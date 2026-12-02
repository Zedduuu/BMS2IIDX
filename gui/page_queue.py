"""队列页：入队/命名/拆分、逐首转换、部署、队列持久化。"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import time
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QApplication, QCheckBox, QGroupBox, QHBoxLayout, QLabel, QMenu, QMessageBox, QProgressBar, QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget

from gui import services
from gui.consts import QUEUE_STATUSES, Q_CONVERTED, Q_DEPLOYED, Q_FAILED, Q_PENDING, Q_RUNNING, SLOT_TAG


class QueuePageMixin:
    """见模块说明。方法体逐字搬自原 Main，行为未改。"""

    def build_queue_tab(self):
        page = QWidget()
        self.pageQueue = page
        self.tabs.addTab(page, "队列")
        lay = QVBoxLayout(page)

        bar = QHBoxLayout()
        self.btnQStart = QPushButton("开始转换")
        self.btnQStart.clicked.connect(self.queue_start)
        self.btnQDeploy = QPushButton("部署到游戏")
        self.btnQDeploy.clicked.connect(self.queue_deploy)
        self.btnQRemove = QPushButton("移除选中")
        self.btnQRemove.clicked.connect(self.queue_remove)
        self.btnQClear = QPushButton("清空")
        self.btnQClear.clicked.connect(self.queue_clear)
        self.btnQCancel = QPushButton("取消")
        self.btnQCancel.setEnabled(False)
        self.btnQCancel.clicked.connect(self.queue_cancel)
        self.btnQDeployOne = QPushButton("部署选中")
        self.btnQDeployOne.clicked.connect(self.queue_deploy_selected)
        bar.addWidget(self.btnQStart)
        bar.addWidget(self.btnQCancel)
        bar.addWidget(self.btnQDeploy)
        bar.addWidget(self.btnQDeployOne)
        bar.addWidget(self.btnQRemove)
        bar.addWidget(self.btnQClear)
        self.lblQState = QLabel("队列为空")
        self.lblQState.setStyleSheet("color:#8a8a8a")
        bar.addSpacing(10)
        bar.addWidget(self.lblQState, 1)
        lay.addLayout(bar)

        split = QSplitter(Qt.Horizontal)
        lay.addWidget(split, 1)

        # 左：转换队列
        left = QGroupBox("转换队列")
        lv = QVBoxLayout(left)
        self.tblQueue = QTableWidget(0, 5)
        self.tblQueue.setHorizontalHeaderLabels(["状态", "曲名", "ID", "放入", "谱面"])
        self.tblQueue.verticalHeader().setVisible(False)
        self.tblQueue.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tblQueue.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tblQueue.setDragDropMode(QAbstractItemView.InternalMove)
        self.tblQueue.setDefaultDropAction(Qt.MoveAction)
        self.tblQueue.setDragEnabled(True)
        self.tblQueue.horizontalHeader().setStretchLastSection(True)
        self.tblQueue.setColumnWidth(0, 72)
        self.tblQueue.setColumnWidth(1, 220)
        self.tblQueue.setColumnWidth(2, 70)
        self.tblQueue.setColumnWidth(3, 110)
        lv.addWidget(self.tblQueue, 1)
        split.addWidget(left)

        # 右：曲库已有
        right = QGroupBox("曲库已有（游戏里现在有哪些歌，避免重复加）")
        rv = QVBoxLayout(right)
        filt = QHBoxLayout()
        self.ckShowOfficial = QCheckBox("显示 IIDX 本家")
        self.ckShowOmnimix = QCheckBox("显示 omnimix")
        self.ckShowLeftover = QCheckBox("显示残留文件")
        self.ckShowLeftover.setToolTip("目录里有文件、但曲库里没有对应记录的孤儿文件")
        for c, key in ((self.ckShowOfficial, "show_official"),
                       (self.ckShowOmnimix, "show_omnimix"),
                       (self.ckShowLeftover, "show_leftover")):
            c.setChecked(self.settings.value(key, False, bool))   # 默认不勾
            c.toggled.connect(self._on_queue_lib_filter)
            filt.addWidget(c)
        filt.addStretch(1)
        rv.addLayout(filt)
        self.tblQueueLib = QTableWidget(0, 3)
        self.tblQueueLib.setHorizontalHeaderLabels(["ID", "曲名", "来源"])
        self.tblQueueLib.verticalHeader().setVisible(False)
        self.tblQueueLib.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tblQueueLib.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tblQueueLib.horizontalHeader().setStretchLastSection(True)
        self.tblQueueLib.setColumnWidth(0, 70)
        self.tblQueueLib.setColumnWidth(1, 240)
        self.tblQueueLib.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tblQueueLib.customContextMenuRequested.connect(self.on_queuelib_menu)
        rv.addWidget(self.tblQueueLib, 1)
        split.addWidget(right)
        split.setSizes([640, 560])

        self.pbar = QProgressBar()
        self.pbar.setRange(0, 100)
        self.pbar.setValue(0)
        self.pbar.setFormat("%p%")
        self.pbar.setMaximumHeight(16)
        lay.addWidget(self.pbar)
        try:
            self.tblQueue.model().rowsMoved.connect(self._on_queue_rows_moved)
        except Exception:                                  # noqa: BLE001
            pass
        self.tblQueue.doubleClicked.connect(self.on_queue_double_click)
        lay.addWidget(QLabel(
            "提示：先把歌「添加到队列」，再点「开始转换」；产物集中在暂存区，"
            "确认无误后点「部署到游戏」。左栏可拖动行排序。"))
        self.refresh_queue_table()
        self.refresh_queue_lib()

    def _queue_key(self) -> str:
        """队列按安装分开存（32 代与 34 代的暂存区/曲库完全不同，混一份会互相打乱）"""
        gd = ""
        try:
            gd = (self.target or {}).get("game_dir") or ""
            if not gd:
                ed = getattr(self, "edGame", None)
                gd = ed.text().strip() if ed is not None else ""
        except (AttributeError, TypeError):
            gd = ""
        if not gd:
            return "default"
        try:
            return services._install_key(services._contents_of(pathlib.Path(gd)))
        except Exception:
            return "default"

    def _queue_path(self) -> pathlib.Path:
        return services.LIB_ROOT / "queue" / f"{self._queue_key()}.json"

    def _queue_save(self):
        """原子写：崩溃/断电不会留下半截 json（docs/LOGIC.md 4.7 的写法）"""
        path = self._queue_path()
        tmp = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            data = [{k: v for k, v in it.items() if k != "report"} for it in self.queue]
            tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            os.replace(tmp, path)
            self._queue_load_note = ""
        except OSError as e:
            if tmp is not None:
                try:
                    tmp.unlink()
                except OSError:
                    pass
            self.set_status(f"队列保存失败：{e}", "warn")

    def _queue_load(self):
        self._queue_load_note = ""
        self._queue_key_now = self._queue_key()
        path = self._queue_path()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.queue = []
            # 旧版只有一份全局 queue.json：第一次按安装分开时把它搬过来，
            # 旧文件改名留证（用户升级后不会觉得队列凭空空了）
            legacy = services.LIB_ROOT / "queue.json"
            if not legacy.exists():
                return
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(legacy.read_text(encoding="utf-8"), encoding="utf-8")
                legacy.replace(legacy.with_name("queue.json.migrated"))
                self._queue_load_note = "旧的全局队列已按安装分开存放"
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return
        except (OSError, ValueError) as e:
            self.queue = []
            self._queue_load_note = self._set_aside_queue(path, e)
            return
        if isinstance(raw, list):
            self.queue = raw
            # report 里才有 song_id；旧队列/异常退出后可能只剩状态，
            # 这种「已转换」既不能部署也不能重转 → 降级成待转换
            for it in self.queue:
                # 手改过的 json / 以后改名留下的状态：认不出来的一律当待转换
                _st = str(it.get("status") or Q_PENDING)
                it["status"] = _st if _st in QUEUE_STATUSES else Q_PENDING
                if it["status"] == Q_CONVERTED and not (it.get("report") or {}).get("song_id"):
                    it["status"] = Q_PENDING
                    it.pop("report", None)
        else:
            self.queue = []

    def _set_aside_queue(self, path: pathlib.Path, err: Exception) -> str:
        """队列文件读不出来时另存一份，别让下一次保存直接盖掉它。

        队列只是待办清单，丢了要重加；但坏文件里往往还有能手工救的曲名与
        谱面路径，所以改名留存而不是删除（与曲库索引的 _set_aside_index 同思路）。
        """
        bad = path.with_name(f"{path.name}.bad-{time.strftime('%Y%m%d_%H%M%S')}.json")
        try:
            path.replace(bad)
        except OSError:
            return f"队列文件读不出来（{err}），也没法另存，已从空队列开始"
        return f"队列文件损坏，旧文件已另存为 {bad.name}"

    def _queue_follow_target(self):
        """检测到的安装变了（32 ↔ 34）就换成那份安装的队列"""
        if not hasattr(self, "tblQueue"):
            return
        if self._queue_key() == getattr(self, "_queue_key_now", None):
            return
        # 还没选目标目录时加的条目落在 queue/default.json：这会儿知道是哪台安装了，
        # 把它们并进这台安装的队列——否则用户会觉得刚加的条目凭空消失。
        if getattr(self, "_queue_key_now", "") == "default" and self.queue:
            old_items = list(self.queue)
            self._queue_load()                  # 先按同一套规则读这台安装自己的那份
            other = list(self.queue)
            seen = {(it.get("folder"), it.get("title")) for it in old_items}
            for it in other:
                if (it.get("folder"), it.get("title")) not in seen:
                    old_items.append(it)
                    seen.add((it.get("folder"), it.get("title")))
            self.queue = old_items
            self._queue_save()
            try:
                (services.LIB_ROOT / "queue" / "default.json").unlink()
            except OSError:
                pass
            self._queue_load_note = f"还没选目标目录时加的 {len(old_items) - len(other)} 首已并入这台安装的队列"
            self.refresh_queue_table()
            self.refresh_queue_lib()
            return
        self._queue_load()
        self.refresh_queue_table()
        self.refresh_queue_lib()

    def _make_queue_item(self, folder: str, title: str, picks: list) -> dict:
        """按当前界面设置生成一条队列项（入队的三处都走这里，字段只写一遍）"""
        return {
            "key": f"q{len(self.queue) + 1}_{pathlib.Path(folder).name[:20]}",
            "folder": folder,
            "title": title,
            "artist": self.edArtist.text().strip(),
            "genre": self.edGenre.text().strip(),
            "song_id": None,
            "subtitle": self.edSubtitle.toPlainText().strip(),
            "origin": self.cbOrigin.currentText(),
            "picks": picks,
            "with_preview": self.ckPreview.isChecked(),
            "with_thumb": self.ckThumb.isChecked(),
            "with_bga": self.ckBga.isChecked(),
            "sub_auto": self.ckSubAuto.isChecked(),
            "bake_poor": self.ckPoor.isEnabled() and self.ckPoor.isChecked(),
            "thumb": self._persist_thumb(self.chosen_thumb_file()),
            "id_top": self.id_top_value(),
            "status": Q_PENDING,
        }

    def _push_items(self, folder: str, titled: list) -> str:
        """把 [(标题, picks)] 依次入队；撞名自动 P2/P3…，返回加入的说明串"""
        names = []
        for title, picks in titled:
            if any(it.get("folder") == folder and it.get("title") == title
                   for it in self.queue):
                title = self._next_part_title(folder, title)
            self.queue.append(self._make_queue_item(folder, title, picks))
            names.append(f"{title}（{len(picks)} 个谱面）")
        self._queue_save()
        self.refresh_queue_table()
        return "、".join(names)

    def _append_queue_parts(self, folder: str, base: str,
                            groups: dict[int, list]) -> str:
        """按用户在难度槽里分的 P 建队列：P1/P2… 各自成为独立的一首歌。"""
        titled = []
        for pi in sorted(groups):
            picks = [{k: v for k, v in pk.items() if k != "part"}
                     for pk in groups[pi]]
            titled.append((f"{base}P{pi + 1}", picks))
        return self._push_items(folder, titled)

    def _single_chart_title(self, base: str, pick: dict) -> str:
        """单谱面命名：默认「歌名 - 谱名」，开关关掉就用原歌名。

        第一次会弹一次说明（告诉用户默认行为和去哪关），之后不再打扰。
        """
        append = self.settings.value("append_chart_name", True, bool)
        if not self.settings.value("explain_single_name", False, bool):
            self.settings.setValue("explain_single_name", True)
            box = QMessageBox(self)
            box.setWindowTitle("单谱面的命名方式")
            box.setText("只有 1 个谱面时，曲名默认写成「歌名 - 谱名」，"
                        "在选曲界面更容易分辨。")
            box.setInformativeText(
                "本次：" + (f"「{base} - {pathlib.Path(str(pick.get('file', ''))).stem}」"
                           if append else f"「{base}」（设置里已关闭加谱名）")
                + "\n\n想改的话：「设置 → 转换 → 单谱面时在曲名后加谱名」，随时可关。")
            box.addButton("知道了", QMessageBox.AcceptRole)
            box.exec()
        if not append:
            return base
        stem = pathlib.Path(str(pick.get("file", ""))).stem
        return f"{base} - {stem}" if stem else base

    def _next_part_title(self, folder: str, base: str) -> str:
        """同一首歌要拆多条时，算出下一个 P2 / P3… 曲名"""
        import re as _re
        used = {str(it.get("title") or "") for it in self.queue
                if it.get("folder") == folder}
        stem = base
        m = _re.match(r"^(.*?)\s*P(\d+)$", base)
        start = 2
        if m:
            stem, start = m.group(1), int(m.group(2)) + 1
        for n in range(start, start + 50):
            cand = f"{stem}P{n}"
            if cand not in used:
                return cand
        return f"{stem}P{start + 50}"

    def on_queuelib_menu(self, pos):
        """队列页右侧「曲库已有」的右键菜单"""
        row = self.tblQueueLib.rowAt(pos.y())
        if row < 0:
            return
        idcell = self.tblQueueLib.item(row, 0)
        if not idcell:
            return
        sid = int(idcell.text())
        menu = QMenu(self)
        a1 = menu.addAction("在「IIDX 曲库与资源」里定位")
        a2 = menu.addAction("复制歌曲 ID")
        menu.addSeparator()
        a3 = menu.addAction("打开它的文件目录")
        chosen = menu.exec(self.tblQueueLib.viewport().mapToGlobal(pos))
        if chosen is a1:
            self.select_song_in_lib(sid)
        elif chosen is a2:
            QApplication.clipboard().setText(str(sid))
            self.set_status(f"已复制 ID {sid}", "ok")
        elif chosen is a3:
            try:
                items = services.library_overview(self.target["game_dir"]) if self.target else {}
                for g in items.get("groups", []):
                    for it in g.get("items", []):
                        if int(it.get("id", -1)) == sid:
                            p = (it.get("files") or {}).get("sound")
                            if p:
                                import os
                                os.startfile(str(p))               # noqa: S606
                                return
                self.set_status("这首歌没有音源目录", "warn")
            except Exception as e:                             # noqa: BLE001
                self.set_status(f"打开失败：{e}", "err")

    def select_song_in_lib(self, sid: int):
        """在「IIDX 曲库与资源」页选中指定 ID"""
        if not hasattr(self, "pageLib"):
            return
        self.tabs.setCurrentWidget(self.pageLib)
        self.refresh_lib()

        def walk(node):
            for i in range(node.childCount()):
                ch = node.child(i)
                data = ch.data(0, Qt.UserRole)
                if isinstance(data, tuple) and data[0] != "group" \
                        and int(data[1].get("id", -1)) == sid:
                    self.treeLib.setCurrentItem(ch)
                    self.treeLib.scrollToItem(ch)
                    return True
                if walk(ch):
                    return True
            return False

        for i in range(self.treeLib.topLevelItemCount()):
            top = self.treeLib.topLevelItem(i)
            top.setExpanded(True)
            if walk(top):
                return
        self.set_status(f"曲库里没找到 {sid}（可能已删）", "warn")

    def on_queue_double_click(self, index):
        """双击队列条目 → 回到转换页，把这首歌的设置全部回填，便于调整后重存"""
        if not index.isValid():
            return
        row = index.row()
        if not (0 <= row < len(self.queue)):
            return
        it = self.queue[row]
        self._editing_queue_index = row
        self.edSource.setText(it.get("folder", ""))
        self.tabs.setCurrentWidget(self.pageConvert)
        self.set_status(f"正在载入队列条目：{it.get('title')}…", "busy")
        self._pending_queue_item = it
        self.do_scan()

    def _place_pick_quiet(self, slot: int, filename: str) -> bool:
        """把谱面放进槽位，但不走 on_slot_drop（那里会挤走自动排好的谱面、取消别人的勾选）。

        双击队列条目回填时用：用户要看到的正是他当初存的排法，不能被自动编排改掉。
        """
        if not filename or slot not in self.slotWidgets:
            return False
        self.slots[slot] = filename
        self.slotWidgets[slot].set_file(filename)
        return True

    def _apply_pending_queue_item(self):
        """扫描完成后，把队列条目里的设置灌回界面"""
        it = self._pending_queue_item
        if not it:
            return
        if (self.scan or {}).get("folder") and pathlib.Path(str(it.get("folder", ""))) != pathlib.Path(str(self.scan.get("folder", ""))):
            return                      # 这次扫描不是它，等下一次
        self._pending_queue_item = None
        self.edTitle.setText(it.get("title", "") or "")
        self.edArtist.setText(it.get("artist", "") or "")
        self.edGenre.setText(it.get("genre", "") or "")
        self.edSongId.setText(str(it["song_id"]) if it.get("song_id") else "")
        self.ckSubAuto.setChecked(bool(it.get("sub_auto", True)))
        self.edSubtitle.setPlainText(it.get("subtitle", "") or "")
        i = self.cbOrigin.findText(it.get("origin", "") or "")
        if i >= 0:
            # 载入旧条目只是回填界面，不该改掉「记住的文件夹」（那会连带换掉下一首的号段）
            self.cbOrigin.blockSignals(True)
            self.cbOrigin.setCurrentIndex(i)
            self.cbOrigin.blockSignals(False)
        self.ckPreview.setChecked(bool(it.get("with_preview", True)))
        self.ckThumb.setChecked(bool(it.get("with_thumb", True)))
        self.ckBga.setChecked(bool(it.get("with_bga", True)))
        self.ckPoor.setChecked(bool(it.get("bake_poor", False)))
        n = 0
        for pick in it.get("picks") or []:
            fname = pick.get("file", "")
            slot = int(pick.get("slot", 0))
            row = self.find_row(fname)
            if row < 0:
                continue
            cell = self.table.item(row, 0)
            if cell:
                cell.setCheckState(Qt.Checked)
            self._place_pick_quiet(slot, fname)
            n += 1
        self._title_changed()
        self.set_status(f"已载入队列条目：{it.get('title')}（{n} 个谱面）；改完点「添加到队列」会更新这一条", "ok")

    def refresh_queue_table(self):
        if not hasattr(self, "tblQueue"):
            return
        self.tblQueue.setRowCount(len(self.queue))
        for r, it in enumerate(self.queue):
            slots = "·".join(SLOT_TAG.get(int(p["slot"]), str(p["slot"]))
                             for p in it.get("picks") or [])
            vals = [it.get("status", Q_PENDING), it.get("title", ""),
                    str(it.get("song_id") or it.get("report", {}).get("song_id") or "自动"),
                    it.get("origin", ""), slots or "—"]
            for c, v in enumerate(vals):
                self.tblQueue.setItem(r, c, QTableWidgetItem(str(v)))
        if hasattr(self, "lblQueueEmpty"):
            self.lblQueueEmpty.setVisible(not self.queue)
        ready = sum(1 for it in self.queue if it.get("status") == Q_CONVERTED)
        txt = (f"共 {len(self.queue)} 首，{Q_CONVERTED} {ready} 首"
               if self.queue else "队列为空")
        note = getattr(self, "_queue_load_note", "")
        self.lblQState.setText(f"{txt}　｜　{note}" if note else txt)

    def refresh_queue_lib(self):
        if not hasattr(self, "tblQueueLib") or not self.target:
            return
        try:
            ov = services.library_overview(self.target["game_dir"])
        except Exception as e:                                  # noqa: BLE001
            self.set_status(f"读取曲库失败：{e}", "warn")
            return
        show_official = getattr(self, "ckShowOfficial", None) and self.ckShowOfficial.isChecked()
        show_omnimix = getattr(self, "ckShowOmnimix", None) and self.ckShowOmnimix.isChecked()
        show_leftover = getattr(self, "ckShowLeftover", None) and self.ckShowLeftover.isChecked()
        rows = []
        for g in ov.get("groups") or []:
            key = g.get("key")
            if key == "official" and not show_official:
                continue
            if key == "omnimix" and not show_omnimix:
                continue
            if key in ("others", "recoverable") and not show_leftover:
                continue
            for it in g.get("items") or []:
                rows.append((it.get("id"), it.get("title", ""), g.get("label", "")))
        rows.sort(key=lambda r: (r[0] or 0))
        self.tblQueueLib.setRowCount(len(rows))
        for r, (sid, title, src) in enumerate(rows):
            for c, v in enumerate((str(sid), title, src)):
                self.tblQueueLib.setItem(r, c, QTableWidgetItem(str(v)))

    def _on_queue_lib_filter(self, *_a):
        self.settings.setValue("show_official", self.ckShowOfficial.isChecked())
        self.settings.setValue("show_omnimix", self.ckShowOmnimix.isChecked())
        self.settings.setValue("show_leftover", self.ckShowLeftover.isChecked())
        self.refresh_queue_lib()

    def queue_remove(self):
        if self._queue_running:
            self.set_status("队列正在跑：先等它结束（或点取消）再改队列", "warn")
            return
        rows = sorted({i.row() for i in self.tblQueue.selectedIndexes()}, reverse=True)
        for r in rows:
            if 0 <= r < len(self.queue):
                self.queue.pop(r)
        self._queue_save()
        self.refresh_queue_table()

    def queue_clear(self):
        if self._queue_running:
            self.set_status("队列正在跑：先等它结束（或点取消）再清空", "warn")
            return
        if self.queue and QMessageBox.question(
                self, "清空队列", f"确定清空 {len(self.queue)} 首？") != QMessageBox.Yes:
            return
        self.queue.clear()
        self._queue_save()
        self.refresh_queue_table()

    def add_to_queue(self):
        """把当前配置（歌曲文件夹 + 谱面→槽 + 曲目信息 + 选项）加进队列"""
        got = self._gather_picks()
        if not got:
            return
        picks, note = got
        folder = self.scan["folder"]
        edit_idx = self._editing_queue_index
        if edit_idx is not None and 0 <= edit_idx < len(self.queue):
            old = self.queue[edit_idx]
            if pathlib.Path(str(old.get("folder", ""))) != pathlib.Path(str(folder)):
                self._editing_queue_index = None
                QMessageBox.warning(
                    self, "文件夹不一致",
                    "正在编辑的队列条目来自另一个文件夹，已取消这次编辑。\n"
                    "请回到那个文件夹再改，或直接新加一条。")
                return
            old.update({
                "folder": folder,
                "title": self.edTitle.text().strip() or self.scan.get("name", ""),
                "artist": self.edArtist.text().strip(),
                "genre": self.edGenre.text().strip(),
                "song_id": (int(self.edSongId.text()) if self.edSongId.text().strip().isdigit()
                            else None),
                "subtitle": self.edSubtitle.toPlainText().strip(),
                "origin": self.cbOrigin.currentText(),
                "picks": picks,
                "with_preview": self.ckPreview.isChecked(),
                "with_bga": self.ckBga.isChecked(),
                "bake_poor": self.ckPoor.isEnabled() and self.ckPoor.isChecked(),
                "id_top": self.id_top_value(),
                "status": Q_PENDING,
            })
            self._editing_queue_index = None
            self._queue_save()
            self.refresh_queue_table()
            self.set_status(f"已更新队列里的「{old['title']}」{note}", "ok")
            self.tabs.setCurrentWidget(self.pageQueue)
            return
        base_title = self.edTitle.text().strip() or self.scan.get("name", "")

        # 只有 1 个谱面：默认把曲名写成「歌名 - 谱名」；
        # 开关在「设置 → 转换」，第一次会弹一次说明（只说明，不打断流程）
        if len(picks) == 1:
            base_title = self._single_chart_title(base_title, picks[0])

        # 用户自己在难度槽区按 P1/P2 摆好了 → 每个 P 就是一首
        groups: dict[int, list] = {}
        for pk in picks:
            groups.setdefault(int(pk.get("part", 0)), []).append(pk)
        if len(groups) > 1:
            added = self._append_queue_parts(folder, base_title, groups)
            self.set_status(f"已按分P加入 {len(groups)} 首：{added}{note}", "ok")
            self.tabs.setCurrentWidget(self.pageQueue)
            return

        # 一份 P：每侧最多 5 个槽（collect_picks 已按槽去重），直接一条入队
        title = base_title
        for it in self.queue:
            if it.get("folder") == folder and it.get("title") == title:
                QMessageBox.information(self, "已在队列里", f"「{title}」已经在队列里了。")
                return
        item = self._make_queue_item(folder, title, picks)   # 字段只写一遍（L36）
        item["song_id"] = (int(self.edSongId.text())
                           if self.edSongId.text().strip().isdigit() else None)
        self.queue.append(item)
        self._queue_save()
        self.refresh_queue_table()
        self.set_status(f"已加入队列：{item['title']}（{len(picks)} 个谱面，"
                     f"放入 {item['origin']}）{note}", "ok")
        self.tabs.setCurrentWidget(self.pageQueue)      # 自动切到队列页（按控件找，不按序号）

    def convert_and_deploy(self):
        """转换页的一键入口：这首转完立刻部署（docs/LOGIC.md L26）

        流程复用队列那一套：convert_song → merge_staging → deploy_queue（内含自动备份）。
        只做「一首」的情况；分了多份 P 时让人去队列页（每个 P 各自成歌），
        避免出现「只部署了一半」的半套状态。
        """
        if self._queue_running:
            self.set_status("队列正在跑，等它结束再一键部署", "warn")
            return
        got = self._gather_picks()
        if not got:
            return
        picks, note = got
        if len({int(p.get("part", 0)) for p in picks}) > 1:
            QMessageBox.information(
                self, "这个用队列更合适",
                "你把这些谱面分到了多个 P：一键部署一次只做一首。\n"
                "请用「添加到队列」——每个 P 会各自成为一首歌。")
            return
        folder = self.scan["folder"]
        db_path = str((self.target or {}).get("db_path") or "")
        game_dir = str((self.target or {}).get("game_dir") or "")
        if not db_path or not game_dir:
            QMessageBox.information(self, "先检测目标目录",
                                    "没读到曲库路径或游戏目录，请重新点「检测」。")
            return
        base = self.edTitle.text().strip() or self.scan.get("name", "")
        if len(picks) == 1:
            base = self._single_chart_title(base, picks[0])
        if QMessageBox.question(
                self, "转换并部署这一首",
                f"「{base}」转换完会直接写进游戏曲库：\n{game_dir}\n\n"
                "· 部署前会自动备份曲库与 merged XML\n"
                "· 想先攒几首再一起部署，请用「添加到队列」") != QMessageBox.Yes:
            return
        item = self._make_queue_item(folder, base, picks)
        item["song_id"] = (int(self.edSongId.text())
                           if self.edSongId.text().strip().isdigit() else None)
        self._direct_item = item
        self._direct_sid = None
        self._queue_running = True
        self.btnDirect.setEnabled(False)
        self.btnQueue.setEnabled(False)
        self.pbar.setRange(0, 0)                  # 忙碌态（百分比未知）
        self.set_status(f"转换中（转完自动部署）：{base}{note}", "busy")
        self.run_bg(services.convert_song, self._direct_convert_done,
                    folder, db_path, str(self._queue_item_staging()),
                    self._picks_of(item), self._opts_for_item(item),
                    on_error=self._direct_convert_failed)

    def _direct_convert_done(self, r: dict):
        it = self._direct_item or {}
        rep = (r or {}).get("report") or {}
        for w in rep.get("warnings", []):
            self.set_status("· " + w, "warn")
        if not rep.get("ok"):
            self._direct_finish(f"✗ {it.get('title')} 转换失败（没有部署）", "err")
            return
        sid = rep.get("song_id")
        self._direct_sid = int(sid) if str(sid or "").isdigit() else None
        if not self._direct_sid:
            self._direct_finish("✗ 转换报告里没有歌曲 ID，无法部署", "err")
            return
        self.set_status(f"✅ {it.get('title')} → ID {sid}，并进暂存区…", "ok")
        merged = self._merge_item_staging(it, sid)
        if merged != "merged":
            why = ("暂存区里没有曲库文件" if merged == "no_db"
                   else "资源没能并入暂存区")
            self._direct_finish(f"✗ {why}，已取消部署", "err")
            return
        self.set_status(f"部署中：{it.get('title')}（ID {sid}，会先自动备份）", "busy")
        game_dir = str((self.target or {}).get("game_dir") or "")
        if not game_dir:
            self._direct_finish("✗ 没读到游戏目录，无法部署", "err")
            return
        self.run_bg(services.deploy_queue, self._direct_deploy_done,
                    str(self.staging), game_dir, [self._direct_sid],
                    on_error=self._direct_deploy_failed)

    def _direct_deploy_done(self, r: dict):
        it = self._direct_item or {}
        failed = (r or {}).get("failed") or []
        if failed or not (r or {}).get("ok"):
            why = ""
            if failed:
                f0 = failed[0]
                why = str((f0.get("error") if isinstance(f0, dict) else f0) or "")
            for f in failed:                      # 同一条也进运行日志，方便贴出来
                self.info(f"✗ 部署 {f.get('id') if isinstance(f, dict) else ''} 失败：{why}")
            self._direct_finish(f"✗ 部署 {it.get('title')} 失败：{why or '见运行日志'}", "err")
            return
        self.info(f"· 已部署：{it.get('title')}（ID {self._direct_sid}）")
        self._direct_finish(f"✅ 已部署：{it.get('title')}（ID {self._direct_sid}）", "ok")

    def _direct_convert_failed(self, msg):
        self._direct_finish(f"✗ 转换失败（没有部署）：{msg}", "err")

    def _direct_deploy_failed(self, msg):
        self._direct_finish(f"✗ 部署失败：{msg}", "err")

    def _direct_finish(self, message: str, tone: str):
        """一键流程收尾：清子目录、放开按钮、刷新曲库状态（异常路径也必须走到）"""
        try:
            shutil.rmtree(self._queue_item_staging(), ignore_errors=True)
        except Exception:                                   # noqa: BLE001
            pass
        self._drop_thumb_file(self._direct_item)
        self._direct_item = None
        self._direct_sid = None
        self._queue_running = False
        self.btnDirect.setEnabled(True)
        self.btnQueue.setEnabled(True)
        self.pbar.setRange(0, 1)
        self.pbar.setValue(1)
        self.set_status(message, tone)
        try:
            self.refresh_queue_lib()
        except Exception:                                   # noqa: BLE001
            pass
        self.do_probe()

    def queue_start(self):
        if self._queue_running:
            return
        # 已转换/已部署的不再重转（否则每点一次「开始转换」都会把已部署的歌重做一遍）
        pending = [it for it in self.queue
                   if it.get("status") in (Q_PENDING, Q_RUNNING, Q_FAILED)]
        if not pending:
            QMessageBox.information(
                self, "没有待转换的",
                "队列里的歌都已经转换过或已部署了。\n"
                "要重转某一首：双击那一行改设置后再「添加到队列」，"
                "或先「移除选中」再重新入队。")
            return
        if not self.target:
            QMessageBox.information(self, "先检测目标目录", "请先选好游戏目录并点「检测」。")
            return
        self._queue_db = pathlib.Path(self.target["db_path"])
        self._queue_running = True
        self.btnQStart.setEnabled(False)
        self._queue_pending = pending
        self._queue_index = 0
        self._queue_cancel = False
        self.btnQCancel.setEnabled(True)
        self.pbar.setRange(0, max(1, len(pending)) * 100)
        self.pbar.setFormat("%p%")
        self.pbar.setValue(0)
        self.set_status(f"开始转换队列：{len(pending)} 首", "busy")
        self._queue_next()

    def _queue_item_staging(self) -> pathlib.Path:
        """队列里每首转到自己的子目录。

        convert_song 开头会 rmtree 暂存区；队列若共用同一个目录，第二首一转
        就把第一首的 sound/<id>/ 删掉，部署时只剩记录 → 游戏里能进列表、
        选进去却弹回列表（34998 就是这么发现的）。转完再并进常驻目录。
        """
        return pathlib.Path(self.staging) / "_item"

    def _picks_of(self, it: dict) -> list[dict]:
        """队列项 → convert_song 要的 picks（只留 file/slot，part 是界面分P 用的）"""
        return [{"file": p["file"], "slot": p["slot"]} for p in it.get("picks") or []]

    def _opts_for_item(self, it: dict):
        """队列项 → ConvertOptions（队列与一键转换共用，字段只写一遍）

        可选开关全在 ConvertOptions 里（docs/LOGIC.md L36）；run_bg 只多传一个位置参数。
        """
        return services.ConvertOptions(
            origin_folder=it.get("origin", "SUBSTREAM"),
            mod_dir=self.target.get("deploy_mod_dir", "omnimix"),
            music_db_name=self.target.get("music_db_name", "music_omni.bin"),
            font_index=self.font_index_value(),
            title=it.get("title", ""), artist=it.get("artist", ""),
            genre=it.get("genre", ""), song_id=it.get("song_id"),
            with_preview=it.get("with_preview", True),
            with_thumb=it.get("with_thumb", True),
            with_bga=it.get("with_bga", True),
            id_top=it.get("id_top"),
            subtitle=it.get("subtitle", ""),
            bake_poor=it.get("bake_poor", False),
            thumb_override=it.get("thumb"))

    def _queue_next(self):
        if self._queue_cancel or self._queue_index >= len(self._queue_pending):
            cancelled = bool(self._queue_cancel)
            left = 0
            if cancelled:
                left = len(self._queue_pending[self._queue_index:])
                for it in self._queue_pending[self._queue_index:]:
                    it["status"] = Q_PENDING
            self._queue_running = False
            self._queue_cancel = False
            self.btnQStart.setEnabled(True)
            self.btnQCancel.setEnabled(False)
            if cancelled:
                self.pbar.setValue(self.pbar.maximum())     # 取消也算这一轮结束
            self._queue_save()
            self.refresh_queue_table()
            self.refresh_queue_lib()
            if cancelled:
                self.set_status(f"已取消：还剩 {left} 首没转（都留在队列里）", "warn")
            else:
                self.set_status("队列转换结束", "ok")
            return
        it = self._queue_pending[self._queue_index]
        it["status"] = Q_RUNNING
        self.pbar.setValue(self._queue_index * 100)   # 进度条范围是 首数*100
        self.refresh_queue_table()
        self.set_status(f"转换中（{self._queue_index + 1}/{len(self._queue_pending)}）："
                     f"{it.get('title')}", "busy")
        self.run_bg(services.convert_song, self._queue_item_done,
                    it["folder"], str(self._queue_db), str(self._queue_item_staging()),
                    self._picks_of(it), self._opts_for_item(it),
                    on_error=self._queue_item_failed)

    def _queue_item_failed(self, msg):
        """队列里某一首抛异常 → 记失败并继续下一首（不能把队列卡死）"""
        if not getattr(self, "_queue_pending", None):
            return
        try:
            shutil.rmtree(self._queue_item_staging(), ignore_errors=True)
        except Exception:                                      # noqa: BLE001
            pass
        if not (0 <= self._queue_index < len(self._queue_pending)):
            return
        it = self._queue_pending[self._queue_index]
        it["status"] = Q_FAILED
        it["error"] = str(msg)[:400]
        self.info(f"✗ {it.get('title')} 转换失败：{msg}")
        self.set_status(f"✗ {it.get('title')} 转换失败（继续下一首）", "err")
        self._queue_index += 1
        self.pbar.setValue(self._queue_index * 100)
        self.refresh_queue_table()
        self._queue_next()

    def _drop_thumb_file(self, item):
        """转换完成后清掉临时抽帧文件（已经烘进暂存区了）"""
        try:
            thumb = (item or {}).get("thumb")
            if thumb:
                p = pathlib.Path(str(thumb))
                if p.exists() and p.name.startswith("bms2iidx_thumb"):
                    p.unlink()
        except Exception:                                      # noqa: BLE001
            pass

    def _merge_item_staging(self, it: dict, sid) -> str:
        """把单首产物从 staging/_item 并进常驻暂存区

        返回 "merged"（已并入并清掉子目录）/ "no_db"（子目录里没有曲库）/
        "failed"（并资源时出错，产物留在子目录里）。三种状态要分开，
        因为队列与一键对「产物留不留」的处理不同（docs/LOGIC.md L26）。

        累计库必须放在 staging 之外：下一首的 convert_song 会清空自己的子目录。
        """
        if not str(sid or "").strip().isdigit():
            self.set_status("✗ 转换报告里没有歌曲 ID，产物没法并进暂存区", "err")
            self.info("✗ 转换报告里没有歌曲 ID（song_id），已跳过并入暂存区")
            return "failed"
        mod = self.target.get("deploy_mod_dir", "omnimix")
        dbn = self.target.get("music_db_name", "music_omni.bin")
        item = self._queue_item_staging()
        staged = item / "data_mods" / mod / "info/0" / dbn
        if not staged.exists():
            return "no_db"
        base = self.staging.parent / "_queue_base.bin"
        shutil.copy2(staged, base)
        self._queue_db = base             # 下一首在它上面继续加
        # 累计库也放一份进常驻暂存区：部署时坏判层开关、兜底记录都从它取
        keep = pathlib.Path(self.staging) / "data_mods" / mod / "info/0" / dbn
        keep.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(base, keep)
        # 资源并进常驻暂存区（部署时按 ID 挑，不会串歌）
        try:
            moved = services.merge_staging(str(item), str(self.staging), int(sid))
        except Exception as e:                              # noqa: BLE001
            self.set_status(f"✗ {it.get('title')} 的资源没能并入暂存区，先别部署：{e}", "err")
            self.info(f"✗ 并入暂存区失败：{e}")
            return "failed"
        self.info(f"· {it.get('title')}：{len(moved)} 个资源文件已并入暂存区")
        shutil.rmtree(item, ignore_errors=True)
        return "merged"

    def _queue_item_done(self, r: dict):
        if not (0 <= self._queue_index < len(getattr(self, "_queue_pending", []))):
            return
        it = self._queue_pending[self._queue_index]
        rep = (r or {}).get("report") or {}
        it["status"] = Q_CONVERTED if rep.get("ok") else Q_FAILED
        it["report"] = rep
        sid = rep.get("song_id")
        for w in rep.get("warnings", []):
            self.set_status("· " + w, "warn")
        if rep.get("ok"):
            self.set_status(f"✅ {it.get('title')} → ID {sid}", "ok")
            # 没有暂存库时也把子目录清掉（以前就是这个行为）；并资源失败则留着排查
            if self._merge_item_staging(it, sid) == "no_db":
                shutil.rmtree(self._queue_item_staging(), ignore_errors=True)
            self._drop_thumb_file(it)
        else:
            self.set_status(f"✗ {it.get('title')} 转换失败", "err")
            # 失败留下的半成品别攒着（下一首开转会清，但最后一首失败就会留下）
            shutil.rmtree(self._queue_item_staging(), ignore_errors=True)
        self._queue_index += 1
        self.pbar.setValue(self._queue_index * 100)
        self.refresh_queue_table()
        self._queue_next()

    def queue_deploy(self):
        if self._queue_running:
            return
        done = [it for it in self.queue if it.get("status") == Q_CONVERTED]
        if not done:
            QMessageBox.information(self, "还没有转换好的", "先点「开始转换」。")
            return
        if not self.target:
            QMessageBox.information(self, "先检测目标目录",
                                    "还没读到游戏目录。请在上方选好游戏目录并点「检测」，再部署。")
            return
        if not pathlib.Path(self.staging).exists():
            QMessageBox.information(
                self, "暂存区是空的",
                f"{self.staging}\n\n这里没有转换产物（可能换过机器或清过 out 目录）。\n"
                "这些歌要重新转换一次才能部署。")
            return
        self._queue_running = True
        self._queue_cancel = False
        self._queue_deploying = True
        self.btnQDeploy.setEnabled(False)
        self.btnQCancel.setEnabled(True)
        self.pbar.setRange(0, 0)          # 忙碌态
        self.set_status(f"部署 {len(done)} 首到游戏…（会先自动备份）", "busy")
        ids = []
        for it in done:
            sid = (it.get("report") or {}).get("song_id")
            if sid:
                ids.append(sid)
        if not ids:
            self.set_status("✗ 队列里没有可部署的歌曲 ID，请重新转换", "err")
            self._queue_running = False
            self.btnQDeploy.setEnabled(True)
            return
        self.run_bg(services.deploy_queue, self._queue_deploy_done,
                    str(self.staging), self.target["game_dir"], ids,
                    should_stop=lambda: bool(self._queue_cancel),
                    on_error=self._queue_deploy_failed)

    def _queue_deploy_done(self, r: dict):
        self._queue_running = False
        self._queue_deploying = False
        self._queue_cancel = False
        self.btnQDeploy.setEnabled(True)
        self.btnQCancel.setEnabled(False)
        self.pbar.setRange(0, 1)
        self.pbar.setValue(1)
        failed = r.get("failed") or []
        deployed = {int(x) for x in (r.get("deployed") or []) if str(x).isdigit()}
        if not deployed and r.get("ok") and not failed:
            # 服务层没回 deployed（不该发生）：只有全成功时才按"全部已部署"处理
            deployed = {int((it.get("report") or {}).get("song_id"))
                        for it in self.queue
                        if it.get("status") == Q_CONVERTED
                        and (it.get("report") or {}).get("song_id")}
        marked = 0
        for it in self.queue:
            if it.get("status") != Q_CONVERTED:
                continue
            sid = (it.get("report") or {}).get("song_id")
            if sid is None:
                continue
            try:
                hit = int(sid) in deployed
            except (TypeError, ValueError):
                hit = False
            if hit:                        # 部分失败时，失败的必须留在「已转换」等重试
                it["status"] = Q_DEPLOYED
                marked += 1
        self._queue_save()
        self.refresh_queue_table()
        self.refresh_queue_lib()
        for f in failed:
            self.info(f"✗ 部署 {f.get('id')} 失败：{f.get('error')}")
        cancelled = [int(x) for x in (r.get("cancelled") or []) if str(x).isdigit()]
        if failed:
            self.set_status(
                f"⚠ 部署成功 {marked} 首，{len(failed)} 首失败（仍留在队列里，可重试）", "warn")
        elif cancelled:
            self.set_status(
                f"已取消部署：本次成功 {marked} 首，剩下 {len(cancelled)} 首留在「已转换」", "warn")
        else:
            self.set_status(f"✅ 部署完成：{marked} 首 / {len(r.get('copied') or [])} 个文件", "ok")
        self.do_probe()

    def _queue_deploy_failed(self, msg):
        """部署抛异常：必须复位，否则 _queue_running 永远 True、按钮全锁死"""
        self._queue_running = False
        self._queue_deploying = False
        self._queue_cancel = False
        self.btnQDeploy.setEnabled(True)
        self.btnQCancel.setEnabled(False)
        self.pbar.setRange(0, 1)
        self.pbar.setValue(0)
        self.set_status(f"✗ 部署失败：{msg}", "err")

    def _deploy_one_failed(self, msg):
        self.set_status(f"✗ 部署失败：{msg}", "err")
        self._deploy_one_i += 1
        self._deploy_one_next()

    def _on_queue_rows_moved(self, *_a):
        """拖动排序后，把表格里的顺序同步回 self.queue"""
        if self._queue_running:
            # 转换按 _queue_pending 快照推进，此刻改顺序只会让界面与队列对不上
            self.refresh_queue_table()
            return
        order = []
        for r in range(self.tblQueue.rowCount()):
            it0 = self.tblQueue.item(r, 1)
            if it0 is None:
                continue
            title = it0.text()
            for idx, q in enumerate(self.queue):
                if q.get("title") == title and idx not in [o[0] for o in order]:
                    order.append((idx, q))
                    break
        if len(order) == len(self.queue):
            self.queue = [q for _i, q in order]
            self._queue_save()
            self.refresh_queue_table()

    def queue_cancel(self):
        """取消队列：当前这首会转完（不能安全中止），剩下的留在队列里"""
        if not self._queue_running:
            return
        self._queue_cancel = True
        if getattr(self, "_queue_deploying", False):
            self.set_status("已请求取消部署：这一首部署完就停，剩下的留在「已转换」", "warn")
        else:
            self.set_status("已请求取消：当前这首转完后停止", "warn")
        self.btnQCancel.setEnabled(False)

    def _selected_rows(self) -> list[int]:
        return sorted({i.row() for i in self.tblQueue.selectedIndexes()})

    def queue_deploy_selected(self):
        """只部署左栏选中的那几首（不动整库，只并入这几条记录）"""
        if self._queue_running:
            return
        rows = self._selected_rows()
        items = [self.queue[r] for r in rows if 0 <= r < len(self.queue)]
        items = [it for it in items if it.get("report", {}).get("song_id")]
        if not items:
            QMessageBox.information(self, "先选要部署的", "在左栏选中已转换的歌（要看得到 ID）。")
            return
        if not self.target:
            QMessageBox.information(self, "先检测目标目录",
                                    "还没读到游戏目录。请在上方选好游戏目录并点「检测」，再部署。")
            return
        if not pathlib.Path(self.staging).exists():
            QMessageBox.information(self, "暂存区是空的",
                                    f"{self.staging}\n\n这里没有转换产物，先重新转换这几首。")
            return
        if QMessageBox.question(
                self, "部署选中",
                "只把选中的 %d 首并进游戏（会先自动备份）。继续？" % len(items)
        ) != QMessageBox.Yes:
            return
        self._queue_running = True
        self.btnQDeployOne.setEnabled(False)
        self.pbar.setRange(0, 0)
        self.set_status(f"部署选中 {len(items)} 首…", "busy")
        self._deploy_one_queue = list(items)
        self._deploy_one_i = 0
        self._deploy_one_ok = 0
        self._deploy_one_ok_ids: set[int] = set()     # 只有真成功的才标「已部署」
        self._deploy_one_next()

    def _deploy_one_next(self):
        if self._deploy_one_i >= len(self._deploy_one_queue):
            ok_ids = getattr(self, "_deploy_one_ok_ids", set())
            for it in self._deploy_one_queue:
                sid = (it.get("report") or {}).get("song_id")
                if it.get("status") == Q_CONVERTED and sid in ok_ids:
                    it["status"] = Q_DEPLOYED
            self._queue_running = False
            self.btnQDeployOne.setEnabled(True)
            self.pbar.setRange(0, 1)
            self.pbar.setValue(1)
            self._queue_save()
            self.refresh_queue_table()
            self.refresh_queue_lib()
            total = len(self._deploy_one_queue)
            if len(ok_ids) >= total:
                self.set_status(f"✅ 已部署：{', '.join(str(x) for x in sorted(ok_ids))}", "ok")
            else:
                self.set_status(
                    f"⚠ 部署成功 {len(ok_ids)}/{total} 首；失败的仍在队列里（看日志）", "warn")
            self.do_probe()
            return
        it = self._deploy_one_queue[self._deploy_one_i]
        sid = it["report"]["song_id"]
        self.set_status(f"部署 {it.get('title')}（ID {sid}）…", "busy")
        self.run_bg(services.deploy_one, self._deploy_one_done,
                    str(self.staging), self.target["game_dir"], sid,
                    on_error=self._deploy_one_failed)

    def _deploy_one_done(self, r: dict):
        self._warn_merged_lost(r)
        if r.get("ok"):
            self._deploy_one_ok += 1
            sid = r.get("song_id")
            if sid is not None:
                self._deploy_one_ok_ids.add(sid)
            self.set_status(f"✅ ID {sid}：{len(r.get('copied') or [])} 个文件", "ok")
        else:
            self.set_status(f"✗ 部署失败：{r.get('error')}", "err")
        self._deploy_one_i += 1
        self._deploy_one_next()
