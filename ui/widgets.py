# -*- coding: utf-8 -*-
"""主窗口共享的小控件与纯工具：可排序表格项、可点击原图缩略图、日志配色。"""
from __future__ import annotations
import html
import time

from PySide6.QtCore import Qt, Signal, QTimer, QEvent
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton,
                               QSizePolicy, QTableWidgetItem)


class SortItem(QTableWidgetItem):
    """按自定义排序键（Qt.UserRole+1）排序的表格项。"""
    def __lt__(self, other):
        try:
            a = self.data(Qt.UserRole + 1)
            b = other.data(Qt.UserRole + 1)
            if a is None or b is None:
                return super().__lt__(other)
            return a < b
        except Exception:
            return super().__lt__(other)


class _Thumb(QLabel):
    """题目原图缩略图：点击用系统看图器打开原图（谨慎持有，勿在 worker 线程创建）。"""
    clicked = Signal(str)

    def __init__(self, path: str, parent=None):
        super().__init__(parent)
        self.path = path
        pm = QPixmap(path)
        if not pm.isNull():
            self.setPixmap(pm.scaledToWidth(340, Qt.SmoothTransformation))
        else:
            self.setText("（图片无法加载：" + path + "）")
        self.setStyleSheet("border:1px solid #dfe3ea;background:#fff;padding:2px")
        self.setToolTip(path + "\n点击用系统看图器打开原图")
        self.setCursor(Qt.PointingHandCursor)

    def mousePressEvent(self, e):
        self.clicked.emit(self.path)
        super().mousePressEvent(e)


# 可读别名（类名保留下划线前缀 _Thumb 以兼容历史测试/对类名的引用）。
Thumb = _Thumb


def log_color(s: str) -> str:
    """日志配色：失败/告警红、成功绿、其余默认。"""
    t = str(s)
    if ("失败" in t or "出错" in t or "错误" in t or "取消" in t or "已取消" in t
            or "警告" in t or "注意" in t or "未成功" in t):
        return "#C62828"
    if ("成功" in t or "完成" in t):
        return "#2E7D32"
    return ""


def timestamped(msg: str) -> str:
    return "[" + time.strftime("%H:%M:%S") + "] " + str(msg)


class ElidedLabel(QLabel):
    """**单行**标签：宽度不够时右侧出省略号，完整文本进 tooltip。

    为什么需要它（用户报障"进度条百分比文字显示不全"顺带发现）：日志列头那行
    "步骤 2/2：回填网页并提交 · 3/10 · 已运行 12 分 5 秒 · ⚠ 可能卡住" 用
    `wordWrap=True` 的 QLabel 承载时，会**换行成 3~5 行**：列头被撑高一大截，
    抢走的正是用户要看的日志区（而且行高左右跳，看着像布局坏了）。

    现在：固定一行，超宽出省略号；`text()` 仍返回**完整文本**（脚本/测试/复制都拿到全文），
    悬停时 tooltip 也是全文。
    """

    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self._full = ""
        self.setText(text)

    def setText(self, text):                     # noqa: N802 —— Qt 命名
        self._full = "" if text is None else str(text)
        self.setToolTip(self._full)
        self._refresh()

    def text(self):                              # noqa: N802
        """返回**完整文本**（显示层才做省略）。"""
        return self._full

    def fullText(self) -> str:                   # noqa: N802
        return self._full

    def resizeEvent(self, e):                    # noqa: N802
        super().resizeEvent(e)
        self._refresh()

    def changeEvent(self, e):                    # noqa: N802 —— 字体变化后重新裁
        super().changeEvent(e)
        try:
            if e.type() == QEvent.FontChange:
                self._refresh()
        except Exception:
            pass

    def _refresh(self):
        fm = self.fontMetrics()
        w = max(0, int(self.width()) - 2)
        if w <= 0:
            super().setText(self._full)          # 还没布局出来：先给全文，布局后再裁
            return
        super().setText(fm.elidedText(self._full, Qt.ElideRight, w))


# 说明：这里曾有一个 `JobProgress`（QProgressDialog）运行进度框。
# 它被**删除**了，不是改名：主窗口日志列头那一行本来就有「步骤 + 百分比 +
# 进度条 + 已运行时长 + 取消任务」，弹窗只是把同一份信息说了第二遍，
# 还额外带来三个问题（模态挡窗口、弹窗内百分比被全局 QSS 压扁、窗口要管显隐）。
# 用户拍板"这弹窗没必要，就开始任务后直接用主页面那个进度条"，于是整条撤掉。
# 现在的运行状态只有一个显示点：`ui/mixins/progress.py` 的 `_update_run_label()`。


# --------------------------------------------------------------------------
# 非模态横幅（Banner）——替代"干完活必弹一个模态框"的旧交互
# --------------------------------------------------------------------------
_BANNER_STYLES = {
    # 图标一律用纯文字（不用 emoji/图形符号：混在中文里视觉不统一）
    # 带方括号是为了跟正文分开——否则"完成《XX》答案已回填"会被读成一句话。
    "info":    ("#e8f1ff", "#c7dbff", "#1d4ed8", "[提示]"),
    "success": ("#e9f8ee", "#bfe6cb", "#15803d", "[完成]"),
    "warn":    ("#fff7e6", "#f5dfae", "#b45309", "[注意]"),
    "error":   ("#fdecec", "#f3c2c2", "#b91c1c", "[错误]"),
    # "danger" 是调用点一直在用的说法（扫描失败/登录失败），以前没有对应键 →
    # `get(level, info)` 把它渲染成**蓝色「提示」**：失败了却长得像一句中性提醒，
    # 正是"出问题看不出来"的一部分。这里显式别名到 error 配色。
    "danger":  ("#fdecec", "#f3c2c2", "#b91c1c", "[错误]"),
}


class Banner(QFrame):
    """一条可关闭的状态横幅：图标 + 文字 + 可选动作按钮 + 关闭。

    - 默认 6 秒后自动淡出（`autohide_ms=0` 表示常驻直到用户处理）。
    - `action_cb` 存在时显示动作按钮（如「查看详情 / 清除」）。
    - 不抢焦点、不阻塞——这是它相对 QMessageBox 的全部意义。
    """

    closed = Signal()
    action_clicked = Signal()

    def __init__(self, text, level="info", action_label="", action_cb=None,
                 autohide_ms=6000, parent=None):
        super().__init__(parent)
        self.setObjectName("banner")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        bg, border, fg, icon = _BANNER_STYLES.get(str(level), _BANNER_STYLES["info"])
        self.setStyleSheet(
            "QFrame#banner{background:%s;border:1px solid %s;border-radius:8px;}"
            "QFrame#banner QLabel{color:%s;background:transparent;}" % (bg, border, fg))

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 7, 8, 7)
        lay.setSpacing(8)
        self.icon = QLabel(icon)
        lay.addWidget(self.icon)
        self.text = QLabel(str(text))
        self.text.setWordWrap(True)
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.text, 1)
        self.btn_action = None
        if action_label and action_cb is not None:
            self.btn_action = QPushButton(str(action_label))
            self.btn_action.setObjectName("bannerAction")
            self.btn_action.setStyleSheet(
                "QPushButton#bannerAction{background:transparent;border:1px solid %s;"
                "color:%s;border-radius:6px;padding:3px 10px;font-weight:600;}"
                "QPushButton#bannerAction:hover{background:%s;color:#ffffff;}"
                % (fg, fg, fg))
            self.btn_action.setCursor(Qt.PointingHandCursor)

            def _act():
                try:
                    action_cb()
                except Exception:
                    pass
                self.action_clicked.emit()
                self.dismiss()
            self.btn_action.clicked.connect(_act)
            lay.addWidget(self.btn_action)
        self.btn_close = QPushButton("✕")
        self.btn_close.setObjectName("bannerClose")
        self.btn_close.setFixedSize(22, 22)
        self.btn_close.setToolTip("关闭此提示")
        self.btn_close.setCursor(Qt.PointingHandCursor)
        self.btn_close.setStyleSheet(
            "QPushButton#bannerClose{background:transparent;border:none;color:%s;"
            "font-size:13px;}" "QPushButton#bannerClose:hover{background:%s;border-radius:11px;}"
            % (fg, border))
        self.btn_close.clicked.connect(self.dismiss)
        lay.addWidget(self.btn_close)

        if autohide_ms and autohide_ms > 0:
            self._timer = QTimer(self)
            self._timer.setSingleShot(True)
            self._timer.timeout.connect(self.dismiss)
            self._timer.start(int(autohide_ms))

    def dismiss(self):
        try:
            self.hide()
            self.setParent(None)
            self.deleteLater()
        except Exception:
            pass
        self.closed.emit()


def append_runtime_log(widget, msg: str):
    """向只读 QPlainTextEdit 追加一条带时间戳/配色日志（必须在 GUI 线程调用）。"""
    line = timestamped(msg)
    color = log_color(line)
    if color:
        widget.appendHtml('<span style="color:%s">%s</span>' % (
            color, html.escape(line).replace("\n", "<br>")))
    else:
        widget.appendPlainText(line)