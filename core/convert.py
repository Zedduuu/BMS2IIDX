"""BMS to IIDX omnimix song package: orchestration layer.

input : one BMS song folder + a music_omni.bin (read only)
output: <out>/data_mods/omnimix/sound/<ID>/ and .../info/0/music_omni.bin + report

audio models (audio_mode):
  keysound : one container entry per sample (legacy IIDX keysound model)
  stream   : whole song mixed into ONE stream, notes silenced (modern IIDX model)
  hybrid   : stream carries BGM channel only, notes keep their own keysounds
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import audio, bms, chart1, level, mix as mixer, par, timeline
from . import assets, cli_log
from .musicdb import (ORIGIN_NAMES, MusicDB, allocate_song_id, contents_of,
                      id_range, slot_total_for)

# 扩展名的唯一事实源在 core/bms.py（§8-L1）：扫描与转换共用一份，别再各写一套
CHART_EXTS = bms.CHART_EXTS
PMS_EXTS = bms.PMS_EXTS

# 等级来源的合法取值（§8-L15）：以前是「等于 density 走推荐、其它任何字符串走作者等级」，
# 拼错一个字母（或传空串）会静默变成 author。现在只有这两个值，认不出的值给警告并退回 author。
LEVEL_MODE_DENSITY = "density"
LEVEL_MODE_AUTHOR = "author"
LEVEL_MODES = (LEVEL_MODE_DENSITY, LEVEL_MODE_AUTHOR)


def normalize_level_mode(mode) -> tuple[str, str]:
    """把 level_mode 收敛成 LEVEL_MODES 里的一个值。

    返回 (模式, 警告文案)。警告为空表示原值合法。
    认不出的值退回 author（用 BMS 写的 #PLAYLEVEL）——这是以前「非 density 一律 author」的实际行为，
    只是不再静默（§8-L15）。
    """
    m = str(mode or "").strip().lower()
    if m in LEVEL_MODES:
        return m, ""
    return LEVEL_MODE_AUTHOR, (
        f"未知的等级来源 level_mode={mode!r}（支持 {' / '.join(LEVEL_MODES)}），"
        f"按 author 处理：用 BMS 里写的 #PLAYLEVEL；要按物量推荐请用 density")

NAME_KEYWORDS = [
    (re.compile(r"(leg|leggendaria|spl)", re.I), 5),
    (re.compile(r"(another|_a$|\[a\]|extreme|insane|maniac|black|hardest)", re.I), 4),
    (re.compile(r"(hyper|_h$|\[h\]|hard|ex)", re.I), 3),
    (re.compile(r"(normal|_n$|\[n\]|easy|nov)", re.I), 2),
    (re.compile(r"(beginner|_b$|begin)", re.I), 1),
]


@dataclass
class DifficultyPick:
    path: Path
    slot: int
    label: str
    level: int              # 最终写进曲库的等级（1-12）
    kind: int
    reason: str
    author_level: int = 0   # BMS #PLAYLEVEL 原文（可能 >12 或 0）
    suggest_level: int = 0  # 按物量密度推荐的等级（1-12）
    suggest_cont: float = 0.0   # 推荐连续值（如 7.38）
    density: float = 0.0    # 综合密度指标
    notes: int = 0
    seconds: float = 0.0
    level_source: str = ""  # 这个等级是谁给的：density / author / --level 覆盖（§8-L15）


@dataclass
class Report:
    folder: str = ""
    title: str = ""
    artist: str = ""
    genre: str = ""
    song_id: int = 0
    difficulties: list = field(default_factory=list)
    rejected: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    audio: dict = field(default_factory=dict)
    output: str = ""
    base_db_sha256: str = ""      # 转换时目标曲库的哈希（部署前用来判断包是否被换过）
    ok: bool = False

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        d["difficulties"] = [
            {"file": p.path.name, "slot": p.slot, "label": p.label,
             "level": p.level, "reason": p.reason,
             "author_level": p.author_level, "suggest_level": p.suggest_level,
             "suggest_cont": p.suggest_cont, "density": p.density,
             "notes": p.notes, "seconds": p.seconds,
             "level_source": p.level_source} for p in self.difficulties
        ]
        return d


def scan_folder(folder: Path):
    rep = Report(folder=str(folder))
    charts = []
    for p in sorted(folder.iterdir()):
        if not p.is_file():
            continue
        low = p.suffix.lower()
        if low in PMS_EXTS:
            rep.rejected.append(f"{p.name}: PMS (9 keys) not supported")
            continue
        if low not in CHART_EXTS:
            continue
        try:
            c = bms.parse(p)
        except Exception as e:                                     # noqa: BLE001
            rep.rejected.append(f"{p.name}: parse failed {e}")
            continue
        hard = [r for r in c.rejected if "RANDOM" in r or "\u968f\u673a" in r]
        if hard:
            rep.rejected.append(f"{p.name}: {'/'.join(sorted(set(hard)))}")
            continue
        if c.rejected:                       # 其余问题不致命，但要告诉用户
            rep.warnings.append(f"{p.name}: {'；'.join(sorted(set(c.rejected)))}")
        if not c.notes:
            rep.rejected.append(f"{p.name}: no notes")
            continue
        charts.append(c)
    return charts, rep


def _guess_kind(c):
    raw = (c.header.get("DIFFICULTY") or "").strip()
    if raw.isdigit() and 1 <= int(raw) <= 5:
        return int(raw)
    for rx, kind in NAME_KEYWORDS:
        if rx.search(c.path.stem):
            return kind
    return None


def _slot_from_token(tok) -> int | None:
    """槽名 → 槽号。全名（`DP HYPER`）与裸名（`HYPER`，只当 SP）都收。

    以前裸名直接拿去和 `SLOT_NAMES` 去掉 "DP " 前缀后的名字比，可 SP/DP 去掉前缀
    完全同名（ANOTHER 既是 SP 槽 2 也是 DP 槽 8），于是 `--pick ANOTHER=x.bms` 把
    **DP 谱面**解析成 SP 槽 2，紧接着被侧别校验（`(slot>=6) != is_dp`）丢掉，
    按名字指定 DP 谱面根本不可能（§8-L10 之后暴露）。
    """
    t = " ".join(str(tok or "").strip().upper().split())
    if not t:
        return None
    full = {" ".join(n.upper().split()): s for s, n in chart1.SLOT_NAMES.items()}
    if t in full:
        return full[t]
    want_dp = t.startswith("DP ")
    bare = t[3:] if t.startswith(("SP ", "DP ")) else t
    for name, slot in full.items():
        if name.rsplit(" ", 1)[-1] == bare and (slot >= 6) == want_dp:
            return slot
    return None


def _level(c) -> int:
    raw = (c.header.get("PLAYLEVEL") or "").strip()
    m = re.search(r"\d+", raw)
    lv = int(m.group()) if m else 0
    return max(1, min(12, lv)) if lv else 1


def pick_difficulties(charts, rep, level_mode: str = "density"):
    """把一首歌的所有谱面挑进 IIDX 的难度槽（SP / DP 各一套，docs/LOGIC.md §8-L10）。

    BMS 的 #DIFFICULTY：1=BEGINNER 2=NORMAL 3=HYPER 4=ANOTHER 5=INSANE(≡LEGGENDARIA)
    SP 槽：0=SPH 1=SPN 2=SPA 3=SPB 4=SPL；DP 槽：6=DPH 7=DPN 8=DPA 9=DPB 10=DPL
    ★ BEGINNER（kind 1）按用户要求**不导入**；INSANE（kind 5）导入 **LEGGENDARIA**。
    ★ 一个文件夹里 SP 和 DP 混着放时，自动编排只挑 SP 的（DP 请手工放槽或 --pick），
      否则两种侧别会挤进同一首歌的记录，等级与物量都对不上。
    """
    level_mode, _bad_mode = normalize_level_mode(level_mode)
    if _bad_mode:
        rep.warnings.append(_bad_mode)
    sp_charts = [c for c in charts if not getattr(c, "is_dp", False)]
    dp_charts = [c for c in charts if getattr(c, "is_dp", False)]
    dp_mode = not sp_charts and bool(dp_charts)
    if sp_charts and dp_charts:
        rep.warnings.append(
            f"文件夹里同时有 SP 和 DP 谱面（SP {len(sp_charts)} 张 / DP {len(dp_charts)} 张）："
            f"自动编排只挑 SP 的；要转 DP 就在转换页切到 DP 模式把谱面拖进 DP 槽，"
            f"或用 --pick 6=文件名 指定")
    pool = sp_charts or dp_charts
    s_h, s_n, s_a, s_b, s_l = ((chart1.SLOT_DPH, chart1.SLOT_DPN, chart1.SLOT_DPA,
                                chart1.SLOT_DPB, chart1.SLOT_DPL) if dp_mode else
                               (chart1.SLOT_SPH, chart1.SLOT_SPN, chart1.SLOT_SPA,
                                chart1.SLOT_SPB, chart1.SLOT_SPL))
    scored = [(_guess_kind(c), _level(c), c) for c in pool]
    by_kind = {}
    for kind, lv, c in scored:
        if kind is None:
            continue
        cur = by_kind.get(kind)
        if cur is None or len(c.notes) > len(cur.notes):
            by_kind[kind] = c
    picks = []
    if by_kind:
        for kind, slot in ((3, s_h), (2, s_n), (4, s_a), (5, s_l)):
            if kind in by_kind:
                c = by_kind[kind]
                picks.append(DifficultyPick(c.path, slot, chart1.SLOT_NAMES[slot],
                                            _level(c), kind, f"#DIFFICULTY={kind}"))
        extra = [k for k in by_kind if k not in (2, 3, 4, 5)]
        for _k in extra:
            _c = by_kind[_k]
            if _k == 1:
                # BEGINNER 是按约定不自动导入的（不是识别失败）：说清怎么才能有 B 谱
                rep.warnings.append(
                    f"「{_c.path.name}」标的是 #DIFFICULTY 1（BEGINNER，{_level(_c)} 级），"
                    f"自动编排不会放进 {chart1.SLOT_NAMES[s_b]} 槽；"
                    f"要 B 谱就在转换页手动把它拖进 B 槽再转换")
            else:
                rep.warnings.append(
                    f"「{_c.path.name}」的 #DIFFICULTY={_k} 没有对应槽，已跳过")
    else:
        ordered = sorted(scored, key=lambda t: t[1])
        n = len(ordered)
        if n == 1:
            kind, lv, c = ordered[0]
            picks.append(DifficultyPick(c.path, s_h, chart1.SLOT_NAMES[s_h], lv, 3,
                                        "single chart -> HYPER"))
            rep.warnings.append(
                f"「{c.path.name}」没有 #DIFFICULTY、文件名也没认出来，只有一个谱面就放进 "
                f"{chart1.SLOT_NAMES[s_h]} 槽（#PLAYLEVEL {lv}）；放错了在转换页拖到别的槽")
        else:
            take = ordered[:3]
            slots = {1: [s_n], 2: [s_n, s_a], 3: [s_n, s_h, s_a]}[len(take)]
            labels = {slot: chart1.SLOT_NAMES[slot] for slot in (s_n, s_h, s_a)}
            for (_kind, lv, c), slot in zip(take, slots):
                picks.append(DifficultyPick(c.path, slot, labels[slot], lv, 0,
                                            "ordered by #PLAYLEVEL"))
            detail = "、".join(f"{c.path.name}→{labels[slot]}"
                               for (_k, _lv, c), slot in zip(take, slots))
            rep.warnings.append(
                f"没有 #DIFFICULTY、文件名也没认出难度，按 #PLAYLEVEL 从低到高猜：{detail}"
                f"（猜错了就在转换页把谱面拖到对应槽）")
    _attach_density(picks, level_mode)
    return picks


def _attach_density(picks, level_mode: str = "density"):
    """给每个难度补上"按物量密度推荐的等级"，并按 level_mode 决定最终等级。"""
    for p in picks:
        try:
            ch = bms.parse(p.path)
            tc = timeline.build(ch)
        except Exception:
            continue
        if not tc.notes:
            continue
        notes = len(tc.notes)                       # 与 .1 的 0x10 同口径：普通音 + 长按×1
        sec = max(0.1, tc.total_ms / 1000.0)
        ticks = [n.tick for n in tc.notes]
        if getattr(ch, "is_dp", False):
            # DP 按较忙的一侧估级（§8-L10）：两侧总数翻倍会把等级打满
            sides: dict[int, list[int]] = {}
            for n in tc.notes:
                sides.setdefault(getattr(n, "side", 0), []).append(n.tick)
            rec, cont, dens = level.recommend_busiest(sides, sec)
        else:
            rec, cont, dens = level.recommend(notes, sec, ticks)
        p.notes, p.seconds = notes, round(sec, 1)
        p.author_level = p.level
        p.suggest_level, p.suggest_cont, p.density = rec, cont, dens
        if level_mode == LEVEL_MODE_DENSITY:
            p.level = max(1, min(12, int(rec) or 1))     # 兜底：曲库不接受空/0
            p.level_source = f"{LEVEL_MODE_DENSITY}（物量推荐 {rec}）"
        elif p.author_level:
            p.level = max(1, min(12, p.author_level))
            p.level_source = f"{LEVEL_MODE_AUTHOR}（#PLAYLEVEL {p.author_level}）"
        else:
            p.level = max(1, min(12, int(rec) or 1))
            p.level_source = f"{LEVEL_MODE_AUTHOR}（没写 #PLAYLEVEL，用物量推荐 {rec}）"


def _link_or_copy(src: Path, dst: Path, mode: str):
    """把音频容器放到新歌目录：硬链接（省空间）或复制（默认，最稳）。"""
    import os
    import shutil
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    if mode == "hardlink":
        try:
            os.link(src, dst)
            return "hardlink"
        except OSError:
            pass
    shutil.copy2(src, dst)
    return "copy"


def _purge_stale_outputs(mod_root: Path, song_id: int,
                         keep_sound_dir: bool = False) -> list[str]:
    """覆盖一个已存在的 ID 之前，清掉它留下的旧资源。

    记录被替换掉了，但 .1/.2dx/_pre.2dx、BGA 影片、坏判层 .ifs、缩略图还是上一版留下的：
    新一版不再烤 BGA 时游戏会继续播旧 mp4，旧的 .ifs 会顶掉新的坏判层图，
    旧试听还会跟着新曲走。只动 data_mods/<mod>/ 下属于这个 ID 的文件，不碰别的歌。
    """
    import shutil
    sid = f"{song_id:05d}"
    gone: list[str] = []

    sound_dir = mod_root / "sound" / sid
    if sound_dir.is_dir() and not keep_sound_dir:
        shutil.rmtree(sound_dir, ignore_errors=True)
        gone.append(f"sound/{sid}/")
    sound_root = mod_root / "sound"
    if sound_root.is_dir():
        for p in sound_root.glob(f"{sid}.*"):        # 旧代可能把 .ifs 放在 sound/ 下
            if p.is_file():
                try:
                    p.unlink()
                    gone.append(f"sound/{p.name}")
                except OSError:
                    pass

    movie_dir = mod_root / "movie"
    if movie_dir.is_dir():
        for p in movie_dir.glob(f"{sid}.*"):
            if p.is_file():
                try:
                    p.unlink()
                    gone.append(f"movie/{p.name}")
                except OSError:
                    pass

    for sub, name in (("graphic", f"{sid}.ifs"),
                      ("graphic/thumbnail", f"{sid}.png"),
                      ("graphic/movie_thumbnail", f"{sid}_thum.png"),
                      ("thumbnail", f"{sid}.png"),
                      ("movie_thumbnail", f"{sid}_thum.png")):
        q = mod_root / sub / name
        if q.is_file():
            try:
                q.unlink()
                gone.append(f"{sub}/{name}")
            except OSError:
                pass
    return gone


def _probe_task(args) -> tuple[int, float]:
    """模块级 worker：探测一个采样的时长（并行用）。"""
    old, path = args
    from pathlib import Path as _P
    return old, _probe_seconds(_P(path))


def _probe_seconds(f: Path) -> float:
    """探测采样时长（秒）。任何失败都返回 0.0，绝不中断转换。

    ffprobe 优先（输出干净），再退回 ffmpeg 的 Duration 行；stdout/stderr 都可能为 None。
    ogg/wav 先走 audio.duration_seconds 读文件头（不启子进程；一个采样一次 ffprobe 在
    Windows 上要约 10 ms，上千个采样就是十几秒）。
    """
    fast = audio.duration_seconds(f)
    if fast is not None:
        return fast
    cmds = (
        (["ffprobe", "-v", "error", "-show_entries", "format=duration",
          "-of", "default=nw=1:nk=1", str(f)], "float"),
        (["ffmpeg", "-hide_banner", "-i", str(f), "-f", "null", "-"], "duration"),
    )
    for cmd, mode in cmds:
        try:
            r = cli_log.run(cmd, capture_output=True, text=True)
        except OSError:
            break
        out = (getattr(r, "stdout", None) or "") + "\n" + (getattr(r, "stderr", None) or "")
        if mode == "float":
            for line in out.splitlines():
                line = line.strip()
                if line and line.replace(".", "", 1).isdigit():
                    return float(line)
        else:
            m = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", out)
            if m:
                return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    return 0.0


def _warn_glyphs(rep, subtitle: str):
    """标题/副标题里有没有 IIDX 字体显示不了的字（方块/空白）"""
    try:
        from . import romanize as _rom
        if (subtitle or "").strip():
            bad = _rom.unrenderable(subtitle)
            if bad:
                rep.warnings.append(
                    f"副标题里有 {len(bad)} 个 IIDX 字体没有的字（例：{''.join(bad[:4])}），"
                    "游戏里会显示成空白/省略号；建议只保留日文或英文")
        why = _rom.iidx_unsafe_reason(rep.title)
        if why:
            sug, _r = _rom.suggest_title(rep.title)
            rep.warnings.append(
                f"标题在 IIDX 里可能显示成方块：{why}"
                + (f"；建议改成：{sug}" if sug else "；建议改成英文名"))
    except Exception:                                          # noqa: BLE001
        pass


def _build_poor_layer(rep, src_chart, folder: Path, song_id: int, mod_root: Path,
                      info_db_path: Path, meta_root, lib_root, progress):
    """坏判层：从原曲 #BMP 里找 miss 图，借现成图形包模板生成 graphic/<id>.ifs"""
    try:
        from . import poor as poor_mod
        names = [n for n in (src_chart.bmp.get(e.value) for e in src_chart.bga
                             if e.layer in (1, 2)) if n and "miss" in n.lower()]
        miss_src = None
        for n in names:
            q = folder / n.replace("\\", "/")
            if q.exists():
                miss_src = q
                break
        if miss_src is None:
            rep.warnings.append("坏判层：这首歌没有 miss 图，跳过（界面会显示无坏判层）")
            return
        lib = Path(lib_root) if lib_root else Path.cwd() / "library"
        info = poor_mod.find_template(
            Path(meta_root).parent.parent if meta_root else folder,
            lib, progress=lambda m: progress(f"  {m}"))
        if not info:
            rep.warnings.append("坏判层：找不到可用的图形包模板，跳过")
            return
        out_ifs = mod_root / "graphic" / f"{song_id:05d}.ifs"
        poor_mod.build_pack(Path(info["path"]), miss_src, out_ifs,
                            progress=lambda m: progress(f"  {m}"))
        ok = poor_mod.set_layer_flags(info_db_path, song_id, 2, "00")
        if ok:
            # 开关写在记录的 0x6B0，而本机库那份 .rec 是「加开关之前」存的：补存一份带开关的，
            # 部署时就不必再依赖暂存区曲库（§8-L19：暂存库被重转覆盖就丢开关）。
            try:
                from . import songlib as _songlib
                _rec, _ver = _record_of(info_db_path, song_id)
                if _rec:
                    _lib = _songlib.SongLib(lib)
                    _meta = dict(_lib.songs().get(int(song_id)) or {})
                    _meta.pop("game_version", None)      # 旧键迁移（§8-L4）
                    _meta.update({"id": int(song_id), "afp": 2, "record_version": _ver})
                    _lib.save_song(int(song_id), _rec, _meta)
            except Exception as e:                             # noqa: BLE001
                rep.warnings.append(f"坏判层：本机库记录补存失败（不影响本次转换）：{str(e)[:100]}")
        rep.warnings.append(
            f"坏判层：已用原曲 miss 图生成 {out_ifs.name}"
            + ("，记录开关已打开" if ok else "，但记录开关写入失败"))
    except Exception as e:                                     # noqa: BLE001
        rep.warnings.append(f"坏判层生成失败：{str(e)[:120]}")


def _rollback_partial(mod_root: Path, song_id: int, db_path: Path,
                      db_existed: bool) -> list[str]:
    """转换中途失败时，把这次写出的半套产物删掉（§8-L16）。

    否则 deploy 会把残缺的 .2dx / 只写了一半的 mp4 当成正常文件拷进游戏，
    或者留下一份记录对不上的曲库。只动这个 ID 自己的文件。
    """
    import shutil
    sid = f"{song_id:05d}"
    gone: list[str] = []
    sound_dir = mod_root / "sound" / sid
    if sound_dir.is_dir():
        shutil.rmtree(sound_dir, ignore_errors=True)
        gone.append(f"sound/{sid}/")
    for root_name, pattern in (("movie", f"{sid}.*"), ("sound", f"{sid}.*"),
                               ("graphic", f"{sid}.ifs")):
        d = mod_root / root_name
        if not d.is_dir():
            continue
        for q in d.glob(pattern):
            if q.is_file():
                try:
                    q.unlink()
                    gone.append(f"{root_name}/{q.name}")
                except OSError:
                    pass
    if not db_existed and db_path.is_file():
        try:
            db_path.unlink()
            gone.append(f"info/{db_path.name}")
        except OSError:
            pass
    return gone

def _record_of(db_path: Path, song_id: int) -> tuple[bytes | None, int]:
    """从曲库里取出这首歌的原始记录字节（找不到返回 (None, ver)）。

    `_write_side_files` 与本机库补存共用这一份读取，避免两处各写一遍。
    """
    from . import dbmask, reapply
    raw, _masked = dbmask.read_db(db_path)
    lay, avail, _slots, base = reapply.layout_of(raw)
    for i in range(avail):
        off = base + i * lay.rec
        if off + lay.rec > len(raw):
            break
        sid_off = off + lay.song_id_off
        if int.from_bytes(raw[sid_off: sid_off + 4], "little") == song_id:
            return raw[off: off + lay.rec], lay.ver
    return None, lay.ver


def _write_side_files(meta_root: Path, out_dir: Path, song_id: int, title: str,
                      artist: str, subtitle: str, genre: str, level_map: dict,
                      picking: list[dict], source_folder: str, bga: bool,
                      stagefile: str, chart_dir: Path, with_video: bool,
                      db_path: Path, lib_root: Path, video: Path | None = None,
                      base_db_sha256: str = "",
                      contents: Path | None = None,
                      thumb_source: Path | None = None,
                      with_thumb: bool = True,
                      fallback_bmp: str = "",
                      mod_dir: str = "omnimix",
                      progress=print) -> list[str]:
    """写：我们自己的库记录 + 三个 merged XML + 选曲封面（全部在暂存区）"""
    from . import addons, reapply, songlib

    root = meta_root                      # …/data_mods/omnimix 或 …/contents/data
    stage_root = out_dir / "data_mods" / mod_dir
    notes: list[str] = []

    lib = songlib.SongLib(lib_root)
    # ---- 1) 从刚写好的曲库里取出这首歌的原始记录，存进我们自己的库 ----
    rec_bytes, ver = _record_of(db_path, song_id)
    if rec_bytes:
        lib.save_song(song_id, rec_bytes, {
            "id": song_id, "title": title, "artist": artist,
            "subtitle": subtitle, "genre": genre,
            "levels": level_map, "picks": picking,
            "source_folder": source_folder, "bga": bga,
            "record_version": ver,   # 记录格式版本（不是 0x3DC 的文件夹归属，§8-L4）
            # 与报告里的 base_db_sha256 同义：转换**开始前**目标曲库的哈希
            # （以前这里算的是写库之后暂存库的哈希，同名不同义）
            "base_db_sha256": base_db_sha256 or _sha256_of(db_path),
            "written_at": _now(),
        })
        notes.append(f"记录已存入本机库（{song_id}.rec）")

    # ---- 2) 三个 merged XML：用库里所有歌重建，交给 layeredfs 合并 ----
    songs = lib.songs()

    def _slot_has(name: str) -> Path | None:
        """在 info/0、info/1 里找第一个存在的同名文件（官方 XML 按版本槽放）"""
        for slot in (0, 1):
            q = root / f"info/{slot}/{name}"
            if q.exists():
                return q
        return None

    vname = "video_music_omni" if _slot_has("video_music_omni.xml") \
        else "video_music_list"
    if with_video or any(s.get("bga") for s in songs.values()):
        entries = [{"id": sid, "title": s.get("title", ""), "artist": s.get("artist", ""),
                    "flags": 6}
                   for sid, s in songs.items() if s.get("bga")]
        if entries:
            dst = stage_root / "info/0" / f"{vname}.merged.xml"
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(reapply.build_merged_video(entries))
            notes.append(f"{vname}.merged.xml（{len(entries)} 条）")

    for kind, field in (("title", "title"), ("artist", "artist")):
        base_name = (f"music_{kind}_omni" if _slot_has(f"music_{kind}_omni.xml")
                     else f"music_{kind}_yomi")
        entries = [{"id": sid, "yomi": s.get(field, "")} for sid, s in songs.items()
                   if s.get(field)]
        if entries:
            dst = stage_root / "info/0" / f"{base_name}.merged.xml"
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(reapply.build_merged_yomi(entries))
            notes.append(f"{base_name}.merged.xml（{len(entries)} 条）")

    # ---- 3) 选曲封面 ----
    #     转换页的「封面」勾选框关掉时整段跳过（以前那个勾选框没人读，勾掉照样写）
    if not with_thumb:
        notes.append("封面已关闭（转换页没勾「封面」）")
        return notes
    #     来源优先级：用户挑的帧 → STAGEFILE → BGA 视频抽帧 → 第一张 BMP
    src_pic = chart_dir / stagefile.replace("\\", "/") if stagefile else None
    if thumb_source and Path(thumb_source).exists():
        src_pic = Path(thumb_source)              # 界面上挑中的那一帧优先
    if (src_pic is None or not src_pic.exists()) and video and video.exists():
        from . import thumb as thumb_mod
        if progress:
            progress("  没有 STAGEFILE，从 BGA 视频抽帧挑封面")
        src_pic = thumb_mod.pick_frame(video, count=8,
                                       progress=lambda m: progress(m))
    if (src_pic is None or not src_pic.exists()) and fallback_bmp:
        cand = chart_dir / fallback_bmp.replace("\\", "/")
        if cand.exists():
            src_pic = cand
    if src_pic is not None and src_pic.exists():
        # ★ 这里不能用 db_path 反推：db_path 是**暂存区**里刚写的曲库，
        #   反推出来是 staging 根，那里没有 graphic/ 目录 → 封面永远被跳过。
        #   要看的是「目标安装」的 contents，由 convert() 传进来（§9.3 第 2 项）。
        _spec = assets.thumbnail_spec(ver, contents)
        if _spec is None:
            notes.append(f"封面跳过（v{ver} 没有选曲缩略图）")
            return notes
        thumb_dir, thumb_size = _spec
        # 模板优先用目标安装里现成的官方封面（带边框），不够再退回 mod 目录。
        # 和 gui/services.thumbnail_preview 的查找顺序一致。
        tpl = None
        tpl_dirs = [root / "graphic" / thumb_dir]
        if contents:
            tpl_dirs.append(Path(contents) / "data" / "graphic" / thumb_dir)
        for d in tpl_dirs:
            cands = sorted(d.glob("*.png")) if d.is_dir() else []
            if cands:
                tpl = cands[0]
                break
        out_png = stage_root / "graphic" / thumb_dir / f"{song_id:05d}_thum.png"
        addons.make_thumbnail(src_pic, out_png,
                              tpl if tpl and tpl.exists() else None,
                              size=thumb_size)
        notes.append(f"封面 {thumb_dir}/{song_id:05d}_thum.png"
                     f"（{thumb_size[0]}×{thumb_size[1]}）")
    return notes


RECORD_SIZE = 2040


def _sha256_of(p: Path) -> str:
    """曲库哈希：与部署前的「包是否被换过」校验同一套算法。

    掩码库（原版 mode）磁盘上是加密的，部署那边比的是解密后的明文
    （gui/services.py 里 hashlib.sha256(_db_plain(db))），所以这里也走 dbmask。
    """
    import hashlib
    from . import dbmask
    try:
        raw, _masked = dbmask.read_db(p)
    except Exception:                       # noqa: BLE001 - 非掩码或坏文件按原字节
        raw = p.read_bytes()
    return hashlib.sha256(raw).hexdigest()


def _now() -> str:
    import datetime
    return datetime.datetime.now().isoformat(timespec="seconds")


def convert(folder: Path, db_path: Path, out_dir: Path, song_id=None,
            title=None, artist=None, genre=None, bga: str = "29cy",
            with_preview: bool = True, sample_order: str = "long-first",
            audio_mode: str = "keysound", channels: int = 2,
            fx_track: str = "oneshot", level_mode: str = "density",
            pick_spec: list[str] | None = None, level_spec: list[str] | None = None,
            shared_audio: bool = False, reuse_audio: int | None = None,
            copy_mode: str = "copy", bake_bga: bool = True,
            id_top: int | None = None, meta_root: Path | None = None,
            subtitle: str = '', lib_root: Path | None = None,
            bake_poor: bool = False, thumb_source: Path | None = None,
            with_thumb: bool = True,
    origin_version: int = 1,          # ORIGIN 分类索引：1 = SUBSTREAM
    font_index: int | None = None,    # None = 按标题自动选（纯 ASCII → 0，含日文 → 2）
    mod_dir: str = "omnimix",         # data_mods/<这个名字>/（omni 环境=omnimix，原版=bms2iidx）
    music_db_name: str = "music_omni.bin",   # omni 环境读 music_omni.bin，原版读 music_data.bin
            progress=print) -> Report:
    import time as _tm
    if progress is None:                       # 允许调用方显式传 None 关掉日志
        progress = lambda *_a, **_k: None
    _t0 = _tm.time()
    _phase = {"t": _t0}
    # ★ 这两个默认值只在这里算一次：_write_side_files 与 _build_poor_layer 共用。
    # 以前 _build_poor_layer 拿到的是裸 None（参数默认值），它只能退回 BMS 文件夹找
    # 图形包模板 → 用命令行或直接调 convert() 时坏判层永远报「找不到模板」（§8-L19）。
    _meta_root = Path(meta_root) if meta_root else Path(db_path).parent.parent.parent
    _lib_root = Path(lib_root) if lib_root else Path.cwd() / "library"
    # 目标安装的 contents：缩略图目录（graphic/movie_thumbnail）要用它定位（core.musicdb.contents_of）。
    # 影片容器从 2026-12-02 起只看代次，不再看这个目录，见 core/assets.video_format。
    # 以前缩略图那段用「暂存区曲库」反推，得到的目录里没有 graphic/，封面就永远不写。
    _contents = contents_of(db_path)

    def _mark(msg):
        now = _tm.time()
        progress(f"[{now-_t0:6.1f}s] {msg}")
        _phase["t"] = now

    def _pct(p, msg=""):
        """统一发 "[PROGRESS n] 说明"，界面按百分比画进度条"""
        try:
            progress(f"[PROGRESS {max(0, min(100, int(p)))}] {msg}")
        except Exception:                                      # noqa: BLE001
            pass

    charts, rep = scan_folder(folder)
    _pct(3, "谱面解析完成")
    _mark("解析完成")
    if not charts:
        rep.warnings.append("no convertible chart in this folder")
        return rep
    # 等级来源先归一（§8-L15）：拼错/空串不再静默当 author；归一后的值也用于手工挑谱面那条分支
    level_mode, _bad_mode = normalize_level_mode(level_mode)
    if _bad_mode:
        rep.warnings.append(_bad_mode)
    picks = pick_difficulties(charts, rep, level_mode)
    if pick_spec:
        by_name = {c.path.name.lower(): c for c in charts}
        chosen = []
        _sp_to_dp = dict(chart1.SP_TO_DP_SLOT)
        _dp_to_sp = {dp: sp for sp, dp in _sp_to_dp.items()}
        for spec in pick_spec:
            slot_name, _, fname = spec.partition("=")
            tok = slot_name.strip()
            slot = int(tok) if tok.isdigit() else _slot_from_token(tok)
            if slot is None or not 0 <= slot <= 10:
                rep.warnings.append(
                    f"--pick 槽名无法识别: {slot_name}（可用 0-10，或 HYPER / DP HYPER 这类名字）")
                continue
            c = by_name.get(fname.strip().lower())
            if c is None:
                rep.warnings.append(f"--pick 找不到谱面: {fname}")
                continue
            # 侧别对不上就自动换到同名的另一侧：以前这种谱面会在下面被侧别校验
            # 悄悄丢掉，用户只看到「--pick 指定」的槽没生效（§8-L10）。
            _is_dp = bool(getattr(c, "is_dp", False))
            if (int(slot) >= 6) != _is_dp:
                # DP 谱面落在 SP 槽 → 用 SP→DP 表换到同名的 DP 槽；反之用反向表
                other = _sp_to_dp.get(slot) if _is_dp else _dp_to_sp.get(slot)
                if other is not None:
                    rep.warnings.append(
                        f"--pick {tok}={c.path.name}：「{c.path.name}」是"
                        f"{'DP' if _is_dp else 'SP'} 谱面，"
                        f"{chart1.SLOT_NAMES.get(slot, slot)} 是"
                        f"{'SP' if _is_dp else 'DP'} 槽，已改放 "
                        f"{chart1.SLOT_NAMES.get(other, other)}")
                    slot = other
            old = next((p for p in picks if p.path == c.path), None)
            lv = old.level if old else _level(c)
            chosen.append(DifficultyPick(c.path, slot, chart1.SLOT_NAMES.get(slot, str(slot)),
                                         lv, _guess_kind(c) or 0, "--pick 指定"))
        if chosen:
            # 同一个槽被指了两次：后一张会静默盖掉前一张（timelines / levels 都以槽号为键），
            # 报告里却列着两张谱面。保留第一张，把被忽略的那张说清楚。
            _taken: set[int] = set()
            _uniq = []
            for p in chosen:
                if p.slot in _taken:
                    rep.warnings.append(
                        f"--pick 槽 {chart1.SLOT_NAMES.get(p.slot, p.slot)} 被指定了多张谱面，"
                        f"只保留第一张；忽略「{p.path.name}」")
                    continue
                _taken.add(p.slot)
                _uniq.append(p)
            picks = _uniq
            _attach_density(picks, level_mode)     # 手工挑的谱面也要算推荐等级
    if level_spec:
        for spec in level_spec:
            slot_name, _, val = spec.partition("=")
            try:
                want = max(1, min(12, int(val)))
            except ValueError:
                rep.warnings.append(f"--level 数值非法: {spec}")
                continue
            tok = slot_name.strip()
            # 先按槽名/槽号精确定位那个槽；名字认不出来才退回旧的"按名字模糊匹配"，
            # 否则 --level HYPER=12 会把 SP HYPER 和 DP HYPER 同时改掉。
            slot = int(tok) if tok.isdigit() else _slot_from_token(tok)
            hit = [p for p in picks if slot is not None and p.slot == slot]
            if slot is None:
                hit = [p for p in picks
                       if p.label.replace("DP ", "").upper() == tok.upper()]
            if not hit:
                rep.warnings.append(f"--level 找不到对应的槽: {spec}")
            for p in hit:
                p.level_source = f"--level 覆盖（原 {p.level_source or '未知'}）"
                p.level = want
    # 槽位必须和谱面侧别一致（§8-L10）：DP 谱面写进 SP 槽，.1 里就没有 P2 侧；
    # SP 谱面进 DP 槽，游戏按 DP 谱启动却只有 P1 音符。
    if picks:
        _by_path = {c.path: c for c in charts}
        _bad_side = []
        for p in picks:
            c = _by_path.get(p.path)
            if c is None:
                continue
            _is_dp = bool(getattr(c, "is_dp", False))
            if (int(p.slot) >= 6) != _is_dp:
                _bad_side.append(p)
                rep.warnings.append(
                    f"跳过 {p.label}：「{c.path.name}」是 {'DP' if _is_dp else 'SP'} 谱面，"
                    f"不能放进 {chart1.SLOT_NAMES.get(p.slot, p.slot)} 槽")
        if _bad_side:
            _bad = {id(p) for p in _bad_side}
            picks = [p for p in picks if id(p) not in _bad]
    if not picks:
        rep.warnings.append("no usable difficulty")
        return rep

    # 旧代能存哪些难度：门槛只有一份，见 core/chart1.py 的 SLOT_MIN_VER / slot_allowed。
    try:
        from . import dbmask as _dm, reapply as _ra
        _raw, _ = _dm.read_db(Path(db_path))
        _lay, _a, _s, _b = _ra.layout_of(_raw)
        _ver = _lay.ver
    except Exception:                                          # noqa: BLE001
        _ver = None
    if _ver is not None:
        dropped, keep = [], []
        for p in picks:
            ok, why = chart1.slot_allowed(_ver, p.slot)
            if ok:
                keep.append(p)
            else:
                dropped.append(p)
                rep.warnings.append(f"跳过 {p.label}：{why}")
        if dropped:
            picks = keep
    if not picks:
        rep.warnings.append("该曲库版本存不了任何选中的难度")
        return rep

    rep.difficulties = picks

    timelines = {}
    for pick in picks:
        c = next(x for x in charts if x.path == pick.path)
        tc = timeline.build(c)
        timelines[pick.slot] = (tc, c)
        rep.warnings.extend(f"[{pick.label}] {w}" for w in tc.warnings)

    src_chart = next(x for x in charts if x.path == picks[0].path)

    # 目录只扫一次，建"小写文件名 → 路径"和"小写主名 → 路径"两张索引。
    # 之前每个采样找不到就直接扫整个目录（1176 个文件 × 1220 次 ≈ 39 秒）。
    by_name: dict[str, Path] = {}
    by_stem: dict[str, Path] = {}
    for f in folder.iterdir():
        if f.is_file():
            by_name.setdefault(f.name.lower(), f)
            by_stem.setdefault(f.stem.lower(), f)

    def resolve_name(name):
        if not name:
            return None
        rel = name.replace("\\", "/")
        p = folder / rel
        hit = by_name.get(p.name.lower())
        if hit:
            return hit
        return by_stem.get(p.stem.lower())

    # 采样号 → 文件名并集：--shared-audio / --reuse-audio 要求"同一文件夹同一套编号"，
    # 所以并集仍然要建。但**真正打包**时按每个谱面自己的 #WAV 取文件（见 _key）：
    # 同一个号在不同难度里指向不同文件是常态（实测 C:\BMS\BMS1：88 个多谱面文件夹里
    # 54 个有这种冲突，861 个谱面受影响）。旧做法只取并集里先出现的那个名字，
    # 这些谱面就会发出别人的音（docs/LOGIC.md L5）。
    wav_union: dict[int, str] = {}
    for _c in charts:
        for _id, _nm in _c.wav.items():
            if not _id or _id <= 0 or not _nm:
                continue
            wav_union.setdefault(_id, _nm)

    def _key(chart, old_id: int) -> tuple[int, str | None]:
        """容器条目的身份 = (原采样号, 该谱面自己的文件的**主名**小写)。

        为什么用主名而不是完整文件名：实测冲突绝大多数是同一段音存了两种格式
        （909sner.ogg / 909sner.wav），这类必须合并成一条，否则容器白白翻倍；
        主名也不同才是真的两个音源，那才各占一条、各发各的音。
        谱面自己没定义这个号时退回并集（保持旧行为，不让它凭空变静音）。
        """
        nm = chart.wav.get(old_id) or wav_union.get(old_id)
        if not nm:
            return (int(old_id), None)
        base = str(nm).replace("\\", "/").rsplit("/", 1)[-1]
        stem = base.rsplit(".", 1)[0] if "." in base else base
        return (int(old_id), stem.lower())

    def resolve_key(key) -> Path | None:
        if not key or not key[1]:
            return None
        return by_stem.get(key[1]) or resolve_name(key[1])

    # ★ 预览事件必须在**采样号重映射之前**快照，否则会拿到容器编号，解码成别的东西。
    # 存的是 key（原采样号 + 该谱面自己的文件名），不是裸采样号：预览也要按本谱面的音源。
    _prev_slot = max(timelines, key=lambda s: len(timelines[s][0].notes))
    _tc_prev, _chart_prev = timelines[_prev_slot]
    preview_events = sorted(
        [(t, _key(_chart_prev, s)) for t, s in _tc_prev.bgm if s > 0]
        + [(n.tick, _key(_chart_prev, n.sample)) for n in _tc_prev.notes if n.sample > 0])
    mixed_pcm = None

    # 容器条目按 (采样号, 文件) 收集：同一号在不同谱面指不同文件时各占一条
    used_keys: list[tuple[int, str | None]] = []
    _seen_keys: set = set()
    for tc, c in timelines.values():
        for _k in ([_key(c, n.sample) for n in tc.notes if n.sample > 0]
                   + [_key(c, s) for _, s in tc.bgm if s > 0]):
            if _k not in _seen_keys:
                _seen_keys.add(_k)
                used_keys.append(_k)
    used_keys.sort(key=lambda k: (k[0], k[1] or ""))
    used_ids = {k[0] for k in used_keys}
    _names_by_id: dict[int, set] = {}
    for _k in used_keys:
        _names_by_id.setdefault(_k[0], set()).add(_k[1])
    _split_ids = sorted(i for i, names in _names_by_id.items() if len(names) > 1)
    if _split_ids:
        _detail = "；".join(
            f"{i}: " + " / ".join(sorted(str(n) for n in _names_by_id[i]))
            for i in _split_ids[:5])
        rep.warnings.append(
            f"{len(_split_ids)} 个采样号在不同谱面里指向不同文件，已按各谱面自己的音源"
            f"分别打包（{_detail}{'…' if len(_split_ids) > 5 else ''}）")
    # 身份快照：下面 remap 会把 n.sample 换成容器号，而 --shared-audio 的并集映射
    # 按**重映射之前的身份**建，必须留一份原值。
    # 2026-11-29（L17）：身份统一成 (原号, 主名) 后，shared 与非 shared 是同一套键空间。
    raw_keys = {slot: [_key(c, n.sample) for n in tc.notes]
                for slot, (tc, c) in timelines.items()}
    if sample_order == "long-first":
        # 逐个探测时长也是一个采样一个 ffmpeg 进程 → 必须并行，否则这一步就要一两分钟
        _paths = {k: resolve_key(k) for k in used_keys}
        todo = [(i, str(_paths[k])) for i, k in enumerate(used_keys) if _paths[k] is not None]
        dur_by_key = {k: 0.0 for k in used_keys}
        for i, d in par.pmap(_probe_task, todo):
            dur_by_key[used_keys[i]] = float(d)
        used_keys.sort(key=lambda k: (-dur_by_key[k], k[0], k[1] or ""))
        if used_keys:
            _k0 = used_keys[0]
            progress(f"long-first sample order, longest {dur_by_key[_k0]:.1f}s "
                     f"(old id {_k0[0]} / {_k0[1]})")
    remap = {key: i + 1 for i, key in enumerate(used_keys)}
    for tc, c in timelines.values():
        for n in tc.notes:
            n.sample = remap.get(_key(c, n.sample), 0) if n.sample > 0 else 0
        tc.bgm = [(t, remap.get(_key(c, s), 0)) for t, s in tc.bgm]
        tc.bgm = [(t, s) for t, s in tc.bgm if s > 0]

    sample_files = {remap[k]: resolve_key(k) for k in used_keys}
    # 两类"没声音"要分开说，别混成一句：
    #   ① #WAV 里根本没定义这个号 —— 很多谱面拿 01 之类当"无声"占位，是 BMS 常态；
    #   ② 定义了 #WAV，但文件夹里找不到那个音频文件 —— 这才是素材缺了，要提醒。
    # 先只收集（原始 BMS 采样号空间），最后和 shared 并集里的号合并后统一报一次，
    # 否则 --shared-audio 时同一个号会由这里和下面的 lost_undef 各打印一遍。
    # 按 key 判：同一号可能"某个谱面定义了、另一个没定义"，分开算才对
    _undef_raw = [k[0] for k in used_keys if not k[1]]
    _miss_raw = [k[0] for k in used_keys if k[1] and resolve_key(k) is None]

    total_ms = max(tc.total_ms for tc, _ in timelines.values())
    main_slot = max(timelines, key=lambda s: len(timelines[s][0].notes))

    # --shared-audio：采样号按"整个文件夹所有谱面的并集"编号。
    # 这样同一文件夹的多个歌曲副本（--reuse-audio）才能共用同一个 .2dx：
    # 即使第二首复用了音频、跳过了容器生成，也必须用**同一张** id 映射。
    shared_keys: list[tuple[int, str | None]] | None = None
    shared_map: dict[tuple[int, str | None], int] | None = None
    if shared_audio and audio_mode in ("stream", "hybrid"):
        # 并集必须按身份 (原号, 主名) 取：同号不同文件在 shared 下也要各占一条，
        # 否则 --shared-audio 会把 L5 修好的"发出别人的音"重新引回来（docs/LOGIC.md L17）。
        shared_keys = sorted({_key(c, n.value) for c in charts for n in c.notes if n.value > 0},
                             key=lambda k: (k[0], k[1] or ""))
        shared_map = {k: i + 2 for i, k in enumerate(shared_keys)}

    if reuse_audio is not None:
        # 「新建歌曲副本」：音频与另一首完全相同，直接复制/硬链接，不重新混音转码。
        # 前提：两首必须用同一份容器（即 --shared-audio 生成的并集编号）。
        keys_bytes = None
        if shared_map is not None:
            # 并集映射的键是重映射前的身份（容器号查不到）→ 用 raw_keys 的原值
            for slot, (tc, _) in timelines.items():
                for n, key in zip(tc.notes, raw_keys[slot]):
                    n.sample = shared_map.get(key, 2)
                tc.bgm = [(0, 1)]
        else:
            # 没有 --shared-audio 时，能被复用的只可能是"整曲流"容器：
            # 条目 1 = 整曲流、条目 2 = 静音，所以所有音符都指向 2。
            for tc, _ in timelines.values():
                for n in tc.notes:
                    n.sample = 2
                tc.bgm = [(0, 1)]
            rep.warnings.append(
                "复用了没带 --shared-audio 的容器：按整曲流处理全部音符；"
                "源曲若不是 stream 模式，键音会错位")
        progress(f"跳过音频生成，复用歌曲 {reuse_audio:05d} 的容器（{copy_mode}）")
        _mark("复用音频")
        rep.audio = {"mode": f"reuse:{reuse_audio:05d}", "copy_mode": copy_mode}
    elif audio_mode == "schedule":
        # ===== 真实 IIDX 的发声模型 =====
        # 实测 31252：每个音符的同一 tick 上都有一个 0x07 事件，音符附近没有 0x02。
        # 也就是：所有声音由谱面"定时播放"（0x07），按键本身不出声。
        # 这样无论玩家何时按键，声音都与谱面对齐，不会错位。
        all_ids = sorted({n.sample for tc, _ in timelines.values() for n in tc.notes if n.sample > 0}
                         | {s for tc, _ in timelines.values() for _, s in tc.bgm if s > 0})
        id_map = {old: i + 1 for i, old in enumerate(all_ids)}      # 1 基，无"流"条目
        for tc, _ in timelines.values():
            sched = [(n.tick, id_map.get(n.sample, 0)) for n in tc.notes if n.sample > 0]
            sched += [(t, id_map.get(s, 0)) for t, s in tc.bgm if s > 0]
            sched = sorted((t, s) for t, s in sched if s > 0)
            tc.bgm = sched
            for n in tc.notes:
                n.sample = 0                                     # 音符静音
        todo = [(o, sample_files[o]) for o in all_ids if sample_files.get(o)]
        progress(f"转码 {len(todo)} 个采样（{par.MAX_WORKERS} 进程并行）…")
        got, errs = audio.transcode_many(
            todo, channels=channels, block_size=256,
            on_progress=lambda d, n: _pct(3 + 52 * d / max(1, n), f"键音转码 {d}/{n}"))
        for sid, msg in list(errs.items())[:5]:
            rep.warnings.append(f"采样 {sid} 转码失败（用静音）：{msg}")
        silence_riff = audio.pcm_to_adpcm_riff([0.0] * int(audio.RATE * 0.05),
                                               channels=channels, block_size=256)
        entries = [got.get(o) or silence_riff for o in all_ids]
        if fx_track == "column":
            col_of = {}
            for tc, _ in timelines.values():
                for n in tc.notes:
                    col_of.setdefault(n.sample, n.column)
            fields = [audio.field_block_for((col_of.get(o, 0) % 7) + 1) for o in all_ids]
        else:
            fields = [audio.FIELD_FX] * len(entries)             # 全部一次性音效
        keys_bytes = audio.build_container(entries, per_entry_fields=fields)
        _pct(58, "键音容器拼装完成")
        _mark("容器拼装完成")
        rep.audio = {"mode": "schedule", "entries": len(entries),
                     "events": sum(len(tc.bgm) for tc, _ in timelines.values())}
    elif audio_mode in ("stream", "hybrid"):
        tc_main = timelines[main_slot][0]
        if audio_mode == "stream":
            ev = [(t, s) for t, s in tc_main.bgm] + [(n.tick, n.sample) for n in tc_main.notes]
        else:
            ev = [(t, s) for t, s in tc_main.bgm]
        ev.sort()
        progress(f"mixing whole song ({audio_mode}, {len(ev)} events, {total_ms/1000:.1f}s)")
        pcm = mixer.mix_events(ev, lambda s: sample_files.get(s), total_ms,
                               progress=progress, warnings=rep.warnings)
        mixed_pcm = pcm
        _mark("混音完成")
        stream_riff = audio.s16_to_adpcm_riff(pcm.tobytes(), channels=channels, block_size=256)
        silence_riff = audio.pcm_to_adpcm_riff([0.0] * int(audio.RATE * 0.05), channels=channels, block_size=256)
        fields = None
        if audio_mode == "stream":
            entries = [stream_riff, silence_riff]
            for tc, _ in timelines.values():
                for n in tc.notes:
                    n.sample = 2
                tc.bgm = [(0, 1)]
        else:
            # --shared-audio：容器条目按"整个文件夹所有谱面的并集"编号，
            # 身份同样是 (原号, 主名)，与本曲自己的 remap 是同一套键空间（docs/LOGIC.md L17）。
            # 这样同一文件夹的多个歌曲副本可以共用同一个 .2dx（配合 --reuse-audio）。
            col_of = {}

            def _sk(keys):
                """按身份排序：同号不同文件时只有 (号, 主名) 才稳定；None 不能直接和 str 比。"""
                return sorted(keys, key=lambda k: (k[0], k[1] or ""))

            if shared_keys is not None:
                note_ids = _sk(shared_keys)
                id_map = shared_map
                shared_mode = True
                # 并集里**每一个身份**都要解析出来：同文件夹别的谱面用到的采样，
                # 本曲不发声也得占住容器条目，否则复用同一容器的副本会指到静音/错位。
                sample_by_id = {k: resolve_key(k) for k in note_ids}
            else:
                note_ids = sorted({n.sample for tc, _ in timelines.values()
                                   for n in tc.notes if n.sample > 0})
                id_map = {old: i + 2 for i, old in enumerate(note_ids)}
                shared_mode = False
                sample_by_id = {o: v for o, v in sample_files.items() if v}
            _rev = {v: k for k, v in remap.items()}

            def _key_of(o) -> tuple[int, str | None]:
                """容器号 → 身份。shared 时 o 本身就是身份；非 shared 时 o 是 remap 后的号。"""
                return o if shared_mode else _rev.get(int(o), (int(o), None))

            def _entry_no(o) -> int:
                """转码结果与容器条目的对齐号：shared 用最终容器号，非 shared 用 remap 号。"""
                return id_map[o] if shared_mode else int(o)

            for slot, (tc, _) in timelines.items():
                olds = raw_keys[slot] if shared_mode else [n.sample for n in tc.notes]
                for n, old in zip(tc.notes, olds):
                    # 轨道映射的键必须和 note_ids 同一套编号（身份或容器号），
                    # 所以在这里、在改写 n.sample 之前记下来
                    col_of.setdefault(old, n.column)
                    n.sample = id_map.get(old, 2)
                tc.bgm = [(0, 1)]
            todo = [(_entry_no(o), sample_by_id[o]) for o in note_ids if sample_by_id.get(o)]

            def _orig(o) -> int:
                return _key_of(o)[0]

            def _defined(o) -> bool:
                return bool(_key_of(o)[1])

            lost_file = [o for o in note_ids if _defined(o) and not sample_by_id.get(o)]
            # 上面那段已经按 used 报过一遍"没定义 #WAV"；这里只补 shared 并集里
            # 本曲不发声、但别的谱面引用的号，避免同一条信息打印两遍。
            _used = set(used_ids)
            lost_undef = [o for o in note_ids if not _defined(o) and _orig(o) not in _used]
            # 统一转回原始号，跟上面 collected 的清单合并（最后的统一报告处再说）
            _miss_raw.extend(_orig(o) for o in lost_file)
            _undef_raw.extend(_orig(o) for o in lost_undef)
            progress(f"转码 {len(todo)} 个采样（{par.MAX_WORKERS} 进程并行）…")
            got, errs = audio.transcode_many(
                todo, channels=channels, block_size=256,
                on_progress=lambda d, n: _pct(3 + 52 * d / max(1, n), f"键音转码 {d}/{n}"))
            for sid, msg in list(errs.items())[:5]:
                rep.warnings.append(f"采样 {sid} 转码失败（用静音）：{msg}")
            entries = [stream_riff] + [
                got.get(_entry_no(o)) or silence_riff for o in note_ids]
            # 键音组号（trackId）：实测"同组新声掐旧声，0xFF 不互斥"。
            # 默认 0xFFFF = 不互斥 —— 这是真实 IIDX 曲目的做法（31252 里除整曲流外
            # 883 条全是 0xFFFF），也就是引擎默认不掐断任何采样，让作曲/谱师的意图完整播出。
            # `--fx-track lane` 才切成"按轨 1..8 强制互斥"，仅供对照实验。
            if fx_track != "lane":
                fields = None                                      # 全部 0xFFFF = 不互斥
            else:
                fields = [audio.FIELD_MAIN] + [
                    audio.field_block_for(col_of.get(o, 0) + 1)     # 轨 0..7 → 组 1..8
                    for o in note_ids]
        if fields:
            keys_bytes = audio.build_container(entries, per_entry_fields=fields)
        else:
            keys_bytes = audio.build_container(entries)
        _pct(58, "键音容器拼装完成")
        _mark("容器拼装完成")
        rep.audio = {"mode": audio_mode, "entries": len(entries),
                     "stream_seconds": round(len(pcm) / audio.RATE, 2)}
    else:
        progress(f"packing keysounds: {len(used_keys)} samples（{par.MAX_WORKERS} 进程并行）")
        keys_bytes, rep.audio = audio.build_keysound(
            {k: v for k, v in sample_files.items() if v}, max_sample=len(used_keys),
            warnings=rep.warnings,
            progress=lambda i, n: _pct(3 + 52 * i / max(1, n), f"键音打包 {i}/{n}")
            if i % 100 == 0 else None,
        )

    # 两类"没声音"分开说（原始 BMS 采样号，去重保序；只在这里报一次）
    _seen_u: set = set()
    _seen_m: set = set()
    undef_ids = [x for x in _undef_raw if not (x in _seen_u or _seen_u.add(x))]
    miss_ids = [x for x in _miss_raw if not (x in _seen_m or _seen_m.add(x))]
    if miss_ids:
        rep.warnings.append(
            f"{len(miss_ids)} 个采样的音频文件不存在（用静音）：{miss_ids[:8]}")
    if undef_ids:
        rep.warnings.append(
            f"{len(undef_ids)} 个采样号没有 #WAV 定义（静音）：{undef_ids[:8]}")

    slot_bytes = {slot: chart1.build_slot(tc, rep.warnings) for slot, (tc, _) in timelines.items()}
    chart_bytes = chart1.assemble(slot_bytes)

    _base_db_sha256 = _sha256_of(Path(db_path)) if Path(db_path).exists() else ""
    db = MusicDB(db_path)
    if song_id is None:
        if music_db_name == "music_data.bin":
            # 原版曲库没有 ORIGIN 分组：从槽表顶部往下找（v25 槽表 26000 → 25999 起）
            top = id_top if id_top is not None else (getattr(db, "slot_total", 0) - 1)
            song_id = allocate_song_id(db, top, block=None)
        else:
            # 号段跟着「放入 IIDX 文件夹」走：1ST/SUBSTREAM 共用 1xxx，第 n 代用 nxxx
            # （实测官方 2677 首里 2644 首的 ID 千位 == ORIGIN）
            block = origin_version if origin_version >= 2 else 1
            lo, _hi, clamped = id_range(db, id_top, block)
            _oname = (ORIGIN_NAMES[origin_version]
                      if 0 <= origin_version < len(ORIGIN_NAMES)
                      else f"#{origin_version}")
            if clamped is not None:
                # 以前这里静默夹到号段上限：设置里写 34999、实际却分到 1xxx，
                # 用户看到「ID 上限没生效」也不知道为什么（docs/LOGIC.md L11）
                rep.warnings.append(
                    f"「ID 上限」{clamped} 不在放入文件夹「{_oname}」对应的号段 "
                    f"{lo}~{lo + 999} 内，已按号段上限分配；ID 千位必须跟文件夹一致，"
                    f"否则游戏会按 ID 把歌归到别的文件夹")
            song_id = allocate_song_id(db, id_top, block=block)
    rep.song_id = song_id
    _replacing = song_id in db.ids
    if _replacing:
        # 迭代重转同一首时把旧记录替换掉（ID 是显式给的，视为覆盖）。
        # 只摘内存里的记录，等下面 save() 才落盘；旧资源文件由 _purge_stale_outputs 清。
        db.drop_song(song_id)
        rep.warnings.append(f"song id {song_id} replaced")

    rep.title = title or src_chart.title or folder.name
    rep.artist = artist or src_chart.artist or "Unknown"
    rep.genre = genre or src_chart.genre or "BMS"
    try:
        rep.title.encode("cp932")
        ascii_title = rep.title
    except UnicodeEncodeError:
        ascii_title = re.sub(r"[^\x20-\x7E]", "", rep.title).strip() or f"BMS {song_id}"

    preview_bytes = None
    if with_preview and reuse_audio is None:
        progress("building 10s preview")
        if mixed_pcm is not None:
            # 首选：直接从混好的整曲 PCM 截前 10 秒 —— 与真正播出来的完全一致
            preview_bytes = audio.preview_from_pcm(mixed_pcm)
        else:
            # preview_events 里存的是 key（原采样号 + 本谱面的文件名），
            # 直接用 key 解析音源，不再经过容器号，避免再次错位
            preview_bytes = audio.build_preview(preview_events, resolve_key)
        if len(preview_bytes) < 1000:
            rep.warnings.append("preview too short, skipped")
            preview_bytes = None

    mod_root = out_dir / "data_mods" / mod_dir
    SID = f"{song_id:05d}"          # IIDX 里目录与文件名统一 5 位补零（01999/01999.1）
    song_dir = mod_root / "sound" / SID
    info_dir = mod_root / "info/0"
    if _replacing:
        # 记录换了、资源还是上一版的：先清掉，免得旧 BGA / 旧坏判层 / 旧试听跟着新曲走
        _gone = _purge_stale_outputs(mod_root, song_id,
                                     keep_sound_dir=(reuse_audio == song_id))
        if _gone:
            rep.warnings.append(
                f"覆盖已存在的 ID {song_id}：清掉旧资源 {len(_gone)} 个"
                f"（{', '.join(_gone[:5])}{'…' if len(_gone) > 5 else ''}）")
    _db_out = info_dir / music_db_name
    _db_existed = _db_out.exists()
    try:
        song_dir.mkdir(parents=True, exist_ok=True)
        info_dir.mkdir(parents=True, exist_ok=True)
        _pct(64, "曲库与谱面写入完成")
        _mark("曲库与谱面准备完成")
        (song_dir / f"{SID}.1").write_bytes(chart_bytes)

        if reuse_audio is not None:
            src_dir = mod_root / "sound" / f"{reuse_audio:05d}"
            for name in (f"{reuse_audio:05d}.2dx", f"{reuse_audio:05d}_pre.2dx"):
                src = src_dir / name
                if not src.exists():
                    # 试听是可选的：源曲没做试听（with_preview=False）时副本也不会有，不算缺失
                    if not name.endswith("_pre.2dx"):
                        rep.warnings.append(f"复用音频缺失: {src}")
                    continue
                dst = song_dir / name.replace(f"{reuse_audio:05d}", f"{song_id:05d}")
                if src.exists() and dst.exists() and src.resolve() == dst.resolve():
                    continue          # 复用自己的音频（覆盖重转同一 ID）：原地留着就行
                _link_or_copy(src, dst, copy_mode)
        else:
            (song_dir / f"{SID}.2dx").write_bytes(keys_bytes)
            if preview_bytes:
                (song_dir / f"{SID}_pre.2dx").write_bytes(preview_bytes)

        levels = {p.slot: p.level for p in picks}

        # ---- BGA：默认自动烘焙（视频底直转 / 图片底翻转 / 叠加层合成）----
        from . import bga as bga_mod
        movie_dir = mod_root / "movie"
        movie_dir.mkdir(parents=True, exist_ok=True)
        movie_path: Path | None = None
        if not bake_bga:
            # 不生成影片：把 bga 指向自己（没有对应 mp4）→ 游戏里该区域黑屏。
            # 绝不指向别的歌，避免复用他人画面。
            bga = f"{song_id:05d}"
            movie_path = None
            rep.warnings.append("BGA: 按设置跳过（游戏内显示黑屏）")
            main_pick = None
        else:
            main_pick = max(picks, key=lambda p: len(timelines[p.slot][0].notes))
        if bake_bga and main_pick is not None and main_pick.path is not None:
            main_tc = timelines[main_pick.slot][0]
            _fmt = assets.video_format(db.version, _contents)
            out_movie = movie_dir / f"{song_id:05d}{assets.video_ext(_fmt)}"
            try:
                src_chart_for_bga = bms.parse(Path(main_pick.path))
                info = bga_mod.bake(src_chart_for_bga, main_tc, out_movie,
                            on_progress=lambda f: _pct(64 + 32 * f, "BGA 合成"),
                                    progress=lambda m: progress(f"  {m.strip()}"),
                                    video_fmt=_fmt)
                movie_path = out_movie
                rep.warnings.append(f"BGA: {info.get('mode')} → {out_movie.name} "
                                    f"（{_fmt}，{out_movie.stat().st_size/1e6:.1f} MB）")
                bga = f"{song_id:05d}"
            except Exception as e:                                 # noqa: BLE001
                # 失败时 mp4 可能只写了半截：留着会被 deploy 当成正常影片拷进游戏
                try:
                    out_movie.unlink(missing_ok=True)
                except OSError:
                    pass
                rep.warnings.append(f"BGA 烘焙失败（游戏内将黑屏）：{str(e)[:120]}")
                bga = f"{song_id:05d}"
        elif bake_bga:
            rep.warnings.append("BGA: 拿不到主谱面路径，跳过（游戏内将黑屏）")

        # ---- 附属数据：只写"我们自己的库"需要的文件（记录存库 / merged XML / 封面）----
        # 注意：必须在 db.save 之后调用 —— 那时才拿得到写进曲库的原始记录
        _warn_glyphs(rep, subtitle)
        db.add_song(song_id=song_id, title=rep.title, title_ascii=ascii_title,
                    genre=rep.genre, artist=rep.artist, levels=levels, bga_filename=bga,
                    # 0x3DC = 归到哪一代文件夹 → 写「放入 IIDX 文件夹」的序号（§8-L4）
                    subtitle=subtitle, game_version=origin_version,
                    font_idx=font_index)
        _pct(97, "写入曲库")
        db_path_out = info_dir / music_db_name
        db.save(db_path_out, slot_total=slot_total_for(db, song_id))
    except BaseException as exc:                              # noqa: BLE001
        # 半套产物回滚：staging 里这次写出的文件全删掉，别让 deploy 拷到残缺的 .2dx/mp4
        _gone = _rollback_partial(mod_root, song_id, _db_out, _db_existed)
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        raise RuntimeError(
            f"转换失败，已回滚这次写出的 {len(_gone)} 个半套产物"
            f"（{', '.join(_gone[:5])}）：{type(exc).__name__}: {exc}") from exc
    info_db_path = db_path_out
    _pct(100, "完成")

    try:
        _meta = _write_side_files(
            meta_root=_meta_root,
            out_dir=out_dir, song_id=song_id, title=rep.title, artist=rep.artist,
            mod_dir=mod_dir,
            subtitle=subtitle, genre=rep.genre,
            level_map={p.slot: p.level for p in picks},
            picking=[{"file": p.path.name if p.path else "", "slot": p.slot} for p in picks],
            source_folder=str(folder), bga=bake_bga,
            stagefile=(src_chart.header.get("STAGEFILE") or ""),
            chart_dir=folder, with_video=bool(movie_path and movie_path.exists()),
            db_path=db_path_out, contents=_contents,
            base_db_sha256=_base_db_sha256,
            thumb_source=thumb_source, with_thumb=with_thumb,
            lib_root=_lib_root,
            video=movie_path,
            fallback_bmp=next((_bm for _bm in (src_chart.bmp or {}).values()
                               if str(_bm).lower().endswith((".png", ".bmp", ".jpg"))), ""),
            progress=progress)
        if _meta:
            rep.warnings.append("附属文件：" + "；".join(_meta))
    except Exception as e:                                     # noqa: BLE001
        rep.warnings.append(f"附属文件写入失败（不影响主转换）：{str(e)[:140]}")

    # ---- 坏判层（POOR 层）：借模板生成 graphic/<id>.ifs，并打开记录开关 ----
    if bake_poor:
        _build_poor_layer(rep, src_chart, folder, song_id, mod_root, info_db_path,
                          _meta_root, _lib_root, progress)

    rep.base_db_sha256 = _base_db_sha256
    rep.output = str(out_dir)
    rep.ok = True
    (out_dir / "转换报告.json").write_text(
        json.dumps(rep.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return rep
