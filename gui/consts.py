"""界面层的常量与路径：不依赖 Qt 对象，可被任何界面模块导入。

历史上这些都写在 gui/ui.py 顶部；拆 Main 时先搬到这里，避免各模块互相 import
形成环，也避免同一份常量被抄两遍。
"""
from __future__ import annotations

import pathlib
import sys

if getattr(sys, "frozen", False):
    ROOT = pathlib.Path(sys.executable).resolve().parent
else:
    ROOT = pathlib.Path(__file__).resolve().parent.parent


# 槽位/难度映射只有一份，在 core.chart1（§9.3 第 3 项）。这里只做界面层转出，
# 免得各 page 模块为了一个常量去 import core。
from core.chart1 import (KIND_TO_SLOT, SLOT_TAG, SP_SLOT_ORDER as SLOT_ORDER,
                         DP_SLOT_ORDER as SLOT_ORDER_DP,
                         SP_TO_DP_SLOT as SP_SLOT_TO_DP_SLOT)


COLUMNS = ["", "谱面文件", "类型", "建议槽", "作者等级", "推荐", "物量", "时长",
           "均值NPS", "峰值NPS", "本机成绩"]


_DEF_WIDGETS = {
    "def_preview": ("ckPreview", "ckDefPreview"),
    "def_thumb": ("ckThumb", "ckDefThumb"),
    "def_bga": ("ckBga", "ckDefBga"),
    "def_poor": ("ckPoor", "ckDefPoor"),
}


Q_PENDING = "待转换"


Q_RUNNING = "转换中"


Q_CONVERTED = "已转换"


Q_DEPLOYED = "已部署"


Q_FAILED = "失败"


QUEUE_STATUSES = (Q_PENDING, Q_RUNNING, Q_CONVERTED, Q_DEPLOYED, Q_FAILED)
