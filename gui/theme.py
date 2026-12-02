"""主题、调色板、图标与 QSS：与 Main 无关，可单独测试。"""
from __future__ import annotations

import pathlib
import tempfile

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPalette
from PySide6.QtWidgets import QApplication, QProxyStyle, QStyle

from gui.consts import ROOT


def icon_path(name: str = "BMS2IIDX.ico") -> pathlib.Path | None:
    """图标文件位置：开发时在仓库 assets/icon，打包后在 _internal/assets/icon"""
    for cand in (ROOT / "assets" / "icon" / name,
                 ROOT / "_internal" / "assets" / "icon" / name):
        if cand.exists():
            return cand
    return None


def app_icon():
    """窗口/任务栏图标；找不到就返回空图标（不影响启动）"""
    from PySide6.QtGui import QIcon
    p = icon_path("BMS2IIDX.ico") or icon_path("BMS2IIDX-256.png")
    return QIcon(str(p)) if p else QIcon()


class FastTipStyle(QProxyStyle):
    """把 Qt 默认的 tooltip 唤醒延迟（700ms）压到 250ms

    默认值正好落在"用户怀疑没反应、于是去点一下"的区间，
    缩短后悬停立刻就能看到说明。
    """

    WAKE_MS = 50
    ASLEEP_MS = 50

    def styleHint(self, hint, option=None, widget=None, returnData=None):
        from PySide6.QtWidgets import QStyle
        if hint == QStyle.SH_ToolTip_WakeUpDelay:
            return self.WAKE_MS
        if hint == QStyle.SH_ToolTip_FallAsleepDelay:
            return self.ASLEEP_MS
        return super().styleHint(hint, option, widget, returnData)


def _is_dark() -> bool:
    """当前是不是深色（看应用调色板的窗口色亮度）"""
    from PySide6.QtGui import QPalette
    app = QApplication.instance()
    if app is None:
        return False
    return app.palette().color(QPalette.Window).lightness() < 128


def dark_palette():
    """一套干净的深色调色板（Fusion 下效果好）"""
    from PySide6.QtGui import QColor, QPalette
    p = QPalette()
    bg = QColor(45, 45, 45)
    base = QColor(30, 30, 30)
    text = QColor(228, 228, 228)
    p.setColor(QPalette.Window, bg)
    p.setColor(QPalette.WindowText, text)
    p.setColor(QPalette.Base, base)
    p.setColor(QPalette.AlternateBase, QColor(50, 50, 50))
    p.setColor(QPalette.ToolTipBase, QColor(60, 60, 60))
    p.setColor(QPalette.ToolTipText, text)
    p.setColor(QPalette.Text, text)
    p.setColor(QPalette.Button, QColor(53, 53, 53))
    p.setColor(QPalette.ButtonText, text)
    p.setColor(QPalette.BrightText, QColor(255, 90, 90))
    p.setColor(QPalette.Link, QColor(90, 160, 240))
    p.setColor(QPalette.Highlight, QColor(42, 122, 226))
    p.setColor(QPalette.HighlightedText, QColor(255, 255, 255))
    p.setColor(QPalette.Disabled, QPalette.Text, QColor(130, 130, 130))
    p.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(130, 130, 130))
    p.setColor(QPalette.Disabled, QPalette.WindowText, QColor(130, 130, 130))
    return p


def light_palette():
    from PySide6.QtGui import QColor, QPalette
    p = QPalette()
    p.setColor(QPalette.Window, QColor(240, 240, 240))
    p.setColor(QPalette.WindowText, QColor(20, 20, 20))
    p.setColor(QPalette.Base, QColor(255, 255, 255))
    p.setColor(QPalette.AlternateBase, QColor(245, 245, 245))
    p.setColor(QPalette.Text, QColor(20, 20, 20))
    p.setColor(QPalette.Button, QColor(240, 240, 240))
    p.setColor(QPalette.ButtonText, QColor(20, 20, 20))
    p.setColor(QPalette.Highlight, QColor(42, 122, 226))
    p.setColor(QPalette.HighlightedText, QColor(255, 255, 255))
    p.setColor(QPalette.Disabled, QPalette.Text, QColor(150, 150, 150))
    p.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(150, 150, 150))
    return p


def apply_theme(app, mode: str):
    """mode: system / light / dark —— 一律用 Fusion，勾选框就不会有淡入动画"""
    from PySide6.QtWidgets import QApplication
    app.setStyle(FastTipStyle("Fusion"))
    # 提示气泡不要弹出动画、也不要淡入淡出（直接出现、直接消失）
    app.setEffectEnabled(Qt.UI_AnimateTooltip, False)
    app.setEffectEnabled(Qt.UI_FadeTooltip, False)
    if mode == "dark":
        app.setPalette(dark_palette())
    elif mode == "light":
        app.setPalette(light_palette())
    else:
        # 跟随系统：用 Qt 的系统配色方案判断，再套我们自己的调色板
        try:
            from PySide6.QtCore import Qt as _Qt
            scheme = app.styleHints().colorScheme()
            dark = scheme == _Qt.ColorScheme.Dark
        except Exception:                                  # noqa: BLE001
            dark = False
        app.setPalette(dark_palette() if dark else light_palette())


def _check_icon() -> pathlib.Path | None:
    """画一个 15×15 的白色勾，供 QSS 使用（一次生成，避免运行时依赖资源）

    先写程序目录的 out/_ui；装在 Program Files 这类只读位置时退到临时目录，
    都写不了就返回 None（QSS 里不带勾选图标，但程序照常启动）。
    """
    from PIL import Image, ImageDraw
    for d in (ROOT / "out" / "_ui",
              pathlib.Path(tempfile.gettempdir()) / "bms2iidx_ui"):
        f = d / "check.png"
        try:
            if not f.exists():
                d.mkdir(parents=True, exist_ok=True)
                im = Image.new("RGBA", (15, 15), (0, 0, 0, 0))
                dr = ImageDraw.Draw(im)
                dr.line([(4, 8), (7, 11), (12, 4)], fill=(255, 255, 255, 255), width=2)
                im.save(f)
            return f
        except OSError:
            continue
    return None


def check_stylesheet() -> str:
    """静态勾选框：不加动画，去掉原生指示器的 hover 重绘问题"""
    _icon = _check_icon()
    icon = f"image: url({_icon.as_posix()});" if _icon else ""
    return f"""
    QToolTip {{
        background: #2f2f2f; color: #f0f0f0; border: 1px solid #6a6a6a;
        padding: 4px 6px;
    }}
    QTableWidget::indicator, QTableView::indicator {{
        width: 15px; height: 15px; border-radius: 3px;
    }}
    QTableWidget::indicator:unchecked, QTableView::indicator:unchecked {{
        border: 1px solid #9aa0a6; background: #ffffff;
    }}
    QTableWidget::indicator:checked, QTableView::indicator:checked {{
        border: 1px solid #1c7ed6; background: #1c7ed6; {icon}
    }}
    """
