# -*- coding: utf-8 -*-
"""回填报告对话框：逐题【题目区截图 + 期望答案 vs 页面实际读回】。

回填是写进网页的，这层核对让你『亲眼确认写没写对』：
- 每题一张回填后的题目区域截图（点击看原图）；
- 「期望答案」与「页面实际（回填后从 #answer/编辑器读回）」并排对照；
- 失败/不一致置顶分色（红=失败、橙=不一致、绿=一致），可过滤、可一键重试；
- 可导出回填核对单(HTML)、一键在浏览器查看作业页。
"""
from __future__ import annotations
import html as _html
import os
import re
import threading

from PySide6.QtCore import Qt, Signal, QUrl
from PySide6.QtGui import QDesktopServices, QColor
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QTableWidget, QTableWidgetItem,
    QSplitter, QPushButton, QCheckBox, QLabel, QScrollArea, QWidget,
    QAbstractItemView, QHeaderView, QMessageBox,
)

from plugins.review.service import save_fill_report_ex
from ui.widgets import _Thumb


class FillReportDialog(QDialog):
    _BAD_ORDER = {"failed": 0, "mismatch": 1, "skipped": 2, "ok": 3}
    _BAD_COLOR = {"failed": "#C62828", "mismatch": "#E65100", "ok": "#2E7D32"}
    _BAD_LABEL = {"failed": "失败", "mismatch": "不一致", "skipped": "跳过",
                  "ok": "一致"}

    export_done = Signal(object)   # 后台导出完成 → (ok, path|error)

    @staticmethod
    def _similar(a, b) -> bool:
        """期望/页面实际 是否算一致（宽松比对，仅作**兜底**）。

        注意：「页面实际」是给人看的描述串（`勾选: … | 答案域=Y`、`文本: <p>…</p>`、
        `空1=…；空2=…`），「期望答案」是纯值。拿两者整串比对必然判不一致——
        所以首选 `item["consistent"]`（Filler 侧的机器判定），这里只在旧报告
        （没有该字段）时兜底：忽略空白/分隔符/『空N』/HTML 标签/描述前缀，允许顺序差异。
        """
        if str(a).strip() == str(b).strip():
            return True

        def norm(s):
            s = re.sub(r"<[^>]*>", "", str(s))          # HTML 标签（UEditor 同步的是 HTML）
            s = _html.unescape(s)
            s = re.sub(r"空\d+|第[一二三四五六七八九十\d]+[空空]", "", s)
            return re.sub(r"[\s\n；;，,、。.·:：=＝（）()\[\]【】\-—_\"'“”‘’/|｜]", "", s)
        na, nb = norm(a), norm(b)
        if na == nb or sorted(na) == sorted(nb):
            return True
        # 描述串里的权威字段（答案域=… / 文本: …）单独抠出来比
        for lbl in ("答案域", "文本"):
            m = re.search(re.escape(lbl) + r"[=:：]\s*([^|｜]*)", str(b))
            if not m:
                continue
            got = norm(m.group(1))
            if got and got == na:
                return True
            # 判断题：期望「正确/对」↔ 页面域「true/false」
            try:
                from plugins.judge.service import parse_judge
                pa, pb = parse_judge(str(a)), parse_judge(m.group(1))
                if pa is not None and pb is not None:
                    return pa == pb
            except Exception:
                pass
        return False

    @staticmethod
    def _classify(it) -> str:
        status = str(it.get("status", ""))
        if status in ("failed", "skipped"):
            return status
        if status == "filled":
            # 首选回填侧机器判定：它与页面真实写入同源，能处理「选项乱序显示字母↔data键」
            # 「UEditor 存 HTML」这类字符串比对永远判不出的情况。
            cons = it.get("consistent", None)
            if isinstance(cons, bool):
                return "ok" if cons else "mismatch"
            return "ok" if FillReportDialog._similar(it.get("expected", ""),
                                                     it.get("actual", "")) else "mismatch"
        return status or "ok"

    def __init__(self, task, report: dict, api=None, parent=None, on_retry=None):
        super().__init__(parent)
        self.task = task
        self.report = report or {}
        self.api = api
        self._on_retry = on_retry
        raw_items = self.report.get("items", []) or []
        self._all = [(i, it, self._classify(it)) for i, it in enumerate(raw_items)]
        self._all.sort(key=lambda x: (self._BAD_ORDER.get(x[2], 9), x[0]))
        self._items = [x[1] for x in self._all]
        self._kinds = [x[2] for x in self._all]
        self.setWindowTitle("回填报告 —— 截图 · 期望 vs 页面实际")
        self.resize(1180, 720)
        lay = QVBoxLayout(self)
        cnt = {k: self._kinds.count(k) for k in ("ok", "mismatch", "failed", "skipped")}
        info = QLabel("【%s】%s —— 共 %d 题：%s %d ｜ %s %d ｜ %s %d ｜ %s %d。"
                      "失败/不一致已置顶；逐题对照「期望答案」与「页面实际」；"
                      "确认无误后回主界面点「确认提交」。"
                      % (str(getattr(task, "course_name", "")), str(getattr(task, "title", "")),
                         len(self._items),
                         self._BAD_LABEL["ok"], cnt["ok"], self._BAD_LABEL["mismatch"], cnt["mismatch"],
                         self._BAD_LABEL["failed"], cnt["failed"],
                         self._BAD_LABEL["skipped"], cnt["skipped"]))
        info.setWordWrap(True)
        lay.addWidget(info)

        split = QSplitter(Qt.Horizontal)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["#", "状态", "期望答案", "页面实际（读回）", "回填详情"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.Stretch)
        hh.setSectionResizeMode(3, QHeaderView.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        split.addWidget(self.table)

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.addWidget(QLabel("题目区域截图（回填后，点击看原图）："))
        self.shot_area = QScrollArea()
        self.shot_area.setWidgetResizable(True)
        self._thumb = QLabel("选中左侧题目查看截图")
        self._thumb.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self._thumb.setWordWrap(True)
        self.shot_area.setWidget(self._thumb)
        rv.addWidget(self.shot_area, 1)
        split.addWidget(right)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        lay.addWidget(split, 1)

        self._fill_table()
        self.table.itemSelectionChanged.connect(self._show)
        if self._items:
            self.table.selectRow(0)

        btns = QHBoxLayout()
        self.chk_only_bad = QCheckBox("仅看失败/不一致")
        self.chk_only_bad.toggled.connect(self._apply_filter)
        self.btn_retry = QPushButton("重试失败项")
        self.btn_retry.setToolTip("重新打开作业页并回填失败/不一致的题（草稿覆盖需确认）")
        self.btn_retry.setEnabled(any(k in ("failed", "mismatch") for k in self._kinds))
        self.btn_export = QPushButton("导出回填核对单(HTML)")
        self.btn_export.setToolTip("生成自包含 HTML（截图内嵌）到 data/review/，可离线/打印核对")
        self.btn_view = QPushButton("在浏览器中查看作业页")
        self.btn_view.setToolTip("切到可见浏览器并打开作业页（草稿已保存，页面上就是回填后的内容）")
        self.btn_close = QPushButton("关闭")
        btns.addWidget(self.chk_only_bad)
        btns.addWidget(self.btn_retry)
        btns.addWidget(self.btn_export)
        btns.addWidget(self.btn_view)
        btns.addStretch(1)
        btns.addWidget(self.btn_close)
        lay.addLayout(btns)
        self.btn_export.clicked.connect(self._export)
        self.btn_view.clicked.connect(self._view_in_browser)
        self.btn_retry.clicked.connect(self._retry_failed)
        self.btn_close.clicked.connect(self.accept)
        self.export_done.connect(self._on_export_done)

    def _apply_filter(self):
        only_bad = self.chk_only_bad.isChecked()
        for r, k in enumerate(self._kinds):
            self.table.setRowHidden(r, only_bad and k not in ("failed", "mismatch"))

    def _retry_failed(self):
        cb = self._on_retry
        self.accept()
        if cb:
            try:
                cb()
            except Exception:
                pass

    def _fill_table(self):
        self.table.setRowCount(len(self._items))
        for r, it in enumerate(self._items):
            kind = self._kinds[r] if r < len(self._kinds) else "ok"
            # 状态只用文字（不叠 emoji/图形符号：混在中文里视觉不统一）
            stxt = {"ok": "一致", "mismatch": "不一致", "failed": "失败", "skipped": "跳过"}.get(
                kind, str(it.get("status", "")))
            vals = [str(it.get("idx", r) + 1), stxt,
                    str(it.get("expected", "")), str(it.get("actual", "")), str(it.get("msg", ""))]
            color = self._BAD_COLOR.get(kind, "")
            for c, v in enumerate(vals):
                cell = QTableWidgetItem(v)
                cell.setFlags(cell.flags() & ~Qt.ItemIsEditable)
                if color and c in (1, 2, 3):
                    cell.setForeground(QColor(color))
                self.table.setItem(r, c, cell)

    def _show(self):
        r = self.table.currentRow()
        if not (0 <= r < len(self._items)):
            return
        path = str(self._items[r].get("shot") or "")
        old = self.shot_area.takeWidget()
        if old is not None:
            old.deleteLater()
        if not path or not os.path.exists(path):
            lbl = QLabel("（本题无截图，可点「在浏览器中查看作业页」核对）")
            lbl.setWordWrap(True)
            lbl.setAlignment(Qt.AlignTop | Qt.AlignLeft)
            self.shot_area.setWidget(lbl)
            return
        th = _Thumb(path)
        th.clicked.connect(self._open_image)
        self.shot_area.setWidget(th)

    def _open_image(self, path: str):
        try:
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.abspath(path)))
        except Exception:
            pass

    def _export(self):
        if getattr(self, "_exporting", False):
            return
        self._exporting = True
        self.btn_export.setEnabled(False)
        self.btn_export.setText("导出中…")
        task, report = self.task, self.report

        def work():
            try:
                ok, path, err, warns = save_fill_report_ex(task, report)
                if not ok:
                    self.export_done.emit((False, "保存核对单失败: " + str(err)))
                    return
                val = path + (("\n注意：" + "；".join(str(w) for w in warns)) if warns else "")
                self.export_done.emit((True, val))
            except Exception as e:
                self.export_done.emit((False, str(e)))
        threading.Thread(target=work, daemon=True, name="fill-export").start()

    def _on_export_done(self, payload):
        ok, val = payload
        self._exporting = False
        self.btn_export.setEnabled(True)
        self.btn_export.setText("导出回填核对单(HTML)")
        if ok:
            QMessageBox.information(self, "已导出", "回填核对单已生成：\n" + str(val))
            try:
                QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.abspath(val)))
            except Exception:
                pass
        else:
            QMessageBox.warning(self, "导出失败", str(val))

    def _view_in_browser(self):
        """在可见浏览器里打开作业页人工核对。

        改版：`open_task_in_browser(keep_visible=False)` —— 临时显示、看完自动恢复，
        不再顺手把用户的「显示浏览器」持久设置改掉；
        同时去掉"已排队打开"这种"还没发生就先报成功"的模态框。

        兼容性：老控制器 / 测试替身的方法签名可能没有 keep_visible，
        此时退回只传 url。**失败一律走非模态提示**——
        离屏/无界面环境下 QMessageBox 会永久阻塞（曾把整个测试套件卡死）。
        """
        if self.api is None:
            return
        url = getattr(self.task, "url", "")
        try:
            try:
                self.api.open_task_in_browser(url, keep_visible=False)
            except TypeError:
                self.api.open_task_in_browser(url)   # 签名不支持 keep_visible
        except Exception as e:
            self._say("打开作业页失败：%s" % str(e)[:120])
            return
        self._say("已在可见浏览器打开作业页（草稿已保存，页面上就是回填后的答案）；"
                  "核对完回来点「确认提交」")

    def _say(self, msg: str, ms: int = 8000):
        """非模态提示：能写状态栏就写状态栏，绝不弹模态框。"""
        try:
            self.statusBar().showMessage(str(msg), ms)
        except Exception:
            pass
