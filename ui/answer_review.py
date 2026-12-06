# -*- coding: utf-8 -*-
"""答案核对对话框：逐题【原图 + 逐图OCR + 题干原文 + 答案】，可改可补填可导出。

功能：
- 覆盖全部题目：未作答/留空的题也列出，可当场补填；
- 图片题：缩略图（点击看原图）+ 每张图 OCR 识别文本；
- 置信度着色 + 来源标注（AI/拟人化/留空/人工/未作答）；
- 搜索 / 跳低置信 / 跳留空 / 摘要列开关 / 还原初始答案；
- 「导出核对单」后台生成自包含 HTML。
"""
from __future__ import annotations
import copy
import threading

from PySide6.QtCore import Qt, Signal, QUrl
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QTableWidget, QTableWidgetItem,
    QSplitter, QLineEdit, QPushButton, QCheckBox, QPlainTextEdit, QLabel,
    QScrollArea, QWidget, QAbstractItemView, QMessageBox,
)

from kernel.models import STAGE_LABELS  # noqa: F401（保持导出一致性）
from plugins.review.service import (
    iter_review_rows, question_stem, question_full, question_images, question_ocr,
    image_ocr_map, answer_text, source_label, save_review_sheet_ex, reliability_of,
    risk_badge, risk_badge_for_row,
)
from ui.widgets import SortItem, _Thumb

import os


def _one_line(v) -> str:
    """答案 → 单行文本（明细区显示用）。"""
    return answer_text(v).replace("\n", " ").strip() or "（空）"


class AnswerReviewDialog(QDialog):
    export_done = Signal(object)   # 后台导出完成 → (ok, path|error)

    def __init__(self, task, answers, parent=None):
        super().__init__(parent)
        self.task = task
        # 编辑副本——accept 才写回，取消真正回滚
        self._answers0 = copy.deepcopy(answers or [])
        self._rows = iter_review_rows(getattr(task, "questions", None) or [], self._answers0)
        self._init_values = {i: answer_text(getattr(r["answer"], "value", None))
                             for i, r in enumerate(self._rows)}
        self._init_sources = {i: str(getattr(r["answer"], "source", "") or "")
                              for i, r in enumerate(self._rows)}
        self._exporting = False
        self.setWindowTitle("答案核对 —— 原图 · OCR识别 · 题干 · 答案")
        self.resize(1180, 780)
        lay = QVBoxLayout(self)
        n_img = sum(len(question_images(r["question"])) for r in self._rows
                    if r["question"] is not None)
        n_noq = sum(1 for r in self._rows if r["question"] is None)
        info = QLabel("【" + str(getattr(task, "course_name", "")) + "】" +
                      str(getattr(task, "title", "")) +
                      " —— 共 " + str(len(self._rows)) + " 题（图片 " + str(n_img) +
                      " 张）。上=原图与逐图OCR识别，中=题干原文，下=答案（可改/补填）；点击图片看原图。")
        info.setWordWrap(True)
        lay.addWidget(info)
        if n_noq:
            warn = QLabel(
                "有 %d 行没有对应题目信息（会显示「（无题目信息）」）："
                "说明这个任务只存了答案、没抓到题目（或题号与答案对不上）。\n"
                "建议先在主界面点「自动作答」重新抓题，或用「抓题」入口重抓后再核对。" % n_noq)
            warn.setObjectName("warnBanner")
            warn.setWordWrap(True)
            from ui.style import T
            warn.setStyleSheet(
                "background:%s;color:%s;border:1px solid %s;"
                "border-radius:%dpx;padding:8px 10px;" % (T.WARN_SOFT, T.WARN, "#f0e0bd", T.R_MD))
            lay.addWidget(warn)

        tools = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索题干/答案…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._apply_filter)
        tools.addWidget(self.search, 1)
        self.btn_low = QPushButton("下一个低置信 →")
        self.btn_low.setToolTip("跳到下一道低置信（<0.5）的题")
        self.btn_blank = QPushButton("下一个留空 →")
        self.btn_blank.setToolTip("跳到下一道未作答/留空的题")
        self.btn_risk = QPushButton("下一个高风险 →")
        self.btn_risk.setToolTip("跳到下一道高风险题（题面信息缺失 / 答案与选项不匹配 / "
                                 "按设定随机改错 / 复答校验改口）")
        self.btn_risk.setProperty("danger", True)
        self.chk_summary = QCheckBox("摘要列")
        self.chk_summary.setChecked(True)
        self.chk_summary.setToolTip("显示/隐藏『题干摘要 / 答案摘要』列")

        def _toggle_cols(on):
            self.table.setColumnHidden(4, not on)
            self.table.setColumnHidden(5, not on)
        self.chk_summary.toggled.connect(_toggle_cols)
        tools.addWidget(self.btn_low)
        tools.addWidget(self.btn_blank)
        tools.addWidget(self.btn_risk)
        tools.addWidget(self.chk_summary)
        lay.addLayout(tools)

        split = QSplitter(Qt.Horizontal)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["#", "题型", "置信", "来源", "题干摘要", "答案摘要"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setFixedWidth(430)
        # 列宽必须**加起来放得进 430**：6 列默认各 100 = 600 > 430，
        # 于是"题干摘要/答案摘要"被挤到视口外，只能横向滚动才能看到，
        # 看起来就是"条目的宽度不太一样"（用户反馈）。这里显式给宽 + 省略号。
        _hh = self.table.horizontalHeader()
        _hh.setMinimumSectionSize(28)
        _hh.setStretchLastSection(True)      # 隐藏摘要列时，最后一列自动补满
        for _c, _w in ((0, 30), (1, 42), (2, 76), (3, 56), (4, 112), (5, 68)):
            self.table.setColumnWidth(_c, _w)
        self.table.setTextElideMode(Qt.ElideRight)
        self.table.setWordWrap(False)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        split.addWidget(self.table)
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.addWidget(QLabel("题目原图（点击看原图）："))
        self.img_area = QScrollArea()
        self.img_area.setWidgetResizable(True)
        self.img_area.setMinimumHeight(120)
        self.img_area.setMaximumHeight(300)
        self.img_box = QWidget()
        self.img_lay = QHBoxLayout(self.img_box)
        self.img_lay.setContentsMargins(2, 2, 2, 2)
        self.img_lay.addStretch(1)
        self.img_area.setWidget(self.img_box)
        rv.addWidget(self.img_area)
        rv.addWidget(QLabel("图片 OCR 识别文本（逐图对照上图）："))
        self.otext = QPlainTextEdit()
        self.otext.setReadOnly(True)
        self.otext.setPlaceholderText("本题无图片 / 未识别")
        self.otext.setMaximumHeight(140)
        rv.addWidget(self.otext)
        rv.addWidget(QLabel("题干 + 选项（页面原文）："))
        self.qtext = QPlainTextEdit()
        self.qtext.setReadOnly(True)
        self.qtext.setPlaceholderText("选中左侧题目查看")
        rv.addWidget(self.qtext, 1)
        rv.addWidget(QLabel("答案（可直接修改；未作答的题可在此补填）："))
        self.atext = QPlainTextEdit()
        self.atext.setPlaceholderText("这里是完整答案，可编辑")
        rv.addWidget(self.atext, 1)
        split.addWidget(right)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        lay.addWidget(split, 1)

        btns = QHBoxLayout()
        self.btn_export = QPushButton("导出核对单(HTML)")
        self.btn_export.setToolTip("生成自包含 HTML（图片内嵌）到 data/review/，离线/打印核对（后台执行）")
        self.chk_open = QCheckBox("导出后自动打开")
        self.chk_open.setChecked(True)
        self.btn_true = QPushButton("勾选「显示AI正确答案」")
        self.btn_true.setToolTip("人设化改错的题：显示 AI 原本答对的答案（这才是正确答案）")
        self.btn_restore = QPushButton("此题还原正确答案")
        self.btn_restore.setToolTip("把当前题的答案还原为 AI 的正确答案（并标记为人工改过）")
        self.btn_restore_all = QPushButton("全部还原为正确答案")
        self.btn_restore_all.setToolTip("把所有「被故意答错」的题一次性还原成 AI 的正确答案")
        self.btn_reset = QPushButton("还原初始答案")
        self.btn_reset.setToolTip("把当前题的答案恢复为打开核对框时的初始值")
        self.btn_cancel = QPushButton("取消")
        self.btn_ok = QPushButton("确认，去提交")
        self.btn_ok.setProperty("accent", True)
        btns.addWidget(self.btn_export)
        btns.addWidget(self.chk_open)
        btns.addWidget(self.btn_true)
        btns.addWidget(self.btn_restore)
        btns.addWidget(self.btn_restore_all)
        btns.addWidget(self.btn_reset)
        btns.addStretch(1)
        btns.addWidget(self.btn_cancel)
        btns.addWidget(self.btn_ok)
        lay.addLayout(btns)
        self.btn_ok.clicked.connect(self.accept)
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_export.clicked.connect(self._export)
        self.btn_reset.clicked.connect(self._reset_initial)
        self.btn_restore.clicked.connect(self._restore_true_current)
        self.btn_restore_all.clicked.connect(self._restore_true_all)
        self.btn_true.setCheckable(True)
        self.btn_true.setChecked(True)          # 默认直接显示正确答案（用户最想看的是这个）
        self.btn_true.toggled.connect(lambda _=False: self._show())
        self.btn_low.clicked.connect(lambda: self._goto_next(self._is_low))
        self.btn_blank.clicked.connect(lambda: self._goto_next(self._is_blank))
        self.btn_risk.clicked.connect(lambda: self._goto_next(self._is_risky))
        self.atext.textChanged.connect(self._save)
        self.table.itemSelectionChanged.connect(self._show)
        self.export_done.connect(self._on_export_done)
        QShortcut(QKeySequence("Ctrl+Return"), self, self.accept)
        QShortcut(QKeySequence("Ctrl+Enter"), self, self.accept)
        for key, fn in ((Qt.Key_Left, self._prev_row), (Qt.Key_Right, self._next_row)):
            sc = QShortcut(QKeySequence(key), self.table, fn)
            sc.setContext(Qt.WidgetWithChildrenShortcut)
        self._fill()
        if self._rows:
            self.table.selectRow(0)

    # ---------- 表格 ----------
    def _rel_of(self, row) -> dict:
        """该行的可靠度记录（含按当前题目/答案现算的兜底）。"""
        cache = getattr(self, "_rel_cache", None)
        if cache is None:
            cache = self._rel_cache = {}
        key = id(row)
        if key not in cache:
            try:
                cache[key] = reliability_of(row.get("question"), row["answer"])
            except Exception:
                cache[key] = {"trust": None, "flags": [], "flag_labels": []}
        return cache[key]

    def _fill(self):
        self._rel_cache = {}
        self.table.setRowCount(len(self._rows))
        for r, row in enumerate(self._rows):
            a, q = row["answer"], row["question"]
            ttype = str(getattr(q, "type_label", "") if q is not None else "")
            imgs = question_images(q) if q is not None else []
            if imgs:
                ttype += "(图)"
            conf = float(getattr(a, "confidence", 0.0) or 0.0)
            rel = self._rel_of(row)
            trust = rel.get("trust")
            # 第 3 列：可信度（可验证信号）/ 自报置信度 —— 两者分开显示，别混为一谈
            conf_s = "%.2f" % conf + (" 低" if conf < 0.5 else "")
            if trust is not None:
                conf_s = "%.2f/%.2f%s" % (float(trust), conf,
                                          " 低" if conf < 0.5 else "")
                if float(trust) < 0.45:
                    conf_s += " 极低"
            stem = (question_stem(q) if q is not None else "").replace("\n", " ")[:24]
            true_v = getattr(a, "true_value", None)
            changed = bool(getattr(a, "was_changed", False))
            # 第 6 列：被故意答错的题显示 **AI 正确答案**（用户最需要看的就是它）
            if changed:
                ans_sum = "%s ← 提交的是 %s" % (
                    answer_text(true_v).replace("\n", " ")[:14],
                    answer_text(getattr(a, "value", None)).replace("\n", " ")[:14])
            else:
                ans_sum = answer_text(getattr(a, "value", None)).replace("\n", " ")[:24]
            vals = [str(r + 1), ttype, conf_s,
                    source_label(getattr(a, "source", "")), stem, ans_sum]
            for c, v in enumerate(vals):
                it = SortItem(v)
                it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                if c == 2:
                    if trust is not None and float(trust) < 0.45:
                        it.setForeground(Qt.red)
                    elif conf < 0.4:
                        it.setForeground(Qt.red)
                    elif conf < 0.7:
                        it.setForeground(Qt.darkYellow)
                if c == 3 and getattr(a, "source", "") in ("missing", "omitted", "humanized"):
                    it.setForeground(Qt.red)
                if c == 5 and changed:
                    it.setForeground(Qt.darkGreen)
                    it.setToolTip("这道题被故意答错了；AI 的正确答案是 %s"
                                  % answer_text(true_v))
                if rel.get("flags"):
                    it.setToolTip("；".join(rel.get("flag_labels") or rel.get("flags") or []))
                self.table.setItem(r, c, it)
        self.table.setHorizontalHeaderLabels(
            ["#", "题型", "可信/自报", "来源", "题干摘要", "答案摘要"])
        # 表头文字要短（列宽就那么大）："答案 / AI正确答案" 这种长表头在 68px
        # 列里会被截成看不懂的半截字，完整解释改放 tooltip。
        try:
            _m = self.table.horizontalHeaderItem(5)
            if _m is not None:
                _m.setToolTip("勾选「显示AI正确答案」时，这里显示 AI 原本答对的答案")
        except Exception:
            pass

    # ---------- 详情 ----------
    def _show(self):
        r = self.table.currentRow()
        if not (0 <= r < len(self._rows)):
            return
        row = self._rows[r]
        a, q = row["answer"], row["question"]
        self._render_images(q)
        rel = self._rel_of(row)
        badge = risk_badge_for_row(q, a)
        text = question_full(q) if q is not None else "（无题目信息）"
        true_v = getattr(a, "true_value", None)
        changed = bool(getattr(a, "was_changed", False))
        if changed:
            # 关键：明确告诉用户"正确答案是什么、现在提交的是什么"，不再靠猜
            text = ("这道题被故意答错了（模拟人为失误）\n"
                    "   AI 正确答案：%s\n"
                    "   现在提交的是：%s\n"
                    "   （想改回正确的，点下方「此题还原正确答案」）\n"
                    % (_one_line(true_v), _one_line(getattr(a, "value", None)))
                    + ("─" * 30) + "\n" + text)
        if badge:
            text = badge + "\n" + ("─" * 30) + "\n" + text
        self.qtext.setPlainText(text)
        ocr_map = image_ocr_map(q) if q is not None else {}
        imgs = question_images(q) if q is not None else []
        lines = []
        for k, p in enumerate(imgs):
            lines.append("【图%d】%s" % (k + 1, ocr_map.get(str(p), "（未识别）")))
        ocr_all = question_ocr(q) if q is not None else ""
        if ocr_all:
            lines.append("")
            lines.append("—— 合并识别题目文本 ——")
            lines.append(ocr_all)
        self.otext.setPlainText("\n".join(lines))
        # 编辑框里放"要提交的答案"；勾了「显示AI正确答案」且本题被改错时显示真答案
        shown = true_v if (changed and self.btn_true.isChecked()) else getattr(a, "value", None)
        self._set_editor_text(answer_text(shown), baseline=(r, answer_text(shown)))

    # ---------- 还原正确答案 ----------
    def _restore_true_current(self):
        r = self.table.currentRow()
        if not (0 <= r < len(self._rows)):
            return
        a = self._rows[r]["answer"]
        tv = getattr(a, "true_value", None)
        if tv is None or tv == [] or tv == "":
            QMessageBox.information(self, "提示", "这道题没有被故意改错过，无需还原。")
            return
        a.value = tv
        a.true_value = None
        a.source = "manual" if getattr(a, "source", "") == "humanized" else a.source
        a.rationale = (str(getattr(a, "rationale", "") or "") + "（已还原为 AI 正确答案）").strip()
        self._fill()
        self.table.selectRow(r)
        self._show()

    def _restore_true_all(self):
        n = 0
        for row in self._rows:
            a = row["answer"]
            tv = getattr(a, "true_value", None)
            if tv is None or tv == [] or tv == "":
                continue
            a.value = tv
            a.true_value = None
            a.source = "manual" if getattr(a, "source", "") == "humanized" else a.source
            a.rationale = (str(getattr(a, "rationale", "") or "")
                           + "（已还原为 AI 正确答案）").strip()
            n += 1
        if not n:
            QMessageBox.information(self, "提示", "本次没有被故意答错的题，无需还原。")
            return
        QMessageBox.information(self, "已还原", "已把 %d 道题还原为 AI 的正确答案。" % n)
        cur = self.table.currentRow()
        self._fill()
        if 0 <= cur < self.table.rowCount():
            self.table.selectRow(cur)
        self._show()

    def _render_images(self, q):
        while self.img_lay.count():
            item = self.img_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        imgs = question_images(q) if q is not None else []
        if not imgs:
            lbl = QLabel("本题无图片")
            lbl.setObjectName("muted")
            self.img_lay.addWidget(lbl)
        else:
            for p in imgs:
                th = _Thumb(str(p))
                th.clicked.connect(self._open_image)
                self.img_lay.addWidget(th)
        self.img_lay.addStretch(1)

    def _set_editor_text(self, text: str, baseline=None):
        """程序化写入答案框：屏蔽 textChanged，避免把"我们写入的内容"当成用户编辑。

        （还原正确答案时踩过坑：_show() 重新写入正确答案 → 触发 _save →
        又把提交值写回答案框内容，结果"还原"看起来没生效。）
        """
        self._suppress_save = True
        try:
            self.atext.blockSignals(True)
            self.atext.setPlainText(text)
            self.atext.blockSignals(False)
        finally:
            self._suppress_save = False
        if baseline is not None:
            self._shown_baseline = baseline

    def _open_image(self, path: str):
        try:
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.abspath(path)))
        except Exception:
            pass

    # ---------- 编辑与导出 ----------
    def _save(self):
        r = self.table.currentRow()
        if 0 <= r < len(self._rows):
            if getattr(self, "_suppress_save", False):
                return              # 程序化写入（还原/切换显示）不算用户编辑
            a = self._rows[r]["answer"]
            txt = self.atext.toPlainText()
            base = getattr(self, "_shown_baseline", None)
            if base is not None and base[0] == r and txt == base[1]:
                return          # 只是把"正确答案"显示出来，用户没改 → 不动提交值
            a.value = txt
            if getattr(a, "source", "") in ("missing", "humanized"):
                a.source = "manual"
            it = self.table.item(r, 5)
            if it is not None:
                it.setText(answer_text(a.value).replace("\n", " ")[:24])

    # ---------- 导航/搜索/还原 ----------
    def _is_low(self, row) -> bool:
        a = row["answer"]
        v = getattr(a, "value", None)
        if v is None or v == "" or v == []:
            return False
        try:
            return float(getattr(a, "confidence", 0.0) or 0.0) < 0.5
        except Exception:
            return False

    def _is_blank(self, row) -> bool:
        a = row["answer"]
        v = getattr(a, "value", None)
        return (v is None or v == "" or v == [] or
                str(getattr(a, "source", "")) in ("missing", "omitted"))

    def _is_risky(self, row) -> bool:
        """高风险：可信度 <0.45、或带风险标记（题面缺失/答案不匹配/随机改错等）。"""
        v = getattr(row["answer"], "value", None)
        if v is None or v == "" or v == []:
            return False          # 留空有单独的「下一个留空」
        rel = self._rel_of(row)
        t = rel.get("trust")
        if t is not None and float(t) < 0.45:
            return True
        return bool(rel.get("flags"))

    def _goto_next(self, pred) -> bool:
        n = len(self._rows)
        if not n:
            return False
        start = self.table.currentRow()
        for k in range(1, n + 1):
            r = (start + k) % n
            if pred(self._rows[r]):
                self.table.selectRow(r)
                it = self.table.item(r, 0)
                if it is not None:
                    self.table.scrollToItem(it)
                return True
        return False

    def _next_row(self):
        r = self.table.currentRow()
        if r < len(self._rows) - 1:
            self.table.selectRow(r + 1)

    def _prev_row(self):
        r = self.table.currentRow()
        if r > 0:
            self.table.selectRow(r - 1)

    def _reset_initial(self):
        r = self.table.currentRow()
        if not (0 <= r < len(self._rows)):
            return
        a = self._rows[r]["answer"]
        a.value = self._init_values.get(r, "")
        a.source = self._init_sources.get(r, "llm")
        self._show()
        self._save()
        self._fill()

    def _apply_filter(self):
        kw = self.search.text().strip().lower()
        for r in range(self.table.rowCount()):
            if not kw:
                self.table.setRowHidden(r, False)
                continue
            parts = []
            for c in range(self.table.columnCount()):
                it = self.table.item(r, c)
                if it is not None:
                    parts.append(it.text())
            row = self._rows[r] if r < len(self._rows) else {}
            q = row.get("question")
            if q is not None:
                parts.append(str(getattr(q, "content", "") or ""))
            hay = " ".join(parts).lower()
            self.table.setRowHidden(r, kw not in hay)

    def edited_answers(self):
        self._save()
        return [row["answer"] for row in self._rows]

    def _export(self):
        if self._exporting:
            return
        self._exporting = True
        self.btn_export.setEnabled(False)
        self.btn_export.setText("导出中…")
        task = self.task
        questions = [r["question"] for r in self._rows if r["question"] is not None]
        answers = copy.deepcopy(self.edited_answers())

        def work():
            try:
                ok, path, err, warns = save_review_sheet_ex(task, questions, answers)
                if not ok:
                    self.export_done.emit((False, "保存核对单失败: " + str(err)))
                    return
                val = path + (("\n注意：" + "；".join(str(w) for w in warns)) if warns else "")
                self.export_done.emit((True, val))
            except Exception as e:
                self.export_done.emit((False, str(e)))
        threading.Thread(target=work, daemon=True, name="review-export").start()

    def _on_export_done(self, payload):
        ok, val = payload
        self._exporting = False
        self.btn_export.setEnabled(True)
        self.btn_export.setText("导出核对单(HTML)")
        if ok:
            msg = "核对单已生成：\n" + str(val)
            if self.chk_open.isChecked():
                try:
                    QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.abspath(val)))
                except Exception:
                    pass
            QMessageBox.information(self, "已导出", msg)
        else:
            QMessageBox.warning(self, "导出失败", str(val))