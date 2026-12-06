# -*- coding: utf-8 -*-
"""材料相关的前端行为：在线附件 / 本地材料 / 课程资料 / 材料库 / 结果页截图。

从 `ui/main_window.py` 拆出来的（重构第 2 步）。用 mixin 是为了**只搬文件、
不改调用语义**：这些方法依旧挂在同一个 `MainWindow` 实例上，互相之间照旧
`self.xxx()`。想看主窗口骨架请看 `ui/main_window.py`，这里只看"材料"这一件事。
"""
from __future__ import annotations

import os

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QVBoxLayout,
)


class MaterialsMixin:
    def _answers_for(self, task):
        """取某任务的答案（优先内存副本，回退库）。"""
        if (self._last_answers and getattr(self, "_last_task", None) is not None
                and self._last_task.task_id == task.task_id):
            return list(self._last_answers)
        try:
            return self.api.load_answers(task.task_id)
        except Exception:
            return []

    def _on_materials(self):
        t = self._current_task()
        if not t:
            self._no_task_hint()   # P1-2：按钮已置灰，不再弹窗
            return
        self._append_log(f"解析附件：{t.title}")
        self._job_start("正在解析附件《%s》…\n请稍候，完成后会提示你" % str(t.title)[:24])
        def done(ok, res):
            if ok and res:
                self.bus.log.emit("附件内容（截取）：" + chr(10) + str(res)[:500])
                self.bus.finish.emit("附件解析完成", "附件内容已提取，可作为作答/报告素材。",
                                     "下一步：生成报告", self._on_report)
            else:
                self.bus.log.emit("未获取到附件内容（可能无附件）")
        self.api.fetch_materials(t, on_done=done)

    def _on_attach_materials(self, t=None):
        """P1：本地 PPT/Word 等材料解析并关联到任务（跨扫描持久）。

        `t` 由右键菜单传入（「① 关联材料…」）——**必须用它**，不能退回
        `_current_task()`：后者优先返回勾选行，会造成"勾了 A 行、右键 B 行，
        材料挂到 A 上"。不传时保持旧口径（齿轮入口、完成后的"补关联"按钮）。
        """
        t = t or self._current_task()
        if not t:
            self._no_task_hint()
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self, "选择要关联的材料（PPT/Word/PDF/图片，可多选）", "",
            "文档材料 (*.ppt *.pptx *.doc *.docx *.pdf *.txt *.md);;"
            "图片 (*.png *.jpg *.jpeg *.bmp *.gif);;所有文件 (*.*)")
        if not paths:
            self._append_log("未选择材料文件")
            return
        self._append_log("正在解析并关联 %d 份材料到《%s》…" % (len(paths), str(t.title)[:24]))
        self._job_start("正在解析并关联 %d 份材料…\n请稍候，完成后会提示你" % len(paths))

        def done(ok, res):
            if ok and isinstance(res, dict):
                ok_n, fail_lines = 0, []
                for d in res.get("details", []):
                    if d.get("ok"):
                        ok_n += 1
                        msg = "%s：%d 字" % (d.get("file", ""), d.get("chars", 0))
                        if d.get("warn"):
                            msg += "（注意：%s）" % d["warn"]
                        self.bus.log.emit(msg)
                    else:
                        fail_lines.append("%s：%s" % (d.get("file", ""), d.get("error", "")))
                        self.bus.log.emit(fail_lines[-1])
                self.bus.log.emit(str(res.get("note", "")))
                if fail_lines:
                    # 有失败：不催生成，先让用户补——失败原因写在弹窗里（不逼翻日志）
                    self.bus.finish.emit(
                        "有 %d 份材料未能解析" % len(fail_lines),
                        "成功 %d 份：%s\n\n失败清单：\n%s\n\n"
                        "失败的不会进入报告素材。可换格式（如另存为 .docx/.pptx）"
                        "或改选其他文件后补关联；已成功的会保留不丢。"
                        % (ok_n, str(res.get("note", "")), "\n".join(fail_lines)),
                        "补关联剩余材料…", self._on_attach_materials)
                elif res.get("ok"):
                    self.bus.done.emit(True, "材料已关联，可点「生成报告」")
                    self.bus.finish.emit("材料已关联",
                                         "%s\n\n这些内容将作为报告素材。" % str(res.get("note", "")),
                                         "下一步：生成报告", self._on_report)
                else:
                    self.bus.finish.emit("未关联到可用材料",
                                         "没有解析到任何文本，任务材料未改动。",
                                         "重新选择材料…", self._on_attach_materials)
            else:
                self.bus.finish.emit("关联材料失败", str(res),
                                     "重新选择材料…", self._on_attach_materials)
        self.api.attach_local_materials(t.task_id, paths, on_done=done)

    def _m_attach(self):
        self._on_attach_materials()

    def _m_shot(self):
        self._on_shot_page()

    def _m_manage_materials(self):
        self._on_manage_materials()

    def _m_material_lib(self):
        """材料库：三档归属 —— 实验材料（一份/实验）+ 课程材料（这门课都用）+ 通用材料（全部都用）。

        典型用法：十几个 PPT 对应十几个实验（实验材料）；两门课各有一份课程手册
        （课程材料）；一份通用模板每门课都用（通用材料）。加进库后生成报告时自动绑定：
        每个实验 = 课程材料 + 通用材料 + 自己那份 PPT。
        """
        from PySide6.QtWidgets import (QDialog, QVBoxLayout, QLabel, QListWidget,
                                       QListWidgetItem, QHBoxLayout, QPushButton,
                                       QMessageBox, QFileDialog, QComboBox)
        dlg = QDialog(self)
        dlg.setWindowTitle("材料库 — 实验材料 / 课程材料 / 通用材料")
        dlg.resize(760, 500)
        v = QVBoxLayout(dlg)
        tip = QLabel("")
        tip.setWordWrap(True)
        v.addWidget(tip)

        # 课程材料归属选择器（默认当前选中作业的课程）
        rowc = QHBoxLayout()
        rowc.addWidget(QLabel("课程材料归属："))
        cb = QComboBox()
        try:
            courses = self.api.list_courses() or []
        except Exception:
            courses = []
        _cur = self._current_task()
        _cur_cid = str(getattr(_cur, "course_id", "") or "") if _cur else ""
        for c in courses:
            cb.addItem(str(c.get("name") or c.get("course_id")),
                       str(c.get("course_id") or ""))
        if not courses:
            cb.addItem("（还没有课程：先扫描作业）", "")
        if _cur_cid:
            _i = cb.findData(_cur_cid)
            if _i >= 0:
                cb.setCurrentIndex(_i)
        rowc.addWidget(cb, 1)
        v.addLayout(rowc)

        lw = QListWidget()
        v.addWidget(lw, 1)

        def _course_label(cid) -> str:
            try:
                for c in (self.api.list_courses() or []):
                    if str(c.get("course_id")) == str(cid):
                        return str(c.get("name") or cid)
            except Exception:
                pass
            return str(cid)

        def refresh():
            lw.clear()
            sh = self.api.matlib_shared() or []
            cid = cb.currentData() or ""
            cf = self.api.matlib_course_files(cid) if cid else []
            groups = [("实验", self.api.matlib_files() or []),
                      ("课程", cf), ("通用", sh)]
            for kind, items in groups:
                if kind == "课程" and not cid:
                    continue
                for f in items:
                    if kind == "通用":
                        tag = "【通用】"
                    elif kind == "课程":
                        tag = "【课程：%s】" % _course_label(cid)
                    else:
                        tag = "【实验】"
                    it = QListWidgetItem(tag + " " + ("" if os.path.exists(str(f))
                                                      else "(文件丢失) ")
                                         + os.path.basename(str(f)))
                    it.setToolTip(str(f))
                    it.setCheckState(Qt.Unchecked)
                    it.setData(Qt.UserRole, str(f))
                    lw.addItem(it)
            tip.setText(
                "实验材料 %d 份（一个实验一份，按『实验序号+关键词』自动匹配）＋ "
                "课程材料 %d 份（%s，这门课每次作业都带上）＋ "
                "通用材料 %d 份（所有课程都带上）。\n"
                "生成报告时自动绑定；歧义时不乱绑，弹确认框让你挑。"
                % (len(self.api.matlib_files() or []), len(cf),
                   _course_label(cid) if cid else "未选课程", len(sh)))
        refresh()

        def _add(paths, shared, course_id=""):
            if not paths:
                return
            r = self.api.matlib_add(paths, shared=shared, course_id=course_id)
            where = ("课程材料（%s）" % _course_label(course_id) if course_id
                     else ("通用材料" if shared else "实验材料"))
            self._append_log("材料库：%s 新增 %d 份（跳过 %d）"
                             % (where, len(r.get("added", [])), len(r.get("skipped", []))))
            refresh()

        def add_exp():
            paths, _ = QFileDialog.getOpenFileNames(
                dlg, "选择实验材料（一个实验一份 PPT，可多选）", "",
                "文档材料 (*.ppt *.pptx *.doc *.docx *.pdf *.txt *.md);;所有文件 (*.*)")
            _add(paths, False)

        def add_course():
            cid = cb.currentData() or ""
            if not cid:
                QMessageBox.information(dlg, "提示",
                                        "先在「课程材料归属」里选择课程（没有课程就先扫描作业）")
                return
            paths, _ = QFileDialog.getOpenFileNames(
                dlg, "选择课程材料（《%s》每次作业都带上，可多选）" % _course_label(cid), "",
                "文档材料 (*.doc *.docx *.pdf *.ppt *.pptx *.txt *.md);;所有文件 (*.*)")
            _add(paths, False, course_id=cid)

        def add_shared():
            paths, _ = QFileDialog.getOpenFileNames(
                dlg, "选择通用材料（每门课每次实验都用的 Word/手册/模板，可多选）", "",
                "文档材料 (*.doc *.docx *.pdf *.ppt *.pptx *.txt *.md);;所有文件 (*.*)")
            _add(paths, True)

        def add_dir():
            d = QFileDialog.getExistingDirectory(dlg, "选择存放实验材料的文件夹")
            if not d:
                return
            exts = (".ppt", ".pptx", ".doc", ".docx", ".pdf", ".txt", ".md")
            paths = [os.path.join(d, fn) for fn in sorted(os.listdir(d))
                     if os.path.splitext(fn)[1].lower() in exts]
            _add(paths, False)

        def _checked():
            return [lw.item(i).data(Qt.UserRole) for i in range(lw.count())
                    if lw.item(i).checkState() == Qt.Checked]

        def mark(shared):
            names = _checked()
            if not names:
                QMessageBox.information(dlg, "提示", "先勾选要标记的材料")
                return
            self.api.matlib_set_shared(names, shared=shared)
            refresh()

        def mark_course():
            names = _checked()
            cid = cb.currentData() or ""
            if not names:
                QMessageBox.information(dlg, "提示", "先勾选要标记的材料")
                return
            if not cid:
                QMessageBox.information(dlg, "提示", "先在「课程材料归属」里选择课程")
                return
            self.api.matlib_set_shared(names, course_id=cid)
            refresh()

        def rm_sel():
            names = _checked()
            if not names:
                QMessageBox.information(dlg, "提示", "先勾选要移除的材料")
                return
            self.api.matlib_remove(names)
            refresh()

        def bind_all():
            self._append_log("材料库：正在一键绑定（每个实验 = 通用材料 + 自己那份实验材料）…")
            self._job_start("正在一键绑定材料库…\n请稍候，完成后会提示你")

            def done(ok, res):
                def ui():
                    try:
                        self._job_end("matlib_bind", bool(ok), "")
                    except Exception:
                        pass
                    if ok and isinstance(res, dict):
                        b = res.get("bound", [])
                        msg = ("已绑定 %d 个任务（实验材料+通用材料）：\n" % len(b)
                               + "\n".join("· %s ← %s" % (str(x[0])[:22], x[1])
                                           for x in b[:12]))
                        if res.get("unmatched"):
                            msg += ("\n\n没绑到任何材料（%d 个）：%s"
                                    % (len(res["unmatched"]),
                                       "、".join(str(x)[:16] for x in res["unmatched"][:8])))
                        if res.get("failed"):
                            msg += "\n\n失败：" + "、".join(str(x) for x in res["failed"][:5])
                        self._finish("材料库绑定完成", msg,
                                     "下一步：生成报告", self._on_report)
                    else:
                        self._append_log("材料库绑定失败: " + str(res)[:120])
                try:
                    self._main_call.emit(ui)
                except RuntimeError:
                    pass
            self.api.matlib_bind_all(on_done=done)

        row1 = QHBoxLayout()
        b_exp = QPushButton("添加实验材料…（一份/实验）")
        b_crs = QPushButton("添加课程材料…（这门课都用）")
        b_sh = QPushButton("添加通用材料…（全部都用）")
        b_dir = QPushButton("添加文件夹…")
        for b in (b_exp, b_crs, b_sh, b_dir):
            row1.addWidget(b)
        row1.addStretch(1)
        v.addLayout(row1)
        row2 = QHBoxLayout()
        b_msh = QPushButton("标记为通用材料")
        b_mcrs = QPushButton("标记为课程材料")
        b_mexp = QPushButton("标记为实验材料")
        b_rm = QPushButton("移除所选")
        for b in (b_msh, b_mcrs, b_mexp, b_rm):
            row2.addWidget(b)
        row2.addStretch(1)
        b_bind = QPushButton("一键绑定到任务")
        b_close = QPushButton("关闭")
        row2.addWidget(b_bind)
        row2.addWidget(b_close)
        v.addLayout(row2)
        b_exp.clicked.connect(add_exp)
        b_crs.clicked.connect(add_course)
        b_sh.clicked.connect(add_shared)
        b_dir.clicked.connect(add_dir)
        b_msh.clicked.connect(lambda: mark(True))
        b_mcrs.clicked.connect(mark_course)
        b_mexp.clicked.connect(lambda: mark(False))
        b_rm.clicked.connect(rm_sel)
        b_bind.clicked.connect(bind_all)
        b_close.clicked.connect(dlg.accept)
        try:
            cb.currentIndexChanged.connect(lambda _i: refresh())
        except Exception:
            pass
        dlg.exec()

    def _m_course_files(self, t=None, preselect_all=False, download_only=False):
        """从课程『资料』栏目直接关联：材料就在课程资料里，一键拉下来关联/存材料库。

        `t`：由「查看作业内容」对话框传它正在展示的那条作业。**必须用它**，不能
        退回 `_current_task()`（后者优先返回勾选行，会出现"看的是 B、材料挂到 A"
        ——与 `_on_attach_materials` 同一个坑）。不传时取当前选中任务。

        `preselect_all`：清单打开时默认全勾。「先看材料」入口用它——进来直接点
        「只下载到文件夹」就能把材料落到本地，不用先点「全选」。

        `download_only=True`（2026-12-06 报告类改版）：**只下载、不关联、不入库**。
        清单只留「全选 / 全不选 / 打开下载文件夹 / 下载资料 / 关闭」，
        下载后不做"下一步：生成报告"，文件原样落到 `data/course_files`，交给 DSH。
        """
        t = t or self._current_task()
        if not t:
            self._no_task_hint()
            return
        self._append_log("正在读取课程《%s》的『资料』列表…" % str(t.course_name or t.title)[:24])
        self._job_start("正在读取课程《%s》的『资料』列表…\n请稍候，完成后会提示你"
                        % str(t.course_name or t.title)[:24])

        def done(ok, res):
            def ui():
                try:
                    self._job_end("course_files", bool(ok), "")
                except Exception:
                    pass
                if ok and isinstance(res, dict) and res.get("ok"):
                    files = res.get("files") or []
                    if not files:
                        if download_only:
                            self._finish("课程资料里没找到文件",
                                         "『资料』栏目里没识别到文档（PPT/Word/PDF 等）。\n"
                                         "可以点「查看网页」自己去课程资料里看，"
                                         "或确认老师在『资料』栏放了文件。",
                                         "查看网页",
                                         lambda: self._open_report_task_in_browser(t))
                        else:
                            self._finish("课程资料里没找到文件",
                                         "『资料』栏目里没识别到文档（PPT/Word/PDF 等）。\n"
                                         "可能资料在子文件夹深层，或页面结构有变化。",
                                         "改为本地关联材料…",
                                         lambda: self._on_attach_materials(t))
                        return
                    self._open_course_files_dialog(t, files,
                                                   preselect_all=preselect_all,
                                                   download_only=download_only)
                else:
                    err = res.get("error") if isinstance(res, dict) else str(res)
                    self._finish("课程资料读取失败", str(err)[:200],
                                 "重试…", lambda: self._m_course_files(t, preselect_all,
                                                                      download_only))
            try:
                self._main_call.emit(ui)
            except RuntimeError:
                pass
        self.api.course_materials(t.task_id, on_done=done)

    def _open_course_files_dialog(self, t, files, preselect_all=False,
                                  download_only=False):
        """课程资料清单：勾选 → 下载并关联本任务 / 存入材料库（实验|通用）。

        **按原文件夹结构分组显示**（2026-10-24 用户："还是不对，能不能还原原结构"）：
        清单条目现在带 `folder`（原文件夹路径），这里用 QTreeWidget 还原成
        "文件夹节点 + 文件"的层级；下载时也按同样结构落到
        `data/course_files/<原文件夹>/`（见 `get_course_files` 的 docstring）。
        `preselect_all=True`（「查看作业内容」里的『课程资料（下载材料）』入口）：
        默认全部勾选，并把提示改成"直接下载先看材料"的口径。
        """
        from PySide6.QtWidgets import (QDialog, QVBoxLayout, QLabel, QHBoxLayout,
                                       QPushButton, QMessageBox, QTreeWidget,
                                       QTreeWidgetItem)
        dlg = QDialog(self)
        if download_only:
            dlg.setWindowTitle("下载资料 —《%s》" % str(t.course_name or t.title)[:24])
        else:
            dlg.setWindowTitle("课程资料 —《%s》（勾选后处理）" % str(t.course_name or t.title)[:24])
        dlg.resize(800, 520)
        v = QVBoxLayout(dlg)
        n_folders = len({str(f.get("folder") or "") for f in files
                         if str(f.get("folder") or "")})
        if download_only:
            tip_text = ("共 %d 个文件（来自课程『资料』栏目，按原文件夹结构分组%s）。"
                        "勾选后点「下载资料」：文件原样保存到 data/course_files/"
                        "（保留原文件夹结构），不解析、不关联、不生成报告，"
                        "下载完可直接把路径交给 DSH。"
                        % (len(files), ("，%d 个文件夹" % n_folders) if n_folders else ""))
            if preselect_all:
                tip_text += "\n已默认全部勾选：直接点「下载资料」即可。"
        else:
            tip_text = ("共 %d 个文件（来自课程『资料』栏目，按原文件夹结构分组%s）。勾选后："
                        "直接关联到本任务、存入材料库（之后每个实验自动绑定），"
                        "或「只下载到文件夹」（按原文件夹结构存到 data/course_files，"
                        "文件原样保存）。"
                        % (len(files), ("，%d 个文件夹" % n_folders) if n_folders else ""))
            if preselect_all:
                tip_text += ("\n已默认全部勾选：点「只下载到文件夹」就能把材料按原结构"
                             "存到本地先看。")
        tip = QLabel(tip_text)
        tip.setWordWrap(True)
        v.addWidget(tip)

        # ---- 按原结构建树：文件夹节点可勾（= 全选该文件夹），文件是叶子 ----
        tree = QTreeWidget()
        tree.setHeaderHidden(True)
        tree.setRootIsDecorated(True)
        tree.setUniformRowHeights(True)
        tree.setIndentation(18)
        tree.setAnimated(True)
        # 行高按字体实测给足：默认行高 ~19px，16px 勾选框几乎顶满，
        # 用户看到的是"间距太小、打勾显示不齐"。QSS 里另有 min-height 兜底。
        _row_h = max(26, int(tree.fontMetrics().height()) + 12)
        tree.setToolTip("按课程『资料』栏的原文件夹结构分组；勾文件夹 = 勾选其中全部文件")
        _file_items = []
        _folder_nodes = {}
        _href_map = {}
        _sync = {"busy": False}

        def _entry(f):
            return {"name": str(f.get("name") or ""),
                    "href": str(f.get("href") or ""),
                    "data_id": str(f.get("data_id") or ""),
                    "type": str(f.get("type") or ""),
                    "folder": str(f.get("folder") or "")}

        def _add_file(parent, f):
            e = _entry(f)
            it = QTreeWidgetItem([e["name"]])
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(0, Qt.Checked if preselect_all else Qt.Unchecked)
            it.setData(0, Qt.UserRole, e)
            it.setToolTip(0, e["href"] or e["name"])
            it.setSizeHint(0, QSize(0, _row_h))
            if parent is None:
                tree.addTopLevelItem(it)
            else:
                parent.addChild(it)
            _file_items.append(it)
            _href_map[e["name"]] = e
            return it

        def _ensure_folder_node(path: str):
            """按 "A/B" 逐级建文件夹节点，返回最深一级。"""
            parent, built = None, ""
            for seg in path.split("/"):
                built = (built + "/" + seg) if built else seg
                node = _folder_nodes.get(built)
                if node is None:
                    node = QTreeWidgetItem([seg])
                    node.setFlags(node.flags() | Qt.ItemIsUserCheckable)
                    node.setCheckState(0, Qt.Checked if preselect_all else Qt.Unchecked)
                    node.setToolTip(0, "文件夹：" + built + "（勾选 = 全选其中文件）")
                    node.setSizeHint(0, QSize(0, _row_h))
                    if parent is None:
                        tree.addTopLevelItem(node)
                    else:
                        parent.addChild(node)
                    node.setExpanded(True)
                    _folder_nodes[built] = node
                parent = node
            return parent

        by_folder, folder_order, root_files = {}, [], []
        for f in files:
            fold = str(f.get("folder") or "")
            if fold:
                if fold not in by_folder:
                    by_folder[fold] = []
                    folder_order.append(fold)
                by_folder[fold].append(f)
            else:
                root_files.append(f)
        # 文件夹在前、根目录文件在后（与课程『资料』页面顺序一致）
        for fold in folder_order:
            node = _ensure_folder_node(fold)
            for f in by_folder[fold]:
                _add_file(node, f)
        for f in root_files:
            _add_file(None, f)
        tree.expandAll()
        v.addWidget(tree, 1)

        def _iter_child_files(node):
            out, stack = [], [node]
            while stack:
                cur = stack.pop()
                for i in range(cur.childCount()):
                    ch = cur.child(i)
                    if ch.childCount() == 0:
                        out.append(ch)
                    else:
                        stack.append(ch)
            return out

        def _on_item_changed(it, _col):
            if _sync["busy"]:
                return
            _sync["busy"] = True
            try:
                if it.childCount() and it.data(0, Qt.UserRole) is None:
                    # 文件夹：勾/取消 → 同步全部子文件
                    st = it.checkState(0)
                    if st != Qt.PartiallyChecked:
                        for ch in _iter_child_files(it):
                            ch.setCheckState(0, st)
                else:
                    # 文件：向上刷新父文件夹三态
                    up = it.parent()
                    while up is not None:
                        states = [up.child(i).checkState(0)
                                  for i in range(up.childCount())]
                        if all(s == Qt.Checked for s in states):
                            up.setCheckState(0, Qt.Checked)
                        elif all(s == Qt.Unchecked for s in states):
                            up.setCheckState(0, Qt.Unchecked)
                        else:
                            up.setCheckState(0, Qt.PartiallyChecked)
                        up = up.parent()
            finally:
                _sync["busy"] = False

        tree.itemChanged.connect(_on_item_changed)
        chk_light = QCheckBox("轻量关联：仅提取文字，不保留原文件（下载→提取→即删，磁盘零残留）")
        chk_light.setToolTip("写报告只需要材料的文字内容。\n"
                             "勾选后原文件用完即删；『存入材料库』不受影响"
                             "（材料库要长期保存文件，一定留）。")
        if not download_only:      # 报告类只下载文件，没有"轻量关联"概念
            v.addWidget(chk_light)

        def _names():
            return [it.data(0, Qt.UserRole)["name"] for it in _file_items
                    if it.checkState(0) == Qt.Checked]

        def _hrefs():
            # 清单阶段已拿到链接/行号 + 原文件夹路径 → 下载走直连、按原结构落盘
            return {e["name"]: dict(e) for e in _href_map.values()
                    if e["name"] in set(_names())}

        def _set_all(state):
            _sync["busy"] = True
            try:
                for it in _file_items:
                    it.setCheckState(0, state)
                for node in _folder_nodes.values():
                    node.setCheckState(0, state)
            finally:
                _sync["busy"] = False

        def _run_bind(to_library, shared, download_only=False):
            names = _names()
            if not names:
                QMessageBox.information(dlg, "提示", "先勾选要处理的文件")
                return
            keep = (to_library or download_only or not chk_light.isChecked())   # 材料库/纯下载必须留原文件
            # **先关清单再跑下载**：清单是模态的，下载/完成横幅在主窗口——
            # 不关的话用户看不到进度、也点不到横幅上的「打开下载文件夹」
            # （模态框挡着，动作按钮永远点不到）。
            dlg.accept()
            self._append_log("课程资料：正在下载 %d 个文件…" % len(names))
            self._job_start(("正在下载课程资料…" if download_only
                             else "正在下载并关联课程资料…")
                            + "\n请稍候，完成后会提示你")

            def _retry():
                # 失败重来：不用再跑一遍浏览器拿清单（清单还在手边），
                # 直接重新打开同一个勾选清单，省十几秒。
                self._open_course_files_dialog(t, files, preselect_all=download_only,
                                               download_only=download_only)

            def done(ok, res):
                def ui():
                    try:
                        self._job_end("course_bind", bool(ok), "")
                    except Exception:
                        pass
                    r = res if isinstance(res, dict) else {}
                    results = list(r.get("results") or [])
                    ok_files = [x for x in results if x.get("ok")]
                    bad = [x for x in results if not x.get("ok")]
                    # 接口级失败（后端抛错 / 超时）：res 是错误文本，没有逐文件结果。
                    # 以前这里不管 ok 一律报"处理完成"，绿色横幅 10 秒就消失，
                    # 失败原因直接丢——用户以为下载好了、去文件夹里找不到。
                    if (ok is False and not results) or not isinstance(res, dict):
                        detail = r.get("error") if isinstance(res, dict) else str(res)
                        self._finish("课程资料下载失败", str(detail or "后端没有返回结果")[:300],
                                     "重试…", _retry)
                        return
                    if download_only:
                        msg = ("已下载 %d / %d 个文件到：%s\n"
                               % (len(ok_files), len(results),
                                  r.get("dir") or "data/course_files"))
                    elif to_library:
                        msg = ("已下载 %d 个文件并存入材料库（%s）。生成报告时自动绑定。\n"
                               % (len(ok_files), "通用材料（每次都用）" if shared
                                  else "实验材料（一份/实验）"))
                    elif keep:
                        msg = "已下载 %d 个文件并关联到本任务。\n" % len(ok_files)
                    else:
                        msg = ("已提取 %d 个文件的文字并关联到本任务"
                               "（轻量模式：原文件已删除，不留存）。\n" % len(ok_files))
                    if download_only and ok_files:
                        # 路径只在这档列：用户接下来要去文件夹里看材料。
                        # 别的档（关联/入库）路径不是用户要的东西，列出来只会撑高横幅。
                        paths = [str(x.get("path")) for x in ok_files if x.get("path")]
                        if paths:
                            msg += "\n".join("· " + p for p in paths[:12]) + "\n"
                            if len(paths) > 12:
                                msg += "· …（其余 %d 个见日志）\n" % (len(paths) - 12)
                    if bad:
                        msg += "\n失败 %d 个：\n%s" % (
                            len(bad), "\n".join("%s：%s" % (x.get("name", ""),
                                                              x.get("error", ""))
                                                for x in bad[:6]))
                    # 标题决定横幅颜色（_finish 按"失败/出错"判 error）：
                    # 有失败就**不能**还是成功绿条，否则等于把失败藏起来。
                    title = ("课程资料有 %d 个失败" % len(bad)) if bad else "课程资料处理完成"
                    if download_only:
                        if ok_files:
                            msg += ("\n下一步：这些文件已在本地，点横幅上的「打开下载文件夹」"
                                    "就能看到；要给 DSH 写报告，直接把路径复制过去。")
                            self._finish(title, msg,
                                         "打开下载文件夹", self._open_course_files_dir)
                        else:
                            # 一个都没下成：别给"打开文件夹"（里面是空的），给重试
                            self._finish(title, msg, "重试…", _retry)
                    elif bad and not ok_files:
                        self._finish(title, msg, "重试…", _retry)
                    else:
                        self._finish(title, msg,
                                     "下一步：生成报告", self._on_report)
                try:
                    self._main_call.emit(ui)
                except RuntimeError:
                    pass
            self.api.bind_course_files(t.task_id, names, to_library=to_library,
                                        shared=shared, keep_files=keep,
                                        on_done=done, hrefs=_hrefs(),
                                        download_only=download_only)

        row1 = QHBoxLayout()
        b_all = QPushButton("全选")
        b_none = QPushButton("全不选")
        b_open = QPushButton("打开下载文件夹")
        b_open.setToolTip("在资源管理器里打开课程资料的本地目录（data/course_files）。\n"
                          "「只下载到文件夹」下的文件都在这里。")
        row1.addWidget(b_all)
        row1.addWidget(b_none)
        row1.addStretch(1)
        row1.addWidget(b_open)
        v.addLayout(row1)
        row2 = QHBoxLayout()
        b_bind = QPushButton("下载并关联本任务")
        b_lib = QPushButton("存入材料库（实验）")
        b_sh = QPushButton("存入材料库（通用）")
        if download_only:
            b_dl = QPushButton("下载资料")
            b_dl.setToolTip("文件原样保存到 data/course_files（保留原文件夹结构），"
                            "不解析、不关联、不生成报告；下载完把路径交给 DSH 写报告。")
        else:
            b_dl = QPushButton("只下载到文件夹")
            b_dl.setToolTip("下载到 data/course_files，不解析、不关联 —— 想先看材料就用这档。\n"
                            "文件原样保存，下载完会给出路径并可「打开下载文件夹」。")
        if preselect_all or download_only:
            b_dl.setProperty("accent", True)
        b_close = QPushButton("关闭")
        if download_only:
            # 报告类只留"下载"这一个实事按钮：关联/材料库/轻量解析都是为生成报告服务的，
            # 本程序已不生成报告（2026-12-06）。
            row2.addWidget(b_dl)
        else:
            for b in (b_bind, b_lib, b_sh, b_dl):
                row2.addWidget(b)
        row2.addStretch(1)
        row2.addWidget(b_close)
        v.addLayout(row2)
        b_all.clicked.connect(lambda: _set_all(Qt.Checked))
        b_none.clicked.connect(lambda: _set_all(Qt.Unchecked))
        b_bind.clicked.connect(lambda: _run_bind(False, False))
        b_lib.clicked.connect(lambda: _run_bind(True, False))
        b_sh.clicked.connect(lambda: _run_bind(True, True))
        b_dl.clicked.connect(lambda: _run_bind(False, False, download_only=True))
        b_open.clicked.connect(self._open_course_files_dir)
        b_close.clicked.connect(dlg.accept)
        dlg.exec()

    def _open_course_files_dir(self) -> bool:
        """在资源管理器里打开课程资料的本地目录（data/course_files）。

        「先看材料」这条路的最后一步：下载完不知道文件在哪 = 白下载。
        目录不存在（还没下过）时只提示，不去创建空目录。
        """
        try:
            from kernel.paths import DATA_DIR
            d = DATA_DIR / "course_files"
        except Exception:
            d = None
        if d is None or not d.exists():
            msg = ("还没有下载过课程材料。勾选文件后点「只下载到文件夹」就会存到本地。")
            # 真机从清单里点这个按钮时要**当场看到反馈**（只写状态栏/日志会被忽略）；
            # offscreen（自动化测试）不弹框，否则会把测试挂在模态上。
            if self._interactive():
                try:
                    QMessageBox.information(self, "课程资料", msg)
                except Exception:
                    pass
            try:
                self._show_status(msg, 5000)
            except Exception:
                pass
            self._append_log(msg)
            return False
        try:
            if os.name == "nt":
                os.startfile(str(d))                      # noqa: S606  (Windows 专用)
            else:
                from PySide6.QtCore import QUrl
                from PySide6.QtGui import QDesktopServices
                if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(d))):
                    self._append_log("打开课程资料文件夹失败（系统没有可用的文件管理器）："
                                     + str(d))
                    return False
            self._append_log("已打开课程资料文件夹：" + str(d))
            return True
        except Exception as e:
            self._append_log("打开课程资料文件夹失败：%s（路径：%s）" % (e, d))
            return False

    def _on_manage_materials(self):
        """管理已关联材料：查看/移除勾选/全部清空（关联错了能反悔）。"""
        t = self._current_task()
        if not t:
            self._no_task_hint()
            return
        from PySide6.QtWidgets import (QDialog, QVBoxLayout, QLabel, QListWidget,
                                       QListWidgetItem, QHBoxLayout, QPushButton,
                                       QMessageBox)
        dlg = QDialog(self)
        dlg.setWindowTitle("管理关联材料 —《%s》" % str(t.title)[:24])
        dlg.resize(520, 380)
        v = QVBoxLayout(dlg)
        tip = QLabel("")
        v.addWidget(tip)
        lw = QListWidget()
        v.addWidget(lw, 1)

        def refresh():
            lw.clear()
            items = self.api.list_materials(t)
            for it in items:
                box = QListWidgetItem(("" if it.get("exists") else "(文件缺失) ")
                                      + it["file"])
                box.setCheckState(Qt.Unchecked)
                box.setData(Qt.UserRole, it["file"])
                lw.addItem(box)
            tip.setText("已关联 %d 个材料。勾选后点「移除所选」；"
                        "移除后重新生成报告即按剩余材料写作。" % len(items))
        refresh()

        row = QHBoxLayout()
        b_rm = QPushButton("移除所选")
        b_all = QPushButton("全部清空")
        b_close = QPushButton("关闭")
        row.addWidget(b_rm)
        row.addWidget(b_all)
        row.addStretch(1)
        row.addWidget(b_close)
        v.addLayout(row)

        def _do_remove(names):
            if not names:
                QMessageBox.information(dlg, "提示", "先勾选要移除的材料")
                return
            self._job_start("正在移除关联材料…\n请稍候，完成后会提示你")

            def done(res, err):
                def ui():
                    self._job_end("remove_materials", not err,
                                  (res or {}).get("note", "") if not err else err)
                    if not err:
                        self._append_log("材料管理：" + str((res or {}).get("note", "")))
                    refresh()
                    self.bus.refresh.emit()
                try:
                    self._main_call.emit(ui)
                except RuntimeError:
                    pass
            self.api.remove_materials(str(t.task_id), names, on_done=done)

        def _rm_selected():
            names = [lw.item(i).data(Qt.UserRole) for i in range(lw.count())
                     if lw.item(i).checkState() == Qt.Checked]
            _do_remove(names)
        b_rm.clicked.connect(_rm_selected)

        def _clear_all():
            if QMessageBox.question(dlg, "确认",
                                    "清空全部关联材料？（可用「关联材料…」重新添加）",
                                    QMessageBox.Yes | QMessageBox.No,
                                    QMessageBox.No) != QMessageBox.Yes:
                return
            _do_remove([])   # 空=全清
        b_all.clicked.connect(_clear_all)
        b_close.clicked.connect(dlg.accept)
        dlg.exec()
