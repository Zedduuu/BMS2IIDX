"""增量写入 / 重应用（v20–v34 通用）

不做整份重建，只做三件事：
  1. 在记录区末尾追加一条记录（长度按版本）
  2. 把槽表对应项指向这条新记录（索引宽度按版本：u16 / i32）
  3. avail（记录数）+1

各代布局（实测）：

| 版本 | 记录长度 | 槽表元素 | song_id 偏移 | ORIGIN/version 偏移 |
|---|---|---|---|---|
| 20–21 | 800 | u16 | 0x1C8 | 0x118 |
| 22–25 | 832 | u16 | 0x1C8 | 0x118 |
| 26 | 836 | u16 | 0x1C8 | 0x118 |
| 27–31 | 1324 | u16 | 0x3B0 | 0x118 |
| 32–34 | 2040 | i32 | 0x67C | 0x3DC |

头 16 字节：`IIDX` | ver u32 | avail u16 | 对齐字段 | 槽表大小
  · v<32：槽表大小是 u16 @0x0A，0x0C 起 4 字节为 0
  · v≥32：槽表大小是 u32 @0x0C
"""
from __future__ import annotations

import dataclasses
import pathlib
import re
import struct

from . import dbmask

HDR_MAGIC = b"IIDX"
RECORD_SIZE = 2040          # 新代记录长度（保留旧名字给外部引用）
EMPTY16 = 0xFFFF


class PatchError(RuntimeError):
    pass


@dataclasses.dataclass(frozen=True)
class Layout:
    ver: int
    idx_w: int              # 2 或 4
    rec: int                # 记录长度
    song_id_off: int        # 记录内 song_id 偏移
    gv_off: int             # 记录内 game_version / ORIGIN 字段偏移

    @property
    def empty_idx(self) -> int:
        return EMPTY16 if self.idx_w == 2 else -1


def layout_for(ver: int) -> Layout:
    if ver >= 32:
        return Layout(ver, 4, 2040, 0x67C, 0x3DC)
    if ver >= 27:
        return Layout(ver, 2, 1324, 0x3B0, 0x118)
    if ver >= 26:
        return Layout(ver, 2, 836, 0x1C8, 0x118)
    if ver >= 22:
        return Layout(ver, 2, 832, 0x1C8, 0x118)
    if ver >= 20:
        return Layout(ver, 2, 800, 0x1C8, 0x118)
    raise PatchError(f"不支持的曲库版本 v{ver}（支持 20–34）")


def _header(raw: bytes):
    """返回 (ver, avail, unk, slots)，槽表大小按版本取对字段"""
    if raw[:4] != HDR_MAGIC:
        raise PatchError("不是 IIDX 曲库文件")
    ver = struct.unpack_from("<I", raw, 4)[0]
    avail = struct.unpack_from("<H", raw, 8)[0]
    if ver >= 32:
        unk = struct.unpack_from("<H", raw, 10)[0]
        slots = struct.unpack_from("<I", raw, 12)[0]
    else:
        slots = struct.unpack_from("<H", raw, 10)[0]
        unk = struct.unpack_from("<I", raw, 12)[0]
    return ver, avail, unk, slots


def layout_of(raw: bytes) -> tuple[Layout, int, int, int]:
    """返回 (layout, avail, slots, 记录区起点)"""
    ver, avail, _unk, slots = _header(raw)
    lay = layout_for(ver)
    return lay, avail, slots, 16 + slots * lay.idx_w


def _read_idx(raw: bytes, slot: int, lay: Layout) -> int:
    if lay.idx_w == 4:
        return struct.unpack_from("<i", raw, 16 + slot * 4)[0]
    return struct.unpack_from("<H", raw, 16 + slot * 2)[0]


def _write_idx(buf: bytearray, slot: int, value: int, lay: Layout) -> None:
    if lay.idx_w == 4:
        struct.pack_into("<i", buf, 16 + slot * 4, value)
    else:
        struct.pack_into("<H", buf, 16 + slot * 2, value)


def _is_empty(idx: int, lay: Layout) -> bool:
    return idx == lay.empty_idx or idx < 0


def _check_size(raw: bytes, lay: Layout, avail: int, base: int) -> None:
    """文件长必须 = 头 + 槽表 + 条数×记录长。

    写入类操作（删记录、清幽灵）都会按 avail 截/拼记录区，库若是被截断或半途
    写坏，照 avail 算就会**静默丢掉后面的记录**（用户只看到歌少了几首）。
    这里统一先拒掉，让调用方看到真实原因。
    """
    want = base + avail * lay.rec
    if len(raw) != want:
        raise PatchError(
            f"曲库结构异常：按头部应有 {want} 字节（v{lay.ver}，{avail} 条记录），"
            f"实际 {len(raw)} 字节。文件可能被截断或上次写入没写完，"
            f"请先用备份还原再操作。")


def ids_in_db(raw: bytes) -> dict[int, int]:
    """返回 {歌曲ID: 记录索引}（只认「槽号 == 记录里的 song_id」的真实曲目）"""
    lay, _avail, slots, base = layout_of(raw)
    out: dict[int, int] = {}
    for slot in range(slots):
        idx = _read_idx(raw, slot, lay)
        if _is_empty(idx, lay):
            continue
        off = base + idx * lay.rec
        if off + lay.rec > len(raw):
            continue
        sid = struct.unpack_from("<I", raw, off + lay.song_id_off)[0]
        if sid == slot:
            out[sid] = idx
    return out


def free_slots(raw: bytes, lo: int, hi: int) -> list[int]:
    """槽号在 [lo,hi] 里可复用的位置：空槽，或指向占位/别名记录"""
    lay, _avail, slots, base = layout_of(raw)
    used = set(ids_in_db(raw))
    out: list[int] = []
    for slot in range(lo, min(hi, slots - 1) + 1):
        if slot in used:
            continue
        idx = _read_idx(raw, slot, lay)
        if _is_empty(idx, lay):
            out.append(slot)
            continue
        off = base + idx * lay.rec
        if off + lay.rec > len(raw):
            out.append(slot)          # 指向不存在的记录（空库常见：槽值写 0）→ 可用
            continue
        sid = struct.unpack_from("<I", raw, off + lay.song_id_off)[0]
        if sid != slot:
            out.append(slot)          # 占位/别名记录 → 可用
    return out


def _record_index_of(raw: bytes, song_id: int) -> tuple[int, int] | None:
    """按 song_id 找 (槽号, 记录索引)；库里没有就 None。insert_many 判重用。

    先看**槽号就是 song_id** 的那一格（正常写入的结果），再扫别的槽：
    有些第三方 omni 库里同一份记录被多个槽指向（别名槽），先命中的槽号可能不是
    song_id 本身，直接拿它覆盖会把记录里的 ID 改写成别名槽号（见 insert_many）。
    """
    lay, avail, slots, base = layout_of(raw)
    first: tuple[int, int] | None = None
    for slot in range(slots):
        idx = _read_idx(raw, slot, lay)
        if _is_empty(idx, lay) or idx < 0 or idx >= avail:
            continue
        off = base + idx * lay.rec
        if off + lay.rec > len(raw):
            continue
        if struct.unpack_from("<I", raw, off + lay.song_id_off)[0] == song_id:
            if slot == song_id:
                return slot, idx
            if first is None:
                first = (slot, idx)
    return first


def slot_free(raw: bytes, slot: int) -> bool:
    """这个槽能不能直接放一首 ID == slot 的歌（空槽 / 占位别名 / 越界索引都算可用）"""
    lay, _avail, slots, base = layout_of(raw)
    if slot < 0 or slot >= slots:
        return False
    idx = _read_idx(raw, slot, lay)
    if _is_empty(idx, lay):
        return True
    off = base + idx * lay.rec
    if off + lay.rec > len(raw):
        return True
    sid = struct.unpack_from("<I", raw, off + lay.song_id_off)[0]
    return sid != slot          # 占位/别名记录 → 可用


def insert_record(raw: bytes, record: bytes, slot: int,
                  game_version: int | None = None) -> tuple[bytes, int]:
    """把一条记录插进曲库，占用指定槽位。返回 (新字节, 新记录索引)"""
    lay, avail, slots, base = layout_of(raw)
    if len(record) != lay.rec:
        raise PatchError(f"v{lay.ver} 的记录长度必须是 {lay.rec}，收到 {len(record)}")
    if len(raw) != base + avail * lay.rec:
        raise PatchError(f"曲库结构异常：期望 {base + avail * lay.rec} 字节，"
                         f"实际 {len(raw)}")
    if slot >= slots:
        raise PatchError(f"槽号 {slot} 超出槽表大小 {slots}")
    if lay.idx_w == 2 and avail >= EMPTY16 - 1:
        raise PatchError("记录数已达 u16 上限")

    rec = bytearray(record)
    struct.pack_into("<I", rec, lay.song_id_off, slot)      # 记录 id 必须等于槽号
    if game_version is not None:
        struct.pack_into("<H", rec, lay.gv_off, game_version)

    new_idx = avail
    out = bytearray(raw)
    out.extend(rec)
    _write_idx(out, slot, new_idx, lay)
    struct.pack_into("<H", out, 8, avail + 1)
    return bytes(out), new_idx


def insert_many(db_path: pathlib.Path, entries: list[tuple[int, bytes]],
                game_version: int | None = None,
                prefer_original_slot: bool = True,
                allow_move: bool = False) -> dict:
    """批量插入。entries = [(期望槽号, 记录字节)]，返回实际使用的槽号映射

    allow_move 默认 False：期望槽位被**别的歌**占着时宁可跳过，也不搬号。
    记录里的 song_id 就是槽号，音源与谱面按 sound/<song_id>/ 命名——把记录搬到
    别的槽等于让那首歌指到不存在的资源（游戏里选进去弹回列表）。要搬号必须显式传
    allow_move=True（docs/LOGIC.md §8-L21）。
    跳过的条目连同原因放在 result["skipped_reason"]，调用方要报出来，别再静默。
    """
    raw, _masked = dbmask.read_db(db_path)
    ver, _avail, _unk, _slots = _header(raw)
    lo, hi = ver * 1000, ver * 1000 + 999
    result = {"used": {}, "moved": [], "skipped": [], "replaced": [],
              "skipped_reason": {}}
    for want, record in entries:
        # 已经存在同号记录 → 原地覆盖。
        # 以前这里不看「这个 ID 是否已在库里」，只找空槽，于是**重新部署同一首歌**
        # 会占掉 34994 旁边的 34993 另插一条（insert_record 会把记录 id 改写成槽号），
        # 游戏里就多出一首只有记录、没有音源/谱面的假歌（2026-11-27 实测踩到）。
        existing = _record_index_of(raw, want)
        # 只有「槽号 == 这个 ID」才原地覆盖。若只找到别名槽（某槽指向一份
        # song_id=want 的记录），覆盖会把记录里的 ID 改写成别名槽号，等于让这首
        # 歌从库里消失、同时音源还留在 sound/<want>/。这种情况交给下面的常规插入。
        if existing is not None and existing[0] == want:
            slot, idx = existing
            if len(record) != layout_of(raw)[0].rec:
                raise PatchError(
                    f"v{ver} 的记录长度必须是 {layout_of(raw)[0].rec}，收到 {len(record)}")
            lay = layout_of(raw)[0]
            rep = bytearray(record)
            struct.pack_into("<I", rep, lay.song_id_off, slot)
            if game_version is not None:
                struct.pack_into("<H", rep, lay.gv_off, game_version)
            _, _, _, base = layout_of(raw)
            out = bytearray(raw)
            out[base + idx * lay.rec: base + (idx + 1) * lay.rec] = rep
            raw = bytes(out)
            result["used"][want] = slot
            result["replaced"].append((want, slot))
            continue
        free = free_slots(raw, lo, hi)
        # 期望槽位只要本身可用就直接用它——包括**当前号段之外**的老号（3xxx 之类）：
        # 记录里的 song_id 必须等于槽号，音源又在 sound/<id>/，把老歌搬到 34xxx
        # 等于让它指到不存在的资源（docs/LOGIC.md §8-L21）。
        if prefer_original_slot and (want in free or slot_free(raw, want)):
            slot = want
        else:
            slot = max(free) if free else None
        if slot is None:
            result["skipped"].append(want)
            result["skipped_reason"][want] = "号段里已经没有空槽"
            continue
        if slot != want and not allow_move:
            # 期望槽位被别的歌占着。搬号会让记录里的 song_id 与 sound/<id>/ 对不上，
            # 所以默认跳过并给出原因，由调用方提示（以前是静默搬到最大空槽）。
            result["skipped"].append(want)
            result["skipped_reason"][want] = (
                f"槽位 {want} 不可用（被占或越界；要搬号请显式传 allow_move=True）")
            continue
        raw, _idx = insert_record(raw, record, slot, game_version)
        result["used"][want] = slot
        if slot != want:
            result["moved"].append((want, slot))
    # 一条都没写成就别动磁盘：重写一次不但白改 mtime，还多一次把库写坏的机会
    if result["used"]:
        dbmask.write_db(db_path, raw, _masked)
    return result


def remove_song(db_path: pathlib.Path, song_id: int) -> bool:
    """把一首歌从曲库文件里摘掉（改磁盘字节，立即生效）。

    槽表置空 → 物理删除那条记录的字节 → 后面所有记录的索引 -1 → avail-1。

    ★ 和 core.musicdb.MusicDB.drop_song 不是一回事：那个只改内存，等 save() 才落盘。
    """
    _plain, _masked = dbmask.read_db(db_path)
    raw = bytearray(_plain)
    plain = bytes(raw)                   # 循环里反复 bytes(raw) 是 O(槽数×库大小)
    lay, avail, slots, base = layout_of(plain)
    _check_size(plain, lay, avail, base)
    hit_idx = hit_slot = None
    for slot in range(slots):
        idx = _read_idx(plain, slot, lay)
        if _is_empty(idx, lay):
            continue
        off = base + idx * lay.rec
        if off + lay.rec > len(raw):
            continue
        if struct.unpack_from("<I", raw, off + lay.song_id_off)[0] == song_id:
            hit_idx, hit_slot = idx, slot
            break
    if hit_idx is None:
        return False

    _write_idx(raw, hit_slot, lay.empty_idx, lay)
    # 物理删除并前移后面的记录索引。
    # 以前只在「删的是最后一条」时才截断，其它情况只清槽，记录字节留在库里成了
    # 「同一个 song_id 的幽灵记录」——重转同一 ID 时会插进第二条，游戏读到的
    # 可能还是旧记录（2026-11-27 定位：34998 MOBILYS P2 进不去就是这个）。
    del raw[base + hit_idx * lay.rec: base + (hit_idx + 1) * lay.rec]
    for slot in range(slots):
        idx = _read_idx(raw, slot, lay)          # 槽表在记录区之前，删记录不影响它
        if _is_empty(idx, lay):
            continue
        if idx > hit_idx:
            _write_idx(raw, slot, idx - 1, lay)
    struct.pack_into("<H", raw, 8, avail - 1)
    dbmask.write_db(db_path, bytes(raw), _masked)
    return True


def drop_orphans(db_path: pathlib.Path) -> int:
    """删掉「没有任何槽位指向」的记录，返回删掉的条数。

    历史版本 remove_song 不截断，所以老库里可能攒着一批幽灵记录（尤其是重转过的 ID）。
    清一遍能保证「一个 song_id 只有一条记录」。
    """
    plain, masked = dbmask.read_db(db_path)
    lay, avail, slots, base = layout_of(plain)
    _check_size(plain, lay, avail, base)
    used: set[int] = set()
    for slot in range(slots):
        idx = _read_idx(plain, slot, lay)
        if _is_empty(idx, lay) or idx < 0 or idx >= avail:
            continue
        used.add(idx)
    keep = [i for i in range(avail) if i in used]
    removed = avail - len(keep)
    if not removed:
        return 0
    remap = {old: new for new, old in enumerate(keep)}
    recs = b"".join(plain[base + i * lay.rec: base + (i + 1) * lay.rec] for i in keep)
    out = bytearray(plain[:base]) + bytearray(recs)
    struct.pack_into("<H", out, 8, len(keep))
    for slot in range(slots):
        idx = _read_idx(plain, slot, lay)
        if _is_empty(idx, lay):
            continue
        if idx not in remap:                      # 指向越界的坏槽 → 置空
            _write_idx(out, slot, lay.empty_idx, lay)
            continue
        _write_idx(out, slot, remap[idx], lay)
    dbmask.write_db(db_path, bytes(out), masked)
    return removed


# ------------------------------------------------------------------ merged XML
_MERGED_ID_RE = re.compile(rb'id="(\d+)"')
_MERGED_INDEX_RE = re.compile(rb'<index __type="s32">(\d+)</index>')


def merged_entry_ids(data: bytes) -> set[int]:
    """从 merged XML 里取出所有曲目 ID（video 版用 id=\"N\"，title/artist 版用 <index>）。"""
    ids = {int(m.group(1)) for m in _MERGED_ID_RE.finditer(data)}
    ids |= {int(m.group(1)) for m in _MERGED_INDEX_RE.finditer(data)}
    return ids


def build_merged_video(entries: list[dict]) -> bytes:
    """entries: [{id,title,artist,flags}]"""
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', "<mdb>"]
    for e in sorted(entries, key=lambda x: -x["id"]):
        lines += [f'  <music id="{e["id"]}">', "    <info>",
                  f'      <title_name>{_esc(e["title"])}</title_name>',
                  f'      <artist_name>{_esc(e["artist"])}</artist_name>',
                  f'      <play_video_flags>{e.get("flags", 6)}</play_video_flags>',
                  "    </info>", "  </music>"]
    lines.append("</mdb>")
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


def _sjis_safe(s: str) -> str:
    """剔掉编不进 Shift-JIS 的字符。

    以前整段 encode("shift_jis", "replace")，编不出的字会变成 ?，
    游戏读到的读音就是一串问号（排序也跟着乱）。逐字判断，编不出直接丢。
    """
    out = []
    for ch in s or "":
        try:
            ch.encode("shift_jis")
        except UnicodeEncodeError:
            continue
        out.append(ch)
    return "".join(out)


def build_merged_yomi(entries: list[dict], key: str = "yomi") -> bytes:
    """entries: [{id, yomi}]，Shift-JIS 编码；编不了的字剔除"""
    lines = ['<?xml version="1.0" encoding="Shift-JIS"?>', "<data_list>"]
    for e in sorted(entries, key=lambda x: -x["id"]):
        lines += ["  <data>",
                  f'    <index __type="s32">{e["id"]}</index>',
                  f'    <{key} __type="str">{_esc(_sjis_safe(e["yomi"]))}</{key}>',
                  "  </data>"]
    lines.append("</data_list>")
    text = "\r\n".join(lines) + "\r\n"
    return text.encode("shift_jis")


def _esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
