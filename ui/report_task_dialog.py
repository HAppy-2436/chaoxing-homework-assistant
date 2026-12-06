# -*- coding: utf-8 -*-
"""实验报告/上传类作业的**唯一详情窗**。

## 为什么改成这个形状（2026-12-06 用户需求）

用户完成实验报告的流程是：

    本程序下载资料 → 交给 DSH 写报告 → 回来上传报告

所以本程序**不再生成报告、不再做实验、不再管模板**。报告类作业只剩
两个核心动作：**下载资料**、**上传报告**（外加"查看网页"）。

双击报告类作业 → 打开这个非模态详情窗（窗口不挡主界面，下载/上传的进度
横幅仍然看得到），四个按钮固定为：下载资料 / 查看网页 / 上传报告 / 关闭。

非模态是有意的：下载资料会再弹出课程资料清单（模态），如果详情窗本身也是
模态，就会形成"模态套模态"，下载进度和主窗口横幅都被挡在后面。
"""
from __future__ import annotations

import os
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QGridLayout, QHBoxLayout, QLabel,
                               QPushButton, QVBoxLayout)

from ui.deadline_display import deadline_cells


def _fmt_ts(ts) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts)))
    except Exception:
        return "—"


def _materials_info() -> tuple:
    """(目录, 已下载文件数)。课程资料是所有课共享的 data/course_files。"""
    try:
        from kernel.paths import DATA_DIR
        d = DATA_DIR / "course_files"
    except Exception:
        return "", 0
    if not d.exists():
        return str(d), 0
    n = 0
    try:
        for _root, _dirs, files in os.walk(str(d)):
            n += len(files)
    except Exception:
        pass
    return str(d), n


class ReportTaskDialog(QDialog):
    """报告类作业详情：下载资料 / 查看网页 / 上传报告 / 关闭。"""

    def __init__(self, win, task):
        super().__init__(win)
        self.win = win
        self.task = task
        self.setModal(False)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle("作业详情 · %s" % str(getattr(task, "title", "") or "")[:40])
        self.resize(640, 470)
        self._build()
        self.refresh_info()

    # ---------- UI ----------
    def _build(self):
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(10)

        self.lbl_title = QLabel()
        self.lbl_title.setObjectName("title")
        self.lbl_title.setWordWrap(True)
        v.addWidget(self.lbl_title)

        self.lbl_sub = QLabel()
        self.lbl_sub.setObjectName("muted")
        self.lbl_sub.setWordWrap(True)
        v.addWidget(self.lbl_sub)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(6)
        self._vals = {}
        for i, key in enumerate(("形式", "状态", "阶段", "截止", "剩余")):
            k = QLabel(key)
            k.setObjectName("muted")
            val = QLabel("—")
            val.setWordWrap(True)
            grid.addWidget(k, i, 0, Qt.AlignTop)
            grid.addWidget(val, i, 1)
            self._vals[key] = val
        v.addLayout(grid)

        self.lbl_materials = QLabel()
        self.lbl_materials.setObjectName("muted")
        self.lbl_materials.setWordWrap(True)
        v.addWidget(self.lbl_materials)

        self.lbl_submit = QLabel()
        self.lbl_submit.setObjectName("muted")
        self.lbl_submit.setWordWrap(True)
        v.addWidget(self.lbl_submit)

        hint = QLabel(
            "本程序不再生成实验报告。流程：① 下载资料 → ② 把资料和模板交给 DSH 写报告 "
            "→ ③ 回来点「上传报告」提交。")
        hint.setWordWrap(True)
        hint.setObjectName("muted")
        v.addWidget(hint)
        v.addStretch(1)

        row = QHBoxLayout()
        b_dl = QPushButton("下载资料")
        b_dl.setProperty("accent", True)
        b_dl.setToolTip("列出本课程『资料』栏里的文件（含子文件夹），下载到本地 "
                        "data/course_files（保留原文件夹结构），交给 DSH 用")
        b_dl.clicked.connect(self._on_download)
        b_web = QPushButton("查看网页")
        b_web.setToolTip("用自动化浏览器打开作业页（已登录超星）")
        b_web.clicked.connect(self._on_view)
        b_up = QPushButton("上传报告")
        b_up.setToolTip("选择或直接拖入一份已完成的报告文件（.docx/.pdf/.zip …），"
                        "上传并提交到这条作业")
        b_up.clicked.connect(self._on_upload)
        b_close = QPushButton("关闭")
        b_close.clicked.connect(self.close)
        row.addWidget(b_dl)
        row.addWidget(b_web)
        row.addStretch(1)
        row.addWidget(b_up)
        row.addWidget(b_close)
        v.addLayout(row)

    def refresh_info(self):
        t = self.task
        title = str(getattr(t, "title", "") or "")
        course = str(getattr(t, "course_name", "") or "—")
        self.lbl_title.setText(title)
        self.lbl_sub.setText(course)
        try:
            tt = self.win._task_type(t)
            type_label = getattr(tt, "label", None) or str(tt)
        except Exception:
            type_label = "—"
        self._vals["形式"].setText(str(type_label))
        self._vals["状态"].setText(str(getattr(t, "status_label", "") or "—"))
        self._vals["阶段"].setText(str(getattr(t, "stage_label", "") or "未作答"))
        try:
            cd, dl, _tip = deadline_cells(t)
            self._vals["截止"].setText(str(dl or "未设置"))
            self._vals["剩余"].setText(str(cd or "—"))
        except Exception:
            self._vals["截止"].setText("—")
            self._vals["剩余"].setText("—")

        d, n = _materials_info()
        self.lbl_materials.setText(
            "资料：%s 个文件%s\n目录：%s"
            % (n, "（已下载）" if n else "（还没下载过）", d or "—"))

        extra = getattr(t, "extra", None)
        rec = extra.get("report_submit") if isinstance(extra, dict) else None
        if isinstance(rec, dict) and rec:
            state = ("已提交（平台确认）" if rec.get("submitted")
                     else ("已提交（待确认）" if rec.get("unconfirmed")
                           else ("需人工验证码" if rec.get("need_captcha") else "未完成")))
            self.lbl_submit.setText(
                "最近提交：%s（%s，%s）"
                % (rec.get("name") or "—", state, _fmt_ts(rec.get("at"))))
        else:
            self.lbl_submit.setText("最近提交：还没有通过本程序提交过报告")

    # ---------- 四个动作 ----------
    def _on_download(self):
        try:
            self.win._m_course_files(self.task, preselect_all=True, download_only=True)
        except Exception as e:
            self.win._append_log("下载资料失败: " + str(e)[:120])

    def _on_view(self):
        try:
            self.win._open_report_task_in_browser(self.task)
        except Exception as e:
            self.win._append_log("查看网页失败: " + str(e)[:120])

    def _on_upload(self):
        try:
            self.win._open_report_upload_dialog(self.task)
        except Exception as e:
            self.win._append_log("打开上传面板失败: " + str(e)[:120])


def open_report_task_dialog(win, task):
    """打开（或复用）报告类作业详情窗。返回 dialog。"""
    old = getattr(win, "_report_dialog", None)
    if old is not None:
        try:
            old.close()
        except Exception:
            pass
    dlg = ReportTaskDialog(win, task)
    win._report_dialog = dlg

    def _closed(*_a):
        try:
            if getattr(win, "_report_dialog", None) is dlg:
                win._report_dialog = None
        except Exception:
            pass
    try:
        dlg.finished.connect(_closed)
        dlg.destroyed.connect(lambda *_a: _closed())
    except Exception:
        pass
    dlg.show()
    try:
        dlg.raise_()
        dlg.activateWindow()
    except Exception:
        pass
    return dlg
