"""我们自己的歌曲库（程序侧，不放在游戏目录）

为什么存原始记录：
  · 重应用时零字段映射，直接把这 2040 字节粘回曲库，不怕我们解析/写回出错
  · 每首只有 2 KB
  · 另外存一份 JSON，跨代（34→35）时按新布局重建要用

目录结构：
  <root>/index.json               所有歌的索引（含 base_db_sha256）
  <root>/index.json.bak           上一次完好的索引（index.json 写坏时兜底）
  <root>/records/<id>.rec         2040 字节原始记录
  <root>/records/<id>.json        可读字段
  <root>/merged/<name>.merged.xml 三个 XML 的增量文件（只含我们的条目）

写入规矩（2026-11-29 AC 批）：三个文件都走「同目录 .tmp + os.replace」原子写，
索引写入前把上一次完好的 index.json 备份成 index.json.bak。原因是以前 index()
读坏文件时静默返回空索引，紧接着 save_song 又整份覆盖 —— 索引半写坏一次就会把
全部歌曲条目清空（records/*.rec 还在，界面上却一首不剩）。
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil

RECORD_SIZE = 2040          # 新代（32+）记录长度，仅作参考；旧代 800/832/836/1324


def _atomic_write(path: pathlib.Path, data: bytes) -> None:
    """原子写：先写同目录临时文件，再 os.replace 换名。

    临时名带 pid，避免上一个崩溃残留的 .tmp 挡住这一次（os.replace 会覆盖目标，
    但不会覆盖同名 .tmp 的写入冲突）。
    """
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _json_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")


def _parse_index(path: pathlib.Path) -> dict | None:
    """读并校验一个索引文件；读不出来或结构不对返回 None（不抛异常）。"""
    try:
        idx = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(idx, dict) and isinstance(idx.get("songs"), dict):
        return idx
    return None


class SongLib:
    def __init__(self, root: str | pathlib.Path):
        self.root = pathlib.Path(root)
        self.records_dir = self.root / "records"
        self.merged_dir = self.root / "merged"
        self.index_path = self.root / "index.json"
        self.index_bak = self.root / "index.json.bak"
        self.repair_note = ""       # index() 修过索引时写一句原因，给界面显示

    # ---------------------------------------------------------------- 基础
    def _ensure(self):
        self.records_dir.mkdir(parents=True, exist_ok=True)
        self.merged_dir.mkdir(parents=True, exist_ok=True)

    def index(self) -> dict:
        """读索引：index.json → 从 records/*.json 重建 → index.json.bak。

        records 排在备份之前：每首歌都有 records/<id>.json，重建出来最完整；
        备份是「上一次保存前」的索引，天生少一条，只在 records 也读不到时兜底。
        后两条路会在 self.repair_note 里留一句话（界面据此提示用户），
        真正把 index.json 写回去要等下一次保存 —— 读操作不落盘。
        """
        self.repair_note = ""
        if self.index_path.exists():
            idx = _parse_index(self.index_path)
            if idx is not None:
                return idx
        rebuilt = self._rebuild_index()
        if rebuilt["songs"]:
            self.repair_note = (f"index.json 读不出来，已从 records/ 找回 "
                                f"{len(rebuilt['songs'])} 首（下次保存时重建 index.json）")
            return rebuilt
        if self.index_bak.exists():
            idx = _parse_index(self.index_bak)
            if idx is not None:
                self.repair_note = "index.json 读不出来，已改用备份 index.json.bak"
                return idx
        if self.index_path.exists() or self.index_bak.exists():
            self.repair_note = "索引和 records/ 都读不出来，本机库显示为空"
        return {"version": 1, "songs": {}}

    def _rebuild_index(self) -> dict:
        """按 records/<id>.json 重建索引（.rec 里只有二进制，元数据在 .json）。"""
        songs: dict[str, dict] = {}
        if self.records_dir.is_dir():
            for p in sorted(self.records_dir.glob("*.json")):
                if not p.stem.isdigit():
                    continue
                try:
                    meta = json.loads(p.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if isinstance(meta, dict):
                    songs[p.stem] = meta
        return {"version": 1, "songs": songs}

    def save_index(self, idx: dict):
        self._ensure()
        # 只备份「读得出来」的旧索引：现在的 index.json 已经坏了就别拿它盖掉好备份
        if self.index_path.exists() and _parse_index(self.index_path) is not None:
            try:
                shutil.copyfile(self.index_path, self.index_bak)
            except OSError:
                pass
        _atomic_write(self.index_path, _json_bytes(idx))

    # ---------------------------------------------------------------- 写入
    def save_song(self, song_id: int, record: bytes, meta: dict):
        """存一首：原始记录 + 可读字段 + 索引条目"""
        self._ensure()
        if not record:
            raise ValueError("记录为空，跳过")
        _atomic_write(self.records_dir / f"{song_id}.rec", record)
        _atomic_write(self.records_dir / f"{song_id}.json", _json_bytes(meta or {}))
        idx = self.index()
        meta = dict(meta or {}, record_size=len(record))
        idx.setdefault("songs", {})[str(song_id)] = meta
        self.save_index(idx)

    def remove_song(self, song_id: int):
        """删本机库里的记录副本（records/<id>.rec/.json），不动游戏曲库。"""
        idx = self.index()
        idx.get("songs", {}).pop(str(song_id), None)
        self.save_index(idx)
        for suffix in (".rec", ".json"):
            p = self.records_dir / f"{song_id}{suffix}"
            if p.exists():
                p.unlink()

    # ---------------------------------------------------------------- 读取
    def songs(self) -> dict[int, dict]:
        idx = self.index()
        out = {}
        for k, v in (idx.get("songs") or {}).items():
            try:
                out[int(k)] = v
            except ValueError:
                continue
        return out

    def record(self, song_id: int) -> bytes | None:
        p = self.records_dir / f"{song_id}.rec"
        return p.read_bytes() if p.exists() else None

    # ---------------------------------------------------------------- merged xml
