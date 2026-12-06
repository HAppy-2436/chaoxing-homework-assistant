# -*- coding: utf-8 -*-
"""单实例互斥 + "把已在运行的窗口调到前台"（纯 ctypes，不依赖 Qt）。

两个机制，各解决一件事：

1. **命名互斥体** `Global\\ChaoxingHomeworkAuto_SI`
   防多开：开机自启（`pythonw main.py --autostart` 常驻托盘）撞上手动双击时，
   后启动的进程必须退出，不能开出两份常驻托盘。

2. **"叫窗口"信号：第二实例 → 常驻实例**
   用户双击快捷方式时如果程序已在跑（很可能藏在托盘里），正确行为是**把已有的
   主窗口调到最前**，而不是弹一个"已在运行"对话框。做法是用
   `RegisterWindowMessageW` 注册一个全局窗口消息，第二实例
   `PostMessageW(HWND_BROADCAST, msg)`；常驻实例在 Qt 原生事件过滤器里收到后
   调 `showNormal/raise_/activateWindow`。

为什么不走 QLocalServer/QLocalSocket：
- `bootstrap.py`（控制台引导，此刻连 PySide6 都还没检查）也要能发这个信号；
  纯 ctypes 广播不用拉起 Qt，也不涉及管道生命周期/残留；
- 隐藏（托盘）的**顶层**窗口一样会收到 PostMessage 广播 → 托盘里的程序也能被叫出来。

为什么还要 `AllowSetForegroundWindow(ASFW_ANY)`：
Windows 前台规则下，非前台进程直接调 `SetForegroundWindow`/`activateWindow`
往往只闪一下任务栏。第二实例是用户点击拉起的（持有前台权限），先把这个权限
让渡给常驻实例，它才真的能把窗口顶到最前。再叠一层
`FindWindowW` + `ShowWindow/SetForegroundWindow` 兜底：即使对方是**旧版本**实例
（没有装监听器）也能被叫出来。

非 Windows 平台：`acquire()` 恒 True（不做单实例限制），其余函数安全空转。
"""
from __future__ import annotations

import ctypes
import os
import sys
import time

# 与 tools/restart_app.py 共用（本测试 test_single_instance_activate.py 会断言一致）
MUTEX_NAME = "Global\\ChaoxingHomeworkAuto_SI"

# 主窗口标题（ui/main_window.py 里 setWindowTitle 的那个）
WINDOW_TITLE = "超星学习通 · 作业自动化"

# 全局唯一窗口消息名（RegisterWindowMessageW：同名 → 同 ID，跨进程可用）
ACTIVATE_MESSAGE = "ChaoxingHomeworkAuto_ACTIVATE_v1"

_IS_WIN = sys.platform == "win32"
_MUTEX = None            # 互斥体句柄：必须全局存活，否则句柄一关锁就没了
_K32 = None
_U32 = None

ERROR_ALREADY_EXISTS = 183
ERROR_FILE_NOT_FOUND = 2
HWND_BROADCAST = 0xFFFF
ASFW_ANY = 0xFFFFFFFF
SW_SHOW = 5
SW_RESTORE = 9


# --------------------------------------------------------------------------
# DLL 绑定（显式 restype/argtypes：默认 c_int 会把 64 位句柄截断成 32 位）
# --------------------------------------------------------------------------
def _kernel32():
    global _K32
    if _K32 is None:
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateMutexW.restype = wintypes.HANDLE
        k.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        k.OpenMutexW.restype = wintypes.HANDLE
        k.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        k.CloseHandle.restype = wintypes.BOOL
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.GetCurrentThreadId.restype = wintypes.DWORD
        k.GetCurrentThreadId.argtypes = []
        _K32 = k
    return _K32


def _user32():
    global _U32
    if _U32 is None:
        from ctypes import wintypes
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.RegisterWindowMessageW.restype = wintypes.UINT
        u.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        u.PostMessageW.restype = wintypes.BOOL
        u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                   wintypes.WPARAM, wintypes.LPARAM]
        u.AllowSetForegroundWindow.restype = wintypes.BOOL
        u.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
        u.FindWindowW.restype = wintypes.HWND
        u.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        u.IsWindowVisible.restype = wintypes.BOOL
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.IsIconic.restype = wintypes.BOOL
        u.IsIconic.argtypes = [wintypes.HWND]
        u.ShowWindow.restype = wintypes.BOOL
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.SetForegroundWindow.restype = wintypes.BOOL
        u.SetForegroundWindow.argtypes = [wintypes.HWND]
        u.GetForegroundWindow.restype = wintypes.HWND
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.AttachThreadInput.restype = wintypes.BOOL
        u.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        u.BringWindowToTop.restype = wintypes.BOOL
        u.BringWindowToTop.argtypes = [wintypes.HWND]
        _U32 = u
    return _U32


# --------------------------------------------------------------------------
# 1) 互斥体：防多开
# --------------------------------------------------------------------------
def acquire() -> bool:
    """创建/打开单实例互斥体。已有实例在跑 → 返回 False（调用方应退出）。

    句柄保存在模块级 `_MUTEX`，进程活着锁就在；进程死亡（含崩溃）系统自动释放。
    """
    global _MUTEX
    if not _IS_WIN:
        return True
    try:
        k = _kernel32()
        h = k.CreateMutexW(None, False, MUTEX_NAME)
        if not h:
            return True                      # 拿不到锁：宁可放行，也别把用户挡在门外
        _MUTEX = h
        return ctypes.get_last_error() != ERROR_ALREADY_EXISTS
    except Exception:
        return True


def is_running() -> bool:
    """是否已有实例在跑（只探锁，不创建、不干扰对方）。"""
    if not _IS_WIN:
        return False
    try:
        k = _kernel32()
        h = k.OpenMutexW(0x00100000, False, MUTEX_NAME)   # SYNCHRONIZE
        if not h:
            # 打开失败：只有"不存在"才算没在跑（权限不足等一律按在跑处理）
            return ctypes.get_last_error() != ERROR_FILE_NOT_FOUND
        k.CloseHandle(h)
        return True
    except Exception:
        return False


# --------------------------------------------------------------------------
# 2) "把已有窗口调到前台"
# --------------------------------------------------------------------------
def activate_message_id() -> int:
    """注册（或取回）全局窗口消息 ID；失败返回 0。"""
    if not _IS_WIN:
        return 0
    try:
        return int(_user32().RegisterWindowMessageW(ACTIVATE_MESSAGE)) or 0
    except Exception:
        return 0


def broadcast_activate() -> bool:
    """向所有顶层窗口广播"把主窗口调出来"（常驻实例的监听器负责响应）。"""
    if not _IS_WIN:
        return False
    msg = activate_message_id()
    if not msg:
        return False
    try:
        return bool(_user32().PostMessageW(HWND_BROADCAST, msg, 0, 0))
    except Exception:
        return False


def allow_set_foreground() -> bool:
    """把本进程的前台权限让渡出去（ASFW_ANY），让对方能真的顶到最前。"""
    if not _IS_WIN:
        return False
    try:
        return bool(_user32().AllowSetForegroundWindow(ASFW_ANY))
    except Exception:
        return False


def find_main_window() -> int:
    """按标题找主窗口句柄（隐藏的托盘窗口同样能找到）；没有则 0。"""
    if not _IS_WIN:
        return 0
    try:
        return int(_user32().FindWindowW(None, WINDOW_TITLE)) or 0
    except Exception:
        return 0


def _force_foreground(hwnd: int) -> bool:
    """Win32 兜底：最小化就还原、隐藏就显示，然后顶到最前。"""
    if not _IS_WIN or not hwnd:
        return False
    try:
        u = _user32()
        if u.IsIconic(hwnd):
            u.ShowWindow(hwnd, SW_RESTORE)
        elif not u.IsWindowVisible(hwnd):
            u.ShowWindow(hwnd, SW_SHOW)
        u.BringWindowToTop(hwnd)
    except Exception:
        pass
    return force_foreground(hwnd)


def force_foreground(hwnd: int) -> bool:
    """把窗口真正顶到最前（拿到前台焦点），失败返回 False。

    为什么不能只调 SetForegroundWindow：Windows 前台锁会拒掉"非前台进程"的
    请求——结果窗口是刷出来了，却**留在当前窗口后面**（实测：浏览器仍在前台，
    用户根本看不到作业界面）。这里用 AttachThreadInput 把本线程挂到当前前台
    线程的输入队列上，前台锁就绕过了；用完立刻脱钩（异常路径也脱）。
    """
    if not _IS_WIN or not hwnd:
        return False
    u = _user32()
    k = _kernel32()
    fg, tgt, cur, attached = 0, 0, 0, False
    try:
        fg = int(u.GetForegroundWindow() or 0)
        cur = int(k.GetCurrentThreadId())
        if fg:
            tgt = int(u.GetWindowThreadProcessId(fg, None))
        if fg and tgt and tgt != cur:
            attached = bool(u.AttachThreadInput(cur, tgt, True))
        ok = bool(u.SetForegroundWindow(hwnd))
        if not ok:
            ok = bool(u.SetForegroundWindow(hwnd))     # 挂上输入队列后补一次
        return ok
    except Exception:
        return False
    finally:
        if attached:
            try:
                u.AttachThreadInput(cur, tgt, False)
            except Exception:
                pass


def activate(timeout_s: float = 2.0, poll_s: float = 0.2) -> bool:
    """请已在运行的实例把主窗口调到最前；没有任何实例/窗口时返回 False。

    三条路一起上（谁先成谁算）：
    1. 广播消息 → 新版本实例自己 `showNormal/raise_/activateWindow`（托盘里
       隐藏的窗口只有 Qt 自己 show 才能正确重绘，这是主路径）；
    2. Win32 兜底：找到窗口就还原/显示并 `SetForegroundWindow`（对方是旧版本、
       没有监听器时也有救）；
    3. 对方还在启动（窗口尚未创建）→ 每 `poll_s` 重试一次，最多 `timeout_s`。
    """
    if not _IS_WIN or not is_running():
        return False
    allow_set_foreground()
    deadline = time.monotonic() + max(0.0, float(timeout_s))
    done = False
    while True:
        if broadcast_activate():
            done = True
        hwnd = find_main_window()
        if hwnd:
            _force_foreground(hwnd)
            return True
        if done or time.monotonic() >= deadline:
            return done
        time.sleep(max(0.05, float(poll_s)))


if __name__ == "__main__":     # 手工排查用：python -m kernel.single_instance
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    print("平台            :", sys.platform, os.name)
    print("互斥体          :", MUTEX_NAME)
    print("已有实例在跑    :", is_running())
    print("激活消息 ID     :", activate_message_id())
    print("主窗口句柄      :", find_main_window())
    print("唤起已有窗口    :", activate())
