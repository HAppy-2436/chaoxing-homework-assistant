# -*- coding: utf-8 -*-
"""实验步骤向导：一步一步指导完成实验，直到提供截图。

单按钮设计：核心只有「下一步 ▶」，每一步都是程序告诉你该干什么。
标 📸 的步骤需要截图；最后一步统一提供截图（可多张），完成后自动进报告。
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QPlainTextEdit,
    QFileDialog, QProgressBar, QWidget,
)


class ExperimentWizardDialog(QDialog):
    """plan={"needs_shots","reason","steps":[{title,guide,command,expect,shot}]}"""

    def __init__(self, plan: dict, task_title: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle("实验指导：" + str(task_title)[:40])
        self.resize(680, 560)
        self.plan = plan or {}
        self.steps = list(self.plan.get("steps") or [])
        self.shots = []
        self._i = 0

        v = QVBoxLayout(self)
        # 顶部：进度 + 标题
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        v.addWidget(self.bar)
        self.lbl_progress = QLabel("")
        self.lbl_progress.setObjectName("muted")
        v.addWidget(self.lbl_progress)
        self.lbl_title = QLabel("")
        f = QFont()
        f.setPointSize(13)
        f.setBold(True)
        self.lbl_title.setFont(f)
        self.lbl_title.setWordWrap(True)
        v.addWidget(self.lbl_title)

        # 中部：指导内容（大字、只读）
        self.txt = QPlainTextEdit()
        self.txt.setReadOnly(True)
        self.txt.setStyleSheet("font-size: 15px;")
        v.addWidget(self.txt, 1)

        # 命令框（等宽、可复制）
        self.lbl_cmd_title = QLabel("照着输入/执行：")
        v.addWidget(self.lbl_cmd_title)
        self.cmd_box = QPlainTextEdit()
        self.cmd_box.setReadOnly(True)
        self.cmd_box.setMaximumHeight(72)
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.Monospace)
        self.cmd_box.setFont(mono)
        self.cmd_box.setStyleSheet(
            "background:#1e1e2e; color:#9fe89f; padding:6px; border-radius:4px;")
        v.addWidget(self.cmd_box)

        self.lbl_expect = QLabel("")
        self.lbl_expect.setWordWrap(True)
        self.lbl_expect.setStyleSheet("color:#2a7d2a;")
        v.addWidget(self.lbl_expect)

        self.shot_hint = QLabel("这一步需要截图（做完这步截一张，最后一步统一提供）")
        self.shot_hint.setStyleSheet(
            "color:#b8860b; background:#fff6d9; padding:6px; border-radius:4px;")
        self.shot_hint.setWordWrap(True)
        v.addWidget(self.shot_hint)

        # 截图页：选择截图（该步的操作按钮）
        self.pick_btn = QPushButton("选择截图文件…（可多选）")
        self.pick_btn.clicked.connect(self._pick_shots)
        v.addWidget(self.pick_btn)
        self.lbl_shots = QLabel("")
        v.addWidget(self.lbl_shots)

        # 底部：核心按钮「下一步」（+上一步回看）
        bottom = QHBoxLayout()
        quit_btn = QPushButton("退出向导")
        quit_btn.setObjectName("muted")
        quit_btn.setStyleSheet("border:none; color:#888;")
        quit_btn.clicked.connect(self.reject)
        bottom.addWidget(quit_btn)
        bottom.addStretch(1)
        self.btn_prev = QPushButton("上一步")
        self.btn_prev.setMinimumHeight(38)
        self.btn_prev.setStyleSheet(
            "font-size:14px; padding:8px 18px; border-radius:6px;")
        self.btn_prev.clicked.connect(self._on_prev)
        bottom.addWidget(self.btn_prev)
        self.btn_next = QPushButton("下一步")
        self.btn_next.setMinimumHeight(38)
        self.btn_next.setStyleSheet(
            "font-size:15px; font-weight:bold; background:#1f6feb; color:white;"
            "border-radius:6px; padding:8px 28px;")
        self.btn_next.clicked.connect(self._on_next)
        bottom.addWidget(self.btn_next)
        v.addLayout(bottom)

        self._render()

    # ---------- 步进 ----------
    def _render(self):
        i, n = self._i, len(self.steps)
        total = n + 1   # steps + 截图页
        self.bar.setMaximum(total)
        self.bar.setValue(i + 1)
        if i < n:
            st = self.steps[i] or {}
            self.lbl_progress.setText("第 %d / %d 步" % (i + 1, total))
            self.lbl_title.setText(str(st.get("title") or ("步骤 %d" % (i + 1))))
            self.txt.setPlainText(str(st.get("guide") or "按材料完成这一步。"))
            cmd = str(st.get("command") or "").strip()
            self.cmd_box.setPlainText(cmd)
            self.cmd_box.setVisible(bool(cmd))
            self.lbl_cmd_title.setVisible(bool(cmd))
            self.lbl_expect.setText("预期：" + str(st.get("expect") or "完成后继续"))
            self.shot_hint.setVisible(bool(st.get("shot")))
            self.pick_btn.setVisible(False)
            self.lbl_shots.setVisible(False)
            self.btn_next.setText("下一步" if i < n - 1 else "下一步：完成")
        else:
            self.lbl_progress.setText("第 %d / %d 步（最后一步）" % (total, total))
            self.lbl_title.setText("提供实验截图")
            shot_steps = [str(s.get("title") or "") for s in self.steps if s.get("shot")]
            lines = ["把做实验过程中的截图提供给我（可多张），我会把它们插进报告文末：", ""]
            for t in shot_steps:
                lines.append(t)
            if not shot_steps:
                lines.append("（命令输出、软件界面、数据结果等画面）")
            lines += ["", "选完点右下角「完成」；图没截好可以先不选，之后用",
                      "『材料 → 结果页截图』补上。"]
            self.txt.setPlainText("\n".join(lines))
            self.cmd_box.setVisible(False)
            self.lbl_cmd_title.setVisible(False)
            self.lbl_expect.setText("")
            self.shot_hint.setVisible(False)
            self.pick_btn.setVisible(True)
            self.lbl_shots.setVisible(True)
            self.lbl_shots.setText("已选 %d 张" % len(self.shots))
            self.btn_next.setText("完成（不生成报告）")
        self.btn_prev.setVisible(self._i > 0)   # 首页无「上一步」

    def _on_next(self):
        if self._i < len(self.steps):
            self._i += 1
            self._render()
        else:
            self.accept()

    def _on_prev(self):
        """上一步：回看已完成的指导（进度不丢，下一步原路返回）。"""
        if self._i > 0:
            self._i -= 1
            self._render()

    def _pick_shots(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "选择实验截图", "",
            "图片 (*.png *.jpg *.jpeg *.bmp *.webp)")
        self.shots += [p for p in paths if p]
        self.lbl_shots.setText("已选 %d 张" % len(self.shots))
