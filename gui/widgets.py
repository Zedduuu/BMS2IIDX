"""转换页用到的自绘控件：从 gui/ui.py 搬出来，行为一字未改。"""
from __future__ import annotations

from PySide6.QtCore import QMimeData, QObject, Qt, Signal
from PySide6.QtGui import QDrag, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFrame, QHBoxLayout, QLabel, QMenu, QPushButton,
    QSizePolicy, QTableWidget, QTableWidgetItem)

from gui.consts import COLUMNS, SLOT_TAG
from gui.theme import _is_dark


class StreamCatcher:
    """把 sys.stdout / sys.stderr 的写入转成界面信号（线程安全用 Qt 信号）"""

    def __init__(self, sink):
        self._sink = sink
        self._buf = ""

    def write(self, s):
        if not s:
            return
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                self._sink(line.rstrip())

    def flush(self):
        if self._buf.strip():
            self._sink(self._buf.rstrip())
        self._buf = ""


class Worker(QObject):
    done = Signal(object)
    failed = Signal(str)
    progress = Signal(str)

    def __init__(self, fn, *args, **kwargs):
        super().__init__()
        self.fn, self.args, self.kwargs = fn, args, kwargs

    def run(self):
        try:
            import inspect
            if "progress" in inspect.signature(self.fn).parameters:
                self.kwargs["progress"] = self.progress.emit
            self.done.emit(self.fn(*self.args, **self.kwargs))
        except BaseException as e:                             # noqa: BLE001
            # SystemExit 也要接住：vendored 工具在未知版本时会 raise SystemExit，
            # 不接就会直接把 QThread 打死，队列卡住不动
            import traceback
            self.failed.emit(f"{e}\n{traceback.format_exc(limit=3)}")


class ThumbLabel(QLabel):
    """预览图：单击=抽帧（有图时双击重抽）"""
    clicked = Signal(int)          # 1=单击, 2=双击

    def __init__(self):
        super().__init__()
        self._clicks = 0
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumSize(230, 92)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setCursor(Qt.PointingHandCursor)
        self.setText("无预览图")
        self.setStyleSheet("background:transparent;color:#888;border:1px dashed #bbb;"
                           "border-radius:4px")

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:      # 右键/中键不该抽帧
            return super().mousePressEvent(e)
        self._clicks += 1
        from PySide6.QtCore import QTimer
        QTimer.singleShot(220, self._emit)

    def _emit(self):
        n = self._clicks
        self._clicks = 0
        self.clicked.emit(2 if n >= 2 else 1)


class NumItem(QTableWidgetItem):
    """按 UserRole 里的数值排序（否则 "12" 会排在 "7" 前面）"""

    def __lt__(self, other):
        a = self.data(Qt.UserRole)
        b = other.data(Qt.UserRole) if isinstance(other, QTableWidgetItem) else None
        try:
            return float(a) < float(b)
        except (TypeError, ValueError):
            return self.text() < other.text()


class ChartTable(QTableWidget):
    """整行可以拖出去（拖到难度槽里）；鼠标经过时通知外部，便于高亮对应难度槽"""
    hovered = Signal(str)
    assigned = Signal(int, str)

    def __init__(self):
        super().__init__(0, len(COLUMNS))
        self.setHorizontalHeaderLabels(COLUMNS)
        _tips = {
            2: "类型：由谱面内容判断（5K/7K、SP/DP）；拒收的谱面这里写原因（完整原因在文件名悬浮上）",
            3: "建议槽：按谱面文件名里的难度词猜的槽位（SPB/SPN/SPH/SPA/SPL、DPB…DPL）",
            4: "作者等级：谱面里 #PLAYLEVEL 写的等级",
            5: "推荐：本程序按物量密度算出的建议等级（1-12）",
            6: "物量：可击打音符数（不含长条中间点）",
            7: "时长：整曲长度",
            8: "均值 NPS：平均每秒音符数",
            9: "峰值 NPS：最密 1 秒内的音符数",
            10: "本机成绩：来自 beatoraja（没设置就显示 —）",
        }
        for _c, _t in _tips.items():
            self.horizontalHeaderItem(_c).setToolTip(_t)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragOnly)   # 关键：不然拖不起来
        self.setDefaultDropAction(Qt.CopyAction)
        self.setMouseTracking(True)
        self.verticalHeader().setVisible(False)
        self.setAlternatingRowColors(True)
        self.viewport().setMouseTracking(True)

    def mouseMoveEvent(self, e):
        super().mouseMoveEvent(e)
        it = self.itemAt(e.position().toPoint())
        if it is not None:
            name = self.item(it.row(), 1)
            if name:
                self.hovered.emit(name.text())

    def leaveEvent(self, e):
        self.hovered.emit("")

    def contextMenuEvent(self, e):
        it = self.itemAt(e.pos())
        if it is None:
            return
        name = self.item(it.row(), 1)
        if not name:
            return
        menu = QMenu(self)
        head = menu.addAction(f"把 {name.text()[:36]} 放到槽：")
        head.setEnabled(False)
        # 建议槽（来自 BMS #DIFFICULTY）放最前面
        sug_item = self.item(it.row(), 3)
        sug_txt = sug_item.text() if sug_item else "-"
        sug_val = sug_item.data(Qt.UserRole) if sug_item else None
        if sug_txt not in ("-", "", None) and isinstance(sug_val, int):
            act = menu.addAction(f"　放入建议槽（{sug_txt}）")
            act.setData(sug_val)
            menu.addSeparator()
        for tag, sid in (("B", 3), ("N", 1), ("H", 0), ("A", 2), ("L", 4)):
            act = menu.addAction(f"　{tag}")
            act.setData(sid)
        menu.addSeparator()
        clear = menu.addAction("　清空该谱面占用的槽")
        clear.setData(-1)
        chosen = menu.exec(e.globalPos())          # exec 返回被点中的 action
        if chosen is None or chosen.data() is None:
            return
        sid = int(chosen.data())
        self.assigned.emit(sid, name.text())

    def mousePressEvent(self, e):
        """记住鼠标按下的那一行：拖拽时以它为准（currentRow 可能是别处的选中行）"""
        try:
            self._press_row = self.rowAt(int(e.position().toPoint().y()))
        except Exception:                                      # noqa: BLE001
            self._press_row = -1
        super().mousePressEvent(e)

    def startDrag(self, actions):
        row = getattr(self, "_press_row", -1)
        if row < 0 or row >= self.rowCount():
            row = self.currentRow()
        if row < 0:
            return
        item = self.item(row, 1)
        if not item:
            return
        drag = QDrag(self)
        drag.setPixmap(QPixmap(1, 1))
        md = QMimeData()
        md.setData("application/x-bms-chart", item.text().encode("utf-8"))
        drag.setMimeData(md)
        drag.exec(Qt.CopyAction)


class SlotBox(QFrame):
    """IIDX 难度槽：正方形彩色徽标（B绿 N蓝 H黄 A红 L紫），有内容时整槽染色"""
    dropped = Signal(int, str)
    hover_changed = Signal(int, bool)

    # SP: 3=B 1=N 0=H 2=A 4=L；DP: 9=B 7=N 6=H 8=A 10=L
    COLORS = {3: "#2f9e44", 1: "#1c7ed6", 0: "#e8a90c", 2: "#e03131", 4: "#9c36b5",
              9: "#2f9e44", 7: "#1c7ed6", 6: "#e8a90c", 8: "#e03131", 10: "#9c36b5"}

    def __init__(self, slot_id: int):
        super().__init__()
        self.slot_id = slot_id
        self.file = ""
        self.color = self.COLORS.get(slot_id, "#666")
        self.setObjectName("slot")
        self.setAcceptDrops(True)
        self.setFixedHeight(34)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 2, 6, 2)
        lay.setSpacing(8)

        self.badge = QLabel(SLOT_TAG.get(slot_id, "?"))
        self.badge.setFixedSize(22, 22)
        self.badge.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.badge)

        self.lblName = QLabel("拖谱面到这里")
        lay.addWidget(self.lblName, 1)

        self.btnClear = QPushButton("×")
        self.btnClear.setFixedWidth(22)
        self.btnClear.setVisible(False)
        self.btnClear.clicked.connect(lambda: self.dropped.emit(slot_id, ""))
        lay.addWidget(self.btnClear)

        self.set_file("")

    def _dark(self) -> bool:
        from PySide6.QtGui import QPalette
        return _is_dark()

    def _badge_style(self):
        return (f"background:{self.color};color:#ffffff;font-weight:bold;"
                f"font-size:15px;border-radius:6px;border:none;")

    def _frame_style(self, filled: bool, hover: bool = False):
        dark = self._dark()
        empty_bg = "#3a3a3a" if dark else "#f7f7f7"
        empty_bd = "#5f5f5f" if dark else "#c4c4c4"
        text = "#d0d0d0" if dark else "#999999"
        fill_bg = self._tint(0.22 if dark else 0.12)
        if hover:
            bg = fill_bg if filled else empty_bg
            return (f"QFrame#slot{{background:{bg};"
                    f"border:3px solid {self.color};border-radius:6px}}")
        if filled:
            return (f"QFrame#slot{{background:{fill_bg};"
                    f"border:1px solid {self.color};border-radius:6px}}")
        return (f"QFrame#slot{{background:{empty_bg};"
                f"border:1px dashed {empty_bd};border-radius:6px}}")

    def _tint(self, alpha: float) -> str:
        """把槽的颜色和当前底色混一下，得到浅/深的填充色"""
        from PySide6.QtGui import QColor, QPalette
        app = QApplication.instance()
        base = app.palette().color(QPalette.Window)
        c = QColor(self.color)
        mix = QColor(
            round(c.red() * alpha + base.red() * (1 - alpha)),
            round(c.green() * alpha + base.green() * (1 - alpha)),
            round(c.blue() * alpha + base.blue() * (1 - alpha)))
        return mix.name()

    def set_locked(self, reason: str = ""):
        """这一代没有这个难度槽（B 要 26 代、L 要 27 代）：置灰并说明"""
        self.locked = boom = bool(reason)
        self.setEnabled(not boom)
        self.setToolTip(reason or "")
        if boom:
            self.lblName.setText(reason or "该代没有这个难度")
            self.badge.setStyleSheet("background:#999;color:#fff;font-weight:bold;"
                                     "font-size:15px;border-radius:6px;border:none;")
            self.setStyleSheet("QFrame#slot{background:#f0f0f0;border:1px dashed #ddd;"
                               "border-radius:6px}")
        else:
            self.lblName.setText("拖谱面到这里")
            self.setStyleSheet(self._frame_style(bool(self.file)))

    def set_file(self, name: str):
        self.file = name or ""
        self.badge.setStyleSheet(self._badge_style())
        if name:
            self.lblName.setText(name)
            self.lblName.setStyleSheet(
                "color:#e8e8e8;background:transparent;" if self._dark()
                else "color:#222;background:transparent;")
            self.btnClear.setVisible(True)
            self.setStyleSheet(self._frame_style(True))
        else:
            self.lblName.setText("拖谱面到这里")
            self.lblName.setStyleSheet(
                "color:#9a9a9a;background:transparent;" if self._dark()
                else "color:#999;background:transparent;")
            self.btnClear.setVisible(False)
            self.setStyleSheet(self._frame_style(False))

    def flash(self, on: bool):
        self.setStyleSheet(self._frame_style(bool(self.file), hover=on))
        if self.file:
            weight = "bold" if on else "normal"
            colour = "#e8e8e8" if self._dark() else "#222"
            self.lblName.setStyleSheet(f"color:{colour};background:transparent;"
                                       f"font-weight:{weight}")

    def dragEnterEvent(self, e):
        if e.mimeData().hasFormat("application/x-bms-chart"):
            e.acceptProposedAction()
            self.flash(True)

    def dragLeaveEvent(self, e):
        self.flash(False)

    def dropEvent(self, e):
        name = bytes(e.mimeData().data("application/x-bms-chart")).decode("utf-8")
        self.dropped.emit(self.slot_id, name)
        self.flash(False)
        e.acceptProposedAction()

    def enterEvent(self, e):
        self.hover_changed.emit(self.slot_id, True)

    def leaveEvent(self, e):
        self.hover_changed.emit(self.slot_id, False)


class PartButton(QPushButton):
    """分P 按钮：左键切换，鼠标中键删除这一份分P。

    用子类而不是事件过滤器，是因为按钮本身要保留 QPushButton 的
    可勾选 / clicked 行为，只额外接管中键。
    """

    middle_clicked = Signal(int)

    def __init__(self, text: str, index: int, parent=None):
        super().__init__(text, parent)
        self.index = index

    def mousePressEvent(self, e):
        if e.button() == Qt.MiddleButton:
            self.middle_clicked.emit(self.index)
            e.accept()
            return
        super().mousePressEvent(e)
