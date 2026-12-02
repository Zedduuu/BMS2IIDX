"""转换页：选谱面文件夹、谱面表、难度槽与分P、封面/帧、目标检测与部署。"""
from __future__ import annotations

import pathlib
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QSplitter, QTableWidgetItem, QVBoxLayout, QWidget

from gui import services
from gui.consts import (SLOT_ORDER, SLOT_ORDER_DP, SLOT_TAG,
                        SP_SLOT_TO_DP_SLOT)
from gui.theme import _is_dark
from gui.widgets import ChartTable, NumItem, PartButton, SlotBox, ThumbLabel


# 类型列只放得下几个字，完整原因留在文件名的 tooltip 上（G10）
_REJECT_LABELS = (
    ("PMS", "9K(PMS)"),
    ("RANDOM", "RANDOM"),
    ("LNTYPE", "LNTYPE"),
    ("小节长度", "#02 长度"),
    ("长度为奇数", "数据长度"),
    ("非法字符", "非法字符"),
    ("十六进制", "BPM 非法"),
    ("解析失败", "解析失败"),
    ("时间轴", "时间轴"),
    ("没有可转换音符", "无音符"),
)


def _reject_kind_label(rej: str) -> str:
    """把一段拒收原因压成类型列能显示的几个字（G10）"""
    text = rej.strip()
    for pat, label in _REJECT_LABELS:
        if pat in text:
            return label
    return ("拒收 " + text[:8]) if text else "拒收"


class ConvertPageMixin:
    """见模块说明。方法体逐字搬自原 Main，行为未改。"""

    @property
    def slots(self) -> dict[int, str]:
        """当前分P 的槽位表（`parts[part_index]` 的别名，只读派生）

        以前这是第二个引用：add/switch/remove 每处都要手工 `self.slots = self.parts[...]`（§8-L29），
        漏一处谱面就写进别的分P。现在只从 parts 派生，没有第二份状态要同步。
        """
        return self.parts[self.part_index]

    def build_convert_tab(self):
        page = QWidget()
        self.pageConvert = page
        self.tabs.addTab(page, "转换")
        lay = QVBoxLayout(page)
        split = QSplitter(Qt.Horizontal)
        lay.addWidget(split, 1)

        # 左：源 + 表
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 6, 0)
        row = QHBoxLayout()
        self.edSource = QLineEdit()
        self.edSource.setPlaceholderText("拖入歌曲文件夹，或点「选择」…")
        b = QPushButton("选择")
        b.clicked.connect(self.pick_source)
        r = QPushButton("读取")
        r.clicked.connect(self.do_scan)
        row.addWidget(self.edSource, 1)
        row.addWidget(b)
        row.addWidget(r)
        lv.addLayout(row)

        prow = QHBoxLayout()
        self.edPlayer = QLineEdit()
        self.edPlayer.setPlaceholderText("可选：beatoraja 根目录（设了才显示本机成绩）")
        pb = QPushButton("选择成绩库")
        pb.clicked.connect(self.pick_player)
        pc = QPushButton("清除")
        pc.clicked.connect(self.clear_player)
        prow.addWidget(QLabel("成绩库"))
        prow.addWidget(self.edPlayer, 1)
        prow.addWidget(pb)
        prow.addWidget(pc)
        lv.addLayout(prow)

        self.lblScan = QLabel("尚未读取")
        lv.addWidget(self.lblScan)
        hintrow = QHBoxLayout()
        hint = QLabel("勾选要导入的谱面；把行拖到右边难度槽可指定槽位；点表头排序。")
        hint.setStyleSheet("color:#777")
        self.btnSp = QPushButton("SP")
        self.btnDp = QPushButton("DP")
        for b in (self.btnSp, self.btnDp):
            b.setCheckable(True)
            b.setMinimumWidth(48)
            b.setMinimumHeight(26)
        self.btnSp.setChecked(True)
        self.btnSp.clicked.connect(lambda: self.set_mode("SP"))
        self.btnDp.clicked.connect(lambda: self.set_mode("DP"))
        hintrow.addWidget(self.btnSp)
        hintrow.addWidget(self.btnDp)

        self.ckHide5k = QCheckBox("隐藏非标准谱面")
        self.ckHide5k.setChecked(self.settings.value("def_hide5k", True, bool))
        self.ckHide5k.stateChanged.connect(lambda *_: self.apply_filter())
        hintrow.addWidget(hint, 1)
        hintrow.addWidget(self.ckHide5k)
        lv.addLayout(hintrow)

        self.table = ChartTable()
        self.table.assigned.connect(self.on_slot_drop)
        self.table.hovered.connect(self.on_table_hover)
        self.table.itemChanged.connect(self.on_item_changed)
        self.table.itemSelectionChanged.connect(self.on_row_selected)
        for col, w in ((0, 28), (1, 260), (2, 96), (3, 58), (4, 62), (5, 48),
                       (6, 62), (7, 60), (8, 74), (9, 74), (10, 110)):
            self.table.setColumnWidth(col, w)
        hdr = self.table.horizontalHeader()
        # 谱面文件列原来设成 Stretch，表头拖不动、文件名长短也不能自己调（G10）
        hdr.setSectionResizeMode(1, hdr.ResizeMode.Interactive)
        hdr.setStretchLastSection(True)
        hdr.sortIndicatorChanged.connect(lambda *_: self.invalidate_row_cache())
        lv.addWidget(self.table, 1)
        split.addWidget(left)

        # 右
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(6, 0, 0, 0)

        top = QHBoxLayout()
        self.slotbox = QGroupBox("难度槽（可直接拖动谱面进来）")
        slotv = QVBoxLayout(self.slotbox)
        slotv.setSpacing(3)

        # 分P 条：超过 5 个谱面时用 P1/P2… 分开摆，各 5 个槽
        partRow = QHBoxLayout()
        partRow.setContentsMargins(0, 0, 0, 0)
        partRow.setSpacing(4)
        lblP = QLabel("分P")
        lblP.setStyleSheet("color:#888")
        partRow.addWidget(lblP)
        self.partBtnBox = QWidget()
        self.partBtnLayout = QHBoxLayout(self.partBtnBox)
        self.partBtnLayout.setContentsMargins(0, 0, 0, 0)
        self.partBtnLayout.setSpacing(2)
        self.partBtnBox.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        partRow.addWidget(self.partBtnBox)
        self.btnAddPart = QPushButton("＋")
        self.btnAddPart.setFixedWidth(26)
        self.btnAddPart.setToolTip(
            "再加一份难度槽（P2、P3…）\n"
            "超过 5 个谱面时用：每份最多 5 个 SP + 5 个 DP，\n"
            "加入队列时会变成「曲名P1 / 曲名P2…」多首歌")
        self.btnAddPart.clicked.connect(self.add_part)
        partRow.addWidget(self.btnAddPart)
        self.lblPartMore = QLabel("鼠标中键点 P1/P2… 可删除该分P")
        self.lblPartMore.setStyleSheet("color:#777")
        self.lblPartMore.setVisible(False)
        partRow.addWidget(self.lblPartMore)
        self.lblPartHint = QLabel("一首歌最多 5 个难度槽；更多请点 ＋ 加 P2")
        self.lblPartHint.setStyleSheet("color:#777")
        partRow.addStretch(1)
        partRow.addWidget(self.lblPartHint)
        slotv.addLayout(partRow)

        outer = QHBoxLayout()
        self.slotLayout = outer
        slotv.addLayout(outer)
        self.slotWidgets: dict[int, SlotBox] = {}
        self.slotColumns: dict[str, QVBoxLayout] = {}
        self.slotHeaders: dict[str, QLabel] = {}
        for mode, sids in (("SP", SLOT_ORDER), ("DP", SLOT_ORDER_DP)):
            col = QVBoxLayout()
            head = QLabel(mode)
            head.setAlignment(Qt.AlignCenter)
            head.setStyleSheet("color:#888;font-weight:bold")
            col.addWidget(head)
            self.slotHeaders[mode] = head
            self.slotColumns[mode] = col
            for sid in sids:
                w = SlotBox(sid)
                w.dropped.connect(self.on_slot_drop)
                w.hover_changed.connect(self.on_slot_hover)
                col.addWidget(w)
                self.slotWidgets[sid] = w
            col.addStretch(1)
            outer.addLayout(col)
        self.mode = "SP"
        self.parts = [{sid: "" for sid in self.slotWidgets}]
        self.part_index = 0
        self.refresh_part_bar()
        top.addWidget(self.slotbox, 1)
        rv.addLayout(top)

        fg = QGridLayout()
        for i, (label, attr, ph) in enumerate((
                ("曲名", "edTitle", ""), ("曲风", "edGenre", ""),
                ("作曲人", "edArtist", ""),
                ("歌曲 ID", "edSongId", "留空 = 自动分配（跟文件夹走：SUBSTREAM→1xxx、ZINRAI→34xxx）"))):
            fg.addWidget(QLabel(label), i, 0)
            ed = QLineEdit()
            if ph:
                ed.setPlaceholderText(ph)
            setattr(self, attr, ed)
            if attr == "edTitle":
                # 曲名：输入框 + 「用罗马音」+ 下方黄色警告（只有字体缺字形时出现）
                box = QWidget()
                bv = QVBoxLayout(box)
                bv.setContentsMargins(0, 0, 0, 0)
                bv.setSpacing(2)
                bh = QHBoxLayout()
                bh.setContentsMargins(0, 0, 0, 0)
                bh.setSpacing(6)
                bh.addWidget(ed, 1)
                self.btnRomanize = QPushButton("自动转写")
                self.btnRomanize.setFixedWidth(86)
                self.btnRomanize.setToolTip(
                    "IIDX 字体没有韩文/简体字形：韩文→罗马音、中文→拼音")
                self.btnRomanize.setVisible(False)
                self.btnRomanize.clicked.connect(self.apply_romanized_title)
                bh.addWidget(self.btnRomanize)
                bv.addLayout(bh)
                self.lblTitleWarn = QLabel("")
                self.lblTitleWarn.setStyleSheet("color:#c98a00")
                self.lblTitleWarn.setWordWrap(True)
                self.lblTitleWarn.setVisible(False)
                bv.addWidget(self.lblTitleWarn)
                fg.addWidget(box, i, 1)
                ed.textChanged.connect(self._title_changed)
            else:
                fg.addWidget(ed, i, 1)

        # ---- 副标题：压成一行，放在歌曲信息最下面（同一网格，保证对齐）----
        subrow_i = 4
        fg.addWidget(QLabel("副标题"), subrow_i, 0, Qt.AlignTop)
        subwrap = QWidget()
        sh = QHBoxLayout(subwrap)
        sh.setContentsMargins(0, 0, 0, 0)
        sh.setSpacing(6)
        self.edSubtitle = QPlainTextEdit()
        self.edSubtitle.setFixedHeight(22)
        self.edSubtitle.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.edSubtitle.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.edSubtitle.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.edSubtitle.textChanged.connect(lambda: self._title_changed())
        self.edSubtitle.setPlaceholderText("谱师署名（≤3 行，可手动换行）")
        sh.addWidget(self.edSubtitle, 1)
        self.lblSubHint = QLabel("")
        self.lblSubHint.setStyleSheet("color:#888")
        sh.addWidget(self.lblSubHint)
        self.ckSubAuto = QCheckBox("自动")
        self.ckSubAuto.setToolTip("从 #SUBARTIST 自动生成（可手动改）")
        self.ckSubAuto.setChecked(True)
        self.ckSubAuto.stateChanged.connect(lambda *_: self.refill_subtitle())
        sh.addWidget(self.ckSubAuto)
        b_recalc = QPushButton("重算")
        b_recalc.setFixedWidth(54)
        b_recalc.clicked.connect(self.refill_subtitle)
        b_clear = QPushButton("清空")
        b_clear.setFixedWidth(54)
        b_clear.clicked.connect(self.edSubtitle.clear)
        sh.addWidget(b_recalc)
        sh.addWidget(b_clear)
        fg.addWidget(subwrap, subrow_i, 1)
        fg.setColumnStretch(1, 1)


        self.btnQueue = QPushButton("添加到队列")
        self.btnQueue.setToolTip("把当前勾选和设置打包成一个任务；\n"
                                 "转换 / 部署都在「队列」页执行（转换不写游戏目录）")
        self.btnQueue.clicked.connect(self.add_to_queue)
        self.btnDirect = QPushButton("转换并部署这一首")
        self.btnDirect.setToolTip(
            "跳过队列：这首转完立刻写进游戏曲库（部署前会自动备份曲库与 XML）。\n\n"
            "适合一次只做一首。分了好几个 P（多份谱面）时请用「添加到队列」——"
            "每个 P 会各自成为一首歌，转完一起部署。")
        self.btnDirect.clicked.connect(self.convert_and_deploy)
        self.lblQueueHint = QLabel("队列页：先转换再部署")
        self.lblQueueHint.setStyleSheet("color:#8a8a8a")
        self.lblQueueHint.setWordWrap(True)
        self.lblQueueHint.setMaximumWidth(200)
        opt = QHBoxLayout()
        self.ckPreview = QCheckBox("试听")
        self.ckThumb = QCheckBox("封面")
        self.ckBga = QCheckBox("BGA")
        self.ckPoor = QCheckBox("坏判层")
        self.lblOrigin = QLabel("放入 IIDX 文件夹")
        self.cbOrigin = QComboBox()
        from core.musicdb import ORIGIN_DEFAULT, ORIGIN_NAMES
        self.cbOrigin.addItems(ORIGIN_NAMES)
        # 上次选的文件夹要沿用：origin 决定歌曲 ID 号段（1xxx / 34xxx），
        # 每次重启都退回 SUBSTREAM 会让下一首悄悄落到 1xxx 号段去。
        _saved_origin = str(self.settings.value("def_origin", "", str) or "").strip()
        _origin_idx = (ORIGIN_NAMES.index(_saved_origin) if _saved_origin in ORIGIN_NAMES
                       else ORIGIN_DEFAULT)
        self.cbOrigin.setCurrentIndex(_origin_idx)
        self.cbOrigin.setToolTip(
            "转换后放进游戏里哪个文件夹（选曲界面按代数分的那个列表）\n"
            "SUBSTREAM = 官方只有 12 首，最干净；ZINRAI = 34 代\n"
            "歌曲 ID 的号段会跟着这里走：SUBSTREAM → 1xxx，ZINRAI → 34xxx\n"
            "这个选择会被记住，下次启动沿用")
        self.cbOrigin.currentIndexChanged.connect(
            lambda *_: self.settings.setValue("def_origin", self.cbOrigin.currentText()))
        self._poor_label = "坏判层"
        for c, key, dflt in ((self.ckPreview, "def_preview", True),
                             (self.ckThumb, "def_thumb", True),
                             (self.ckBga, "def_bga", True),
                             (self.ckPoor, "def_poor", True)):
            c.setChecked(self.settings.value(key, dflt, bool))
            c.setToolTip("这里的勾选会被记住，和设置页的「默认勾选项」是同一组开关")
            # 只接 clicked：用户点的才算改默认值。回填旧队列条目、没有 miss 图时
            # 自动取消「坏判层」都是程序 setChecked，不该改掉记住的默认（§8-L34）。
            c.clicked.connect(
                lambda _checked, k=key, x=c: self._sync_def_option(k, x.isChecked(), x))
            opt.addWidget(c)
        opt.addSpacing(12)
        opt.addWidget(self.lblOrigin)
        opt.addWidget(self.cbOrigin)
        opt.addStretch(1)
        # ---- 曲目信息 + 选项 | 预览图 ----
        infoRow = QHBoxLayout()
        leftCol = QVBoxLayout()
        leftCol.addLayout(fg)
        leftCol.addLayout(opt)
        infoRow.addLayout(leftCol, 1)

        thumb = QGroupBox("预览图")
        thumb.setFixedWidth(300)          # 高度不写死，跟着左边整块走
        tv = QVBoxLayout(thumb)
        tv.setContentsMargins(6, 2, 6, 2)
        tv.setSpacing(2)
        help_text = ("如果 BMS 本身含预览图，会直接展示。\n"
                     "如果不含，请点击从视频 BGA 中抽帧。")
        self.thumb = ThumbLabel()
        self.thumb.clicked.connect(self.on_thumb_click)
        tv.addWidget(self.thumb, 1, Qt.AlignCenter)
        brow = QHBoxLayout()
        self.btnPrev = QPushButton("‹")
        self.btnPrev.setFixedWidth(26)
        self.btnPrev.clicked.connect(lambda: self.step_frame(-1))
        self.btnNext = QPushButton("›")
        self.btnNext.setFixedWidth(26)
        self.btnNext.clicked.connect(lambda: self.step_frame(1))
        self.btnDraw = QPushButton("抽帧")
        self.btnDraw.clicked.connect(lambda: self.on_thumb_click(2))
        brow.addWidget(self.btnPrev)
        brow.addWidget(self.btnDraw, 1)
        brow.addWidget(self.btnNext)
        tv.addLayout(brow)
        hrow = QHBoxLayout()
        hrow.setContentsMargins(0, 0, 0, 0)
        self.lblThumbHint = QLabel("单击抽帧 / 双击重抽")
        self.lblThumbHint.setStyleSheet("color:#888;font-size:11px")
        self.lblThumbHint.setWordWrap(False)
        self.lblThumbHint.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        hrow.addWidget(self.lblThumbHint, 1)
        self.lblThumbHelp = QPushButton("?")
        self.lblThumbHelp.setFixedSize(18, 18)
        self.lblThumbHelp.setFlat(True)
        self.lblThumbHelp.setCursor(Qt.WhatsThisCursor)
        self.lblThumbHelp.setToolTip(help_text)
        self.lblThumbHelp.setStyleSheet(
            "QPushButton{border:1px solid #8a8a8a;border-radius:9px;"
            "color:#9a9a9a;font-weight:bold;font-size:11px;padding:0}"
            "QPushButton:hover{background:#3d3d3d;color:#ffffff;"
            "border-color:#cfcfcf}")
        self.lblThumbHelp.clicked.connect(
            lambda: self.show_help_at(self.lblThumbHelp, help_text))
        hrow.addWidget(self.lblThumbHelp)
        tv.addLayout(hrow)
        infoRow.addWidget(thumb, 0)
        rv.addLayout(infoRow)

        # ---- 游戏环境 | 队列按钮 ----
        bottomRow = QHBoxLayout()
        envbox = QGroupBox("游戏环境")
        ev = QVBoxLayout(envbox)
        envbox.setFixedHeight(120)
        envscroll = QScrollArea()
        envscroll.setWidgetResizable(True)
        envscroll.setFrameShape(QFrame.NoFrame)
        self.lblEnv = QLabel("（未检测）")
        self.lblEnv.setWordWrap(True)
        self.lblEnv.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.lblEnv.setTextInteractionFlags(Qt.TextSelectableByMouse)
        envscroll.setWidget(self.lblEnv)
        ev.addWidget(envscroll, 1)
        bottomRow.addWidget(envbox, 1)

        actv = QVBoxLayout()
        actv.setSpacing(4)
        actv.addWidget(self.btnQueue)
        actv.addWidget(self.btnDirect)
        actv.addWidget(self.lblQueueHint)
        actv.addStretch(1)
        bottomRow.addLayout(actv, 0)
        rv.addLayout(bottomRow)


        tgt = QGroupBox("目标游戏目录")
        tgl = QVBoxLayout(tgt)
        grow = QHBoxLayout()
        self.edGame = QLineEdit()
        hookrow = QHBoxLayout()
        self.lblHook = QLabel("")
        self.lblHook.setWordWrap(True)
        self.lblHook.setStyleSheet("color:#c98a00")
        self.btnFixHook = QPushButton("让 spice2x 加载 ifs_hook")
        self.btnFixHook.setVisible(False)
        self.btnFixHook.clicked.connect(self.fix_hook)
        hookrow.addWidget(self.lblHook, 1)
        hookrow.addWidget(self.btnFixHook)
        tgl.addLayout(hookrow)

        self.edGame.setPlaceholderText("选择 …\\contents 目录（含 data/ 与 data_mods/）")
        gb = QPushButton("选择")
        gb.clicked.connect(self.pick_game)
        grow.addWidget(self.edGame, 1)
        grow.addWidget(gb)
        tgl.addLayout(grow)
        self.edGame.editingFinished.connect(self.do_probe)
        hint = QLabel("统一以 <b>contents</b> 目录为准。选好即自动检测。")
        hint.setStyleSheet("color:#888")
        hint.setWordWrap(True)
        tgl.addWidget(hint)
        rv.insertWidget(0, tgt)      # 第一步就是选目标目录，放最上面
        rv.addStretch(1)

        split.addWidget(right)
        split.setSizes([620, 760])

    def pick_source(self):
        p = QFileDialog.getExistingDirectory(self, "选择 BMS 歌曲文件夹")
        if p:
            self.edSource.setText(p)
            self.do_scan()

    def pick_player(self):
        p = QFileDialog.getExistingDirectory(self, "选择 beatoraja 根目录")
        if p:
            self.apply_score_root(p, src="convert")
            if self.scan:
                self.do_scan()

    def clear_player(self):
        self.apply_score_root("", src="convert")

    def apply_score_root(self, path: str, src: str = ""):
        """成绩库改动的唯一入口：三个页面 + 全局设置一起同步"""
        path = (path or "").strip()
        if hasattr(self, "edPlayer") and self.edPlayer.text() != path:
            self.edPlayer.setText(path)
        if hasattr(self, "edScoreCfg") and self.edScoreCfg.text() != path:
            self.edScoreCfg.setText(path)
        if hasattr(self, "pageBms") and src != "bms" and hasattr(self.pageBms, "set_score_root"):
            self.pageBms.set_score_root(path, emit=False)
        self.settings.setValue("player_root", path)
        services.set_player_root(path or None)
        if hasattr(self, "pageBms") and hasattr(self.pageBms, "model"):
            try:
                ready = services.player() is not None
            except Exception:                                  # noqa: BLE001
                ready = False
            self.pageBms.model.set_score_ready(ready)

    def _score_text(self, path: pathlib.Path) -> str:
        """给 BMS 谱面库的「本机成绩」列用"""
        try:
            pl = services.player()
        except Exception:                                      # noqa: BLE001
            return "—"
        if not pl or not getattr(pl, "scores", None):
            return "—"
        s = pl.lookup(path)
        if not s:
            return "—"
        return f"{s.get('rank', '')} {s.get('score', 0)}"

    def pick_game(self):
        p = QFileDialog.getExistingDirectory(self, "选择游戏根目录（含 contents）")
        if p:
            self.edGame.setText(p)
            self.do_probe()

    def autodetect(self):
        proot = self.settings.value("player_root", "", str)
        if proot and pathlib.Path(proot).is_dir():
            self.edPlayer.setText(proot)
            services.set_player_root(proot)
        try:
            self.pageBms.model.set_score_ready(services.player() is not None)
        except Exception:                                      # noqa: BLE001
            pass
        gd = self.settings.value("game_dir", "", str)
        if not (gd and pathlib.Path(gd).is_dir()):
            gd = services.detect_game_dir()
        if gd:
            self.edGame.setText(gd)
            self.do_probe()
        else:
            self.info("请点「选择」或把游戏文件夹拖进来")

    def do_scan(self):
        folder = self.edSource.text().strip()
        if not folder:
            return
        self.set_status("正在读取谱面…", "busy")
        self.run_bg(services.scan_folder, self.on_scanned, folder)

    def on_scanned(self, d: dict):
        self.scan = d
        self.rebuild_slots()          # 按当前 SP/DP 模式重置 5 个槽
        charts = d["charts"]
        self.table.blockSignals(True)
        self.table.setSortingEnabled(False)
        self.table.setRowCount(0)
        n_warn = n_rej = 0
        for i, c in enumerate(charts):
            self.table.insertRow(i)
            chk = QTableWidgetItem("")
            chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled
                         | Qt.ItemIsSelectable | Qt.ItemIsDragEnabled)
            chk.setCheckState(Qt.Unchecked)          # 不默认勾选
            self.table.setItem(i, 0, chk)

            name = QTableWidgetItem(c["file"])
            name.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable
                          | Qt.ItemIsDragEnabled)
            # 解析期/时间轴的警告与拒收原因只在这里有出口（§9.36）：挂到文件名
            # 的 tooltip 上，并在类型列打标记，免得"坏 #BPM 定义已忽略"变成静默
            notes = [str(w) for w in (c.get("warning") or []) if str(w).strip()]
            rej = "；".join(str(x) for x in (c.get("rejected") or []) if str(x).strip())
            if rej:
                notes.insert(0, f"已拒收：{rej}")
                n_rej += 1
            elif notes:
                n_warn += 1
            if notes:
                name.setToolTip("⚠ " + "\n· ".join(notes))
            self.table.setItem(i, 1, name)

            kind = "5K" if c.get("five_key") else ("DP" if c.get("dp") else "SP")
            if rej:
                kind = _reject_kind_label(rej)
            elif notes:
                kind = f"{kind} ⚠"
            self._set(i, 2, kind, kind)
            if rej:
                self.table.item(i, 2).setToolTip("已拒收：" + rej)
            slot_id = next((v for v in (c.get("auto_slot"), c.get("kind_slot"))
                        if v is not None), None)
            if c.get("dp") and slot_id in SP_SLOT_TO_DP_SLOT:
                slot_id = SP_SLOT_TO_DP_SLOT[slot_id]    # SP 槽号 → DP 槽号
            tag = SLOT_TAG.get(slot_id, "-")
            if tag != "-":
                # 玩家习惯叫 SPH/SPA/DPH/DPA，只写一个字母看不出是哪一侧（G10）
                tag = ("DP" if c.get("dp") else "SP") + tag
            self._set(i, 3, tag, 99 if slot_id is None else slot_id)
            self._set(i, 4, c.get("author_level") or "-", c.get("author_level") or -1)
            self._set(i, 5, c.get("suggest_level") or "-", c.get("suggest_level") or -1)
            self._set(i, 6, c.get("notes") or "-", c.get("notes") or 0)
            secs = c.get("seconds")
            self._set(i, 7, f"{int(secs // 60)}:{int(secs % 60):02d}" if secs else "-",
                      secs or 0)
            self._set(i, 8, f"{c['nps']:.2f}" if c.get("nps") else "-", c.get("nps") or 0)
            self._set(i, 9, f"{c['peak_nps']:.2f}" if c.get("peak_nps") else "-",
                      c.get("peak_nps") or 0)
            sc = c.get("score") or {}
            self._set(i, 10, sc.get("text") or "-", sc.get("rate") or -1)
            if c.get("five_key"):                     # 5K 整行灰底，一眼区分
                from PySide6.QtGui import QBrush
                for col in range(self.table.columnCount()):
                    cell = self.table.item(i, col)
                    if cell:
                        cell.setBackground(QBrush(QColor("#ececec")))
                        cell.setForeground(QBrush(QColor("#8a8a8a")))
        self.table.setSortingEnabled(True)
        self.table.blockSignals(False)
        self.invalidate_row_cache()
        self.apply_filter()

        self.edTitle.setText(d.get("title", ""))
        self._title_changed()
        self.edGenre.setText(d.get("genre", ""))
        self.edArtist.setText(d.get("artist", ""))
        parts = []
        if n_warn:
            parts.append(f"{n_warn} 个有警告")
        if n_rej:
            parts.append(f"{n_rej} 个被拒收")
        note_txt = "，".join(parts)
        self.lblScan.setText(f"{pathlib.Path(d['folder']).name}：{len(charts)} 个谱面"
                             f"（5K {sum(1 for c in charts if c.get('five_key'))} 个"
                             + (f"；{note_txt}" if note_txt else "") + "）")
        self.frames = []
        self.frames_view = []
        self.frame_idx = -1
        self.refresh_poor_state()
        self.update_frame_buttons()
        self.refill_subtitle()
        self.update_thumb()
        pend = self._pending_queue_item
        if pend and pathlib.Path(str(pend.get("folder", ""))) == pathlib.Path(str(d.get("folder", ""))):
            self._apply_pending_queue_item()
        else:
            self.set_status(f"已读取 {len(charts)} 个谱面"
                            + (f"（{note_txt}）" if note_txt else "")
                            + "，请勾选要导入的", "ok")

    def rebuild_slots(self):
        """清空所有分P的槽位，回到只有 P1"""
        self.parts = [{sid: "" for sid in self.slotWidgets}]
        self.part_index = 0
        for sid, w in self.slotWidgets.items():
            w.set_file("")
        self.refresh_part_bar()

    def refresh_part_bar(self):
        """按 parts 数量重建 P1 / P2 … 按钮"""
        while self.partBtnLayout.count():
            item = self.partBtnLayout.takeAt(0)
            w = item.widget()
            if w:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        for i in range(len(self.parts)):
            b = PartButton(f"P{i + 1}", i)
            b.setFixedWidth(34)
            b.setCheckable(True)
            b.setChecked(i == self.part_index)
            b.setToolTip(f"左键切到 P{i + 1}；鼠标中键删除 P{i + 1}"
                         if len(self.parts) > 1 else f"当前只有 P{i + 1}")
            b.clicked.connect(lambda _=False, n=i: self.switch_part(n))
            b.middle_clicked.connect(self.remove_part)
            self.partBtnLayout.addWidget(b)
        self.btnAddPart.setVisible(True)
        more = len(self.parts) > 1
        self.lblPartHint.setVisible(not more)
        self.lblPartMore.setVisible(more)

    def switch_part(self, index: int):
        if not (0 <= index < len(self.parts)) or index == self.part_index:
            return
        self.part_index = index
        for sid, w in self.slotWidgets.items():
            w.set_file(self.slots.get(sid, ""))
        self.refresh_part_bar()
        self.refresh_poor_state()

    def add_part(self):
        self.parts.append({sid: "" for sid in self.slotWidgets})
        self.part_index = len(self.parts) - 1
        for sid, w in self.slotWidgets.items():
            w.set_file("")
        self.refresh_part_bar()
        self.refresh_poor_state()      # 新分P 是空的：坏判层开关要按"还没选谱面"重算
        self.set_status(f"已添加 P{len(self.parts)}：可再放 5 个 SP + 5 个 DP", "info")

    def remove_part(self, index: int):
        """鼠标中键删除一份分P；只剩一份时不删（留空不影响转换）"""
        if len(self.parts) <= 1:
            self.set_status("只剩 P1，不能再删；用不到的槽留空就行，不影响转换", "info")
            return
        if not (0 <= index < len(self.parts)):
            return
        used = [v for v in self.parts[index].values() if v]
        if used:
            shown = "\n".join(f"· {u}" for u in used[:6])
            if len(used) > 6:
                shown += f"\n· …（共 {len(used)} 个）"
            if QMessageBox.question(
                    self, f"删除 P{index + 1}",
                    f"P{index + 1} 里已经放了 {len(used)} 个谱面：\n{shown}\n\n"
                    f"删除后这些槽位会清空（不会动磁盘上的文件）。确定删除？"
            ) != QMessageBox.Yes:
                return
        del self.parts[index]
        if self.part_index > index:
            self.part_index -= 1
        elif self.part_index == index:
            self.part_index = min(index, len(self.parts) - 1)
        for sid, w in self.slotWidgets.items():
            w.set_file(self.slots.get(sid, ""))
        self.refresh_part_bar()
        self.refresh_poor_state()
        self.set_status(f"已删除 P{index + 1}，现在共 {len(self.parts)} 份分P", "ok")

    def all_slot_files(self) -> list[str]:
        out = []
        for part in self.parts:
            out.extend(v for v in part.values() if v)
        return out

    def set_mode(self, mode: str):
        if mode == self.mode:
            self.btnSp.setChecked(mode == "SP")
            self.btnDp.setChecked(mode == "DP")
            return
        self.mode = mode
        self.btnSp.setChecked(mode == "SP")
        self.btnDp.setChecked(mode == "DP")
        bright = "#e6e6e6" if _is_dark() else "#222"
        dim = "#7a7a7a" if _is_dark() else "#999"
        for m, head in self.slotHeaders.items():
            on = (m == mode)
            head.setStyleSheet(
                f"color:{bright if on else dim};font-weight:bold;"
                f"font-size:{'13px' if on else '12px'}")
        self.apply_filter()
        self.refresh_poor_state()
        n = sum(1 for r in range(self.table.rowCount())
                if not self.table.isRowHidden(r))
        self.set_status(f"已切到 {mode}（显示 {n} 个谱面）", "ok")

    def chart_matches_mode(self, c: dict) -> bool:
        std = c.get("standard_sp") if self.mode == "SP" else c.get("standard_dp")
        return bool(std)

    def apply_filter(self):
        """隐藏非标准谱面：SP 只留 7键+1皿，DP 只留 14键+2皿"""
        hide = self.ckHide5k.isChecked()
        charts = {x["file"]: x for x in (self.scan or {}).get("charts", [])}
        for row in range(self.table.rowCount()):
            name = self.table.item(row, 1)
            if not name:
                continue
            c = charts.get(name.text(), {})
            ok = self.chart_matches_mode(c)
            self.table.setRowHidden(row, hide and not ok)

    def invalidate_row_cache(self):
        self._row_cache = None

    def find_row(self, filename: str) -> int:
        """按文件名找当前显示行（排序会改变行号，缓存按键表失效）

        缓存只在"填表/排序"之后重建一次，之后是 O(1) 查字典。
        """
        if not filename:
            return -1
        cache = getattr(self, "_row_cache", None)
        if cache is None:
            cache = {}
            for r in range(self.table.rowCount()):
                it = self.table.item(r, 1)
                if it:
                    cache.setdefault(it.text(), r)
            self._row_cache = cache
        return cache.get(filename, -1)

    def _set(self, row: int, col: int, text, sortval):
        it = NumItem()
        it.setData(Qt.DisplayRole, text)
        it.setData(Qt.UserRole, sortval)
        it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsDragEnabled)
        self.table.setItem(row, col, it)

    def on_item_changed(self, item: QTableWidgetItem):
        if item.column() == 0:
            self.refill_subtitle()

    def checked_files(self) -> list[str]:
        out = []
        for row in range(self.table.rowCount()):
            it = self.table.item(row, 0)
            if it and it.checkState() == Qt.Checked:
                name = self.table.item(row, 1)
                if name:
                    out.append(name.text())
        return out

    def on_slot_drop(self, slot_id: int, filename: str):
        if slot_id in self.slotWidgets:
            why = self._slot_reject_reason(slot_id)
            if why:
                self.set_status(f"✗ {why}，换到 N / H / A 槽", "err")
                return
        if slot_id not in self.slotWidgets:            # 右键菜单的「清空」传 -1
            for part in self.parts:
                for sid in list(part):
                    if part[sid] == filename:
                        part[sid] = ""
            for sid, w in self.slotWidgets.items():
                if w.file == filename:
                    w.set_file("")
            self.refill_subtitle()
            self.refresh_poor_state()
            return

        # 先校验（放在"挪槽"之前，否则被拒绝时原内容已经被清掉了）
        chart = next((x for x in (self.scan or {}).get("charts", [])
                      if x["file"] == filename), {})
        is_dp_slot = slot_id >= 6
        if chart and bool(chart.get("dp")) != is_dp_slot:
            self.set_status(
                f"✗ {filename} 是 {'DP' if chart.get('dp') else 'SP'} 谱面，"
                f"要放到 {'右' if chart.get('dp') else '左'}边那一列", "err")
            return

        # 这个槽里原来那张：被挤出来以后如果哪个槽都没占，就顺手取消勾选，
        # 否则它会以"没放槽"身份再入队一次、建议槽往往还是同一个（§9.40 的重复槽）
        prev = self.slots.get(slot_id, "")

        # 同一张谱面只能占一个槽（跨所有 P）：先把它从别处摘掉
        for part in self.parts:
            for sid in list(part):
                if part[sid] == filename and not (part is self.slots and sid == slot_id):
                    part[sid] = ""
        for sid, w in self.slotWidgets.items():
            if w.file == filename and sid != slot_id:
                w.set_file("")
        self.slots[slot_id] = filename
        self.slotWidgets[slot_id].set_file(filename)
        if prev and prev != filename and prev not in self.all_slot_files():
            prow = self.find_row(prev)
            if prow >= 0:
                pit = self.table.item(prow, 0)
                if pit and pit.checkState() == Qt.Checked:
                    self.table.blockSignals(True)
                    pit.setCheckState(Qt.Unchecked)
                    self.table.blockSignals(False)
                    self.info(f"· {prev} 已从 {SLOT_TAG[slot_id]} 槽移出，不再勾选"
                              "（要保留它就再勾一次，别放同一个槽）")
        if filename:
            row = self.find_row(filename)
            if row >= 0:
                it = self.table.item(row, 0)
                if it:
                    it.setCheckState(Qt.Checked)
            self.set_status(
                f"已把 {filename} 放到 {self.mode} {SLOT_TAG[slot_id]} 槽", "ok")
        else:
            self.set_status("已清空该槽", "ok")
        self.refill_subtitle()
        self.refresh_poor_state()
        self.update_frame_buttons()

    def on_slot_hover(self, slot_id: int, on: bool):
        name = self.slots.get(slot_id, "")
        if not name:
            return
        row = self.find_row(name)
        if row < 0:                     # 谱面不在当前表里（筛选/重读），别去清用户的选择
            return
        self.table.selectRow(row if on else -1)

    def on_table_hover(self, name: str):
        for w in self.slotWidgets.values():
            w.flash(bool(name) and w.file == name)

    def on_row_selected(self):
        rows = {i.row() for i in self.table.selectedItems()}
        for sid, w in self.slotWidgets.items():
            w.flash(bool(w.file) and self.find_row(w.file) in rows)
        if rows:
            self.update_thumb()

        self.refresh_poor_state()

    def collect_picks(self) -> list[dict]:
        """勾选的谱面 + 目标槽位（含属于哪个分P）"""
        picks: list[dict] = []
        conflicts: list[dict] = []
        by_slot: dict[tuple[int, int], dict] = {}
        owner = {}
        for pi, part in enumerate(self.parts):
            for sid, name in part.items():
                if name:
                    owner[name] = (pi, sid)
        for row in range(self.table.rowCount()):
            it = self.table.item(row, 0)
            if not (it and it.checkState() == Qt.Checked):
                continue
            name = self.table.item(row, 1).text()
            c = next((x for x in (self.scan or {}).get("charts", [])
                      if x["file"] == name), {})
            if c.get("rejected"):
                continue        # 解析阶段整首拒收的谱面转不了，别静默混进队列
            placed = name in owner
            if placed:                              # 已经放进某个 P 的槽里
                part, slot = owner[name]            # 槽位上看得见，隐藏也照收
            elif self.table.isRowHidden(row):
                continue                            # 筛选隐藏的行不静默混进队列
            else:                                   # 没放槽：按建议槽，算当前 P
                part = self.part_index
                slot = next((v for v in (c.get("auto_slot"), c.get("kind_slot"), 2)
                             if v is not None), 2)
                if c.get("dp") and int(slot) < 6:
                    # DP 谱面不能落 SP 槽：用和表格显示同一套映射
                    slot = SP_SLOT_TO_DP_SLOT.get(int(slot), int(slot) + 6)
            key = (int(part), int(slot))
            cur = by_slot.get(key)
            if cur is not None:
                # 同一份分P 的同一个槽只能放一张：以前两张都进去，convert 只留第一张、
                # 报告里给一行警告，界面上却显示「N 个谱面」（§9.40）。这里当场定下来。
                keep_new = placed and not cur["_placed"]
                loser = cur["file"] if keep_new else name
                winner = name if keep_new else cur["file"]
                conflicts.append({"file": loser, "kept": winner,
                                  "part": int(part), "slot": int(slot)})
                if keep_new:
                    by_slot[key] = {"file": name, "slot": int(slot),
                                    "part": int(part), "_placed": placed}
                continue
            by_slot[key] = {"file": name, "slot": int(slot),
                            "part": int(part), "_placed": placed}
        self._pick_conflicts = conflicts
        for p in by_slot.values():
            picks.append({"file": p["file"], "slot": p["slot"], "part": p["part"]})
        return picks

    def checked_hidden_files(self) -> list[str]:
        """勾选了、但被当前筛选（隐藏 5K / SP-DP 模式）藏起来的谱面

        它们不会入队（collect_picks 跳过），但得跟用户说一声，
        否则「勾了却没进队列」会被当成 bug。
        """
        placed = set(self.all_slot_files())     # 放了槽的隐藏行照样会入队，不算"跳过"
        out = []
        for row in range(self.table.rowCount()):
            it = self.table.item(row, 0)
            if not (it and it.checkState() == Qt.Checked) or not self.table.isRowHidden(row):
                continue
            cell = self.table.item(row, 1)
            if cell and cell.text() not in placed:
                out.append(cell.text())
        return out

    def checked_rejected_files(self) -> list[str]:
        """勾选了、但解析阶段被整首拒收的谱面（转不了，collect_picks 会跳过）

        不给出口的话，勾了却没进队列会被当成 bug —— 和"被筛选隐藏"同一类静默。
        """
        charts = {x.get("file"): x for x in (self.scan or {}).get("charts", [])}
        out = []
        for row in range(self.table.rowCount()):
            it = self.table.item(row, 0)
            if not (it and it.checkState() == Qt.Checked):
                continue
            cell = self.table.item(row, 1)
            name = cell.text() if cell else ""
            if (charts.get(name) or {}).get("rejected"):
                out.append(name)
        return out

    def refresh_poor_state(self):
        """按当前要导入的谱面决定坏判层开关能不能勾

        BMS 没有 miss 图 → 这首歌做不出坏判层，开关变灰并标注"无坏判层"。
        """
        charts = (self.scan or {}).get("charts") or []
        files = self.all_slot_files() if hasattr(self, "all_slot_files") else []
        if not files:                                  # 还没放槽 → 看勾选的行
            rows = {i.row() for i in self.table.selectedItems()}
            for r in rows:
                it = self.table.item(r, 1)
                if it:
                    files.append(it.text())
        picked = [c for c in charts if c.get("file") in files] if files else []
        if not picked:
            # 还没选谱面：整首都没有 miss 图就提前标灰，省得用户勾了才发现没用
            if charts and not any(c.get("has_poor_layer") for c in charts):
                self.ckPoor.setEnabled(False)
                self.ckPoor.setChecked(False)
                self.ckPoor.setText("无坏判层")
                self.ckPoor.setToolTip("这个 BMS 没有 miss 图，做不出坏判层")
            else:
                self.ckPoor.setEnabled(True)
                self.ckPoor.setText(self._poor_label)
                self.ckPoor.setToolTip("")
            return
        has = [c for c in picked if c.get("has_poor_layer")]
        if has:
            self.ckPoor.setEnabled(True)
            self.ckPoor.setText(self._poor_label)
            missing = [c["file"] for c in picked if not c.get("has_poor_layer")]
            self.ckPoor.setToolTip(
                "这些谱面有 miss 图，可以生成坏判层" if not missing
                else "部分谱面没有 miss 图：\n" + "\n".join(missing[:6]))
        else:
            self.ckPoor.setEnabled(False)
            self.ckPoor.setChecked(False)
            self.ckPoor.setText("无坏判层")
            self.ckPoor.setToolTip("这个 BMS 没有 miss 图，做不出坏判层")

    def _title_changed(self, *_a):
        """曲名改动 → 检查有没有 IIDX 字体缺的字"""
        if not hasattr(self, "lblTitleWarn"):
            return
        from core import romanize
        text = self.edTitle.text().strip()
        sub = self.edSubtitle.toPlainText().strip() if hasattr(self, "edSubtitle") else ""
        bad_sub = romanize.unrenderable(sub) if sub else []
        if not text:
            # 曲名还没填也要报副标题：副标题是用户自己敲的，同样会进游戏
            if bad_sub:
                self.lblTitleWarn.setText(
                    f"⚠ 副标题里有 {len(bad_sub)} 个 IIDX 字体没有的字"
                    f"（例：{''.join(bad_sub[:4])}），游戏里会显示成空白")
                self.lblTitleWarn.setVisible(True)
            else:
                self.lblTitleWarn.setVisible(False)
            self.btnRomanize.setVisible(False)
            return
        sug, reason = romanize.suggest_title(text)
        if not reason and bad_sub:
            reason = (f"副标题里有 {len(bad_sub)} 个 IIDX 字体没有的字"
                      f"（例：{''.join(bad_sub[:4])}），游戏里会显示成空白")
        if reason:
            self.lblTitleWarn.setText(f"⚠ {reason}" + ("；可点右边转写" if sug else "，建议改成英文"))
            self.lblTitleWarn.setVisible(True)
        else:
            self.lblTitleWarn.setText("")
            self.lblTitleWarn.setVisible(False)
        self.btnRomanize.setVisible(bool(sug))

    def apply_romanized_title(self):
        from core import romanize
        sug, _reason = romanize.suggest_title(self.edTitle.text().strip())
        if sug:
            self.edTitle.setText(sug)
            self.set_status(f"曲名已转写：{sug}", "ok")

    def refill_subtitle(self):
        if not self.scan or not self.ckSubAuto.isChecked():
            return
        files = self.checked_files()
        text = services.default_subtitle(self.scan["charts"], files)
        self.edSubtitle.setPlainText(text)
        n_lines = len(text.splitlines()) if text else 0
        warn = services.subtitle_warning(text) if text else ""
        if warn:
            self.lblSubHint.setStyleSheet("color:#a00")
            self.lblSubHint.setText(warn)
        else:
            self.lblSubHint.setStyleSheet("color:#888")
            self.lblSubHint.setText(f"{n_lines} 行 / {len(text)} 字符（上限 3 行、128 字符）")

    def selected_chart(self) -> dict | None:
        rows = {i.row() for i in self.table.selectedItems()}
        charts = (self.scan or {}).get("charts", [])
        for row in rows:
            it = self.table.item(row, 1)
            if not it:
                continue
            c = next((x for x in charts if x["file"] == it.text()), None)
            if c:
                return c
        return charts[0] if charts else None

    def on_thumb_click(self, clicks: int):
        """单击：没有图就抽；双击/按钮：抽一批新的候选（随机）"""
        if not self.scan:
            return
        if clicks < 2 and self.frames:
            return                                    # 已有候选，单击不重抽
        c = self.selected_chart()
        if c is None:
            return
        self.lblThumbHint.setText("正在抽帧…")
        QApplication.processEvents()
        try:
            batch = services.frame_candidates(self.scan["folder"], c, count=12)
        except Exception as e:                                 # noqa: BLE001
            self.info(f"抽帧失败：{e}")
            batch = []
        if not batch:
            self.lblThumbHint.setText("没有可用视频素材")
            return
        ver = (self.target or {}).get("db_version") or 34
        game = (self.target or {}).get("game_dir", "")
        for raw in batch:                              # 只在内存里留，不写盘
            if len(self.frames) >= self.MAX_FRAMES:
                break
            try:
                preview = services.frame_to_thumb(raw, ver, game)
            except Exception:                          # noqa: BLE001
                preview = None
            pix = QPixmap(preview) if preview else QPixmap()
            if pix.isNull():
                pix.loadFromData(raw, "PNG")
            if not pix.isNull():
                self.frames.append(raw)
                self.frames_view.append(pix)
        self.frame_idx = max(0, len(self.frames_view) - len(batch))
        self.show_frame()
        self.lblThumbHint.setText("‹ › 切换 / 点「抽帧」再抽一批")

    def step_frame(self, delta: int):
        if not self.frames_view:
            return
        self.frame_idx = (self.frame_idx + delta) % len(self.frames_view)
        self.show_frame()

    def show_frame(self):
        if not self.frames_view:
            self.show_thumb(None)
            self.update_frame_buttons()
            return
        self.frame_idx = max(0, min(self.frame_idx, len(self.frames_view) - 1))
        self.set_thumb_pixmap(self.frames_view[self.frame_idx])
        self.thumb.setStyleSheet("background:transparent;border:none")
        self.lblThumbHint.setText(f"第 {self.frame_idx + 1} / {len(self.frames_view)} 张"
                                  f"（本机最多存 {self.MAX_FRAMES} 张）")
        self.update_frame_buttons()

    def update_frame_buttons(self):
        has = bool(self.frames_view)
        self.btnPrev.setEnabled(has)
        self.btnNext.setEnabled(has)

    def chosen_thumb_file(self) -> str | None:
        """把当前选中的那帧写到临时文件，交给转换使用（不留在项目目录）"""
        if not self.frames or self.frame_idx < 0:
            return None
        import tempfile
        f = pathlib.Path(tempfile.gettempdir()) / "bms2iidx_thumb_choice.png"
        f.write_bytes(self.frames[self.frame_idx])     # 原始帧，交给转换流程做封面
        return str(f)

    @staticmethod
    def show_help_at(widget, text: str):
        """在控件下方立刻弹出说明（点击「?」用）"""
        from PySide6.QtWidgets import QToolTip
        QToolTip.hideText()                  # 先收掉悬停已经弹出的提示
        pos = widget.mapToGlobal(widget.rect().bottomLeft())
        QToolTip.showText(pos, text, widget, widget.rect(),
                          msecShowTime=6000)

    def set_thumb_pixmap(self, pix: QPixmap):
        """按原图尺寸 1:1 显示（228×130 或 278×186），整框完整不裁切"""
        if pix.isNull():
            return
        self.thumb.setFixedSize(pix.width(), pix.height())
        self.thumb.setPixmap(pix)               # 不缩放：边框一根线都不丢
        self.thumb.setStyleSheet("background:transparent;border:none")

    def show_thumb(self, path: str | None):
        if path and pathlib.Path(path).exists():
            self.set_thumb_pixmap(QPixmap(path))
        else:
            self.thumb.setPixmap(QPixmap())
            self.thumb.setText("无预览图")
            ver = (self.target or {}).get("db_version") or 34
            size = (278, 186) if ver <= 32 else (228, 130)
            self.thumb.setFixedSize(size[0], size[1])
            self.thumb.setStyleSheet(
                "background:transparent;color:#888;border:1px dashed #bbb;border-radius:4px")

    def update_thumb(self):
        if not self.scan:
            return
        c = None
        rows = {i.row() for i in self.table.selectedItems()}
        for row in rows:
            name = self.table.item(row, 1).text() if self.table.item(row, 1) else ""
            c = next((x for x in self.scan["charts"] if x["file"] == name), None)
            if c:
                break
        if not c:
            c = next((x for x in self.scan["charts"] if x.get("stagefile")), None)
        if not c:
            return
        ver = (self.target or {}).get("db_version") or 34
        game = (self.target or {}).get("game_dir", "")
        p = services.thumbnail_preview(self.scan["folder"], c.get("stagefile", ""),
                                       version=ver, game_dir=game)
        self.show_thumb(p if (p and pathlib.Path(p).exists()) else None)

    def update_hook_hint(self, d: dict):
        """原版模式：告诉用户怎么让 spice2x 加载 ifs_hook；能改配置就给按钮"""
        if not hasattr(self, "lblHook"):
            return
        if d.get("deploy_mode") != "vanilla" or d.get("ifs_hook_loaded"):
            self.lblHook.setText("")
            self.btnFixHook.setVisible(False)
            return
        try:
            st = services.spice2x_hook_state(
                services._contents_of(pathlib.Path(d["game_dir"])))
        except Exception as e:                                  # noqa: BLE001
            self.lblHook.setText(f"⚠ 读不到 spice2x 配置：{e}")
            self.btnFixHook.setVisible(False)
            return
        contents0 = services._contents_of(pathlib.Path(d["game_dir"]))
        if not services.hook_installed(contents0):
            self.lblHook.setText(
                "当前是原版模式，且游戏里还没有 ifs_hook.dll —— "
                "没有它我们写的内容游戏读不到。\n"
                "点右边按钮，从本程序内置的 v4.1 复制一份到 contents\\modules。")
            self.btnFixHook.setText("安装 ifs_hook.dll")
            self.btnFixHook.setVisible(True)
            return

        if st.get("has_ifs_hook") and st.get("ifs_hook_first"):
            self.lblHook.setText(
                f"spice2x 配置里已有 ifs_hook.dll（{st.get('path')}），"
                "但这次启动没加载——请重开游戏再看")
            self.btnFixHook.setVisible(False)
            return
        args = (d.get("env") or {}).get("launch_args") or []
        cli_user = any(a.startswith("-k ") for a in args)
        if st.get("exists") and cli_user:
            # 命令行/快捷方式传参的用户：改配置对他无效，只给说明
            self.lblHook.setText(
                "当前是原版模式，你是用命令行/快捷方式带参数启动的。\n"
                "请在启动参数里把 ifs_hook.dll 放到最前，例如：\n"
                "    -k ifs_hook.dll omnifix.dll\n"
                "（启动参数我们已经能从日志读到，改完重开游戏即可）")
            self.btnFixHook.setVisible(False)
        elif st.get("exists"):
            self.lblHook.setText(
                "当前是原版模式：需要让 spice2x 加载 ifs_hook.dll，"
                "否则我们写进 data_mods\bms2iidx 的内容游戏读不到。")
            self.btnFixHook.setText("写入 spice2x 配置")
            self.btnFixHook.setVisible(True)
        else:
            self.lblHook.setText(
                "当前是原版模式，且找不到 spice2x 配置文件。\n"
                "请在启动参数里加： -k ifs_hook.dll （放在最前）\n"
                "例： spice64.exe -k ifs_hook.dll -url http://…")

    def fix_hook(self):
        """把 ifs_hook.dll 写到配置里 IIDX 段的 k 最前面（先备份）"""
        if not self.target:
            return
        contents = services._contents_of(pathlib.Path(self.target["game_dir"]))
        if not services.hook_installed(contents):
            res = services.install_ifshook(contents)
            if not res.get("ok"):
                QMessageBox.warning(self, "装不上", res.get("error", "未知错误"))
                return
            if res.get("unchanged"):
                self.info(f"ifs_hook.dll 已存在：{res['path']}")
            else:
                self.info(f"已安装 ifs_hook.dll v{res.get('version', '4.1')} → {res['path']}")
            self.set_status("已放入 contents\modules\ifs_hook.dll，下一步配加载方式", "ok")
            self.do_probe()
            return
        r = services.spice2x_ensure_hook(contents)
        if not r.get("ok"):
            QMessageBox.warning(self, "没改成", r.get("error", "未知错误"))
            return
        self.info(f"已写入 spice2x 配置：{r['after']}")
        self.info(f"已备份原配置：{r['backup']}")
        self.set_status("已把 ifs_hook.dll 放到启动 hook 第一位，重开游戏生效", "ok")
        self.do_probe()

    def _slot_reject_reason(self, sid: int, ver=None) -> str:
        """这个槽在本代存不了时返回原因，能存返回 ""。

        版本门槛只认 core.chart1.slot_allowed（B 从 26 代、L 从 27 代），
        以前这里统一写「>=27」，v26 的 B 谱面在拖槽时就被拦了。
        """
        if sid not in self.BL_SLOTS:
            return ""
        from core import chart1 as _ch
        if ver is None:
            ver = int((self.target or {}).get("db_version") or 0)
        return _ch.slot_allowed(int(ver or 0), sid)[1]

    def _slot_allowed(self, sid: int) -> bool:
        return not self._slot_reject_reason(sid)

    def _apply_slot_rules(self, ver) -> None:
        ver = int(ver or 0)
        for sid in self.BL_SLOTS:
            w = self.slotWidgets.get(sid)
            if not w:
                continue
            why = self._slot_reject_reason(sid, ver)
            if why:
                self.slots[sid] = ""
                w.set_file("")
                w.set_locked(why)
            else:
                w.set_locked("")

    def do_probe(self):
        gd = self.edGame.text().strip()
        if not gd:
            return
        self.set_status("正在检测游戏目录…", "busy")
        self.run_bg(services.probe_target, self.on_probed, gd)

    def on_probed(self, d: dict):
        self.target = d
        if hasattr(self, "_queue_follow_target"):
            self._queue_follow_target()
        self._apply_slot_rules(d.get("db_version"))
        root = pathlib.Path(d["game_dir"])
        if root.name.lower() == "contents":
            root = root.parent
        self.settings.setValue("game_dir", str(root))

        env = d.get("env") or {}
        ids = d.get("ids") or {}
        size = d.get("db_size") or 0
        hooks = env.get("hooks") or []
        lines = [
            f"omnimix：{'✅ 已安装' if d.get('omnimix_installed') else '❌ 未安装'}",
            f"曲库：{pathlib.Path(d.get('db_path') or '').name}　{size / 1e6:.1f} MB　"
            f"版本 v{d.get('db_version')}　槽表 {d.get('db_slots')}　"
            f"曲目 {d.get('db_songs')}",
            f"部署到：data_mods/{d.get('deploy_mod_dir')}/"
            f"（{'omni' if d.get('deploy_mode') == 'omni' else '原版'} 模式）",
            f"曲库文件：{d.get('music_db_name')}",
            f"曲库位置：{d.get('db_rel') or '—'}",
            f"槽位：info/{d.get('db_slot')}（{'偶数代' if d.get('db_slot') == 0 else '奇数代'}）",
            f"运行环境：补丁 {env.get('omnifix') or '无'} ／ 文件层 "
            f"{env.get('layeredfs') or '无'} ／ 钩子 {', '.join(hooks) if hooks else '无'}",
        ]
        if env.get("mod_folders"):
            lines.append(f"挂载点：{', '.join(env['mod_folders'])}")
        if env.get("game_version"):
            lines.append(f"游戏版本：{env['game_version']}　缩略图目录："
                         f"{env.get('thumbnail_dir') or '—'}")
        if ids:
            lines.append(f"ID 号段：{ids.get('block_lo')}~{ids.get('block_hi')}　"
                         f"下一个可用：{ids.get('next_id')}　槽表 {ids.get('slot_total')}")
        for cand in (d.get("db_candidates") or []):
            lines.append(
                f"另有曲库：{cand.get('rel')}　v{cand.get('version')}　"
                f"{cand.get('avail')} 曲（未使用）")
        if not d.get("ifs_hook_loaded"):
            lines.append("⚠ 没检测到 ifs_hook（layeredfs）：写进去游戏不会读，"
                         "需要 spice2x 勾上 Inject DLL Hooks")
        if d.get("problems"):
            lines.append("⚠ " + "；".join(map(str, d["problems"])))
        for c in (d.get("env_conflicts") or []):
            lines.append("⚠ 推断不一致：" + str(c))
            self.info(f"⚠ 环境推断不一致：{c}")
        self.lblEnv.setText("\n".join(lines))
        self.set_status(f"检测完成：v{d.get('db_version')}　槽 {d.get('db_slots')}　"
                        f"曲目 {d.get('db_songs')}　下一个空号 {ids.get('next_id')}",
                        "ok")
        self.update_hook_hint(d)
        self.fill_id_usage(d["game_dir"])
        self.check_library(d["game_dir"])
        self.refresh_lib()
        self.refresh_queue_lib()          # 队列页右侧「曲库已有」跟着刷新
        self.refresh_backups()
        self.fill_deploy(d)

    def fill_deploy(self, d: dict):
        man = d.get("manifest") or {}
        songs = d.get("deployed") or []
        if not man:
            self.lblDeploy.setText("无（本工具还没往这个目录部署过）")
            return
        txt = [f"记录文件：{man.get('path')}",
               f"共 {man.get('count', len(songs))} 首　更新于 {man.get('updated_at', '—')}"]
        for s in songs[-12:]:
            bad = "" if s.get("ok", True) else f"　⚠ {', '.join(s.get('issues') or [])}"
            txt.append(f"　ID {s.get('id')}　{s.get('title', '')}{bad}")
        self.lblDeploy.setText("\n".join(txt))

    def fill_id_usage(self, game_dir: str):
        try:
            u = services.id_usage(game_dir)
        except Exception as e:                                 # noqa: BLE001
            self.lblUsage.setText(f"读取失败：{e}")
            return
        if not u.get("ok"):
            self.lblUsage.setText(u.get("error", "读取失败"))
            return
        self.lblUsage.setText(
            f"v{u['version']}　槽表 {u['slot_total']}　本代 {u['block_lo']}~{u['block_hi']}："
            f"已用 {u['block_used']} / 空闲 {u['block_free']}　"
            f"下一个空号 {u['next_free_id']}")

    def check_library(self, game_dir: str):
        try:
            st = services.library_status(game_dir)
        except Exception as e:                                 # noqa: BLE001
            self.lblLib.setVisible(True)
            self.lblLib.setText(f"库状态读取失败：{e}")
            return
        n = st.get("count", 0)
        if not n:
            self.lblLib.setVisible(False)
            self.btnReapply.setVisible(False)
            return
        miss = st.get("missing_in_db", [])
        can = st.get("writable", [])
        dead = st.get("no_files", [])
        bad = st.get("incompatible", [])
        note = st.get("note") or ""
        files = st.get("file_report") or {}
        LABEL = {"sound_dir": "音源目录", "chart": "谱面(.1)", "audio": "键音(.2dx)",
                 "movie": "影片(.mp4)", "thumbnail": "封面"}
        detail = [f"　{LABEL.get(k, k)} 缺 {len(v)}（{', '.join(map(str, v[:5]))}"
                  f"{'…' if len(v) > 5 else ''}）" for k, v in files.items()]
        if miss or bad:
            self.lblLib.setStyleSheet(
                "color:#a00;background:#fff0f0;border:1px solid #e0a0a0;padding:6px")
            lines = []
            if note:
                lines.append(f"⚠ {note}")
            if miss:
                lines.append(f"⚠ 本机库 {n} 首，当前曲库缺 {len(miss)}："
                             f"{', '.join(map(str, miss[:8]))}")
            if dead:
                lines.append(f"⚠ 其中 {len(dead)} 首只剩记录（谱面或键音文件已不在，"
                             f"写回也玩不了）：{', '.join(map(str, dead[:6]))}")
            if bad:
                lines.append(f"⚠ {len(bad)} 首属于其它代（不会写进当前曲库）："
                             f"{', '.join(map(str, bad[:6]))}")
            if detail:
                lines.append("实际核对到的缺失文件：")
                lines += detail
            self.lblLib.setText("\n".join(lines))
            if can:
                self.btnReapply.setText(f"把这 {len(can)} 首重新写回曲库")
            self.btnReapply.setVisible(bool(can))
            self.lblLib.setVisible(True)
            if miss and not self._warned_lib:
                self._warned_lib = True
                QMessageBox.warning(
                    self, "自制曲的曲库记录不见了",
                    f"本机库存着 {n} 首，当前曲库缺 {len(miss)} 首。\n\n"
                    f"缺的 ID：{', '.join(map(str, miss[:8]))}\n\n"
                    + ("文件核对：\n" + "\n".join(detail) if detail else "文件都还在。")
                    + ("\n\n点「重新写回曲库」可以只补记录，不动包里的其它歌。"
                       if can else
                       "\n\n这些歌的谱面/键音已经不在磁盘上了，写回也玩不了；"
                       "要恢复请重新转换一次。"))
        else:
            self.lblLib.setStyleSheet(
                "color:#2a6;background:#f2fff5;border:1px solid #a0e0b0;padding:4px")
            extra = ("；文件有缺：" + "、".join(f"{LABEL.get(k, k)} {len(v)}"
                                            for k, v in files.items())) if files else ""
            tail = f"（{note}）" if note else ""
            self.lblLib.setText(f"✅ 本机库 {n} 首都在当前曲库里{extra}{tail}")
            self.btnReapply.setVisible(False)
            self.lblLib.setVisible(True)

    def do_reapply(self):
        if not self.target:
            return
        self.set_status("正在把记录写回曲库…", "busy")
        self.run_bg(services.reapply_songs, self.on_reapplied, self.target["game_dir"])

    def _warn_merged_lost(self, r: dict):
        """提示 merged XML 里原有、这次重建后消失的曲名。

        merged 只按本机库重建（单一数据源）：本机库没有的歌，旧 XML 里的名字会被覆盖。
        这些多半是以前手工加进去的条目，程序无从恢复，但至少要让用户看见（§8-L20）。
        """
        lost = [x for x in (r.get("merged_lost") or []) if str(x).isdigit()]
        if not lost:
            return
        self.info(f"⚠ merged 里有 {len(lost)} 条曲目不在本机库，重建时被覆盖掉了："
                  + "、".join(str(x) for x in lost[:8])
                  + ("…" if len(lost) > 8 else ""))
        self.info("  这些多半是以前手工加进 merged 的条目；要保住它们，先把记录补进本机库再重应用。")

    def on_reapplied(self, r: dict):
        if r.get("note"):
            self.info(r["note"])
        else:
            self.info(f"重应用完成：写回 {r.get('count')} 首，"
                      f"槽位 {r.get('restored', {}).get('used')}")
        if r.get("skipped_version"):
            self.info(f"跳过跨代记录：{r['skipped_version']}")
        if r.get("skipped_slot"):
            # insert_many 不搬号（搬了记录就指不到 sound/<id>/），被占的槽要明确报出来
            items = r["skipped_slot"]
            self.info(f"⚠ {len(items)} 首没能写回（槽位被别的歌占着）：")
            for sid, why in items[:8]:
                self.info(f"  · {sid}：{why}")
        self._warn_merged_lost(r)
        self.set_status("曲库记录已补回", "ok")
        if self.target:
            self.do_probe()

    def _persist_thumb(self, src: str | None) -> str | None:
        """把选中的缩略图复制到 library/thumbs/，队列里存稳定路径"""
        if not src:
            return None
        p = pathlib.Path(src)
        if not p.exists():
            return None
        try:
            import hashlib
            dst_dir = services.LIB_ROOT / "thumbs"
            dst_dir.mkdir(parents=True, exist_ok=True)
            data = p.read_bytes()
            name = hashlib.sha256(data).hexdigest()[:16] + ".png"
            dst = dst_dir / name
            if not dst.exists():
                dst.write_bytes(data)
            return str(dst)
        except OSError:
            return src          # 失败就用原路径，别丢功能

    def font_index_value(self):
        """设置页里选的字体号；auto → None（由转换器按标题自动挑）"""
        try:
            v = str(self.settings.value("font_idx", "auto", str))
        except Exception:                                      # noqa: BLE001
            return None
        return int(v) if v.isdigit() else None

    def id_top_value(self):
        """设置页里配置的 ID 上限（留空 = None，由转换器按本代算）"""
        try:
            s = (self.settings.value("id_top", "", str) or "").strip()
        except Exception:                                      # noqa: BLE001
            return None
        return int(s) if s.isdigit() else None

    def _gather_picks(self):
        """收集勾选、提示被筛选隐藏的项、滤掉本代没有的槽位

        返回 (picks, note)；已经弹过提示、不该继续时返回 None。
        队列（add_to_queue）与一键「转换并部署这一首」共用这一段（docs/LOGIC.md L26）。
        """
        if not self.scan or not self.target:
            QMessageBox.information(self, "先检测目标目录", "请先选好游戏目录并点「检测」。")
            return None
        picks = self.collect_picks()
        skipped = self.checked_hidden_files()      # 被筛选隐藏、没能入队的勾选项
        bad = self.checked_rejected_files()        # 解析阶段即被拒收、转不了的勾选项
        conflicts = list(getattr(self, "_pick_conflicts", []) or [])
        note = "".join([
            f"；跳过 {len(skipped)} 个被筛选隐藏的勾选项" if skipped else "",
            f"；跳过 {len(bad)} 个被拒收的勾选项" if bad else "",
            f"；跳过 {len(conflicts)} 个抢同一槽的勾选项（想全要请加 P）" if conflicts else "",
        ])
        if skipped:
            self.info(f"· 这些勾选项被筛选隐藏，没有进队列或转换：{'、'.join(skipped[:8])}"
                      f"{' 等' if len(skipped) > 8 else ''}"
                      "（取消隐藏或切到对应模式即可）")
        if bad:
            self.info(f"· 这些勾选项解析阶段就被拒收了，转不了，已跳过：{'、'.join(bad[:8])}"
                      f"{' 等' if len(bad) > 8 else ''}（文件名 tooltip 里有原因）")
        if conflicts:
            for c0 in conflicts[:5]:
                self.info(f"· {c0['file']} 和 {c0['kept']} 抢同一个槽"
                          f"（P{c0['part'] + 1} {SLOT_TAG.get(c0['slot'], c0['slot'])}），"
                          f"只保留 {c0['kept']}")
            if len(conflicts) > 5:
                self.info(f"· ……另有 {len(conflicts) - 5} 个同样抢槽的勾选项，已跳过")
            self.info("· 同一侧只有 5 个难度槽（B / N / H / A / L）。多出来的谱面想一起转："
                      "点分 P 条的「＋」加一个 P，切到 P2 再把它们放进槽里。")
        kept, dropped = [], []
        for p in picks:
            why = self._slot_reject_reason(int(p.get("slot", 0)))
            if why:
                dropped.append(why)
            else:
                kept.append(p)
        if dropped:
            picks = kept
            reasons = list(dict.fromkeys(dropped))          # 去重保序
            QMessageBox.warning(
                self, "这个难度本代没有",
                "\n".join(f"· {why}" for why in reasons)
                + f"\n已去掉 {len(dropped)} 个这个难度的谱面，请改用 N / H / A 槽。")
            if not picks:
                return None
        if not picks:
            if skipped:
                QMessageBox.information(
                    self, "勾选的谱面被隐藏了",
                    f"勾选的 {len(skipped)} 个谱面全被当前筛选藏起来了"
                    "（「隐藏 5K」或 SP/DP 模式）。\n"
                    "取消隐藏或切到对应模式后再试。")
            elif bad:
                QMessageBox.information(
                    self, "勾选的谱面转不了",
                    f"勾选的 {len(bad)} 个谱面在解析阶段就被拒收了（类型列显示「拒收」）。\n"
                    "把鼠标停在文件名上看原因；9 键 PMS、#RANDOM 分支、#LNTYPE 2 目前不支持。")
            else:
                QMessageBox.information(self, "还没勾选谱面", "请在左边表格里勾选要导入的谱面。")
            return None
        return picks, note
