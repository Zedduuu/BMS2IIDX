"""曲库与资源页：已部署曲目树、回收站、备份与恢复。"""
from __future__ import annotations

import pathlib
from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor, QPixmap
from PySide6.QtWidgets import QAbstractItemView, QApplication, QDialog, QGroupBox, QHBoxLayout, QLabel, QListWidget, QMenu, QMessageBox, QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget

from gui import services
from gui.bmslib_view import BmsLibraryPage
from gui.consts import ROOT


class LibPageMixin:
    """见模块说明。方法体逐字搬自原 Main，行为未改。"""

    def build_bmslib_tab(self):
        """BMS 曲库浏览（索引在 library/bms_index.sqlite）"""
        self.pageBms = BmsLibraryPage(ROOT / "library" / "bms_index.sqlite", self.settings)
        self.pageBms.model.set_score_fn(self._score_text)
        try:
            self.pageBms.model.set_score_ready(services.player() is not None)
        except Exception:                                      # noqa: BLE001
            pass
        self.pageBms.scoreRootChanged.connect(
            lambda path: self.apply_score_root(path, src="bms"))
        self.pageBms.requestLoad.connect(self.open_folder_in_convert)
        self.tabs.insertTab(1, self.pageBms, "BMS 谱面库")

    def open_folder_in_convert(self, folder: str):
        """曲库页双击/按钮 → 回到转换页并读这个文件夹"""
        folder = str(folder)
        self.tabs.setCurrentIndex(0)
        self.edSource.setText(folder)
        self.do_scan()

    def build_lib_tab(self):
        page = QWidget()
        self.pageLib = page
        self.tabs.addTab(page, "IIDX 曲库与资源")
        lay = QVBoxLayout(page)

        self.lblUsage = QLabel("检测后显示")
        self.lblUsage.setWordWrap(True)
        lay.addWidget(self.lblUsage)
        legend = QLabel(
            "名词：<b>曲库</b> = 游戏里的选曲列表（music_omni.bin）；"
            "<b>文件</b> = 音源/谱面/影片/封面；"
            "<b>回收区</b> = 删掉的文件先放这里，可还原。"
            "　列表支持 Ctrl / Shift 多选，多选后右键可批量删除。")
        legend.setWordWrap(True)
        legend.setStyleSheet("color:#777")
        lay.addWidget(legend)

        self.splitLib = QSplitter(Qt.Horizontal)
        self.treeLib = QTreeWidget()
        self.treeLib.setHeaderLabels(["ID", "曲名", "文件状态", "占用"])
        self.treeLib.setColumnWidth(0, 100)
        self.treeLib.setColumnWidth(2, 210)
        self.treeLib.setColumnWidth(3, 90)
        hdr = self.treeLib.header()
        hdr.setSectionResizeMode(1, hdr.ResizeMode.Stretch)
        self.treeLib.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.treeLib.setContextMenuPolicy(Qt.CustomContextMenu)
        self.treeLib.customContextMenuRequested.connect(self.on_tree_menu)
        self.treeLib.itemSelectionChanged.connect(self._update_lib_detail)
        self.splitLib.addWidget(self.treeLib)

        # ---- 右侧详情：选中哪首就显示它的资源情况 ----
        self.boxLibDetail = QGroupBox("选中曲目")
        dv = QVBoxLayout(self.boxLibDetail)
        self.lblLibTitle = QLabel("（没有选中）")
        self.lblLibTitle.setStyleSheet("font-size:14px;font-weight:600")
        self.lblLibTitle.setWordWrap(True)
        dv.addWidget(self.lblLibTitle)
        self.lblLibMeta = QLabel("")
        self.lblLibMeta.setWordWrap(True)
        self.lblLibMeta.setTextInteractionFlags(Qt.TextSelectableByMouse)
        dv.addWidget(self.lblLibMeta)
        self.lblLibFiles = QLabel("")
        self.lblLibFiles.setWordWrap(True)
        self.lblLibFiles.setStyleSheet("color:#666")
        self.lblLibFiles.setTextInteractionFlags(Qt.TextSelectableByMouse)
        dv.addWidget(self.lblLibFiles)
        dv.addStretch(1)
        self._lib_detail_btns = QHBoxLayout()
        self.btnLibOpen = QPushButton("打开目录")
        self.btnLibOpen.clicked.connect(self._lib_open_selected)
        self.btnLibReapply = QPushButton("写回曲库")
        self.btnLibReapply.clicked.connect(self._lib_reapply_selected)
        self._lib_detail_btns.addWidget(self.btnLibOpen)
        self._lib_detail_btns.addWidget(self.btnLibReapply)
        self._lib_detail_btns.addStretch(1)
        dv.addLayout(self._lib_detail_btns)
        self.splitLib.addWidget(self.boxLibDetail)
        self.splitLib.setSizes([760, 360])
        self.boxLibDetail.setMinimumWidth(280)
        lay.addWidget(self.splitLib, 1)

        self.lblLib = QLabel("")
        self.lblLib.setWordWrap(True)
        self.lblLib.setVisible(False)
        lay.addWidget(self.lblLib)

        row = QHBoxLayout()
        b1 = QPushButton("刷新")
        b1.clicked.connect(self.refresh_lib)
        self.btnTrash = QPushButton("回收区…")
        self.btnTrash.clicked.connect(self.show_trash)
        row.addWidget(self.btnTrash)
        b2 = QPushButton("把本机库里缺的记录写回曲库")
        b2.clicked.connect(self.do_reapply)
        self.btnReapply = b2
        row.addWidget(b1)
        row.addWidget(b2)
        row.addStretch(1)
        lay.addLayout(row)

        self.boxDeploy = QGroupBox("部署记录")
        dv = QVBoxLayout(self.boxDeploy)
        self.lblDeploy = QLabel("（无）")
        self.lblDeploy.setWordWrap(True)
        dv.addWidget(self.lblDeploy)
        lay.addWidget(self.boxDeploy)

    def _current_lib_item(self):
        it = self.treeLib.currentItem()
        if it is None:
            return None, {}
        data = it.data(0, Qt.UserRole)
        if isinstance(data, tuple) and data[0] != "group":
            return data[0], data[1]
        return None, {}

    def _group_label(self, key: str) -> str:
        return {"ours": "本程序部署", "official": "KONAMI 本家", "omnimix": "omnimix 追加",
                "recoverable": "本机库还留着记录、曲库里已没有",
                "ignored": "已弃用（不再提示）", "others": "其它"}.get(key, key or "")

    def _update_lib_detail(self):
        if not hasattr(self, "lblLibMeta"):
            return
        sel = self._selected_lib_items()
        if len(sel) > 1:
            total = sum((x[1].get("size") or 0) for x in sel)
            groups = {}
            for g, _i in sel:
                groups[self._group_label(g)] = groups.get(self._group_label(g), 0) + 1
            self.lblLibTitle.setText(f"已选中 {len(sel)} 首")
            self.lblLibMeta.setText(
                f"合计占用 {total / 1e6:.1f} MB　·　"
                + "　".join(f"{k} {v}" for k, v in groups.items())
                + "\n右键可以批量移到回收区 / 彻底删除")
            self.lblLibFiles.setText("")
            self.btnLibOpen.setEnabled(False)
            self.btnLibReapply.setEnabled(False)
            self.btnLibReapply.setText("把记录写回曲库")
            return
        gkey, it = self._current_lib_item()
        if not it:
            self.lblLibTitle.setText("（没有选中）")
            self.lblLibMeta.setText("在左边点一首歌，这里会显示它的资源情况。")
            self.lblLibFiles.setText("")
            self.btnLibOpen.setEnabled(False)
            self.btnLibReapply.setEnabled(False)
            self.btnLibReapply.setText("把记录写回曲库")
            return
        self.lblLibTitle.setText(f"{it.get('id')}　{it.get('title', '')}")
        stat = self._file_status_text(it) if gkey in ("ours", "recoverable") else "—"
        size = it.get("size") or 0
        self.lblLibMeta.setText(
            f"来源：{self._group_label(gkey)}　状态：{stat}　占用：{size / 1e6:.1f} MB")
        hint = ""
        if gkey == "recoverable":
            hint = ("\n这一组的成因：omni 包更新或还原曲库备份时覆盖了 music_omni.bin，"
                    "本机库里的记录没动，所以还能补回去。"
                    "\n不想要了：右键「弃用记录，不再提示」，它就不再出现在提示里。")
        elif gkey == "ignored":
            hint = ("\n已弃用：只是不再提醒，记录文件还留着，随时能写回曲库。"
                    "\n右键「恢复提示」可以把它放回「曲库里已没有」那一组。")
        if hint:
            self.lblLibMeta.setText(self.lblLibMeta.text() + hint)
        f = it.get("files") or {}
        contents = services._contents_of(pathlib.Path(self.target["game_dir"])) if self.target else None

        def _rel(v):
            try:
                return pathlib.Path(v).relative_to(contents).as_posix()
            except (ValueError, TypeError, AttributeError):
                return str(v)

        rows, tips = [], []
        for k, name in (("sound", "音源目录"), ("chart", "谱面"), ("audio", "键音"),
                        ("movie", "影片"), ("thumb", "封面"), ("ifs", "图层包")):
            v = f.get(k)
            rows.append(f"{name}：{_rel(v) if v else '（缺）'}")
            if v:
                tips.append(f"{name}：{v}")
        self.lblLibFiles.setText("\n".join(rows))
        self.lblLibFiles.setToolTip("\n".join(tips))       # 完整路径放悬浮里
        self.btnLibOpen.setEnabled(bool(f.get("sound")))
        # 记录已在曲库里 → 不用写回；只有"本机库有记录但曲库里没有"才需要
        in_db = bool(it.get("in_db"))
        self.btnLibReapply.setEnabled(gkey in ("ours", "recoverable") and not in_db)
        self.btnLibReapply.setText("已在曲库里" if in_db else "把记录写回曲库")
        self.btnLibReapply.setToolTip(
            "omnigix/omnimix 包更新会覆盖 music_omni.bin，我们加的歌会从曲库里消失；\n"
            "音源/影片文件一般还在。这时点它能把这个歌的曲库记录补回去（不用重转）。"
            if not in_db else "这首歌的曲库记录已经在里面了，不用写回")

    def _lib_open_selected(self):
        _gkey, it = self._current_lib_item()
        p = (it.get("files") or {}).get("sound")
        if not p:
            self.set_status("这首歌没有音源目录", "warn")
            return
        import os
        try:
            os.startfile(str(p))                               # noqa: S606
        except OSError as e:
            self.set_status(f"打不开目录：{e}", "err")

    def _lib_reapply_selected(self):
        gkey, it = self._current_lib_item()
        if gkey not in ("ours", "recoverable") or not self.target:
            return
        self.run_bg(services.reapply_one, self.on_one_reapplied,
                    self.target["game_dir"], int(it["id"]))

    def _trash_restore_many(self, contents, names: list[str]) -> tuple[str, bool]:
        """逐个还原回收区条目（多选批量）。返回 (给用户看的文案, 是否全部成功)。

        trash_restore 一次只认一条；这里循环，并把「记录已经删了、要重新转换」
        与「跳过已存在」按条计数，别让多选时只看得到最后一首的结果。
        """
        done = 0
        files = 0
        skipped = 0
        need_convert = 0
        fails = []
        for name in names:
            res = services.trash_restore(contents, name)
            if not res.get("ok"):
                fails.append(f"{name}：{res.get('error') or '未知原因'}")
                continue
            done += 1
            files += len(res.get("restored") or [])
            skipped += len(res.get("skipped") or [])
            if res.get("record_removed"):
                need_convert += 1
        msg = f"已还原 {done} 条（{files} 个文件）"
        if skipped:
            msg += f"，跳过已存在 {skipped} 个"
        if need_convert:
            msg += f"\n其中 {need_convert} 条的曲库记录之前被删了，需要重新转换/写回"
        if fails:
            msg += f"\n\n{len(fails)} 条失败：\n" + "\n".join("· " + f for f in fails[:6])
            if len(fails) > 6:
                msg += f"\n…另有 {len(fails) - 6} 条"
        return msg, not fails

    def _trash_purge_many(self, contents, names: list[str]) -> tuple[str, bool]:
        """逐个彻底删除回收区条目（不可还原）。返回 (文案, 是否全部成功)。"""
        freed = 0
        fails = []
        for name in names:
            res = services.trash_purge(contents, name)
            if not res.get("ok"):
                fails.append(f"{name}：{res.get('error') or '未知原因'}")
            else:
                freed += res.get("freed") or 0
        msg = f"已释放 {freed / 1e6:.1f} MB"
        if fails:
            msg += f"；{len(fails)} 条失败：\n" + "\n".join("· " + f for f in fails[:6])
            if len(fails) > 6:
                msg += f"\n…另有 {len(fails) - 6} 条"
        return msg, not fails

    def show_trash(self):
        """回收区：列出被删到 contents 同级 bms2iidx_trash 的条目，可还原

        多选（Shift/Ctrl）时还原与彻底删除都按选中的全部处理；操作完原地刷新
        表格内容，不再 dlg.accept() + 重新 show_trash()（那样每删一条叠一层窗口）。
        """
        if not self.target:
            QMessageBox.information(self, "先检测游戏目录", "请先选好游戏目录并点「检测」。")
            return
        contents = services._contents_of(pathlib.Path(self.target["game_dir"]))
        items = services.trash_list(contents)
        dlg = QDialog(self)
        dlg.setWindowTitle(f"回收区（{services.trash_root(contents)}）")
        dlg.resize(760, 420)
        v = QVBoxLayout(dlg)
        v.addWidget(QLabel("删除在这里的歌曲资源可以还原回游戏目录；"
                           "记录已删的需要重新转换才能回到曲库。\n"
                           "可以按住 Shift/Ctrl 多选：还原、彻底删除都按选中的全部处理。"))
        tb = QTableWidget(len(items), 5, dlg)
        tb.setHorizontalHeaderLabels(["时间_ID_动作", "ID", "曲名", "文件数", "占用"])
        tb.verticalHeader().setVisible(False)
        tb.setEditTriggers(QAbstractItemView.NoEditTriggers)
        tb.setSelectionBehavior(QAbstractItemView.SelectRows)
        # 批量还原/删除靠多选，这里写明，免得以后被改成单选
        tb.setSelectionMode(QAbstractItemView.ExtendedSelection)

        def fill():
            tb.setRowCount(0)
            tb.setRowCount(len(items))
            for r, it in enumerate(items):
                vals = [it["name"], str(it.get("song_id") or ""), it.get("title") or "",
                        str(it.get("files") or 0), f"{it['size'] / 1e6:.1f} MB"]
                for c, val in enumerate(vals):
                    tb.setItem(r, c, QTableWidgetItem(val))

        fill()
        tb.horizontalHeader().setStretchLastSection(True)
        tb.setColumnWidth(0, 260)
        tb.setColumnWidth(2, 200)
        v.addWidget(tb, 1)

        btns = QHBoxLayout()
        b_restore = QPushButton("还原选中（放回游戏目录）")
        b_purge = QPushButton("彻底删除选中（不可还原）")
        b_purge.setProperty("role", "danger")
        b_open = QPushButton("打开该目录")
        b_close = QPushButton("关闭")
        picked_note = "先在回收区里选一条（可按住 Shift/Ctrl 多选）"

        def selected() -> list[dict]:
            rows = sorted({i.row() for i in tb.selectedIndexes()})
            return [items[r] for r in rows if 0 <= r < len(items)]

        def reload_items():
            items[:] = services.trash_list(contents)
            fill()

        def do_restore():
            picks = selected()
            if not picks:
                self.set_status(picked_note, "warn")
                return
            msg, all_ok = self._trash_restore_many(contents, [it["name"] for it in picks])
            if all_ok:
                QMessageBox.information(dlg, "还原完成", msg)
            else:
                QMessageBox.warning(dlg, "部分还原失败", msg)
            self.set_status(msg.splitlines()[0], "ok" if all_ok else "warn")
            reload_items()
            self.refresh_lib()
            self.do_probe()
            if not items:
                dlg.accept()          # 全还原完就没东西可看了

        def do_open():
            picks = selected()
            if not picks:
                self.set_status(picked_note, "warn")
                return
            import os
            opened = 0
            for it in picks:
                try:
                    os.startfile(it["dir"])                    # noqa: S606
                    opened += 1
                except OSError as e:
                    self.set_status(f"打不开 {it['name']}：{e}", "err")
                    return
            if opened > 1:
                self.info(f"已打开 {opened} 个回收目录")

        def do_purge():
            picks = selected()
            if not picks:
                self.set_status(picked_note, "warn")
                return
            total = sum(it.get("size") or 0 for it in picks)
            names = "\n".join("· " + it["name"] for it in picks[:5])
            if len(picks) > 5:
                names += f"\n…另有 {len(picks) - 5} 条"
            if QMessageBox.question(
                    dlg, "彻底删除",
                    f"永久删除回收区里的 {len(picks)} 条？\n\n{names}\n"
                    f"合计占用 {total / 1e6:.1f} MB\n\n"
                    "删除后**无法还原**（不进回收站，直接消失）。") != QMessageBox.Yes:
                return
            msg, all_ok = self._trash_purge_many(contents, [it["name"] for it in picks])
            if all_ok:
                QMessageBox.information(dlg, "已删除", msg)
            else:
                QMessageBox.warning(dlg, "部分删除失败", msg)
            self.set_status(msg.splitlines()[0], "ok" if all_ok else "warn")
            reload_items()

        b_restore.clicked.connect(do_restore)
        b_purge.clicked.connect(do_purge)
        b_open.clicked.connect(do_open)
        b_close.clicked.connect(dlg.reject)
        btns.addWidget(b_restore)
        btns.addWidget(b_purge)
        btns.addWidget(b_open)
        btns.addStretch(1)
        btns.addWidget(b_close)
        v.addLayout(btns)
        dlg.exec()

    def refresh_lib(self):
        if not self.target:
            return
        self.fill_id_usage(self.target["game_dir"])
        self.check_library(self.target["game_dir"])
        try:
            u = services.library_overview(self.target["game_dir"])
        except Exception as e:                                 # noqa: BLE001
            self.info(f"曲库读取失败：{e}")
            return
        if not u.get("ok"):
            # library_overview 失败只回 ok=False + error，别静默什么都不显示
            why = u.get("error") or "未知原因（游戏可能正占着曲库）"
            self.info(f"曲库读取失败：{why}")
            self.set_status(f"✗ 曲库读取失败：{why}", "err")
            return
        self.treeLib.clear()
        for g in u["groups"]:
            top = QTreeWidgetItem([g["label"], "", "", ""])
            top.setData(0, Qt.UserRole, ("group", g["key"]))
            f = top.font(0)
            f.setBold(True)
            top.setFont(0, f)
            if g["key"] == "recoverable" and g["items"]:
                top.setForeground(0, QBrush(QColor("#e03131")))
            elif g["key"] == "ignored" and g["items"]:
                top.setForeground(0, QBrush(QColor("#868e96")))
            for it in g["items"]:
                if g["key"] == "ignored":
                    stat = "已弃用"
                elif g["key"] in ("ours", "recoverable"):
                    stat = self._file_status_text(it)
                else:
                    stat = ""
                size = it.get("size") or 0
                size_txt = f"{size/1e6:.1f} MB" if size else ""
                child = QTreeWidgetItem([str(it["id"]), it.get("title", ""),
                                         stat, size_txt])
                child.setData(0, Qt.UserRole, (g["key"], it))
                if g["key"] == "ignored":
                    for _c in range(4):          # 整行灰掉，和「还能写回」区分开
                        child.setForeground(_c, QBrush(QColor("#868e96")))
                elif g["key"] == "recoverable":
                    child.setForeground(1, QBrush(QColor("#e03131")))
                elif g["key"] == "ours" and (it.get("missing")
                                            or not it.get("in_db")):
                    child.setForeground(2, QBrush(QColor("#e03131")))
                top.addChild(child)
            self.treeLib.addTopLevelItem(top)
            top.setFirstColumnSpanned(True)      # 必须在加入树之后
            top.setExpanded(not g.get("collapsed"))
        self._update_lib_detail()
        self.info("曲库清单已刷新")

    @staticmethod
    def _file_status_text(it: dict) -> str:
        if not it.get("in_db"):
            return "不在曲库"
        miss = it.get("missing") or []
        if not miss:
            return "齐全"
        names = {"chart": "谱面", "audio": "键音", "movie": "影片", "thumb": "封面"}
        return "缺 " + "、".join(names.get(m, m) for m in miss)

    def build_song_menu(self, sid: int, it: dict, gkey: str):
        """右键菜单：按「曲库记录 / 文件 / 两者」分组，名字写清后果

        术语：
          · 曲库 = 游戏里的选曲列表（music_omni.bin / music_data.bin）
          · 文件 = 音源/谱面/影片/封面（sound/、movie/、graphic/）
          · 回收区 = 文件先移走、可还原；彻底删除 = 不可还原
        """
        menu = QMenu(self)
        head = menu.addAction(f"{sid}　{it.get('title', '')[:30]}")
        head.setEnabled(False)
        acts = {}
        is_ours = gkey in ("ours", "recoverable")
        is_official = gkey in ("official", "omnimix")

        menu.addSection("曲库记录（游戏里的选曲列表）")
        if is_ours:
            acts["reapply"] = menu.addAction("把本机保存的记录写回曲库")
            acts["reapply"].setToolTip("omni 包更新覆盖曲库后，用它把这首歌补回去，不用重转")
        if is_official:
            a = menu.addAction("本家/omnimix 自带，不建议删记录")
            a.setEnabled(False)
        else:
            acts["trash_record"] = menu.addAction("从曲库移除（文件名/音源都保留）")
            acts["trash_record"].setToolTip("只是让它不在选曲列表里出现，文件不动")
        if gkey == "recoverable":
            acts["ignore_record"] = menu.addAction("弃用记录，不再提示")
            acts["ignore_record"].setToolTip(
                "只是不再提醒「这首歌可以写回」；记录文件与音源都留着，随时能恢复")
        if gkey == "ignored":
            acts["unignore_record"] = menu.addAction("恢复提示（放回可写回组）")
            acts["unignore_record"].setToolTip(
                "回到「本机库还留着记录、曲库里已没有」那一组")

        menu.addSection("文件（音源 / 谱面 / 影片 / 封面）")
        if is_official:
            a = menu.addAction("本家/omnimix 自带，删了这首歌就废了")
            a.setEnabled(False)
        else:
            acts["trash_files"] = menu.addAction("把文件移到回收区（可还原）")
            acts["trash_files"].setToolTip("移动到 contents 同级的 bms2iidx_trash，可在「回收区」还原")
            acts["delete_files"] = menu.addAction("彻底删除文件（不可还原）")
            acts["delete_files"].setToolTip("直接删除，不进回收区")

        if not is_official:
            menu.addSection("记录和文件一起处理")
            acts["trash_all"] = menu.addAction("从曲库移除 + 文件移到回收区")
            acts["trash_all"].setToolTip("最稳妥的「删掉这首歌」：都能还原")
            acts["delete_all"] = menu.addAction("从曲库移除 + 彻底删除文件")
            acts["delete_all"].setToolTip("彻底清掉，不可还原")

        menu.addSection("其它")
        acts["open_dir"] = menu.addAction("打开它的文件目录")
        acts["copy_id"] = menu.addAction("复制歌曲 ID")
        if gkey in ("recoverable", "others"):
            acts["peek"] = menu.addAction("看影片首帧（帮我认这是哪首歌）")
        return menu, acts

    def _selected_lib_items(self):
        """当前选中的所有歌曲：[(gkey, it)]，组节点会被忽略"""
        out = []
        for node in self.treeLib.selectedItems():
            data = node.data(0, Qt.UserRole)
            if isinstance(data, tuple) and data[0] != "group":
                out.append((data[0], data[1]))
        return out

    def _bulk_menu(self, sel):
        """多选时的右键菜单"""
        menu = QMenu(self)
        head = menu.addAction(f"已选中 {len(sel)} 首")
        head.setEnabled(False)
        deletable = [x for x in sel if x[0] not in ("official", "omnimix")]
        acts = {}
        if deletable:
            n = len(deletable)
            menu.addSection(f"只动曲库记录（{n} 首，文件保留）")
            acts["bulk_trash_record"] = menu.addAction(f"从曲库移除这 {n} 首（文件保留）")
            menu.addSection(f"只动文件（{n} 首，曲库记录保留）")
            acts["bulk_trash_files"] = menu.addAction(f"把这 {n} 首的文件移到回收区（可还原）")
            acts["bulk_purge_files"] = menu.addAction(f"彻底删除这 {n} 首的文件（不可还原）")
            menu.addSection(f"记录和文件一起（{n} 首）")
            acts["bulk_trash"] = menu.addAction(f"从曲库移除 + 文件移到回收区")
            acts["bulk_purge"] = menu.addAction(f"从曲库移除 + 彻底删除文件")
        ign_ids = [int(it["id"]) for g, it in sel if g == "recoverable"]
        unign_ids = [int(it["id"]) for g, it in sel if g == "ignored"]
        if ign_ids or unign_ids:
            menu.addSection("不再提示")
            if ign_ids:
                acts["bulk_ignore"] = menu.addAction(
                    f"弃用这 {len(ign_ids)} 首的记录，不再提示")
            if unign_ids:
                acts["bulk_unignore"] = menu.addAction(
                    f"恢复这 {len(unign_ids)} 首的提示")
        menu.addSection("其它")
        acts["bulk_copy"] = menu.addAction("复制这些 ID")
        extra = {"ignore": ign_ids, "unignore": unign_ids}
        return menu, acts, [int(it["id"]) for _g, it in deletable], extra

    def on_tree_menu(self, pos):
        sel = self._selected_lib_items()
        if len(sel) > 1:
            menu, acts, ids, extra = self._bulk_menu(sel)
            chosen = menu.exec(self.treeLib.viewport().mapToGlobal(pos))
            if chosen is None:
                return
            gd = self.target["game_dir"] if self.target else None
            if chosen is acts.get("bulk_ignore"):
                r = services.ignore_records(gd, extra["ignore"])
                self.set_status(f"已弃用 {len(r.get('ignored') or [])} 首，不再提示", "ok")
                self.refresh_lib()
                return
            if chosen is acts.get("bulk_unignore"):
                r = services.unignore_records(gd, extra["unignore"])
                self.set_status(f"已恢复 {len(r.get('restored') or [])} 首的提示", "ok")
                self.refresh_lib()
                return
            if chosen is acts.get("bulk_copy"):
                QApplication.clipboard().setText("、".join(str(i) for i in ids))
                self.set_status(f"已复制 {len(ids)} 个 ID", "ok")
                return
            plans = {
                "bulk_trash_record": ("从曲库移除（文件保留）", True, False, False,
                                      f"把 {len(ids)} 首从曲库摘掉？文件都还在。"),
                "bulk_trash_files": ("文件移到回收区（记录保留）", False, True, False,
                                     f"把 {len(ids)} 首的文件移到回收区？曲库记录保留，可还原。"),
                "bulk_purge_files": ("彻底删除文件（记录保留）", False, True, True,
                                     f"彻底删除 {len(ids)} 首的文件？不可还原，曲库记录保留。"),
                "bulk_trash": ("记录 + 文件移到回收区", True, True, False,
                               f"把 {len(ids)} 首移出曲库、文件移到回收区？可从「回收区」还原。"),
                "bulk_purge": ("彻底删除记录 + 文件", True, True, True,
                               f"彻底删除 {len(ids)} 首（记录 + 文件）？不可还原。"),
            }
            for key, (title, drop_rec, drop_files, permanent, ask) in plans.items():
                if chosen is not acts.get(key):
                    continue
                if QMessageBox.question(self, title, ask) != QMessageBox.Yes:
                    return
                fn = services.purge_songs if permanent else services.trash_songs
                self.run_bg(fn, self.on_bulk_done, gd, ids, drop_rec, drop_files)
                return
            return
        item = self.treeLib.itemAt(pos)
        if item is None:
            return
        data = item.data(0, Qt.UserRole)
        if not data:
            return
        kind, payload = data
        if kind == "group":
            return
        gkey, it = kind, payload
        sid = int(it["id"])
        menu, acts = self.build_song_menu(sid, it, gkey)
        chosen = menu.exec(self.treeLib.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        for key, act in acts.items():
            if chosen is act:
                self.on_song_action(key, sid, it, gkey)
                return

    def on_bulk_done(self, r: dict):
        n = r.get("done", 0)
        failed = r.get("failed") or []
        if failed:
            self.set_status(f"批量操作完成 {n} 首，失败 {len(failed)} 首", "warn")
            for sid, why in failed[:5]:
                self.info(f"  ✗ {sid}: {why}")
        else:
            self.set_status(f"✅ 批量操作完成：{n} 首", "ok")
        self.refresh_lib()
        self.do_probe()

    def on_song_action(self, action: str, sid: int, it: dict, gkey: str):
        gd = self.target["game_dir"]
        if action in ("ignore_record", "unignore_record"):
            fn = (services.ignore_records if action == "ignore_record"
                  else services.unignore_records)
            r = fn(gd, [sid])
            if action == "ignore_record" and not r.get("ok"):
                self.set_status(f"✗ 弃用失败：{sid} 的本机库记录读不出来", "err")
                return
            self.set_status("已弃用，不再提示" if action == "ignore_record"
                            else "已恢复提示", "ok")
            self.refresh_lib()
            return
        if action == "copy_id":
            QApplication.clipboard().setText(str(sid))
            self.set_status(f"已复制 ID {sid}", "ok")
            return
        if action == "open_dir":
            import os
            p = it.get("files", {}).get("sound") or ""
            if p and pathlib.Path(p).exists():
                os.startfile(p)                                # noqa: S606
            else:
                self.info(f"{sid} 没有音源目录")
            return
        if action == "reapply":
            self.run_bg(services.reapply_one, self.on_one_reapplied, gd, sid)
            return
        if action == "delete_all":
            if QMessageBox.question(
                    self, "移除并删除文件",
                    f"把 {sid} 从曲库摘掉，并删除它的音源/影片/封面？\n"
                    "此操作不可撤销（但可以用「备份与恢复」还原曲库）。") == QMessageBox.Yes:
                self.run_bg(services.remove_song, self.on_song_removed,
                            gd, sid, True, True)
            return
        if action in ("trash_record", "trash_files", "trash_all"):
            drop_rec = action in ("trash_record", "trash_all")
            drop_files = action in ("trash_files", "trash_all")
            what = ("歌单 + 资源" if (drop_rec and drop_files)
                    else ("只删歌单" if drop_rec else "只删资源"))
            if QMessageBox.question(
                    self, "删除到回收区",
                    f"即将删除：{what}\nID {sid}　{it.get('title', '')}\n\n"
                    "资源会移动到 contents 同级的 bms2iidx_trash，可随时还原。\n继续？"
            ) != QMessageBox.Yes:
                return
            self.set_status(f"删除中（{what}）：{sid}", "busy")
            self.run_bg(services.trash_song, self.on_trashed,
                        gd, sid, drop_rec, drop_files)
            return
        if action == "peek":
            self.run_bg(services.orphan_preview, self.on_orphan_preview, gd, sid)
            return
        if action == "delete_files":
            if QMessageBox.question(
                    self, "删除残留文件",
                    f"删除 {sid} 在游戏目录里的文件？\n"
                    "注意：如果这是游戏本体/omnimix 自带的资源，删了这首歌就废了。") \
                    == QMessageBox.Yes:
                self.run_bg(services.delete_song_files, self.on_files_deleted, gd, sid)

    def on_one_reapplied(self, r: dict):
        if r.get("ok"):
            note = "（原地覆盖已有记录）" if r.get("replaced") else ""
            self.set_status(f"已写回曲库：槽位 {r.get('used')}{note}", "ok")
        else:
            self.info("写回失败：" + str(r.get("error")))
        self._warn_merged_lost(r)
        self.refresh_lib()

    def on_trashed(self, r: dict):
        if not r.get("ok"):
            self.set_status(f"✗ 删除失败：{r.get('error')}", "err")
            return
        self.set_status(
            f"已移到回收区：{r.get('title') or ''}（{r.get('files')} 个资源"
            + ("，记录已删" if r.get("record_removed") else "")
            + f"）→ {pathlib.Path(r['trash']).name}", "ok")
        self._warn_merged_lost(r)
        self.refresh_lib()
        if self.target:
            self.do_probe()

    def on_song_removed(self, r: dict):
        removed = len(r.get("removed") or [])
        if not r.get("ok"):
            # remove_song 的 ok 来自 reapply.remove_song（记录不存在就是 False）：
            # 文件可能已经删掉了，但曲库记录没动，不能报「已移除」
            why = r.get("error") or "曲库里已经没有这条记录（也许之前删过）"
            self.info(f"移除失败：{why}")
            self.set_status(f"✗ 没删成：{why}" + (f"（文件删了 {removed} 项）" if removed else ""),
                           "warn")
        else:
            self.set_status(f"已从曲库移除（删除文件 {removed} 项）", "ok")
        self._warn_merged_lost(r)
        self.refresh_lib()

    def on_orphan_preview(self, r: dict):
        if not r.get("ok"):
            self.info(str(r.get("error")))
            return
        box = QMessageBox(self)
        box.setWindowTitle("影片首帧")
        box.setText(f"这是该曲 BGA 的一帧（{r['dir']}）")
        pix = QPixmap(r["path"])
        box.setIconPixmap(pix.scaled(360, 270, Qt.KeepAspectRatio,
                                     Qt.SmoothTransformation))
        box.exec()

    def on_files_deleted(self, r: dict):
        self.set_status(f"已删除 {len(r.get('removed') or [])} 项文件", "ok")
        self.refresh_lib()

    def build_backup_tab(self):
        page = QWidget()
        self.tabs.addTab(page, "备份与恢复")
        lay = QVBoxLayout(page)
        tip = QLabel("只备份/恢复<b>本程序会写的那几个数据文件</b>：曲库 music_omni.bin、"
                     "三个 XML（含 .merged 增量）、以及本体位置的 music_data.bin 等。\n"
                     "<b>歌曲资源（音源/影片/封面）不在备份范围内</b>，"
                     "它们由「IIDX 曲库与资源」页单独管理。")
        tip.setWordWrap(True)
        lay.addWidget(tip)
        self.splitBackup = QSplitter(Qt.Horizontal)
        self.tblBackup = QTableWidget(0, 6)
        self.tblBackup.setHorizontalHeaderLabels(
            ["时间", "类型", "文件数", "大小", "ID", "备注（可双击改）"])
        self.tblBackup.verticalHeader().setVisible(False)
        self.tblBackup.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tblBackup.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tblBackup.setSelectionMode(QAbstractItemView.SingleSelection)
        hb = self.tblBackup.horizontalHeader()
        hb.setStretchLastSection(False)
        for c, w in enumerate((150, 140, 74, 90, 170, 200)):
            self.tblBackup.setColumnWidth(c, w)
        self.tblBackup.itemSelectionChanged.connect(self._update_backup_detail)
        self.tblBackup.itemChanged.connect(self._on_backup_note_edited)
        self.splitBackup.addWidget(self.tblBackup)

        self.boxBackupDetail = QGroupBox("这个备份包含")
        bd = QVBoxLayout(self.boxBackupDetail)
        self.lblBackupDetail = QLabel("（在左边选一个备份）")
        self.lblBackupDetail.setWordWrap(True)
        self.lblBackupDetail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        bd.addWidget(self.lblBackupDetail)
        self.listBackupFiles = QListWidget()
        bd.addWidget(self.listBackupFiles, 1)
        self.splitBackup.addWidget(self.boxBackupDetail)
        self.splitBackup.setSizes([700, 420])
        lay.addWidget(self.splitBackup, 1)

        row = QHBoxLayout()
        for text, fn in (("立即备份", self.do_backup), ("刷新", self.refresh_backups),
                         ("恢复选中", self.do_restore), ("删除选中", self.do_delete_backup)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.lblBackup = QLabel("")
        self.lblBackup.setWordWrap(True)
        lay.addWidget(self.lblBackup)

    def refresh_backups(self):
        if not self.target:
            return
        try:
            items = services.backup_list(self.target["game_dir"])
        except Exception as e:                                 # noqa: BLE001
            self.lblBackup.setText(f"读取备份失败：{e}")
            return
        self._backup_items = {b["id"]: b for b in items}
        self.tblBackup.blockSignals(True)      # 填表时别触发"备注已改"
        self.tblBackup.setRowCount(len(items))
        for r, b in enumerate(items):
            files = b.get("files") or []
            size = sum(int(f.get("size") or 0) for f in files if isinstance(f, dict))
            vals = [str(b.get("created_at", "")).replace("T", " "),
                    b.get("label", ""), str(len(files)), f"{size / 1e6:.1f} MB", b["id"],
                    b.get("note", "")]
            for c, v in enumerate(vals):
                cell = QTableWidgetItem(v)
                if c == 4:
                    cell.setData(Qt.UserRole, b["id"])
                if c != 5:                      # 只有备注可编辑
                    cell.setFlags(cell.flags() & ~Qt.ItemIsEditable)
                self.tblBackup.setItem(r, c, cell)
        self.tblBackup.blockSignals(False)
        self.lblBackup.setText(f"共 {len(items)} 个备份" if items
                               else "还没有备份：点「立即备份」给当前曲库/XML 拍一份快照")
        if items:
            self.tblBackup.selectRow(0)
        else:
            self._update_backup_detail()

    def _update_backup_detail(self):
        if not hasattr(self, "listBackupFiles"):
            return
        row = self.tblBackup.currentRow() if hasattr(self, "tblBackup") else -1
        items = getattr(self, "_backup_items", {})
        bid = None
        if row >= 0:
            cell = self.tblBackup.item(row, 4)
            bid = cell.data(Qt.UserRole) if cell else None
        self.listBackupFiles.clear()
        b = items.get(bid) if bid else None
        if not b:
            self.lblBackupDetail.setText("（在左边选一个备份，这里会列出它包含的文件）")
            return
        files = b.get("files") or []
        self.lblBackupDetail.setText(
            f"{b['id']}　{b.get('label', '')}\n"
            f"{len(files)} 个文件，合计 "
            f"{sum(int(f.get('size') or 0) for f in files) / 1e6:.1f} MB")
        for f in files:
            self.listBackupFiles.addItem(str(f.get("rel") or f.get("path") or f))

    def _on_backup_note_edited(self, item):
        if item is None or item.column() != 5 or not self.target:
            return
        idcell = self.tblBackup.item(item.row(), 4)
        bid = idcell.data(Qt.UserRole) if idcell else None
        if not bid:
            return
        r = services.backup_set_note(self.target["game_dir"], bid, item.text())
        if r.get("ok"):
            self.set_status(f"已保存备注：{bid}", "ok")
        else:
            self.set_status(f"备注保存失败：{r.get('error', '')}", "err")

    def do_backup(self):
        if not self.target:
            self.lblBackup.setText("先选好游戏目录并检测")
            return
        self.run_bg(services.backup_create, self.on_backuped,
                    self.target["game_dir"], "手动备份")

    def on_backuped(self, m: dict):
        self.set_status(f"✅ 已备份 {len(m['files'])} 个文件 → {m['id']}", "ok")
        self.refresh_backups()

    def do_restore(self):
        row = self.tblBackup.currentRow()
        if row < 0 or not self.target:
            self.set_status("先在表格里选一个备份", "warn")
            return
        cell = self.tblBackup.item(row, 4)
        bid = cell.data(Qt.UserRole) if cell else None
        if not bid:
            return
        if QMessageBox.question(
                self, "确认恢复",
                f"把游戏文件恢复成备份 {bid}？\n\n"
                "· 曲库 / XML / 部署记录会被覆盖回备份时\n"
                "· 备份之后新增的歌曲资源会被删除\n"
                "· 恢复前会自动再拍一份快照") != QMessageBox.Yes:
            return
        self.run_bg(services.backup_restore, self.on_restored,
                    self.target["game_dir"], bid)

    def on_restored(self, r: dict):
        restored = r.get("restored") or []
        removed = r.get("removed") or []
        bad = r.get("mismatched") or []
        if not bad:
            self.set_status(f"✅ 已恢复 {len(restored)} 个文件"
                            f"（删除 {len(removed)} 项资源）", "ok")
        else:
            # 备份文件自己坏了：恢复时按 sha256 跳过，不能拿它盖掉正在用的文件
            self.info(f"⚠ 有 {len(bad)} 个备份文件校验值不符，已跳过没恢复：")
            for rel in bad[:6]:
                self.info(f"  · {rel}")
            if len(bad) > 6:
                self.info(f"  …另有 {len(bad) - 6} 个")
            self.set_status(f"⚠ 已恢复 {len(restored)} 个文件，"
                            f"{len(bad)} 个备份文件损坏被跳过", "warn")
        self.refresh_backups()
        self.do_probe()

    def do_delete_backup(self):
        row = self.tblBackup.currentRow()
        if row < 0 or not self.target:
            self.set_status("先在表格里选一个备份", "warn")
            return
        cell = self.tblBackup.item(row, 4)
        bid = cell.data(Qt.UserRole) if cell else None
        if not bid:
            return
        if QMessageBox.question(self, "删除备份", f"删除备份 {bid}？") != QMessageBox.Yes:
            return
        # backup_delete 只回 bool：名字不合法（_check_id）或目录已经不在了都是 False
        if services.backup_delete(self.target["game_dir"], bid):
            self.set_status(f"已删除备份 {bid}", "ok")
        else:
            self.set_status(f"✗ 删除备份失败：{bid}（目录已不存在或名字不合法）", "err")
        self.refresh_backups()
