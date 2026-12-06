# -*- coding: utf-8 -*-
"""系统托盘（需求7 + P2-5）：常驻托盘、动态菜单、通知点击跳转。

托盘菜单：今日待办(N) / 显示主界面 / 扫描 / 设置 / 暂停监视 / 通知中心 / 退出。
tooltip 动态显示"N 个任务 24h 内截止"；通知点击跳转到对应任务。

注意：QMenu/QAction 必须保存为实例属性（self.xxx），
否则会被 Python 垃圾回收，导致右键菜单不弹出（经典坑）。
"""
from __future__ import annotations
import time
from PySide6.QtGui import QIcon, QPixmap, QPainter, QColor, QAction, QCursor
from PySide6.QtWidgets import QSystemTrayIcon, QMenu, QApplication

from kernel.models import TaskStatus

_DONE = {TaskStatus.SUBMITTED, TaskStatus.GRADED}


def make_icon(size: int = 128) -> QIcon:
    """应用图标：蓝色渐变圆角方块 + 白色对勾（自动完成作业）。"""
    from PySide6.QtGui import QLinearGradient, QPen
    from PySide6.QtCore import Qt, QPointF
    pm = QPixmap(size, size)
    pm.fill(QColor(0, 0, 0, 0))
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    grad = QLinearGradient(0, 0, size, size)
    grad.setColorAt(0, QColor("#5b9cf8"))
    grad.setColorAt(1, QColor("#1d4ed8"))
    p.setBrush(grad)
    p.setPen(Qt.NoPen)
    m = size * 0.05
    p.drawRoundedRect(m, m, size - 2 * m, size - 2 * m, size * 0.24, size * 0.24)
    s = size / 128.0
    pen = QPen(QColor("#ffffff"), size * 0.10, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.drawLine(QPointF(36 * s, 68 * s), QPointF(56 * s, 88 * s))
    p.drawLine(QPointF(56 * s, 88 * s), QPointF(94 * s, 44 * s))
    p.end()
    return QIcon(pm)


class Tray(QSystemTrayIcon):
    def __init__(self, window, api, parent=None):
        super().__init__(parent)
        self.window = window
        self.api = api          # 后端门面（HomeworkAPI）
        self.setIcon(make_icon())
        self.setToolTip("超星学习通 · 作业自动化")
        self._last_task_id = ""   # P2-5：通知点击跳转目标
        self._build_menu()
        self.activated.connect(self._on_activate)
        self.messageClicked.connect(self._on_message_clicked)   # P2-5
        self.show()

    def _build_menu(self):
        # 全部保存为实例属性，避免垃圾回收导致右键菜单失效
        self.menu = QMenu()
        # **托盘只做"窗口 / 进程"级的事**（用户取舍 A）：
        #   今日待办(N) 瞥一眼 · 显示主界面 · 暂停监视 · 退出
        # 扫描作业 / 设置 / 通知中心 / 导出诊断包 全回齿轮与状态栏 ——
        # 审计发现托盘 8 项里 6 项与齿轮重复，那才是"乱"的来源。
        self.act_today = QMenu("今日待办(0)", self.menu)
        self.act_show = QAction("显示主界面", self)
        self.act_pause = QAction("暂停监视", self)
        self.act_pause.setCheckable(True)
        self.act_quit = QAction("退出", self)
        self.act_show.triggered.connect(self.show_window)
        self.act_pause.toggled.connect(self._pause)
        self.act_quit.triggered.connect(self.quit)
        self.menu.addMenu(self.act_today)
        self.menu.addAction(self.act_show)
        self.menu.addAction(self.act_pause)
        self.menu.addSeparator()
        self.menu.addAction(self.act_quit)
        self.setContextMenu(self.menu)
        self.menu.setStyleSheet(
            "QMenu{background:#1f2937;color:#e5e7eb;border:1px solid #374151;}"
            "QMenu::item{padding:6px 26px 6px 20px;color:#e5e7eb;}"
            "QMenu::item:selected{background:#3b82f6;color:#ffffff;}"
            "QMenu::separator{height:1px;background:#374151;margin:4px 8px;}"
        )

    def _extend_from_plugins(self):
        """把插件注册的托盘动作接进菜单。

        后端没注册任何托盘动作时静默跳过——内置菜单保持不变，
        StubAPI/单测场景行为与从前完全一致。
        """
        try:
            actions = list(self.api.plugin_tray_actions())
        except Exception:
            return
        if not actions:
            return
        self._plugin_actions = []     # 持有引用，防被 GC 后菜单失效
        self.menu.addSeparator()
        for spec in actions:
            try:
                act = QAction(spec.label, self)
                act.triggered.connect(lambda _=False, h=spec.handler: self._run_plugin_action(h))
                self.menu.addAction(act)
                self._plugin_actions.append(act)
            except Exception:
                continue

    def _run_plugin_action(self, handler):
        """执行插件托盘动作；失败弹通知，不让异常穿透 Qt 事件循环。"""
        try:
            handler(self.window, self.api)
        except Exception as e:
            try:
                self.show_message("操作失败", "插件动作失败：" + str(e)[:80])
            except Exception:
                pass

    # ---------- 动态 tooltip + 今日待办（P2-5） ----------
    @staticmethod
    def _is_done(t) -> bool:
        """已交/已评分 → 不算待办（status 可能是枚举或库里的字符串）。"""
        st = getattr(t, "status", None)
        return str(getattr(st, "value", st)).lower() in ("submitted", "graded")

    def update_summary(self, tasks):
        now = time.time()
        soon = []
        for t in tasks or []:
            ts = float(getattr(t, "deadline_ts", 0) or 0)
            if ts and 0 < ts - now <= 24 * 3600 and not self._is_done(t):
                soon.append(t)
        soon.sort(key=lambda x: float(getattr(x, "deadline_ts", 0) or 0))
        n = len(soon)
        self.setToolTip("超星学习通 · 作业自动化\n" +
                        ("%d 个任务 24h 内截止" % n if n else "今天没有临期任务"))
        self.act_today.setTitle("今日待办(%d)" % n)
        self.act_today.clear()
        if not soon:
            a = QAction("（24h 内没有临期任务）", self.menu)
            a.setEnabled(False)
            self.act_today.addAction(a)
            return
        for t in soon:
            hl = getattr(t, "hours_left", None)
            left = ("剩 %.1f 小时" % hl) if hl is not None else str(getattr(t, "deadline", ""))
            a = QAction("%s · %s" % (str(getattr(t, "title", ""))[:16], left), self.menu)
            a.triggered.connect(lambda _=False, tid=str(t.task_id): self.goto_task(tid))
            self.act_today.addAction(a)

    def goto_task(self, task_id: str):
        """P2-5：通知/待办点击 → 跳到对应任务。"""
        self.show_window()
        try:
            self.window._goto_task(str(task_id))
        except Exception as e:
            self.show_message("操作失败", "跳转任务失败：" + str(e)[:80])

    def _on_message_clicked(self):
        if self._last_task_id:
            self.goto_task(self._last_task_id)
        else:
            self.show_window()

    def _on_activate(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.show_window()
        elif reason == QSystemTrayIcon.Context:
            # 兜底：某些 Windows 环境 setContextMenu 不弹，这里手动弹
            self.menu.popup(QCursor.pos())

    def show_window(self):
        self.window.showNormal()
        self.window.raise_()
        self.window.activateWindow()

    def _scan(self):
        self.show_window()
        self.window._on_scan()

    def _settings(self):
        self.show_window()
        try:
            self.window._on_settings()
        except Exception as e:
            self.show_message("操作失败", "打开设置失败：" + str(e)[:80])

    def _pause(self, on: bool):
        try:
            self.window._on_pause_watch(bool(on))
        except Exception as e:
            # 失败：勾选回滚，别让开关显示假状态
            try:
                self.act_pause.blockSignals(True)
                self.act_pause.setChecked(not on)
                self.act_pause.blockSignals(False)
            except Exception:
                pass
            self.show_message("操作失败", "暂停监视切换失败：" + str(e)[:80])

    def _history(self):
        self.show_window()
        try:
            self.window._show_notifications()
        except Exception as e:
            self.show_message("操作失败", "打开通知历史失败：" + str(e)[:80])

    def show_message(self, title: str, msg: str, task_id: str = ""):
        """弹一条通知。

        **先走系统 Windows 通知**（`kernel.notify.send`：windows-toasts →
        win10toast → PowerShell 气泡）：只有这样，作业告警/提交确认/提交成功
        才会进 Windows 通知中心、在别的窗口也能看到。
        Qt 托盘气泡只作**最后兜底**——它只在"托盘图标存在且未被收进溢出区"时可见，
        而且窗口一关就可能谁也看不到（用户指出："通知本身就该走系统通道"）。
        点击跳转仍由应用内「通知中心」提供（原生通知点不进某条作业）。
        """
        self._last_task_id = str(task_id or "")
        try:
            from kernel.notify import send
            if send(str(title), str(msg)):
                return
        except Exception:
            pass
        self.showMessage(title, msg, self.icon(), 4000)

    def quit(self):
        """真正退出程序。"""
        try:
            self.api.shutdown()
        except Exception:
            pass
        self.hide()
        QApplication.instance().quit()
