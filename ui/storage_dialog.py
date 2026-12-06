# -*- coding: utf-8 -*-
"""存储管理：过程文件看清楚、随手清，项目挪盘后一键修复路径。"""
from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QTableWidget,
    QTableWidgetItem, QFileDialog, QMessageBox,
)


class StorageDialog(QDialog):
    def __init__(self, api, parent=None):
        super().__init__(parent)
        self.api = api          # 后端门面（存储能力都走它）
        self.setWindowTitle("存储管理")
        self.resize(720, 460)
        v = QVBoxLayout(self)
        tip = QLabel("过程文件（实验/下载/缓存/日志）可放心清理；报告可删历史版本。\n"
                     "项目文件夹可整体复制/换磁盘：挪完后点一次「修复路径（迁移后）」即可。")
        tip.setWordWrap(True)
        v.addWidget(tip)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["类别", "文件数", "占用", "说明"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        v.addWidget(self.table, 1)

        row = QHBoxLayout()
        b_open = QPushButton("打开选中位置")
        b_open.clicked.connect(self._open_sel)
        b_clean = QPushButton("清理选中类…")
        b_clean.clicked.connect(self._clean_sel)
        b_one = QPushButton("一键清理过程文件")
        b_one.clicked.connect(self._clean_process)
        b_repair = QPushButton("修复路径（迁移后）")
        b_repair.clicked.connect(self._repair)
        b_refresh = QPushButton("刷新")
        b_refresh.clicked.connect(self.load)
        for b in (b_open, b_clean, b_one, b_repair, b_refresh):
            row.addWidget(b)
        row.addStretch(1)
        v.addLayout(row)
        self.lbl_note = QLabel("")
        self.lbl_note.setWordWrap(True)
        v.addWidget(self.lbl_note)
        self._usage = []
        self.load()

    def load(self):
        self._usage = self.api.storage_usage()
        self.table.setRowCount(len(self._usage))
        for r, u in enumerate(self._usage):
            self.table.setItem(r, 0, QTableWidgetItem(u["title"]))
            self.table.setItem(r, 1, QTableWidgetItem(str(u["count"])))
            self.table.setItem(r, 2, QTableWidgetItem(self.api.storage_fmt_size(u["size"])))
            self.table.setItem(r, 3, QTableWidgetItem(u["desc"]))
        total = sum(u["size"] for u in self._usage)
        self.lbl_note.setText("当前占用合计：%s" % self.api.storage_fmt_size(total))

    def _sel_key(self):
        r = self.table.currentRow()
        return self._usage[r]["key"] if 0 <= r < len(self._usage) else None

    def _open_sel(self):
        r = self.table.currentRow()
        if 0 <= r < len(self._usage):
            path = self._usage[r]["path"]
            import os
            try:
                if hasattr(os, "startfile"):
                    os.startfile(path)
                else:
                    import subprocess
                    subprocess.Popen(["xdg-open", path])
            except Exception:
                QMessageBox.information(self, "打开", path)

    def _clean_sel(self):
        key = self._sel_key()
        if not key:
            return
        keep = 0
        if key == "reports":
            keep, ok = _ask_keep(self)
            if not ok:
                return
        if QMessageBox.question(self, "确认清理",
                                "清理该类过程文件？（不可恢复）") != QMessageBox.Yes:
            return
        r = self.api.storage_clean(key, keep_latest=keep)
        self.lbl_note.setText("已清理：%d 个文件，释放 %s"
                              % (r["files"], self.api.storage_fmt_size(r["freed"])))
        self.load()

    def _clean_process(self):
        if QMessageBox.question(self, "确认清理",
                                "一键清理过程文件（实验/下载/缓存/日志/核对单），"
                                "报告与个人资料不动？") != QMessageBox.Yes:
            return
        r = self.api.storage_clean_process_files()
        self.lbl_note.setText("已清理：%d 个文件，释放 %s"
                              % (r["files"], self.api.storage_fmt_size(r["freed"])))
        self.load()

    def _repair(self):
        try:
            n = self.api.storage_repair_paths()
            self.lbl_note.setText("路径修复完成：%d 处" % n)
        except Exception as e:
            self.lbl_note.setText("修复失败: %s" % str(e)[:120])


def _ask_keep(parent):
    from PySide6.QtWidgets import QInputDialog
    v, ok = QInputDialog.getInt(parent, "保留最近版本",
                                "保留最近几份报告？（0=全部清掉）", 3, 0, 99)
    return (v, ok)
