"""曲库读写（复用 iidx-datatools 的 musicdata_tool.py，不重写格式）

设计要点：
  · 只读源曲库，产物写到输出目录
  · 新增记录 = 深拷贝一条"结构最简单"的现有记录，只改必要字段
    （未知字段全部继承真实数据，避免自己编造）
  · 新歌 ID 从当前版本块尾部（32999）往上/下找空位，并在 registry 里登记
"""
from __future__ import annotations

import copy
import struct
import sys
from pathlib import Path

# 内置副本优先（打包后没有 _ref 目录），开发时回退到 _ref
_BUNDLED = Path(__file__).resolve().parent / "_vendor"
_REF = Path(__file__).resolve().parent.parent / "_ref" / "iidx-datatools"
for _p in (_BUNDLED, _REF):
    if (_p / "musicdata_tool.py").exists():
        if str(_p) not in sys.path:
            sys.path.insert(0, str(_p))
        break

import musicdata_tool as mdt  # noqa: E402

SUPPORTED_VER = set(range(20, 35))   # 20–34：布局按代分段（见 core/reapply.py）
MAX_ID = 99999                     # 槽表最大支持 99999（100 代 * 1000）
ORIGIN_NAMES = [
    "1ST", "SUBSTREAM", "2ND", "3RD", "4TH", "5TH", "6TH", "7TH", "8TH", "9TH",
    "10TH", "IIDX RED", "HAPPYSKY", "DISTORTED", "GOLD", "DJ TROOPERS", "EMPRESS",
    "SIRIUS", "RESORT ANTHEM", "LINCLE", "TRICORO", "SPADA", "PENDUAL", "COPULA",
    "SINOBUZ", "CANNON BALLERS", "ROOTAGE", "HEROIC VERSE", "BISTROVER",
    "CAST HOUR", "RESIDENT", "EPOLIS", "PINKY CRUSH", "SPARKLE SHOWER", "ZINRAI",
]
ORIGIN_DEFAULT = 1          # SUBSTREAM：官方只有 12 首，最干净的可用分类


def origin_index(value) -> int:
    """接受名字（"SUBSTREAM"）或整数索引，返回合法的索引"""
    if isinstance(value, int):
        idx = value
    else:
        text = str(value or "").strip().upper()
        if text.isdigit():
            idx = int(text)
        elif text in ORIGIN_NAMES:
            idx = ORIGIN_NAMES.index(text)
        else:
            raise ValueError(f"未知的 ORIGIN 分类: {value!r}")
    if not 0 <= idx < len(ORIGIN_NAMES):
        raise ValueError(f"ORIGIN 索引越界: {idx}")
    return idx

TEXT_LIMITS = {"title": 0x100, "title_ascii": 0x40, "genre": 0x80,
               "artist": 0x100, "subtitle": 0x100,
               # 0x20 的 cp932 定长字段；写库时 vendor 只按字符数截断（input[:0x20]），
               # 32 个双字节字符会编成 64 字节 → 整条记录变长、后面的记录全部错位。
               "bga_filename": 0x20}


def contents_of(db_path) -> Path:
    """从曲库路径反推 contents（游戏根下那个 contents 目录）。

    曲库只有两种放法：
      <contents>/data/info/<槽>/music_data.bin            原版模式
      <contents>/data_mods/<mod>/info/<槽>/music_omni.bin  omni / 我们自己的 mod
    所以从右往左找第一个 data 或 data_mods 目录，切在它前面就是 contents。

    ★ 以前 core/convert.py 里是硬写 `parents[3]`：对原版模式（data/info/<槽>）刚好对，
      对 mod 模式（data_mods/<mod>/info/<槽>）会得到 data_mods —— 于是
      `assets.thumbnail_spec()` 找不到 graphic/movie_thumbnail，**omni 目标永远不写选曲封面**
      （27–31 代连影片容器也判不出来，只能退回 mp4 默认值）。
    """
    p = Path(db_path)
    parts = list(p.parts)
    low = [x.lower() for x in parts]
    # 取**最深**的那个 data / data_mods：路径本身很可能把某一级目录叫 data
    # （D:\data\game\contents\data\info\0\... 用 index() 会切到 D:\ 去）
    hits = [i for i, x in enumerate(low) if x in ("data_mods", "data")]
    if hits:
        return Path(*parts[:max(hits)])
    return p.parent


class MusicDBError(RuntimeError):
    pass


def _trim(text: str, field: str, ver: int = 34) -> str:
    """按字段的字节上限裁剪；cp932 字段顺带剔除无法编码的字符。

    v32+ 的 title/genre/artist/subtitle 是 UTF-16；v20–31 全是 cp932 0x40。
    """
    limit = TEXT_LIMITS.get(field)
    if not limit:
        return text
    if ver < 32 and field in ("title", "title_ascii", "genre", "artist", "subtitle"):
        limit = 0x40                        # 旧代这几个字段都是 0x40 的 cp932
        keep, used = [], 0
        for ch in text or "":
            try:
                b = ch.encode("cp932")
            except UnicodeEncodeError:
                continue
            if used + len(b) > limit - 2:
                break
            keep.append(ch)
            used += len(b)
        return "".join(keep)
    if field in ("title", "genre", "artist", "subtitle"):
        out = text
        while out and len(out.encode("utf-16-le", "ignore")) > limit - 2:
            out = out[:-1]
        return out
    # cp932 定长字符串
    keep, used = [], 0
    for ch in text:
        try:
            b = ch.encode("cp932")
        except UnicodeEncodeError:
            continue
        if used + len(b) > limit - 2:
            break
        keep.append(ch)
        used += len(b)
    return "".join(keep)


class MusicDB:
    def __init__(self, path: Path, read_only_ok: bool = False):
        self.path = Path(path)
        if not self.path.exists():
            raise MusicDBError(f"曲库文件不存在：{self.path}")
        from . import dbmask
        try:
            plain, self.masked = dbmask.read_db(self.path)
        except ValueError as e:
            raise MusicDBError(str(e)) from e
        raw = plain
        self._tmp_plain = None
        if self.masked:
            # mdt 只吃文件路径：混淆库先落成临时明文再解析；
            # in_memory=True 已经把数据读进内存，解析完立刻删掉，别把明文留在 %TEMP%。
            import os
            import tempfile
            fd, tmp = tempfile.mkstemp(suffix=".bin")
            os.close(fd)
            self._tmp_plain = Path(tmp)
            self._tmp_plain.write_bytes(plain)
        try:
            self._data = mdt.extract_file(
                str(self._tmp_plain or self.path), None, in_memory=True)
        except BaseException as e:                             # noqa: BLE001
            # vendor 在未知版本时是 raise SystemExit（不是 Exception），
            # 之前漏接 → 线程直接死掉 → 队列卡住
            ver = struct.unpack_from("<I", raw, 4)[0]
            raise MusicDBError(
                f"曲库版本 v{ver} 的布局我们还解析不了（只支持 v20–v34）。"
                f"原始错误：{e}") from e
        finally:
            if self._tmp_plain is not None:
                try:
                    self._tmp_plain.unlink()
                except OSError:
                    pass
                self._tmp_plain = None
        self.version = self._data["data_ver"]
        self.writable = self.version in SUPPORTED_VER
        if not self.writable and not read_only_ok:
            raise MusicDBError(
                f"曲库版本 v{self.version} 未验证（只支持 {sorted(SUPPORTED_VER)} 写入）。"
                f"可以读来查看，但不能转换/部署到这一代。")
        self.entries = self._data["data"]
        # ★ 记住原文件的槽表大小：默认保存必须沿用，否则会把扩大的 ID 空间写回 33000
        #   v<32 是 u16 @0x0A，v>=32 是 u32 @0x0C
        if self.version >= 32:
            self.slot_total = struct.unpack_from("<I", raw, 0x0C)[0]
        else:
            self.slot_total = struct.unpack_from("<H", raw, 0x0A)[0]

    # ---------------------------------------------------------------- 查询
    @property
    def ids(self) -> set[int]:
        return {e["song_id"] for e in self.entries}

    def find(self, song_id: int) -> dict | None:
        return next((e for e in self.entries if e["song_id"] == song_id), None)

    def summary(self) -> dict:
        ids = sorted(self.ids)
        return {"version": self.version, "count": len(self.entries),
                "id_min": ids[0] if ids else None, "id_max": ids[-1] if ids else None,
                "path": str(self.path)}

    # ---------------------------------------------------------------- 模板
    def template(self) -> dict:
        """挑一条"结构最简单"的记录当模板：无 DP、无 Beginner/Leggendaria。"""
        best = None
        best_score = 1e9
        for e in self.entries:
            if e["song_id"] == 0:
                continue
            score = 0
            score += sum(1 for k in ("DPB_level", "DPN_level", "DPH_level", "DPA_level", "DPL_level") if e[k])
            score += sum(1 for k in ("SPB_level", "SPL_level") if e[k])
            if e["song_id"] == 29912:
                score -= 0.5
            if score < best_score:
                best, best_score = e, score
        if best is None:
            raise MusicDBError("曲库里找不到可用模板记录")
        return best

    # ---------------------------------------------------------------- 写入
    def drop_song(self, song_id: int) -> bool:
        """从内存的记录表里摘掉这首歌（重复转换同一首歌时用）。

        ★ 只改 self.entries，不碰磁盘：下一次 save() 写出去时那条记录才会消失。
        要立刻按字节从曲库文件里摘掉一条记录（游戏侧马上生效），用
        core.reapply.remove_song(db_path, song_id)——两者名字不同是为了不混。
        """
        before = len(self.entries)
        self.entries = [e for e in self.entries if e["song_id"] != song_id]
        return len(self.entries) != before

    def add_song(self, song_id: int, title: str, title_ascii: str, genre: str, artist: str,
                 levels: dict[int, int], bga_filename: str = "",
                 subtitle: str = "", game_version: int | None = None,
                 font_idx: int | None = None) -> dict:
        """levels: {槽号: 等级}。SP：0=SPH 1=SPN 2=SPA 3=SPB 4=SPL；
        DP：6=DPH 7=DPN 8=DPA 9=DPB 10=DPL。

        game_version 是**这首歌归到哪一代的文件夹**（记录 0x3DC，官方叫 debut version），
        不是曲库格式版本（那是 self.version，决定记录长度与字段布局）。两个概念以前共用
        一个形参名 version，改代码时极易写反（docs/LOGIC.md §8-L4）。
        """
        if not 0 <= int(song_id) <= MAX_ID:
            raise MusicDBError(f"歌曲 ID {song_id} 超出范围 0~{MAX_ID}")
        if song_id in self.ids:
            raise MusicDBError(f"歌曲 ID {song_id} 已存在")
        entry = copy.deepcopy(self.template())
        entry.update({
            "song_id": song_id,
            "title": _trim(title, "title", self.version),
            "title_ascii": _trim(title_ascii, "title_ascii", self.version),
            "genre": _trim(genre, "genre", self.version),
            "artist": _trim(artist, "artist", self.version),
            "subtitle": _trim(subtitle, "subtitle", self.version),
            # 注意：不能写 `version or self.version`——1ST 的 version 是 0，
            # `0 or 34` 会变成 34，歌就跑到 34 代文件夹去了（2026-11-08 定位）
            # 注意区分：这里是「文件夹归属」，不是曲库格式版本
            "game_version": self.version if game_version is None else int(game_version),
            # 0x20 的 cp932 定长字段，双字节字符不裁会撑破记录（见 TEXT_LIMITS 注释）
            "bga_filename": _trim(bga_filename, "bga_filename", self.version),
            "SPB_level": 0, "SPN_level": 0, "SPH_level": 0, "SPA_level": 0, "SPL_level": 0,
            "DPB_level": 0, "DPN_level": 0, "DPH_level": 0, "DPA_level": 0, "DPL_level": 0,
            # 下面这些是从模板记录继承来的，必须显式清掉：
            #   afp_flag  = 0x6B0 的坏判层开关（继承会让歌"开关开着却没图形包"）
            #   afp_data  = 0x6B4 起的附加串
            #   other_folder = 曲库文件夹位图（不该跟着模板走）
            "font_idx": (pick_font_idx(title, subtitle)
                         if font_idx is None else int(font_idx)),
            # ★ 副标题要"显示"必须带 texture_subtitle（0x3D4）：官方带版权行的 68 首里
            #   50 首是 2、13 首是 1，剩下 5 首 subtex=0 的（JASRAC 标注）压根不显示。
            #   我们之前一直写 0 → 文字在库里但游戏不画。
            "texture_subtitle": 2 if (subtitle or "").strip() else 0,
            "afp_flag": 0,
            "afp_data": ["" for _ in range(len(entry.get("afp_data") or [0] * 10))],
            "other_folder": 0,
        })
        slot_key = {1: "SPN_level", 0: "SPH_level", 2: "SPA_level",
                    3: "SPB_level", 4: "SPL_level",
                    # DP 侧（§8-L10）：以前只有 SP 键，DP 槽的等级会被静默丢掉
                    7: "DPN_level", 6: "DPH_level", 8: "DPA_level",
                    9: "DPB_level", 10: "DPL_level"}
        for slot, lv in levels.items():
            key = slot_key.get(slot)
            if key:
                entry[key] = max(1, min(12, int(lv)))
        self.entries.append(entry)
        return entry

    def save(self, out_path: Path, slot_total: int | None = None):
        """写曲库。

        slot_total：槽表大小，默认 None = 沿用读进来时的槽表大小（没有再按
        `data_ver*1000+1000`）。传更大的值可以让 ID 突破当前代号的 1000 个号
        （例如 100000 → 支持 99xxx）。
        实现技巧：第三方 writer 只会按 `ver*1000+1000` 算表长，所以用一个"假的
        data_ver"写出去，再把头部 0x04 的版本号改回真实值——记录布局在 v32+ 是同一套，
        假版本必须 >= 32 才能保证格式正确。

        ★ 记录 ID 必须 < slot_total：槽表里没有对应项时游戏看不见这首歌，
          而记录字节还是会写进去（读端按条数读 → 表与记录不一致）。这里直接拒写。
        """
        if not getattr(self, "writable", True):
            raise MusicDBError(
                f"曲库版本 v{self.version} 未验证，拒绝写入（只支持 {sorted(SUPPORTED_VER)}）")
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        natural = self.version * 1000 + 1000
        if slot_total is None:
            # ★ 默认沿用读取时的槽表大小，避免把扩大的 ID 空间悄悄写回 33000
            slot_total = getattr(self, "slot_total", None) or natural
        too_high = [e["song_id"] for e in self.entries if e["song_id"] >= slot_total]
        if too_high:
            need = max(too_high) // 1000 * 1000 + 1000
            raise MusicDBError(
                f"有 {len(too_high)} 条记录的 ID 超出槽表大小 {slot_total}"
                f"（例如 {sorted(too_high)[:3]}）；写出去游戏看不到它们。"
                f"请把 slot_total 调到 {need} 或更大")
        if slot_total == natural:
            with open(out_path, "wb") as f:
                mdt.writer(self.version, f, self.entries)
            self._maybe_mask(out_path)
            return out_path

        if self.version < 32 and slot_total != natural:
            raise MusicDBError(
                f"v{self.version} 的槽表大小固定为 {natural}，不能扩到 {slot_total}")
        if slot_total % 1000 or slot_total < natural:
            raise MusicDBError(
                f"slot_total 必须是 1000 的倍数且 >= {natural}，收到 {slot_total}")
        if slot_total < int(getattr(self, "slot_total", 0) or 0):
            raise MusicDBError(
                f"不能把槽表从 {self.slot_total} 缩小到 {slot_total}（会截掉高 ID 的记录）")
        fake_ver = slot_total // 1000 - 1        # fake_ver*1000+1000 == slot_total
        if fake_ver < 32:
            raise MusicDBError("slot_total 太小，对应版本号 < 32 会破坏记录布局")

        import io
        import struct
        buf = io.BytesIO()
        mdt.writer(fake_ver, buf, self.entries)
        raw = bytearray(buf.getvalue())
        struct.pack_into("<I", raw, 4, self.version)      # 版本号改回真实值
        with open(out_path, "wb") as f:
            f.write(raw)
        self._maybe_mask(out_path)
        return out_path

    def _maybe_mask(self, path: Path) -> None:
        """原库是混淆格式（omnimix）时，写回也要保持混淆，否则游戏读不了"""
        if not getattr(self, "masked", False):
            return
        from . import dbmask
        path = Path(path)
        raw = path.read_bytes()
        path.write_bytes(dbmask.mask(raw))


def id_block_of(db: MusicDB) -> tuple[int, int]:
    """本代号段的可分配范围 [下限, 上限]（v34 → 34000..34999）"""
    base = db.version * 1000
    return base, base + 999


def pick_font_idx(*texts: str) -> int:
    """按文字内容挑字体号（0=纯 ASCII 字体，2=日文字体）

    实测官方 34 库：font 0 的 1947 首几乎全是纯 ASCII 标题，
    带假名/汉字的 120+157+159+185 首分别用 1/2/3/4（都是日文字体家族）。
    我们的模板歌是纯 ASCII（font 0），所以带中文/日文的标题会缺字形 → 乱码。
    """
    for s in texts:
        if not s:
            continue
        if any(ord(c) > 0x7F for c in s):
            return 2
    return 0


def id_range(db: MusicDB, top: int | None = None,
             block: int | None = None) -> tuple[int, int, int | None]:
    """算出实际会用的号段区间：(下限, 上限, 被夹掉的 top)。

    block 指「放入的文件夹」对应的千位号段（1ST/SUBSTREAM = 1、第 n 代 = n）。
    给了 block 就**不许越出这个号段**：游戏按 ID 千位归类，记录标 1ST、ID 却是
    34xxx 的歌会跑到 34 文件夹（2026-11-07 反馈），所以 top 超界时夹到 lo+999，
    并把被夹掉的原始 top 作为第三项返回，让调用方警告用户（别静默改号）。
    第三个返回值不是 None 就表示「用户的 ID 上限没被采纳」。
    """
    if block is not None:
        lo = max(1000, int(block) * 1000)
        natural_hi = lo + 999
    else:
        lo, natural_hi = id_block_of(db)
    hi = natural_hi if top is None else int(top)
    clamped: int | None = None
    if block is not None and hi > lo + 999:
        clamped, hi = hi, lo + 999
    return lo, hi, clamped


def allocate_song_id(db: MusicDB, top: int | None = None,
                     block: int | None = None) -> int:
    """从号段上限往下找第一个空位。

    top=None → 用本代号段的顶（v34 就是 34999），不写死任何版本号。
    top 可显式指定（GUI 里可改），用于跨代/实验性分配；给了 block 时超界会被
    夹到号段内（见 id_range），调用方应把第三个返回值报给用户。
    block 指定号段（千位）：放 SUBSTREAM 时官方歌都在 1xxx，所以按文件夹选号段
    （block=1 → 1000~1999）。不传就沿用本代号段。
    """
    lo, hi, _clamped = id_range(db, top, block)
    if db.version < 32:
        # 旧代：槽表是 u16，空槽/占位槽很多，直接扫真实空位，从高往低取
        from . import dbmask, reapply
        raw, _masked = dbmask.read_db(db.path)
        _lay, _avail, slots, _base = reapply.layout_of(raw)
        free = reapply.free_slots(raw, lo, min(hi, slots - 1))
        if not free:
            raise MusicDBError(f"号段 {lo}~{hi} 没有空位")
        return max(free)
    if hi < lo:
        raise MusicDBError(f"ID 上限 {hi} 低于本代号段起点 {lo}")
    if hi > MAX_ID:
        raise MusicDBError(f"ID 上限 {hi} 超过最大值 {MAX_ID}")
    used = db.ids
    for sid in range(hi, lo - 1, -1):
        if sid not in used:
            return sid
    raise MusicDBError(
        f"号段 {lo}~{hi} 已经没有空位；可以调高「ID 上限」到其它号段，"
        f"或手动指定一个空号")


def slot_total_for(db: MusicDB, song_id: int) -> int:
    """要让 song_id 能用，槽表至少要多大（1000 的倍数）。

    ★ 必须把**读进来时的槽表大小**也算进去：omni 包可能自带超出本代号段的曲目
    （例如 32 的 omni 包里有一首 99001 的示例曲 → 槽表被扩到 100000）。
    以前只取 max(need, natural) 会把槽表缩回 33000，把那些记录整段截掉。
    """
    need = (song_id // 1000 + 1) * 1000
    natural = db.version * 1000 + 1000
    existing = int(getattr(db, "slot_total", 0) or 0)
    return max(need, natural, existing)


