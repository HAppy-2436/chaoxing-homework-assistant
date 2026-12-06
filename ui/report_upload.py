# -*- coding: utf-8 -*-
"""上传已完成的报告（选择文件 / 直接拖入）。

这是报告类作业的**唯一上传入口**（2026-12-06 改版：主界面不再接受拖放，
拖放只在这个上传面板里生效）。它本身也是一次确认：面板里写清
「文件 → 哪门课/哪条作业/截止」，按钮明确叫「上传并提交」。
"""
from __future__ import annotations

import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel,
                               QPushButton, QVBoxLayout)

from kernel.submit_files import validate_submit_file
from ui.deadline_display import deadline_cells, is_submitted


class DropZone(QFrame):
    """虚线拖放区：接受本地文件，发出 filesDropped([路径...])。"""

    filesDropped = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setObjectName("reportDropZone")
        self.setMinimumHeight(110)
        self.setCursor(Qt.PointingHandCursor)
        self._normal_style = (
            "QFrame#reportDropZone { border: 2px dashed #9aa0a6; border-radius: 10px;"
            " background: #fafafa; }")
        self._active_style = (
            "QFrame#reportDropZone { border: 2px dashed #1a73e8; border-radius: 10px;"
            " background: #eef4ff; }")
        self.setStyleSheet(self._normal_style)
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(6)
        lbl = QLabel("把报告文件拖到这里")
        lbl.setAlignment(Qt.AlignCenter)
        lbl.setStyleSheet("font-size: 15px; font-weight: 600; color: #3c4043;")
        sub = QLabel("支持 .docx / .doc / .pdf / .zip / .rar / .7z / .png / .jpg")
        sub.setAlignment(Qt.AlignCenter)
        sub.setObjectName("muted")
        v.addStretch(1)
        v.addWidget(lbl)
        v.addWidget(sub)
        v.addStretch(1)

    @staticmethod
    def _local_paths(mime) -> list:
        out = []
        try:
            if not mime or not mime.hasUrls():
                return []
            for u in mime.urls():
                try:
                    if u.isLocalFile() and u.toLocalFile():
                        out.append(u.toLocalFile())
                except Exception:
                    continue
        except Exception:
            return []
        return out

    def dragEnterEvent(self, ev):
        if self._local_paths(ev.mimeData()):
            self.setStyleSheet(self._active_style)
            ev.setDropAction(Qt.CopyAction)
            ev.acceptProposedAction()
        else:
            ev.ignore()

    def dragLeaveEvent(self, ev):
        self.setStyleSheet(self._normal_style)
        super().dragLeaveEvent(ev)

    def dropEvent(self, ev):
        self.setStyleSheet(self._normal_style)
        paths = self._local_paths(ev.mimeData())
        if not paths:
            ev.ignore()
            return
        ev.acceptProposedAction()
        self.filesDropped.emit(paths)


class ReportUploadDialog(QDialog):
    """报告上传面板（模态）。拖入或选择文件 → 上传并提交。"""

    def __init__(self, win, task, parent=None):
        super().__init__(parent or win)
        self.win = win
        self.task = task
        self.path = ""
        self.setWindowTitle("上传报告 · %s" % str(getattr(task, "title", "") or "")[:32])
        self.setMinimumWidth(560)
        self.setAcceptDrops(True)
        self._build()

    def _build(self):
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(10)

        head = QLabel(str(getattr(self.task, "title", "") or ""))
        head.setObjectName("title")
        head.setWordWrap(True)
        v.addWidget(head)

        try:
            _cd, dl, _tip = deadline_cells(self.task)
        except Exception:
            dl = ""
        sub = QLabel("【%s】　截止：%s"
                     % (getattr(self.task, "course_name", "") or "—", dl or "未设置"))
        sub.setObjectName("muted")
        sub.setWordWrap(True)
        v.addWidget(sub)

        self.drop = DropZone(self)
        self.drop.filesDropped.connect(self._on_dropped_files)
        v.addWidget(self.drop)

        row = QHBoxLayout()
        self.lbl_file = QLabel("尚未选择文件")
        self.lbl_file.setWordWrap(True)
        self.lbl_file.setObjectName("muted")
        b_pick = QPushButton("选择文件…")
        b_pick.clicked.connect(self._pick_file)
        row.addWidget(self.lbl_file, 1)
        row.addWidget(b_pick)
        v.addLayout(row)

        self.lbl_err = QLabel("")
        self.lbl_err.setWordWrap(True)
        self.lbl_err.setStyleSheet("color: #c5221f;")
        v.addWidget(self.lbl_err)

        warn = QLabel("上传后平台会记录本次提交，通常不可撤销。请确认这是最终版。")
        warn.setWordWrap(True)
        warn.setStyleSheet("color: #b06000;")
        v.addWidget(warn)
        try:
            if is_submitted(self.task):
                warn2 = QLabel("提示：平台显示这条作业已交，再交一次会覆盖/新增一次提交记录。")
                warn2.setWordWrap(True)
                warn2.setStyleSheet("color: #c5221f;")
                v.addWidget(warn2)
        except Exception:
            pass

        btns = QHBoxLayout()
        btns.addStretch(1)
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(self.reject)
        self.b_submit = QPushButton("上传并提交")
        self.b_submit.setProperty("accent", True)
        self.b_submit.setEnabled(False)
        self.b_submit.clicked.connect(self._submit)
        btns.addWidget(b_cancel)
        btns.addWidget(self.b_submit)
        v.addLayout(btns)

    # ---------- 选文件 ----------
    def _on_dropped_files(self, paths: list):
        paths = [p for p in (paths or []) if p]
        if not paths:
            return
        if len(paths) > 1:
            self.path = ""
            self.b_submit.setEnabled(False)
            self.lbl_file.setText("尚未选择文件")
            self.lbl_err.setText("一次只能提交一个文件（你拖入了 %d 个）。" % len(paths))
            return
        self._set_file(paths[0])

    def _pick_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择已完成的报告文件", "",
            "报告/文档 (*.docx *.doc *.pdf *.zip *.rar *.7z *.png *.jpg *.jpeg)")
        if path:
            self._set_file(path)

    def _set_file(self, path: str):
        info = validate_submit_file(path, max_mb=self.win._submit_max_mb())
        if not info.get("ok"):
            self.path = ""
            self.b_submit.setEnabled(False)
            self.lbl_file.setText("尚未选择有效文件")
            self.lbl_err.setText(str(info.get("error") or "文件不可提交"))
            return
        self.path = info["path"]
        self.lbl_err.setText("")
        self.lbl_file.setText("已选择：%s（%.2f MB）" % (info["name"], info["mb"]))
        self.b_submit.setEnabled(True)

    # ---------- 提交 ----------
    def _submit(self):
        if not self.path:
            return
        ok = self.win._submit_report_paths(self.task, [self.path], confirm=False)
        if ok:
            self.accept()

    def dragEnterEvent(self, ev):
        # 面板空白处也接拖放：用户不一定刚好落在虚线框里
        if DropZone._local_paths(ev.mimeData()):
            ev.acceptProposedAction()
        else:
            ev.ignore()

    def dropEvent(self, ev):
        paths = DropZone._local_paths(ev.mimeData())
        if paths:
            ev.acceptProposedAction()
            self._on_dropped_files(paths)
        else:
            ev.ignore()
