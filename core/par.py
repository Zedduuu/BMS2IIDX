"""极简并行工具：把"每个采样一次 ffmpeg"这种扇出任务铺到多核上。

注意：worker 函数必须是模块级函数（Windows 用 spawn 启动子进程）。
"""
from __future__ import annotations

import os
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

MAX_WORKERS = max(1, min(24, (os.cpu_count() or 4) - 2))


def imap(fn, items, workers: int | None = None):
    """按顺序**流式**产出结果：整批只建一个进程池。

    transcode_many 以前按 40 个一批调 pmap，1259 个采样就要建 32 次池子；实测每次
    建池（Windows spawn）约 0.46 s，光建池就 15 s（2026-11-29 实测）。池子起不来
    或中途全挂时退回串行，已经产出的结果不重跑。
    """
    items = list(items)
    if not items:
        return
    n = workers or MAX_WORKERS
    if n <= 1 or len(items) == 1:
        for x in items:
            yield fn(x)
        return
    try:
        ex = ProcessPoolExecutor(max_workers=min(n, len(items)))
    except (OSError, ValueError, NotImplementedError):           # 起不来（受限环境）
        for x in items:
            yield fn(x)
        return
    done = 0
    try:
        with ex:
            for r in ex.map(fn, items):
                done += 1
                yield r
    except BrokenProcessPool:                                    # 子进程中途全挂
        for x in items[done:]:
            yield fn(x)


def pmap(fn, items, workers: int | None = None):
    """按顺序返回结果；items 为空时直接返回 []。"""
    items = list(items)
    if not items:
        return []
    return list(imap(fn, items, workers))
