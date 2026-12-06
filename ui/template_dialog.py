# -*- coding: utf-8 -*-
"""报告模板管理对话框——在软件里按学科导入/管理实验报告模板。

代替「手动把 .docx 放进 config/templates 目录」：
导入时选文件 → 起个匹配关键词（默认=文件名）→ 自动复制进模板库。
生成报告时按『课程名/任务标题 与 关键词的公共子串（≥2 字）』自动套用；
命不中用『通用』模板；任务「关联材料」里的模板优先。
"""
from __future__ import annotations
import os
import shutil

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel,
                               QListWidget, QListWidgetItem, QPushButton,
                               QFileDialog, QMessageBox, QInputDialog)


def default_lib_dir() -> str:
    """模板库目录（与 Controller._template_lib_dir 同一处）。

    路径口径统一走 `kernel.paths.BASE_DIR`：这里以前用三层 dirname，
    从 ui/ 退到了**桌面**（…/Desktop/config/templates），
    与 controller 里的两层 dirname（退到 plugins/）各错一边。
    """
    from kernel.paths import BASE_DIR
    return str(BASE_DIR / "config" / "templates")


def _safe_keyword(kw: str) -> str:
    kw = "".join(c for c in str(kw or "") if c not in '\\/:*?"<>|').strip()
    return kw.replace(" ", "")


class TemplateDialog(QDialog):
    """报告模板管理（列表 + 导入/重命名/删除/打开目录）。"""

    def __init__(self, parent=None, lib_dir: str | None = None):
        super().__init__(parent)
        self.lib = lib_dir or default_lib_dir()
        self.setWindowTitle("报告模板管理")
        self.resize(560, 420)
        self._build()
        self.refresh()

    # ---------- 纯逻辑（可单测） ----------
    def list_templates(self) -> list:
        try:
            return sorted(x for x in os.listdir(self.lib)
                          if x.lower().endswith((".doc", ".docx"))
                          and os.path.isfile(os.path.join(self.lib, x)))
        except Exception:
            return []

    def import_file(self, src: str, keyword: str) -> tuple:
        """把模板文件复制进模板库并命名 <关键词><扩展名>。→ (ok, msg)"""
        kw = _safe_keyword(keyword)
        if not kw:
            return (False, "匹配关键词不能为空")
        if not src or not os.path.exists(src):
            return (False, "模板文件不存在：%s" % src)
        ext = os.path.splitext(src)[1].lower() or ".docx"
        if ext not in (".doc", ".docx"):
            return (False, "只支持 .doc / .docx 模板")
        try:
            os.makedirs(self.lib, exist_ok=True)
            dst = os.path.join(self.lib, kw + ext)
            shutil.copyfile(src, dst)
            return (True, "已导入：%s" % os.path.basename(dst))
        except Exception as e:
            return (False, "导入失败：%s" % str(e)[:80])

    def rename(self, name: str, keyword: str) -> tuple:
        kw = _safe_keyword(keyword)
        if not kw:
            return (False, "匹配关键词不能为空")
        src = os.path.join(self.lib, name)
        if not os.path.exists(src):
            return (False, "模板不存在：%s" % name)
        ext = os.path.splitext(name)[1].lower()
        dst = os.path.join(self.lib, kw + ext)
        if os.path.abspath(src) == os.path.abspath(dst):
            return (True, "关键词未变化")
        try:
            if os.path.exists(dst):
                os.remove(dst)
            os.rename(src, dst)
            return (True, "已改名为：%s" % os.path.basename(dst))
        except Exception as e:
            return (False, "重命名失败：%s" % str(e)[:80])

    def remove(self, name: str) -> tuple:
        p = os.path.join(self.lib, name)
        try:
            if os.path.exists(p):
                os.remove(p)
            return (True, "已移除：%s" % name)
        except Exception as e:
            return (False, "移除失败：%s" % str(e)[:80])

    # ---------- UI ----------
    def _build(self):
        root = QVBoxLayout(self)
        root.setSpacing(8)
        tip = QLabel("导入各学科的实验报告模板（.docx）。生成报告时按【课程名/任务标题 与 "
                     "文件名（匹配关键词）≥2 字公共子串】自动套用，命不中用『通用』模板；"
                     "任务「关联材料」里的模板优先。模板需含信息行（如『实验课程：』）"
                     "和章节标题（一、实验目的…），标题栏会按原格式复制并自动填已知信息。")
        tip.setWordWrap(True)
        tip.setObjectName("muted")
        root.addWidget(tip)

        self.lst = QListWidget()
        self.lst.setSelectionMode(QListWidget.SingleSelection)
        root.addWidget(self.lst, 1)

        row = QHBoxLayout()
        self.b_import = QPushButton("导入模板…")
        self.b_import.setProperty("accent", True)
        self.b_rename = QPushButton("改匹配关键词…")
        self.b_generic = QPushButton("设为通用模板")
        self.b_remove = QPushButton("移除所选")
        self.b_open = QPushButton("打开模板库")
        self.b_close = QPushButton("关闭")
        for b in (self.b_import, self.b_rename, self.b_generic,
                  self.b_remove, self.b_open):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(self.b_close)
        root.addLayout(row)

        self.b_import.clicked.connect(self._on_import)
        self.b_rename.clicked.connect(self._on_rename)
        self.b_generic.clicked.connect(self._on_generic)
        self.b_remove.clicked.connect(self._on_remove)
        self.b_open.clicked.connect(self._on_open_dir)
        self.b_close.clicked.connect(self.accept)

    def refresh(self):
        self.lst.clear()
        for name in self.list_templates():
            stem = os.path.splitext(name)[0]
            if any(k in stem.lower() for k in ("通用", "默认", "default", "common")):
                desc = "通用（兜底模板）"
            else:
                desc = "匹配关键词：%s" % stem
            it = QListWidgetItem("%s　——　%s" % (name, desc))
            it.setData(Qt.UserRole, name)
            self.lst.addItem(it)

    def _selected(self) -> str:
        it = self.lst.currentItem()
        return str(it.data(Qt.UserRole)) if it else ""

    def _on_import(self):
        src, _ = QFileDialog.getOpenFileName(
            self, "选择实验报告模板", "",
            "Word 模板 (*.doc *.docx);;所有文件 (*)")
        if not src:
            return
        default_kw = os.path.splitext(os.path.basename(src))[0]
        kw, ok = QInputDialog.getText(
            self, "匹配关键词",
            "课程名/任务标题与该关键词有 ≥2 字公共子串时自动套用：\n"
            "（写『通用』则作为兜底模板）", text=default_kw)
        if not ok:
            return
        sok, msg = self.import_file(src, kw)
        self.refresh()
        if not sok:
            QMessageBox.warning(self, "导入模板", msg)

    def _on_rename(self):
        name = self._selected()
        if not name:
            QMessageBox.information(self, "改匹配关键词", "请先在列表里选一个模板")
            return
        kw, ok = QInputDialog.getText(
            self, "改匹配关键词", "新的匹配关键词（写『通用』则作为兜底模板）：",
            text=os.path.splitext(name)[0])
        if not ok:
            return
        rok, msg = self.rename(name, kw)
        self.refresh()
        if not rok:
            QMessageBox.warning(self, "改匹配关键词", msg)

    def _on_generic(self):
        name = self._selected()
        if not name:
            QMessageBox.information(self, "设为通用模板", "请先在列表里选一个模板")
            return
        rok, msg = self.rename(name, "通用")
        self.refresh()
        if not rok:
            QMessageBox.warning(self, "设为通用模板", msg)

    def _on_remove(self):
        name = self._selected()
        if not name:
            QMessageBox.information(self, "移除模板", "请先在列表里选一个模板")
            return
        if QMessageBox.question(
                self, "移除模板", "确定移除模板『%s』？\n（只是从模板库移除，不影响原文件）"
                % name) != QMessageBox.Yes:
            return
        rok, msg = self.remove(name)
        self.refresh()
        if not rok:
            QMessageBox.warning(self, "移除模板", msg)

    def _on_open_dir(self):
        try:
            os.makedirs(self.lib, exist_ok=True)
        except Exception:
            pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(self.lib))
