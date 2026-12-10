# -*- coding: utf-8 -*-
"""超星学习通 · 作业自动化 v2 — 程序入口（阶段3 前后端分离）。

启动：双击 启动.bat（或 python main.py）——一个动作完成全部准备并拉起 GUI。
开机自启：注册 Run 键（plugins/autostart/），登录后以
`pythonw main.py --autostart` 静默常驻托盘（不弹主窗口）。
自检：`pythonw main.py --selfcheck`（离线构建主窗口后即退出，供启动回归测试）。
已在运行：再启动一次不会开第二份，也不弹"已在运行"提示，而是把已有主窗口
（含藏在托盘里的）直接调到最前 —— 见 kernel/single_instance.py。

架构（阶段3）：
- **后端** = `backend/`（Backend 组装 kernel+plugins，HomeworkAPI 是对外唯一门面；
  可 headless 运行：`python -m backend check|tasks|scan`，全程不 import PySide6）；
- **前端** = `ui/`（PySide6 外壳：主窗口/托盘/对话框），只消费 `HomeworkAPI`。

本文件现在不含任何业务装配逻辑 —— 那部分已全部搬进 `backend.Backend`。
`ui/` 只持有 `HomeworkAPI`（`be.api`），不 import `plugins.*`、不碰 Controller 内部。
"""
from __future__ import annotations
import ctypes
import os
import shutil
import sys
import signal
import traceback
from ctypes import wintypes

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# ---- pythonw 守卫：无控制台时 stdout/stderr 为 None，print 会炸且崩溃无痕 ----
# stderr 落到日志文件：即使静默崩溃也留线索（"啥也打不开"必须可诊断）。
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    try:
        _logdir = os.path.join(BASE_DIR, "data", "logs")
        os.makedirs(_logdir, exist_ok=True)
        sys.stderr = open(os.path.join(_logdir, "app.log"), "a", encoding="utf-8")
    except Exception:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon
from PySide6.QtCore import QTimer, QAbstractNativeEventFilter
from PySide6.QtGui import QFont

from backend import create_backend
from kernel.single_instance import (
    activate, activate_message_id, acquire as _si_acquire, force_foreground,
)
from ui.style import install_theme
from ui.main_window import MainWindow
from ui.tray import Tray


def _acquire_single_instance() -> bool:
    """Windows 命名互斥体：已有实例在跑返回 False。

    实现搬到 `kernel/single_instance.py`（bootstrap 也要用同一把锁），
    句柄由该模块持有，随进程存活。
    """
    return _si_acquire()


def _raise_main_window(win) -> None:
    """把主窗口从托盘/最小化/背后叫到最前。"""
    try:
        win.showNormal()
        win.raise_()
        win.activateWindow()
    except Exception:
        pass
    # Qt 的 activateWindow 常被 Windows 前台锁拒掉（只闪任务栏/留在别的窗口后面），
    # 补一次 AttachThreadInput 版的原生 SetForegroundWindow
    try:
        force_foreground(int(win.winId()))
    except Exception:
        pass


class _ActivateFilter(QAbstractNativeEventFilter):
    """常驻实例侧：收到第二实例的广播消息 → 把主窗口调到前台。

    为什么用原生事件过滤器：隐藏（托盘常驻）的顶层窗口照样收得到
    PostMessage 广播，而 Win32 从外面 ShowWindow 一个 Qt 隐藏窗口会绕过
    Qt 的可见性状态（容易画出空白）；让 Qt 自己 showNormal 才干净。
    """

    def __init__(self, win):
        super().__init__()
        self._win = win

    def nativeEventFilter(self, eventType, message):
        try:
            if bytes(eventType) in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                msg_id = activate_message_id()
                if msg_id:
                    addr = message if isinstance(message, int) else int(message)
                    msg = ctypes.cast(addr, ctypes.POINTER(wintypes.MSG)).contents
                    if int(msg.message) == msg_id:
                        _raise_main_window(self._win)
        except Exception:
            pass
        return False     # 不吞消息（Qt6 的 nativeEventFilter 返回 bool）


_ACTIVATE_FILTER = None   # 防止过滤器被 GC（注册后 Qt 不持有 Python 引用）


def _activate_existing() -> bool:
    """已有实例在跑 → 请它把窗口调出来，本进程静默退出。

    不再弹"已在运行"提示：用户双击快捷方式想要的是**窗口出来**，
    不是被告知"它已经在跑了"。
    """
    try:
        return activate()
    except Exception:
        return False


def _ensure_config_file() -> bool:
    """首次运行：没有 config.yaml 时从 example 复制一份（不含真实凭据）。

    公开仓库不附带 config.yaml；不复制的话 AppConfig 只有内存默认值，
    首次向导保存后会得到一份缺段落的残缺配置。
    """
    dst = os.path.join(BASE_DIR, "config.yaml")
    src = os.path.join(BASE_DIR, "config.example.yaml")
    try:
        if os.path.exists(dst) or not os.path.exists(src):
            return False
        shutil.copy2(src, dst)
        return True
    except Exception:
        return False


def main():
    autostart = "--autostart" in sys.argv   # 开机自启：静默常驻托盘
    selfcheck = "--selfcheck" in sys.argv   # 启动自检：构建完即退出（测试用）

    if selfcheck:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    elif not _acquire_single_instance():
        # 已有实例：让它把主窗口调到最前，本进程立刻静默退出。
        # 特意**不建 QApplication、不弹任何框**——旧版这里弹"已在运行"，
        # 用户要的是"窗口出来"，不是被教育一句。
        if not autostart:   # 自启撞上已运行实例 → 完全静默，不打扰
            _activate_existing()
        return

    created_config = False
    if not selfcheck and not os.environ.get("DSH_TEST_MODE"):
        created_config = _ensure_config_file()

    app = QApplication(sys.argv)
    app.setApplicationName("超星作业自动化")
    app.setQuitOnLastWindowClosed(False)   # 关窗不退出，常驻托盘
    install_theme(app)   # 强制浅色 palette + QSS + 菜单淡入（系统深色下也保持浅底深字）
    font = QFont("Microsoft YaHei", 10)
    app.setFont(font)

    # 阶段3（前后端分离）：后端装配全部搬到 backend.Backend —— 同一段逻辑
    # 现在 headless 也能跑（python -m backend check）。这里只做 Qt 侧的事。
    be = create_backend()
    api = be.api              # 前端唯一入口（ui/ 只认它）

    win = MainWindow(api)
    tray = Tray(win, api)
    win.tray = tray
    if created_config:
        win.log_msg("首次运行：已从 config.example.yaml 创建 config.yaml")

    # 第二实例"叫窗口"信号：装上监听器（托盘里藏着也能被叫到最前）
    global _ACTIVATE_FILTER
    _ACTIVATE_FILTER = _ActivateFilter(win)
    app.installNativeEventFilter(_ACTIVATE_FILTER)

    # 启动即加载缓存任务
    try:
        cached = api.load_cached_tasks()
        win._set_tasks(cached)
        win.log_msg(f"已加载 {len(cached)} 条历史任务")
    except Exception as e:
        win.log_msg(f"加载历史任务失败: {e}")

    # 启动宿主：跑各插件 start() 钩子 + 拉起注册的驻留 worker（提醒/监视等）
    try:
        be.start()
    except Exception as e:
        win.log_msg(f"插件启动异常（已隔离）: {e}")

    if selfcheck:
        # 自检通过：构建 Backend+Controller+主窗口+托盘 全链路无异常 → 正常退出
        be.stop()
        return

    # 优雅退出
    def _sig(*_):
        be.stop()
        app.quit()
    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)

    if autostart and QSystemTrayIcon.isSystemTrayAvailable():
        # 开机自启：不弹主窗口，仅托盘常驻（点托盘图标打开）
        win.hide()
        win.log_msg("已随开机自启动，程序常驻托盘（点托盘图标打开主界面）")
        try:
            tray.show_message("已随开机启动", "程序已常驻托盘，点图标打开主界面")
        except Exception:
            pass
    else:
        # 普通启动，或开机时系统托盘尚未就绪：显示主窗口，避免“进程在但没有入口”
        win.show()
        if autostart:
            win.log_msg("系统托盘暂不可用，已直接显示主窗口")
        else:
            win.log_msg("程序已启动，可最小化到托盘常驻运行")
    def _boot():
        """先看首次引导；用户完成/跳过后再走自动登录扫描。"""
        if not autostart:
            try:
                if win.maybe_show_onboarding():
                    return
            except Exception as e:
                win.log_msg("首次引导打开失败（跳过）: %s" % str(e)[:120])
        win._auto_start()

    try:
        QTimer.singleShot(1500, _boot)   # 启动后：引导 → 自动登录+扫描
    except Exception:
        pass
    sys.exit(app.exec())


if __name__ == "__main__":
    try:
        main()
    except Exception:
        tb = traceback.format_exc()
        try:
            with open(os.path.join(BASE_DIR, "data", "logs", "app.log"), "a",
                      encoding="utf-8") as f:
                f.write("\n[fatal] 启动失败:\n" + tb)
        except Exception:
            pass
        # 有图形环境就弹窗：绝不"啥也打不开"还不知道为什么
        try:
            app = QApplication.instance() or QApplication([])
            QMessageBox.critical(None, "启动失败",
                                 "程序启动出错，已记录到 data/logs/app.log。\n\n"
                                 + tb[-600:])
        except Exception:
            pass
        sys.exit(1)