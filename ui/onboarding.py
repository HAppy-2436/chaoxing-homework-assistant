# -*- coding: utf-8 -*-
"""首次使用引导：账号、模型、基本偏好一次配好。

公开版第一次运行没有 ``config.yaml`` 时，主窗口会先弹这个向导；
配置完成后写回 ``config.yaml`` 并标记 ``ui.onboarding_done``。
设置入口在右下角齿轮 →「首次使用引导…」，可随时重看。
"""
from __future__ import annotations

import os

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

_LOGIN_MODES = (
    ("半自动（自动填账号，验证码手动过；推荐）", "semi"),
    ("全自动（含验证码自动处理，失败概率高）", "auto"),
    ("全手动（自己登录，程序只负责后续）", "manual"),
)


def _s(cfg, section: str, key: str, default: str = "") -> str:
    try:
        return str(cfg.get(section, key, default=default) or "")
    except Exception:
        return default


def needs_onboarding(api) -> bool:
    """是否需要首次引导。

    - 用户已经点过「完成/稍后配置」→ 不再打扰；
    - 账号和 API Key 都空 → 需要；
    - 只要配置了其中一个 → 不弹，避免已有配置的用户被重复打扰。
    """
    try:
        cfg = api.config
        if bool(cfg.get("ui", "onboarding_done", default=False)):
            return False
        account = _s(cfg, "account", "username").strip()
        key = _s(cfg, "llm", "api_key").strip()
        # 账号和 Key 都齐 → 老用户，不打扰；缺任一项都值得引导一次。
        if account and key:
            return False
        # 只用环境变量、不落盘的用户：账号也有才算齐全，否则仍引导登录。
        if account and (os.environ.get("DEEPSEEK_API_KEY")
                        or os.environ.get("DSH_LLM_API_KEY")):
            return False
        return True
    except Exception:
        return False


class FirstRunWizard(QDialog):
    """四页向导：使用须知 → 超星账号 → 大模型 → 偏好。"""

    def __init__(self, api, parent=None, win=None):
        super().__init__(parent)
        self.api = api
        self.win = win
        self._saved = False
        self.setWindowTitle("首次使用引导")
        self.setMinimumSize(680, 560)
        self._build()

    # ---------- 构建 ----------
    def _page(self, title: str, subtitle: str):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(18, 14, 18, 10)
        v.setSpacing(10)
        t = QLabel(title)
        t.setStyleSheet("font-size: 18px; font-weight: 700; color: #1f2937;")
        v.addWidget(t)
        if subtitle:
            s = QLabel(subtitle)
            s.setWordWrap(True)
            s.setStyleSheet("color: #6b7280;")
            v.addWidget(s)
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        form.setFormAlignment(Qt.AlignLeft | Qt.AlignTop)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)
        v.addLayout(form)
        v.addStretch(1)
        self.stack.addWidget(w)
        return w, form, v

    def _build(self):
        cfg = self.api.config
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 10, 12, 10)
        v.setSpacing(8)

        self.stack = QStackedWidget()
        v.addWidget(self.stack, 1)

        # 1. 使用须知
        w, _form, pv = self._page(
            "欢迎使用超星作业自动化",
            "这不是一个网页，而是跑在你电脑上的本地工具；账号、密码、API Key "
            "只保存在本机 config.yaml。",
        )
        tips = QLabel(
            "完成下面三项就可以用了：\n"
            "① 超星账号（也可稍后用已登录的浏览器会话）\n"
            "② 一个大模型 API（OpenAI 兼容接口）\n"
            "③ 是否启动后自动扫描、是否允许截止前自动提交"
        )
        tips.setWordWrap(True)
        pv.insertWidget(2, tips)
        note = QLabel(
            "⚠ 提交作业/考试可能违反学校或平台规定。自动提交不可逆，默认关闭；"
            "请先拿无关紧要的任务验证。"
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #b45309; background: #fffbeb; "
                           "border: 1px solid #fde68a; border-radius: 6px; padding: 8px;")
        pv.insertWidget(3, note)
        self.agree = QCheckBox("我已阅读并理解上述说明，使用风险由我自己承担")
        pv.insertWidget(4, self.agree)

        # 2. 账号
        w, form, _ = self._page(
            "超星账号",
            "密码会以明文保存在本机 config.yaml；程序不会上传它。"
            "如果你已经用浏览器登录过，也可以先留空，稍后手动登录。",
        )
        self.username = QLineEdit(_s(cfg, "account", "username"))
        self.username.setPlaceholderText("手机号 / 学号")
        self.password = QLineEdit(_s(cfg, "account", "password"))
        self.password.setEchoMode(QLineEdit.Password)
        self.password.setPlaceholderText("超星密码")
        self.login_mode = QComboBox()
        for label, val in _LOGIN_MODES:
            self.login_mode.addItem(label, val)
        cur = _s(cfg, "account", "login_mode", "semi") or "semi"
        idx = max(0, self.login_mode.findData(cur))
        self.login_mode.setCurrentIndex(idx)
        self.save_session = QCheckBox("保存登录态（下次启动不用重新登录）")
        self.save_session.setChecked(bool(cfg.get("account", "save_session", default=True)))
        form.addRow("账号", self.username)
        form.addRow("密码", self.password)
        form.addRow("登录方式", self.login_mode)
        form.addRow("", self.save_session)
        acc_note = QLabel("账号和密码要么都填，要么都先留空；只填一个会校验不过。")
        acc_note.setWordWrap(True)
        acc_note.setStyleSheet("color: #6b7280;")
        form.addRow("", acc_note)

        # 3. 大模型
        w, form, _ = self._page(
            "大模型 API",
            "程序通过 OpenAI 兼容接口生成答案。填你实际可用的地址和 Key；"
            "也可以留空 Key，改用环境变量 DEEPSEEK_API_KEY。",
        )
        self.base_url = QLineEdit(_s(cfg, "llm", "base_url", "https://api.deepseek.com"))
        self.base_url.setPlaceholderText("https://api.deepseek.com 或你的网关地址")
        self.api_key = QLineEdit(_s(cfg, "llm", "api_key"))
        self.api_key.setEchoMode(QLineEdit.Password)
        self.api_key.setPlaceholderText("留空则稍后配置 / 使用环境变量")
        self.model = QLineEdit(_s(cfg, "llm", "model", "deepseek-chat"))
        self.model.setPlaceholderText("deepseek-chat / gpt-4o-mini / 你的模型名")
        form.addRow("接口地址", self.base_url)
        form.addRow("API Key", self.api_key)
        form.addRow("模型名", self.model)
        llm_note = QLabel(
            "Key 只写入本机 config.yaml，不进日志、不会上传。"
            "不确定接口地址时，DeepSeek 可用 https://api.deepseek.com。"
        )
        llm_note.setWordWrap(True)
        llm_note.setStyleSheet("color: #6b7280;")
        form.addRow("", llm_note)

        # 4. 偏好
        w, _form, pv = self._page(
            "使用偏好",
            "这些之后都能在「设置」里改；不确定就保持默认。",
        )
        self.auto_scan = QCheckBox("启动后自动登录并扫描作业")
        self.auto_scan.setChecked(bool(cfg.get("startup", "auto_scan", default=True)))
        self.review = QCheckBox("提交前弹出答案审查（推荐）")
        self.review.setChecked(bool(cfg.get("solver", "review_before_submit", default=True)))
        self.rescue = QCheckBox("启用截止前自动提交（不可逆，默认关闭）")
        self.rescue.setChecked(bool(cfg.get("rescue", "enabled", default=False)))
        self.rescue_dry = QCheckBox("只提醒，不提交（先观察触发时机）")
        self.rescue_dry.setChecked(bool(cfg.get("rescue", "dry_run", default=True)))
        self.rescue_dry.setEnabled(self.rescue.isChecked())
        self.rescue.toggled.connect(self.rescue_dry.setEnabled)
        pv.insertWidget(2, self.auto_scan)
        pv.insertWidget(3, self.review)
        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setStyleSheet("color: #e5e7eb;")
        pv.insertWidget(4, line)
        pv.insertWidget(5, self.rescue)
        pv.insertWidget(6, self.rescue_dry)
        warn = QLabel("自动提交会在截止前替你交作业；没有人工复核，答案错了也会交。")
        warn.setWordWrap(True)
        warn.setStyleSheet("color: #b91c1c;")
        pv.insertWidget(7, warn)

        # footer
        row = QHBoxLayout()
        self.btn_skip = QPushButton("稍后配置")
        self.btn_skip.clicked.connect(self._skip)
        self.btn_back = QPushButton("上一步")
        self.btn_back.clicked.connect(self._back)
        self.btn_next = QPushButton("下一步")
        self.btn_next.setDefault(True)
        self.btn_next.clicked.connect(self._next)
        row.addWidget(self.btn_skip)
        row.addStretch(1)
        row.addWidget(self.btn_back)
        row.addWidget(self.btn_next)
        v.addLayout(row)
        self._update_nav()

    # ---------- 导航 ----------
    def _update_nav(self):
        i = self.stack.currentIndex()
        self.btn_back.setEnabled(i > 0)
        self.btn_next.setText("完成" if i == self.stack.count() - 1 else "下一步")

    def _back(self):
        i = self.stack.currentIndex()
        if i > 0:
            self.stack.setCurrentIndex(i - 1)
            self._update_nav()

    def _next(self):
        i = self.stack.currentIndex()
        if i < self.stack.count() - 1:
            if i == 0 and not self.agree.isChecked():
                QMessageBox.information(self, "先确认使用须知",
                                        "请先勾选「我已阅读并理解上述说明」。")
                return
            self.stack.setCurrentIndex(i + 1)
            self._update_nav()
            return
        self._finish()

    # ---------- 保存 ----------
    def _finish(self):
        if not self.agree.isChecked():
            QMessageBox.warning(self, "还未确认", "请先勾选使用须知。")
            return
        u = self.username.text().strip()
        p = self.password.text()
        if bool(u) != bool(p):
            QMessageBox.warning(self, "账号不完整",
                                "账号和密码要么都填，要么都留空稍后配置。")
            return
        key = self.api_key.text().strip()
        if not key and (self.base_url.text().strip() or self.model.text().strip()):
            ans = QMessageBox.question(
                self, "未填写 API Key",
                "没有填 API Key，扫描后无法自动作答（之后可在设置里补）。\n仍要保存吗？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ans != QMessageBox.Yes:
                self.stack.setCurrentIndex(2)
                self._update_nav()
                return
        cfg = self.api.config
        cfg.set("account", "login_mode", self.login_mode.currentData())
        cfg.set("account", "username", u)
        cfg.set("account", "password", p)
        cfg.set("account", "save_session", self.save_session.isChecked())
        cfg.set("llm", "base_url", self.base_url.text().strip())
        cfg.set("llm", "api_key", key)
        cfg.set("llm", "model", self.model.text().strip())
        cfg.set("startup", "auto_scan", self.auto_scan.isChecked())
        cfg.set("solver", "review_before_submit", self.review.isChecked())
        cfg.set("rescue", "enabled", self.rescue.isChecked())
        cfg.set("rescue", "dry_run", self.rescue_dry.isChecked())
        cfg.set("ui", "onboarding_done", True)
        try:
            ok = bool(self.api.save_config())
        except Exception as e:
            ok = False
            self._err = str(e)
        if not ok:
            QMessageBox.warning(self, "保存失败",
                                "配置没有写进 config.yaml，请检查文件权限。")
            return
        self._saved = True
        if self.win is not None:
            try:
                self.win._refresh_conn_label()
                self.win._append_log("首次配置已保存")
            except Exception:
                pass
        self.accept()
        if self.win is not None and self.auto_scan.isChecked():
            QTimer.singleShot(0, self.win._auto_start)

    def _skip(self):
        """稍后配置：标记已看过，不再每次启动都弹；设置里可重新打开。"""
        try:
            self.api.config.set("ui", "onboarding_done", True)
            self.api.save_config()
        except Exception:
            pass
        if self.win is not None:
            try:
                self.win._append_log("已跳过首次引导；可随时在齿轮菜单里重新打开")
            except Exception:
                pass
        self.accept()
