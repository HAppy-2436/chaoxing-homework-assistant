# -*- coding: utf-8 -*-
"""通知中心对话框：最近 50 条通知回看，双击/『跳转』到对应任务。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QTableWidget,
    QTableWidgetItem, QAbstractItemView, QHeaderView,
)


class NotificationCenterDialog(QDialog):
    def __init__(self, notifications: list, goto_cb=None, parent=None):
        super().__init__(parent)
        self._items = list(notifications or [])
        self._goto = goto_cb
        self.setWindowTitle("通知中心（最近 %d 条）" % len(self._items))
        self.resize(680, 420)
        lay = QVBoxLayout(self)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["时间", "标题", "内容", ""])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.setRowCount(len(self._items))
        for r, it in enumerate(self._items):
            for c, key in enumerate(("ts", "title", "msg")):
                cell = QTableWidgetItem(str(it.get(key, "")))
                cell.setFlags(cell.flags() & ~Qt.ItemIsEditable)
                self.table.setItem(r, c, cell)
            btn = QPushButton("跳转")
            btn.setEnabled(bool(it.get("task_id")))
            btn.clicked.connect(lambda _=False, tid=str(it.get("task_id", "")):
                                self._do_goto(tid))
            self.table.setCellWidget(r, 3, btn)
        self.table.cellDoubleClicked.connect(lambda r, _c: self._row_goto(r))
        lay.addWidget(self.table)
        btns = QHBoxLayout()
        btns.addStretch(1)
        b_close = QPushButton("关闭")
        b_close.clicked.connect(self.accept)
        btns.addWidget(b_close)
        lay.addLayout(btns)

    def _do_goto(self, task_id: str):
        if self._goto and task_id:
            self._goto(task_id)
        self.accept()

    def _row_goto(self, r: int):
        if 0 <= r < len(self._items):
            self._do_goto(str(self._items[r].get("task_id", "")))