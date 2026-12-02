"""BMS2IIDX 界面（组装层）

本文件只做组装：Main 继承四个 page mixin（转换 / 队列 / 曲库 / 外壳），自身只保留
Signal、类常量与 __init__。
  各页实现：gui/page_convert.py、gui/page_queue.py、gui/page_lib.py、gui/shell.py
  控件：gui/widgets.py；主题：gui/theme.py；常量：gui/consts.py
布局：
  标签页（8）：转换 / 队列 / BMS 谱面库 / IIDX 曲库与资源 / 备份与恢复 / 帮助 / 设置 / 关于
  转换页：左 = BMS 谱面表（可排序、可拖动）；右 = 难度槽(B/N/H/A/L) + 封面预览(窄) + 曲目信息
  底部：左 = 日志，右 = CLI 调用记录
"""
import pathlib
from PySide6.QtCore import QSettings, QTimer, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QMainWindow, QPlainTextEdit, QPushButton, QTabWidget, QVBoxLayout, QWidget
from gui import services
from gui.consts import ROOT, SLOT_ORDER
from gui.page_convert import ConvertPageMixin
from gui.page_lib import LibPageMixin
from gui.page_queue import QueuePageMixin
from gui.shell import ShellMixin
from gui.theme import app_icon, apply_theme, check_stylesheet
from gui.widgets import StreamCatcher


class Main(ConvertPageMixin, QueuePageMixin, LibPageMixin, ShellMixin, QMainWindow):
    _cli_signal = Signal(str)

    _stdout_signal = Signal(str)

    def __init__(self):
        super().__init__()
        try:
            from core.version import APP_TITLE as _title
        except Exception:                                      # noqa: BLE001
            _title = "BMS2IIDX"
        self.setWindowTitle(_title)
        self.setWindowIcon(app_icon())
        self.settings = QSettings("bms2iidx", "bms2iidx")
        self.scan: dict | None = None
        self.target: dict | None = None
        # 暂存区是固定路径（不是"这次转换才有的状态"）：重启后队列里保留的
        # 「已转换」条目还要靠它部署，所以构造时就给定，别再置 None（§8-L23）
        self.staging: pathlib.Path = ROOT / "out" / "staging"
        # 槽位表只有一份真身：self.parts[part_index]，slots 是只读派生属性（§8-L29）。
        # 这里先建占位，build_convert_tab 会按实际槽控件重建。
        self.parts: list[dict[int, str]] = [{s: "" for s in SLOT_ORDER}]
        self.part_index: int = 0
        self._warned_lib = False
        self.frames: list[bytes] = []            # 原始帧字节（内存，最多 99 张）
        self.frames_view: list[QPixmap] = []     # 处理后的预览（与上面一一对应）
        self.frame_idx: int = -1
        self.MAX_FRAMES = 99

        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        self.tabs = QTabWidget()
        # 右上角版本 / 更新状态（可点）
        self.btnUpdChip = QPushButton("")
        self.btnUpdChip.setFlat(True)
        self.btnUpdChip.setCursor(Qt.PointingHandCursor)
        self.btnUpdChip.setStyleSheet("color:#777;border:none;padding:2px 8px")
        self.btnUpdChip.setToolTip("点击查看 GitHub 上的版本")
        try:
            from core.version import APP_TITLE
            self.btnUpdChip.setText(APP_TITLE)
        except Exception:                                      # noqa: BLE001
            self.btnUpdChip.setText("BMS2IIDX")
        self.btnUpdChip.clicked.connect(self.open_release_page)
        self.tabs.setCornerWidget(self.btnUpdChip, Qt.TopRightCorner)
        self._update_url = ""
        outer.addWidget(self.tabs, 1)

        self.queue: list[dict] = []
        self._queue_running = False
        self._queue_db: pathlib.Path | None = None
        # 一键「转换并部署这一首」正在跑的那一首（不进队列，docs/LOGIC.md L26）
        self._direct_item: dict | None = None
        self._direct_sid: int | None = None
        # 双击队列条目 → 回填转换页：一个记「正在编辑哪一条」，一个暂存条目等扫描完再灌
        self._editing_queue_index: int | None = None
        self._pending_queue_item: dict | None = None
        self.build_convert_tab()
        self.build_queue_tab()
        self._queue_load()
        self.refresh_queue_table()
        self.build_bmslib_tab()
        self.build_lib_tab()
        self.build_backup_tab()
        self.build_help_tab()
        self.build_settings_tab()
        self.build_about_tab()

        # 状态不再用底部横条显示，全部写进下面的日志（带底色）

        self.logPanel = QWidget()
        _lp = QVBoxLayout(self.logPanel)
        _lp.setContentsMargins(0, 0, 0, 0)
        _lp.setSpacing(2)
        _head = QHBoxLayout()
        self.btnLogToggle = QPushButton("日志 ▾")
        self.btnLogToggle.setFlat(True)
        self.btnLogToggle.setFixedWidth(72)
        self.btnLogToggle.setToolTip("展开/收起下方日志（Ctrl+L）")
        self.btnLogToggle.clicked.connect(self.toggle_log)
        _head.addWidget(self.btnLogToggle)
        self.lblLastStatus = QLabel("")
        self.lblLastStatus.setStyleSheet("color:#666")
        self.lblLastStatus.setTextInteractionFlags(Qt.TextSelectableByMouse)
        _head.addWidget(self.lblLastStatus, 1)
        _lp.addLayout(_head)
        self.logWrap = QWidget()
        _lw = QVBoxLayout(self.logWrap)
        _lw.setContentsMargins(0, 0, 0, 0)

        logs = QTabWidget()
        self.txtLog = QPlainTextEdit()
        self.txtLog.setReadOnly(True)
        self.txtLog.setMaximumBlockCount(self.settings.value("log_lines", 5000, int))
        self.txtCli = QPlainTextEdit()
        self.txtCli.setReadOnly(True)
        self.txtCli.setMaximumBlockCount(self.settings.value("log_lines", 5000, int))
        self.txtCli.setStyleSheet("font-family:Consolas,monospace;font-size:11px")
        self.txtLog.setToolTip("程序自己的日志：info / set_status 的消息、print 与 stderr")
        self.txtCli.setToolTip("只有外部命令行的记录（ffmpeg / ffprobe / ifstools 等）\n程序自己的 print 在「运行日志」页")
        logs.addTab(self.txtLog, "运行日志")
        logs.addTab(self.txtCli, "CLI 调用")
        logs.setMaximumHeight(210)
        _lw.addWidget(logs)
        _lp.addWidget(self.logWrap, 1)
        outer.addWidget(self.logPanel)
        self._log_open = bool(self.settings.value("log_open", True, bool))
        QTimer.singleShot(2500, self._startup_update_check)
        self._apply_log_open()

        from core import cli_log
        cli_log.set_listener(self.on_cli)
        self._cli_signal.connect(self.on_stdout)      # 主线程里落到控件上
        self._open_log_file()

        # 清掉上次遗留的抽帧/预览临时文件（只删 7 天以上没动过的，§8-L37）
        try:
            _purged = services.purge_stale_temp()
            if _purged["removed"]:
                self.info(f"· 清掉 {len(_purged['removed'])} 个过期临时文件")
        except Exception as e:                                 # noqa: BLE001
            print(f"[清理] 临时文件清理失败：{e}")

        # 把 print / 异常输出接到「运行日志」（pythonw 下没有控制台也能看到）；
        # 「CLI 调用」页只留外部命令行记录（§8-L25）
        import sys as _sys
        out_sig = self._stdout_signal
        catcher_out = StreamCatcher(lambda s: out_sig.emit(s))
        catcher_err = StreamCatcher(lambda s: out_sig.emit("[stderr] " + s))
        _sys.stdout = catcher_out
        _sys.stderr = catcher_err

        def _hook(exc_type, exc, tb):
            import traceback
            text = "".join(traceback.format_exception(exc_type, exc, tb))
            self.info(f"✗ 未处理异常：{exc_type.__name__}: {exc}\n{text}")
            self.set_status(
                f"✗ 未处理异常（{exc_type.__name__}），日志文件：{self.log_file_path()}", "err")
        _sys.excepthook = _hook

        self._stdout_signal.connect(self.on_program_output)
        self.update_frame_buttons()
        self.tabs.setCurrentIndex(0)
        self._style_buttons()
        self._restore_window()
        self._install_shortcuts()
        self.info("启动中…")
        self.autodetect()

    W_THUMB = 180

    BL_SLOTS = (3, 4, 9, 10)          # SP/DP 的 Beginner 与 LEGGENDARIA



def main():
    app = QApplication.instance() or QApplication([])
    app.setWindowIcon(app_icon())          # 对话框、任务栏都跟着用藕片图标
    s = QSettings("bms2iidx", "bms2iidx")
    apply_theme(app, s.value("theme", "system", str))
    app.setStyleSheet(check_stylesheet())
    w = Main()
    w.resize(1500, 980)
    w.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
