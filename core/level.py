"""难度等级推荐：由"物量密度"反推 IIDX 1-12 级。

数据来源：本机 IIDX32 曲库 7459 个真实 SP 谱面（`tools/iidx_density.py` 提取，
`work/iidx_density.tsv`），按等级统计中间值得到的经验表。

指标定义
--------
- 平均密度 `avg = 音符数 / 曲长秒数`（音符数采用与 IIDX `.1` 的 0x10 一致的算法：
  普通音符 + 长按条数×1，长按尾巴不另计）
- 峰值密度 `peak = 任意 4 秒窗内的最大音符数 / 4`
- 综合指标 `score = max(avg, peak * 0.62)`
  （0.62 是把峰值折算到平均量纲的经验系数；峰值天然高于平均）

回测（对 7422 个真实谱面）：绝对误差中位 **0.38 级**，**87% 落在 ±1 级内**。
对比：只用平均密度 0.40 / 只用峰值 0.44 —— 综合指标最好。
"""

from __future__ import annotations

import math

# 每级的综合指标中位数（来自 7459 个真实 SP 谱面）
LEVEL_SCORE = {
    1: 1.240, 2: 2.015, 3: 2.790, 4: 3.675, 5: 4.460, 6: 5.233,
    7: 6.200, 8: 7.057, 9: 8.110, 10: 9.655, 11: 11.673, 12: 14.730,
}

PEAK_WINDOW_MS = 4000
PEAK_WEIGHT = 0.62


def peak_density(ticks: list[int], window_ms: int = PEAK_WINDOW_MS) -> float:
    """任意滑动窗内的最大音符密度（音符/秒）。ticks 单位毫秒。"""
    if not ticks:
        return 0.0
    ts = sorted(ticks)
    best, j = 0, 0
    for i, t in enumerate(ts):
        while ts[j] <= t - window_ms:
            j += 1
        best = max(best, i - j + 1)
    return best / (window_ms / 1000.0)


def score(notes: int, seconds: float, ticks: list[int] | None = None) -> float:
    """综合密度指标。ticks 为空时退化为只用平均密度。"""
    if seconds <= 0:
        return 0.0
    avg = notes / seconds
    if not ticks:
        return avg
    return max(avg, peak_density(ticks) * PEAK_WEIGHT)


def level_float(score_value: float) -> float:
    """综合指标 → 连续等级（对数空间分段线性插值）。"""
    lvs = sorted(LEVEL_SCORE)
    xs = [math.log(LEVEL_SCORE[l]) for l in lvs]
    x = math.log(max(1e-6, score_value))
    if x <= xs[0]:
        return float(lvs[0])
    if x >= xs[-1]:
        k = (lvs[-1] - lvs[-2]) / (xs[-1] - xs[-2])
        return min(12.0, lvs[-1] + (x - xs[-1]) * k)
    for i in range(len(xs) - 1):
        if xs[i] <= x <= xs[i + 1]:
            t = (x - xs[i]) / (xs[i + 1] - xs[i])
            return lvs[i] + t * (lvs[i + 1] - lvs[i])
    return 12.0


def recommend(notes: int, seconds: float, ticks: list[int] | None = None) -> tuple[int, float, float]:
    """返回 (推荐等级 1-12, 连续等级, 综合密度)。"""
    sc = score(notes, seconds, ticks)
    lf = level_float(sc)
    return max(1, min(12, round(lf))), round(lf, 2), round(sc, 3)


def busiest_side(sides: dict[int, list[int]], seconds: float) -> tuple[int, list[int]]:
    """挑「较难的一侧」：两侧各算一次推荐，返回 (音符数, tick 列表)。

    比较用的是连续等级（含峰值），不是音符数 —— 音符少但挤在几秒里的一侧更难。
    """
    best: tuple[float, int, list[int]] | None = None
    for ticks in (sides or {}).values():
        cand = list(ticks)
        _lv, cont, _dens = recommend(len(cand), seconds, cand)
        if best is None or cont > best[0]:
            best = (cont, len(cand), cand)
    if best is None:
        return 0, []
    return best[1], best[2]


def recommend_busiest(sides: dict[int, list[int]], seconds: float) -> tuple[int, float, float]:
    """DP 谱面：两侧各算一次推荐，取更难的那一侧当整首的参考（docs/LOGIC.md §8-L10）。

    直接拿两侧总数算会把等级打满：总数天然是单侧的 2 倍，等于凭空多 3-4 级。
    难度标注本来就是「每只手要扛多少」，所以按单侧估；但「按音符数选最多的一侧」
    也不够 —— 一侧音符多却铺得很开、另一侧音符少却挤在几秒里，难的是后者。
    所以两侧各算一次（各自带峰值），取连续等级更高的那个。
    sides: {side: [tick, ...]}（side 0=P1、1=P2）。
    """
    count, ticks = busiest_side(sides, seconds)
    if count <= 0:
        return recommend(0, seconds, [])
    return recommend(count, seconds, ticks)


