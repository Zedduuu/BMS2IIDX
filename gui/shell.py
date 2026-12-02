"""主窗口外壳：标签页组装、日志与状态栏、后台任务、设置、帮助/关于、主题。"""
from __future__ import annotations

import os
import pathlib
from PySide6.QtCore import QThread, Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QDialog, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QTextBrowser, QVBoxLayout, QWidget

from gui import services
from gui.consts import _DEF_WIDGETS
from gui.theme import _is_dark, apply_theme, icon_path
from gui.widgets import Worker


class ShellMixin:
    """见模块说明。方法体逐字搬自原 Main，行为未改。"""

    def _style_buttons(self):
        """给关键按钮分主次：主操作=实心蓝，危险操作=红描边，其余保持默认"""
        primary = {"开始转换", "部署到游戏", "立即备份", "添加到队列", "更新索引",
                   "转换到暂存区", "转换并部署", "安装 ifs_hook.dll"}
        danger = {"删除选中", "移除选中", "清空队列", "恢复默认设置", "删除这些残留文件（永久）",
                  "从曲库移除并删除文件", "都删除（记录 + 资源，移到回收区）"}
        qss = ("QPushButton[role=\"primary\"]{font-weight:700}"
               "QPushButton[role=\"danger\"]{color:#c0392b;font-weight:600}"
               "QPushButton[role=\"danger\"]:hover{color:#e03131}")
        self.setStyleSheet(self.styleSheet() + qss)
        for b in self.findChildren(QPushButton):
            txt = (b.text() or "").strip()
            role = "primary" if txt in primary else ("danger" if txt in danger else "")
            if not role:
                continue
            b.setProperty("role", role)
            b.style().unpolish(b)
            b.style().polish(b)

    def _restore_window(self):
        """恢复上次的窗口大小/位置"""
        geo = self.settings.value("win_geometry")
        if geo is not None:
            try:
                self.restoreGeometry(geo)
            except Exception:                                  # noqa: BLE001
                pass

    def _install_shortcuts(self):
        """常用快捷键：Ctrl+O 选文件夹、Ctrl+Enter 加入队列、F5 刷新索引、Ctrl+L 日志"""
        from PySide6.QtGui import QKeySequence, QShortcut

        def add(seq, fn):
            QShortcut(QKeySequence(seq), self).activated.connect(fn)

        add("Ctrl+O", self.pick_source)
        add("Ctrl+Enter", self.add_to_queue)
        add("Ctrl+L", self.toggle_log)

        def refresh_lib():
            page = getattr(self, "pageBms", None)
            if page is not None:
                self.tabs.setCurrentWidget(page)
                page.refresh_index()

        add("F5", refresh_lib)

    def toggle_log(self):
        self._log_open = not getattr(self, "_log_open", True)
        self.settings.setValue("log_open", self._log_open)
        self._apply_log_open()

    def _apply_log_open(self):
        opened = getattr(self, "_log_open", True)
        if hasattr(self, "logWrap"):
            self.logWrap.setVisible(opened)
        if hasattr(self, "btnLogToggle"):
            self.btnLogToggle.setText("日志 ▾" if opened else "日志 ▸")

    def _on_progress_msg(self, s: str):
        """转换器发 [PROGRESS n] 时更新进度条；其它消息照常进日志"""
        if isinstance(s, str) and s.startswith("[PROGRESS "):
            try:
                n = int(s.split("]", 1)[0].split()[1])
            except (ValueError, IndexError):
                return
            if hasattr(self, "pbar") and getattr(self, "_queue_running", False):
                done = getattr(self, "_queue_index", 0)
                self.pbar.setValue(done * 100 + max(0, min(100, n)))
            if hasattr(self, "lblLastStatus"):
                self.lblLastStatus.setText(str(s).split("]", 1)[-1].strip() or "处理中…")
            return
        self.info(s)

    def _log_to_file(self, text: str):
        """同一条日志同时写进文件：出问题时能事后翻，用户也能直接把文件发过来"""
        fh = getattr(self, "_log_fh", None)
        if fh is None:
            return
        try:
            import datetime as _dt
            fh.write(f"[{_dt.datetime.now():%H:%M:%S}] {text}\n")
            fh.flush()
        except Exception:                                      # noqa: BLE001
            self._log_fh = None

    def log_file_path(self) -> str:
        return str(getattr(self, "_log_path", "") or "")

    def _open_log_file(self):
        """只留一个日志文件：每次启动覆盖重写（用户要求，不累计）"""
        try:
            import datetime as _dt
            logs = services.LIB_ROOT / "logs"
            logs.mkdir(parents=True, exist_ok=True)
            path = logs / "app.log"
            # 顺手清掉早期按日期分的旧日志
            for old in logs.glob("app-*.log"):
                try:
                    old.unlink()
                except OSError:
                    pass
            self._log_fh = open(path, "w", encoding="utf-8")
            self._log_path = path
            self._log_fh.write(f"===== {_dt.datetime.now():%Y-%m-%d %H:%M:%S} 启动 =====\n")
            self._log_fh.flush()
        except Exception as e:                                 # noqa: BLE001
            self._log_fh = None
            self._log_path = None
            print(f"[日志] 无法创建日志文件：{e}")

    def info(self, msg: str):
        self._log_to_file(str(msg))
        self._append_colored(str(msg), "plain")
        sb = self.txtLog.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _append_colored(self, text: str, kind: str = "info"):
        """往日志里插一行带底色的文字（成功绿 / 失败红 / 警告黄 / 普通蓝）"""
        from PySide6.QtGui import QTextBlockFormat, QTextCharFormat, QTextCursor
        dark = _is_dark()
        palette = {
            "ok":   (("#1f3d24", "#d9f5dd") if dark else ("#d7f5dc", "#14532d")),
            "err":  (("#4a1b1b", "#ffd7d7") if dark else ("#ffe0e0", "#7f1d1d")),
            "warn": (("#4a3d12", "#ffe9a8") if dark else ("#fff4cc", "#7a5b00")),
            "info": (("#2b3a4a", "#dce9f7") if dark else ("#e8f0fb", "#1e3a5f")),
        }
        cur = self.txtLog.textCursor()
        cur.movePosition(QTextCursor.End)
        bf = QTextBlockFormat()
        cf = QTextCharFormat()
        if kind == "plain":
            bf.setBackground(QBrush(Qt.NoBrush))        # 明确"无底色"，避免继承上一行
        else:
            bg, fg = palette.get(kind, palette["info"])
            bf.setBackground(QBrush(QColor(bg)))
            cf.setForeground(QBrush(QColor(fg)))
        # 只有一行空白时复用它，别在顶部留个黑块
        doc = self.txtLog.document()
        reuse = (doc.blockCount() == 1 and not doc.firstBlock().text())
        cur.insertBlock(bf) if not reuse else cur.setBlockFormat(bf)
        cur.insertText(str(text), cf)
        self.txtLog.setTextCursor(cur)
        self.txtLog.ensureCursorVisible()

    def set_status(self, text: str, kind: str = "info"):
        # 进行中的提示不上色（只在日志里留一行，避免满屏黄条）
        self._append_colored(text, "plain" if kind == "busy" else kind)
        if hasattr(self, "lblLastStatus"):
            color = {"ok": "#1a7f37", "err": "#c0392b", "warn": "#a06a00"}.get(kind, "#555")
            self.lblLastStatus.setStyleSheet(f"color:{color}")
            self.lblLastStatus.setText(str(text).splitlines()[0][:160] if text else "")

    def on_stdout(self, line: str):
        """外部命令行（cli_log）的一条记录 → 「CLI 调用」页"""
        self.txtCli.appendPlainText(line)
        sb = self.txtCli.verticalScrollBar()
        sb.setValue(sb.maximum())

    def on_program_output(self, line: str):
        """程序自己的 print / stderr → 「运行日志」页

        以前这些和 cli_log 的子进程记录一起塞进「CLI 调用」页（§8-L25）：那页本该只有
        ffmpeg / ifstools 的命令行，结果混着程序输出，子进程报错很难翻。
        """
        for ln in str(line).rstrip("\n").splitlines() or [""]:
            self._append_colored(ln, "plain")
        sb = self.txtLog.verticalScrollBar()
        sb.setValue(sb.maximum())

    def closeEvent(self, e):
        """关窗时等后台任务收尾，避免 QThread 还在跑就被销毁"""
        # BMS 曲库页是标签页子控件，它的 closeEvent 不会触发，得在这里显式收尾
        # （否则退出时扫描线程还在跑，Qt 报 QThread: Destroyed while thread is still running）
        try:
            page = getattr(self, "pageBms", None)
            if page is not None:
                page.shutdown()
        except Exception:                                      # noqa: BLE001
            pass
        try:
            self.settings.setValue("win_geometry", self.saveGeometry())
        except Exception:                                      # noqa: BLE001
            pass
        for thread, worker in list(getattr(self, "_live_tasks", [])):
            try:
                if thread.isRunning():
                    thread.requestInterruption()
                    thread.quit()
                    if not thread.wait(8000):     # 给正在跑的任务一点时间收尾
                        thread.terminate()        # 还不停就强制结束，避免退出崩溃
                        thread.wait(1000)
            except Exception:                                  # noqa: BLE001
                pass
        try:
            fh = getattr(self, "_log_fh", None)
            if fh:
                fh.flush()
                fh.close()                 # 关窗就放句柄：日志目录可能随后被移动/压缩
                self._log_fh = None
        except Exception:                                      # noqa: BLE001
            pass
        super().closeEvent(e)

    def on_cli(self, entry: dict):
        cmd = entry["cmd"]
        if len(cmd) > 320:
            cmd = cmd[:320] + " …"
        line = f"[{entry['at']}] code={entry['code']} {entry['ms']}ms  {cmd}"
        if entry["output"]:
            tail = entry["output"].strip().splitlines()
            line += "\n      " + "\n      ".join(tail[-3:])
        # 工作线程里不能直接碰控件（会闪退），发信号交给主线程
        self._cli_signal.emit(line)

    def run_bg(self, fn, on_done, *args, on_error=None, **kwargs):
        """跑一个后台任务。

        注意：队列会连续发起多次任务，所以线程/worker 必须用列表各自持有到结束，
        不能共用一个 self.thread —— 否则上一个 QThread 还在跑就被覆盖销毁。
        """
        thread = QThread(self)
        worker = Worker(fn, *args, **kwargs)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._on_progress_msg)
        worker.done.connect(on_done)
        if on_error is None:
            worker.failed.connect(self.on_failed)
        else:
            worker.failed.connect(lambda m: (self.on_failed(m), on_error(m)))
        worker.done.connect(thread.quit)
        worker.failed.connect(thread.quit)

        live = getattr(self, "_live_tasks", None)
        if live is None:
            live = self._live_tasks = []
        live.append((thread, worker))

        def _cleanup(*_a):
            try:
                live.remove((thread, worker))
            except ValueError:
                pass
            thread.deleteLater()
            worker.deleteLater()

        # 只能等线程真正结束再放手，否则会出现
        # "QThread: Destroyed while thread is still running"
        thread.finished.connect(_cleanup)
        thread.start()

    def on_failed(self, msg: str):
        text = str(msg or "").strip()
        # 第一行写进状态条（折叠日志时也能看到），全文仍然进日志
        first = text.splitlines()[0] if text else "未知错误"
        self.info(f"✗ 出错：{text}")
        self.set_status(f"✗ 出错：{first[:120]}", "err")
        if not getattr(self, "_log_open", True):
            self._log_open = True
            self.settings.setValue("log_open", True)
            self._apply_log_open()

    def build_settings_tab(self):
        page = QWidget()
        self.tabs.addTab(page, "设置")
        outer = QVBoxLayout(page)
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(10)
        outer.addLayout(grid)

        boxt = QGroupBox("转换")
        gt = QGridLayout(boxt)
        self.ckAskName = QCheckBox("只有 1 个谱面时，在曲名后加「 - 谱面名」（默认开）")
        self.ckAskName.setToolTip(
            "开：曲名写成「歌名 - 谱名」；关：只用歌名。\n"
            "第一次用到时会弹一次说明，之后不再打扰。")
        self.ckAskName.setChecked(self.settings.value("append_chart_name", True, bool))
        self.ckAskName.toggled.connect(
            lambda v: self.settings.setValue("append_chart_name", bool(v)))
        gt.addWidget(self.ckAskName, 0, 0, 1, 2)
        lbl_split = QLabel("超过 5 个谱面会自动拆成「曲名P1、曲名P2…」多首歌（每首最多 5 个难度槽）")
        lbl_split.setStyleSheet("color:#888")
        lbl_split.setWordWrap(True)
        gt.addWidget(lbl_split, 1, 0, 1, 2)
        outer.addWidget(boxt)

        boxu = QGroupBox("更新")
        gu = QGridLayout(boxu)
        self.ckAutoUpdate = QCheckBox("启动时自动检查更新（只查版本号，不传任何数据）")
        self.ckAutoUpdate.setChecked(self.settings.value("check_update", True, bool))
        self.ckAutoUpdate.toggled.connect(
            lambda v: self.settings.setValue("check_update", bool(v)))
        gu.addWidget(self.ckAutoUpdate, 0, 0, 1, 2)
        outer.addWidget(boxu)

        box1 = QGroupBox("外观")
        g1 = QGridLayout(box1)
        g1.addWidget(QLabel("主题"), 0, 0)
        self.cmbTheme = QComboBox()
        self.cmbTheme.addItem("跟随系统", "system")
        self.cmbTheme.addItem("浅色", "light")
        self.cmbTheme.addItem("深色", "dark")
        cur = self.settings.value("theme", "system", str)
        idx = max(0, self.cmbTheme.findData(cur))
        self.cmbTheme.setCurrentIndex(idx)
        self.cmbTheme.currentIndexChanged.connect(self.on_theme_changed)
        self.cmbTheme.setFixedWidth(220)
        g1.addWidget(self.cmbTheme, 0, 1)
        note = QLabel("切换后界面立即生效（保存到本机设置）")
        note.setStyleSheet("color:#888")
        g1.addWidget(note, 1, 0, 1, 2)
        grid.addWidget(box1, 0, 0)

        box_font = QGroupBox("字体（标题/副标题字形缺失时用）")
        gf = QGridLayout(box_font)
        gf.addWidget(QLabel("日文字体"), 0, 0)
        self.cmbFont = QComboBox()
        self.cmbFont.addItem("自动（纯 ASCII → 0，含日文 → 2）", "auto")
        for i, name in ((0, "0 · 拉丁默认"), (1, "1 · 和文A"), (2, "2 · 和文B（默认）"),
                        (3, "3 · 明朝/楷书"), (4, "4 · POP")):
            self.cmbFont.addItem(name, str(i))
        cur_f = str(self.settings.value("font_idx", "auto", str))
        self.cmbFont.setCurrentIndex(max(0, self.cmbFont.findData(cur_f)))
        self.cmbFont.currentIndexChanged.connect(
            lambda *_: self.settings.setValue("font_idx", self.cmbFont.currentData()))
        self.cmbFont.setFixedWidth(220)
        gf.addWidget(self.cmbFont, 0, 1)
        note_f = QLabel("官方 34 库里的用法：font 0 给纯 ASCII 标题（2997 首为主），"
                        "1/2/3/4 给带假名/汉字的标题。选错字体时字会变方块或乱码。")
        note_f.setStyleSheet("color:#888")
        note_f.setWordWrap(True)
        gf.addWidget(note_f, 1, 0, 1, 2)
        grid.addWidget(box_font, 0, 1)

        box_id = QGroupBox("ID 分配")
        gid = QGridLayout(box_id)
        gid.addWidget(QLabel("自动分配上限"), 0, 0)
        self.edIdTopCfg = QLineEdit()
        self.edIdTopCfg.setPlaceholderText("留空 = 放入文件夹号段的顶（34 = 34999、1ST = 1999）")
        self.edIdTopCfg.setFixedWidth(220)
        self.edIdTopCfg.setText(self.settings.value("id_top", "", str))
        self.edIdTopCfg.textChanged.connect(
            lambda s: self.settings.setValue("id_top", s.strip()))
        gid.addWidget(self.edIdTopCfg, 0, 1)
        note_id = QLabel("只影响自动分配从多高的空号往下找。实际号段跟着「放入 IIDX 文件夹」"
                         "走：放到 1ST/SUBSTREAM 时只在 1xxx 里找，这里填 34999 也不会分到 34xxx"
                         "（ID 的千位必须跟文件夹一致，否则游戏会按 ID 把歌归到别的文件夹）。")
        note_id.setStyleSheet("color:#888")
        note_id.setWordWrap(True)
        gid.addWidget(note_id, 1, 0, 1, 2)
        grid.addWidget(box_id, 1, 0)

        box2 = QGroupBox("默认勾选项（读取谱面后）")
        g2 = QHBoxLayout(box2)
        self.ckDefPreview = QCheckBox("试听")
        self.ckDefThumb = QCheckBox("封面")
        self.ckDefBga = QCheckBox("BGA")
        self.ckDefPoor = QCheckBox("坏判层")
        for w, key, dflt in ((self.ckDefPreview, "def_preview", True),
                             (self.ckDefThumb, "def_thumb", True),
                             (self.ckDefBga, "def_bga", True),
                             (self.ckDefPoor, "def_poor", True)):
            w.setChecked(self.settings.value(key, dflt, bool))
            w.clicked.connect(
                lambda _checked, k=key, x=w: self._sync_def_option(k, x.isChecked(), x))
            g2.addWidget(w)
        g2.addStretch(1)
        grid.addWidget(box2, 1, 1)

        box3 = QGroupBox("列表")
        g3 = QGridLayout(box3)
        g3.addWidget(QLabel("读取后默认隐藏 5K"), 0, 0)
        self.ckDefHide5k = QCheckBox()
        self.ckDefHide5k.setChecked(self.settings.value("def_hide5k", True, bool))
        self.ckDefHide5k.stateChanged.connect(
            lambda _v: self.settings.setValue("def_hide5k", self.ckDefHide5k.isChecked()))
        g3.addWidget(self.ckDefHide5k, 0, 1)
        g3.addWidget(QLabel("日志保留行数"), 1, 0)
        self.edLogLines = QLineEdit(str(self.settings.value("log_lines", 5000, int)))
        self.edLogLines.setFixedWidth(120)
        self.edLogLines.editingFinished.connect(self.on_log_lines)
        g3.addWidget(self.edLogLines, 1, 1)
        grid.addWidget(box3, 2, 0)

        box4 = QGroupBox("路径")
        g4 = QVBoxLayout(box4)
        self.lblSetLib = QLabel("")
        self.lblSetLib.setWordWrap(True)
        self.lblSetLib.setTextInteractionFlags(Qt.TextSelectableByMouse)
        g4.addWidget(self.lblSetLib)
        srow = QHBoxLayout()
        srow.addWidget(QLabel("成绩库（beatoraja）"))
        self.edScoreCfg = QLineEdit(self.settings.value("player_root", "", str))
        self.edScoreCfg.setPlaceholderText("可选：用于显示本机成绩")
        self.edScoreCfg.editingFinished.connect(
            lambda: self.apply_score_root(self.edScoreCfg.text(), src="settings"))
        srow.addWidget(self.edScoreCfg, 1)
        sb1 = QPushButton("选择…")
        sb1.clicked.connect(self.pick_player)
        sb2 = QPushButton("不用了")
        sb2.clicked.connect(self.clear_player)
        srow.addWidget(sb1)
        srow.addWidget(sb2)
        g4.addLayout(srow)
        b = QPushButton("打开本机库目录")
        b.clicked.connect(self.open_lib_dir)
        g4.addWidget(b, 0, Qt.AlignLeft)
        grid.addWidget(box4, 2, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        outer.addStretch(1)

        row = QHBoxLayout()
        rst = QPushButton("恢复默认设置")
        rst.clicked.connect(self.reset_settings)
        row.addWidget(rst)
        row.addStretch(1)
        outer.addLayout(row)
        self.refresh_settings_labels()

    def refresh_settings_labels(self):
        self.lblSetLib.setText(
            "本机库（自制曲记录 + 备份）：\n" + str(services.LIB_ROOT)
            + "\n\n游戏目录请统一选择 …\\contents 目录。")

    def open_lib_dir(self):
        import os
        p = services.LIB_ROOT
        p.mkdir(parents=True, exist_ok=True)
        os.startfile(str(p))                                   # noqa: S606

    def on_theme_changed(self):
        mode = self.cmbTheme.currentData()
        self.settings.setValue("theme", mode)
        apply_theme(QApplication.instance(), mode)
        self.repolish()
        self.refresh_slots()

    def repolish(self):
        app = QApplication.instance()
        for w in app.allWidgets():
            w.style().unpolish(w)
            w.style().polish(w)
        app.processEvents()

    def refresh_slots(self):
        for sid, w in self.slotWidgets.items():
            w.set_file(w.file)
        if self.scan:
            self.apply_filter()

    def on_log_lines(self):
        try:
            n = max(500, int(self.edLogLines.text()))
        except ValueError:
            n = 5000
        self.edLogLines.setText(str(n))
        self.settings.setValue("log_lines", n)
        self.txtLog.setMaximumBlockCount(n)
        self.txtCli.setMaximumBlockCount(n)

    def _set_def_option_widgets(self, key: str, checked: bool):
        """把某个「默认勾选项」在两页上的复选框设成同一个值（不发信号，不写设置）"""
        for name in _DEF_WIDGETS.get(key, ()):
            w = getattr(self, name, None)
            if w is None:
                continue
            w.blockSignals(True)
            try:
                w.setChecked(bool(checked))
            finally:
                w.blockSignals(False)

    def _sync_def_option(self, key: str, checked: bool, source=None):
        """用户点了某个「默认勾选项」：存进设置，并让另一页的同名复选框跟着变。

        转换页和设置页各有一组「试听 / 封面 / BGA / 坏判层」勾选，共用同一套设置键
        （def_preview / def_thumb / def_bga / def_poor）。以前只有设置页那组会存盘，
        转换页改了下次启动就丢（§8-L34）。

        只在 clicked 上接：程序里的 setChecked（回填旧队列条目、没有 miss 图时自动
        取消「坏判层」）不算用户改默认值，不该存盘。
        """
        checked = bool(checked)
        self.settings.setValue(key, checked)
        for name in _DEF_WIDGETS.get(key, ()):
            w = getattr(self, name, None)
            if w is None or w is source:
                continue
            w.blockSignals(True)                       # 同步不该再触发一次 clicked
            try:
                w.setChecked(checked)
            finally:
                w.blockSignals(False)

    def reset_settings(self):
        # 设置页上能改的键都要回到默认，否则按钮名不副实（§AH 批）
        for k in ("theme", "def_preview", "def_thumb", "def_bga", "def_poor",
                  "def_hide5k", "log_lines", "append_chart_name", "check_update",
                  "id_top", "font_idx"):
            self.settings.remove(k)
        # 成绩库（player_root）是用户选的路径，不算"选项"，保留
        self.cmbTheme.setCurrentIndex(0)
        self.ckAskName.setChecked(True)
        self.ckAutoUpdate.setChecked(True)
        self.edIdTopCfg.setText("")
        self.cmbFont.setCurrentIndex(0)
        for _key in _DEF_WIDGETS:                     # 两页的同名勾选一起回到默认
            self._set_def_option_widgets(_key, True)
        self.ckDefHide5k.setChecked(True)
        self.edLogLines.setText("5000")
        self.on_log_lines()
        self.set_status("已恢复默认设置（成绩库路径保留）", "ok")

    def build_about_tab(self):
        page = QWidget()
        self.tabs.addTab(page, "关于")
        lay = QVBoxLayout(page)
        bar = QHBoxLayout()
        from core.version import APP_TITLE
        from PySide6.QtGui import QPixmap
        _ip = icon_path("BMS2IIDX-128.png")
        if _ip:
            pic = QLabel()
            pic.setPixmap(QPixmap(str(_ip)).scaled(
                44, 44, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            bar.addWidget(pic)
        self.lblUpdate = QLabel(APP_TITLE)
        self.lblUpdate.setStyleSheet("color:#777")
        bar.addWidget(self.lblUpdate, 1)
        self.btnCheckUpdate = QPushButton("检查更新")
        self.btnCheckUpdate.clicked.connect(self.check_update_manual)
        self.btnChangelog = QPushButton("更新日志")
        self.btnChangelog.clicked.connect(self.show_changelog)
        bar.addWidget(self.btnCheckUpdate)
        bar.addWidget(self.btnChangelog)
        lay.addLayout(bar)
        txt = QTextBrowser()
        txt.setHtml(services.ABOUT_PAGE)
        lay.addWidget(txt, 1)

    def open_release_page(self):
        """点右上角版本行：有新版本就开浏览器并提示怎么覆盖安装"""
        from core.version import REPO
        url = self._update_url or f"https://github.com/{REPO}/releases"
        try:
            os.startfile(url)                                  # noqa: S606
        except OSError:
            QApplication.clipboard().setText(url)
            self.set_status(f"打不开浏览器，链接已复制：{url}", "warn")
            return
        if self._update_url:
            QMessageBox.information(
                self, "怎么更新",
                "已在浏览器打开下载页。\n\n"
                "1. 下载新版 win64.zip\n"
                "2. 关闭本程序\n"
                "3. 把 zip 里的文件解压覆盖到当前程序目录（exe 和 _internal）\n\n"
                "library\\（索引/队列/日志/备份）和 out\\（暂存区）不会被覆盖，放心解压。")

    def check_update_manual(self):
        self.btnCheckUpdate.setEnabled(False)
        self.lblUpdate.setText("正在检查更新…")
        # 必须给 on_error：Worker 只把异常发给 failed，不给按钮复位的机会，
        # 不传的话「检查更新」按一次就永久灰掉（网络异常/解析出错都会）
        self.run_bg(services.check_update, self._on_update_result, manual=True,
                    on_error=lambda m: self._on_update_result(
                        {"ok": False, "manual": True, "error": str(m)}))

    def _startup_update_check(self):
        if not self.settings.value("check_update", True, bool):
            return
        self.run_bg(services.check_update, self._on_update_result, manual=False)

    def _on_update_result(self, d: dict):
        from core.version import APP_TITLE
        self.btnCheckUpdate.setEnabled(True)
        if not d.get("ok"):
            self.btnUpdChip.setText(APP_TITLE)
            self.btnUpdChip.setStyleSheet("color:#777;border:none;padding:2px 8px")
            self._update_url = ""
            if d.get("manual"):
                self.set_status(f"检查更新失败：{d.get('error')}", "warn")
            return
        if d.get("newer"):
            self.btnUpdChip.setText(f"{APP_TITLE} · 有新版本 {d.get('version')}")
            self.btnUpdChip.setStyleSheet(
                "color:#1c7ed6;border:none;padding:2px 8px;text-decoration:underline")
            self._update_url = d.get("url") or ""
            self.btnUpdChip.setToolTip(f"点击打开下载页：{self._update_url}")
            self.set_status(f"发现新版本 {d.get('tag')}，点右上角查看", "info")
        else:
            self.btnUpdChip.setText(f"{APP_TITLE} · 已是最新")
            self.btnUpdChip.setStyleSheet("color:#2a9d4a;border:none;padding:2px 8px")
            self._update_url = ""
            self.btnUpdChip.setToolTip("点击打开 GitHub 发布页")
            if d.get("manual"):
                self.set_status("已是最新版本", "ok")

    def show_changelog(self):
        from core import changelog
        box = QDialog(self)
        box.setWindowTitle("更新日志")
        box.resize(720, 560)
        v = QVBoxLayout(box)
        ed = QPlainTextEdit()
        ed.setReadOnly(True)
        ed.setPlainText(changelog.as_text())
        v.addWidget(ed, 1)
        b = QPushButton("关闭")
        b.clicked.connect(box.accept)
        v.addWidget(b, 0, Qt.AlignRight)
        box.exec()

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        for url in e.mimeData().urls():
            p = pathlib.Path(url.toLocalFile())
            if not p.exists():
                continue
            if p.is_dir():
                if (p / "contents").is_dir() or p.name.lower() == "contents":
                    self.edGame.setText(str(p))
                    self.do_probe()
                else:
                    self.edSource.setText(str(p))
                    self.do_scan()
            break

    def build_help_tab(self):
        page = QWidget()
        self.tabs.addTab(page, "帮助")
        lay = QVBoxLayout(page)
        bar = QHBoxLayout()
        self.lblLogPath = QLabel("")
        self.lblLogPath.setStyleSheet("color:#777")
        try:
            self.lblLogPath.setText(str(services.LIB_ROOT / "logs"))
        except Exception:                                      # noqa: BLE001
            pass
        self.lblLogPath.setTextInteractionFlags(Qt.TextSelectableByMouse)
        bar.addWidget(QLabel("运行日志："))
        bar.addWidget(self.lblLogPath, 1)
        b_open_log = QPushButton("打开日志文件")
        b_open_log.clicked.connect(self.open_log_file)
        b_open_dir = QPushButton("打开日志文件夹")
        b_open_dir.clicked.connect(self.open_log_dir)
        bar.addWidget(b_open_log)
        bar.addWidget(b_open_dir)
        lay.addLayout(bar)
        txt = QTextBrowser()
        txt.setHtml(services.HELP_PAGE)
        lay.addWidget(txt, 1)

    def open_log_file(self):
        p = self.log_file_path()
        if not p or not pathlib.Path(p).exists():
            QMessageBox.information(self, "还没有日志", "这次运行还没有产生日志文件。")
            return
        try:
            os.startfile(p)                                    # noqa: S606
        except OSError as e:
            QMessageBox.warning(self, "打不开", str(e))

    def open_log_dir(self):
        d = pathlib.Path(self.log_file_path() or (services.LIB_ROOT / "logs"))
        try:
            d.mkdir(parents=True, exist_ok=True)
            os.startfile(str(d))                               # noqa: S606
        except OSError as e:
            QMessageBox.warning(self, "打不开", str(e))
