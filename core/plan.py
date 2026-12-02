"""导入计划（Import Plan）：把"拖进来的 BMS 文件夹"变成 GUI 能直接渲染的数据

设计目标（对应用户方案）
------------------------
1. 列出文件夹里**所有**谱面，每条给出：文件名、#DIFFICULTY、作者等级、音符数、曲长、
   平均/峰值 nps、**推荐的 IIDX 等级**、长按数、键数、BPM、是否 DP/被拒。
2. 显示 **5 个 2DX 难度槽**（HYPER/NORMAL/ANOTHER/LEGGENDARIA/BEGINNER）。
3. 谱面 ≤ 5 → 自动进槽；> 5 → 自动按 #DIFFICULTY 先占，剩下的留给用户手工拖，
   并给出 `overflow` 数字与 `needs_manual` 标志，供界面提示"新建歌曲副本"。

本模块只读，不写任何文件。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, asdict
from pathlib import Path

from . import bms, chart1, level, timeline

# 槽位/难度映射表只有一份，在 core/chart1.py（§9.3 第 3 项）：
# 下面的 chart1.SP_SLOT_ORDER 是"难度由低到高"的顺序，用于自动填补空缺。


@dataclass
class ChartInfo:
    file: str
    kind: int | None = None          # BMS #DIFFICULTY（1-5），None=没写
    author_level: int = 0            # #PLAYLEVEL 原文（可能 >12）
    notes: int = 0
    seconds: float = 0.0
    nps: float = 0.0                 # 平均音符/秒
    peak_nps: float = 0.0            # 4 秒窗峰值
    ln: int = 0                      # 长按条数
    keys: int = 7                    # 用到的键数（5/7）
    bpm: float = 0.0
    total_ms: int = 0
    density: float = 0.0             # 综合指标
    suggest_level: int = 0           # 推荐等级 1-12
    suggest_cont: float = 0.0        # 推荐连续值
    auto_slot: str = ""              # 自动分配的槽名（空=未分配）
    dp: bool = False
    rejected: str = ""               # 被拒原因（如有）
    warning: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Plan:
    folder: str = ""
    title: str = ""
    artist: str = ""
    genre: str = ""
    charts: list[ChartInfo] = field(default_factory=list)
    slots: dict = field(default_factory=dict)     # 槽名 → file（"" 表示空）
    overflow: int = 0                              # 塞不下的谱面数
    needs_manual: bool = False                     # 是否需要用户手工安排/新建副本
    warnings: list = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["charts"] = [c.to_dict() for c in self.charts]
        return d


def _keys_used(ch) -> int:
    """键数判定：只要出现 Key6/Key7 的音符就算 7 键。

    以前是"用到的列数 <= 5 就算 5K"，于是把 {K1,K2,K3,K6} 这种也当 5K，
    再按 5K 处理就会动到 K6 —— 这就是"强行转换"的由来。
    5K 谱面本来就只用 K1~K5（+皿），所以按"有没有 K6/K7"判断才准确。
    """
    for n in ch.notes:
        if n.column in (5, 6):
            return 7
    return 5


def scan(folder: Path) -> Plan:
    folder = Path(folder)
    plan = Plan(folder=str(folder))
    charts = []
    header: dict | None = None          # 第一张能解析的谱面的头部（曲名/作者/类型来源）
    for p in sorted(folder.iterdir()):
        if not p.is_file() or p.suffix.lower() not in bms.CHART_EXTS:
            continue
        info = ChartInfo(file=p.name)
        try:
            ch = bms.parse(p)
        except Exception as e:
            msg = str(e).strip()
            info.rejected = f"解析失败: {type(e).__name__}" + (f": {msg[:60]}" if msg else "")
            charts.append(info)
            continue
        if header is None:
            header = ch.header
        info.dp = bool(ch.is_dp)
        if ch.rejected:
            info.rejected = "；".join(sorted(set(ch.rejected)))
        try:
            tc = timeline.build(ch)
        except Exception as e:
            info.rejected = f"时间轴构建失败: {type(e).__name__}"
            charts.append(info)
            continue
        if not tc.notes:
            # 别把解析期已经发现的原因盖掉（例如"通道 11 含非法字符"）
            info.rejected = "没有可转换音符" + (f"；{info.rejected}" if info.rejected else "")
            charts.append(info)
            continue

        notes = len(tc.notes)
        sec = max(0.1, tc.total_ms / 1000.0)
        ticks = [n.tick for n in tc.notes]
        if info.dp:
            # DP 按较忙的一侧估级（§8-L10）：总数是单侧的两倍，会凭空多 3-4 级
            sides: dict[int, list[int]] = {}
            for n in tc.notes:
                sides.setdefault(getattr(n, "side", 0), []).append(n.tick)
            rec, cont, dens = level.recommend_busiest(sides, sec)
        else:
            rec, cont, dens = level.recommend(notes, sec, ticks)
        info.kind = _kind(ch)
        info.author_level = _author_level(ch)
        info.notes = notes
        info.seconds = round(sec, 1)
        info.nps = round(notes / sec, 2)
        info.peak_nps = round(level.peak_density(ticks), 2)
        info.ln = sum(1 for n in tc.notes if n.ln_ticks)
        info.keys = _keys_used(ch)
        info.bpm = tc.initial_bpm or 0.0
        info.total_ms = tc.total_ms
        info.density = dens
        info.suggest_level, info.suggest_cont = rec, cont
        # 解析期警告（坏 #BPMxx 定义、落单长按）与时间轴警告一起交给界面
        info.warning = list(getattr(ch, "warnings", [])) + list(tc.warnings)
        charts.append(info)
    plan.charts = charts
    # 以前用 _header_of 为每个字段再解析一遍文件（同一张谱面最多解析 4 次），
    # 这里直接用扫描时第一张解析成功的头部
    hdr = header or {}
    plan.title = (hdr.get("TITLE") or "").strip()
    plan.artist = (hdr.get("ARTIST") or "").strip()
    plan.genre = (hdr.get("GENRE") or "").strip()
    auto_layout(plan)
    return plan


def _kind(ch) -> int | None:
    raw = (ch.header.get("DIFFICULTY") or "").strip()
    if raw.isdigit() and 1 <= int(raw) <= 5:
        return int(raw)
    for rx, kind in ((r"(leg|leggendaria|spl)", 5),
                     (r"(another|_a$|\[a\]|extreme|insane|maniac|black|hardest)", 4),
                     (r"(hyper|_h$|\[h\]|hard|ex)", 3),
                     (r"(normal|_n$|\[n\]|easy|nov)", 2),
                     (r"(beginner|_b$|begin)", 1)):
        if re.search(rx, ch.path.stem, re.I):
            return kind
    return None


def _author_level(ch) -> int:
    m = re.search(r"\d+", ch.header.get("PLAYLEVEL") or "")
    return int(m.group()) if m else 0


def auto_layout(plan: Plan):
    """自动把谱面放进槽（SP 与 DP 各自一套槽位）

    规则（沿用"小于 5 才自动进槽"）：
      · 同类可用谱面 ≤ 5：按 #DIFFICULTY 精确入槽，其余按推荐等级补空槽
      · > 5：不自动分配，只给 auto_slot 参考，让用户手工拖
    """
    for c in plan.charts:
        c.auto_slot = ""

    def layout(group: list, kind_map: dict, order: list):
        usable = [c for c in group if not c.rejected]
        suggest: dict[int, ChartInfo] = {}
        for c in usable:
            if c.kind in kind_map:
                cur = suggest.get(kind_map[c.kind])
                if cur is None or c.notes > cur.notes:
                    suggest[kind_map[c.kind]] = c
        for s, c in suggest.items():
            c.auto_slot = chart1.SLOT_NAMES.get(s, str(s))

        slots: dict[int, ChartInfo] = {}
        if len(usable) <= 5:
            slots.update(suggest)
            taken = {id(x) for x in slots.values()}
            leftover = [c for c in usable if id(c) not in taken]
            leftover.sort(key=lambda c: c.suggest_cont)
            empty = [s for s in order if s not in slots]
            for c, s in zip(leftover, empty):
                slots[s] = c
                c.auto_slot = chart1.SLOT_NAMES.get(s, str(s))
        return usable, slots

    sp_group = [c for c in plan.charts if not c.dp]
    dp_group = [c for c in plan.charts if c.dp]
    sp_usable, sp_slots = layout(sp_group, chart1.KIND_TO_SLOT, chart1.SP_SLOT_ORDER)
    dp_usable, dp_slots = layout(dp_group, chart1.KIND_TO_SLOT_DP, chart1.DP_SLOT_ORDER)

    all_slots = {**sp_slots, **dp_slots}
    usable_n = len(sp_usable) + len(dp_usable)
    biggest = max(len(sp_usable), len(dp_usable))
    plan.overflow = max(0, biggest - 5)
    plan.needs_manual = biggest > 5
    plan.slots = {chart1.SLOT_NAMES.get(s, str(s)): (all_slots[s].file if s in all_slots else "")
                  for s in list(chart1.SP_SLOT_ORDER) + list(chart1.DP_SLOT_ORDER)}
    return plan


def render_table(plan: Plan) -> str:
    """给终端/界面用的文本表格（GUI 会自己画，这里用于自检）。"""
    lines = []
    lines.append(f"文件夹: {plan.folder}")
    lines.append(f"曲名  : {plan.title}    作者: {plan.artist}    类型: {plan.genre}")
    lines.append("")
    head = (f"{'谱面文件':42s} {'DIFF':>4} {'作者级':>5} {'物量':>5} {'时长':>6} "
            f"{'平均nps':>7} {'峰值':>6} {'推荐':>4} {'槽':>12}")
    lines.append(head)
    lines.append("-" * len(head))
    for c in plan.charts:
        if c.rejected:
            lines.append(f"{c.file[:42]:42s}  ——  {c.rejected}")
            continue
        lines.append(f"{c.file[:42]:42s} {str(c.kind or '-'):>4} {c.author_level:>5} "
                     f"{c.notes:>5} {c.seconds:>6.0f} {c.nps:>7.2f} {c.peak_nps:>6.2f} "
                     f"{c.suggest_level:>4} {c.auto_slot or '（未分配）':>12}")
    lines.append("")
    lines.append("难度槽：")
    for s in chart1.SP_SLOT_ORDER:
        name = chart1.SLOT_NAMES.get(s, str(s))
        lines.append(f"   {name:12s} ← {plan.slots.get(name) or '（空）'}")
    if plan.needs_manual:
        lines.append("")
        lines.append(f"⚠ 还有 {plan.overflow} 张谱面塞不下（一首歌只有 5 个槽）")
        lines.append("   → 手工拖进槽位，或「新建歌曲副本」再放 5 张")
    return "\n".join(lines)
