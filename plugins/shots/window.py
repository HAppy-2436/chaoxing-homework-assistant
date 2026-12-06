# -*- coding: utf-8 -*-
"""真窗口截图：启动一个可见窗口 → 等到它就绪 → 只截该窗口本体。

为什么需要按「窗口标题」而不是按 PID 找窗口：
Windows 11 默认终端是 Windows Terminal，控制台窗口属于
WindowsTerminal.exe / OpenConsole.exe，**不属于**被启动的 powershell.exe；
因此 `window_rect_for_pid(子进程 pid)` 会返回 None（实测踩过）。
标题匹配则对 conhost / Windows Terminal / VS Code / Wireshark 都成立。

另一个实测结论：后台进程调用 `SetForegroundWindow` 常被系统拒绝，
截图会拍到上层的遮挡窗口。所以这里用 `SetWindowPos(HWND_TOPMOST)`
强制置顶后再截，截完恢复 `HWND_NOTOPMOST`。
"""
from __future__ import annotations

import os
import subprocess
import time

__all__ = [
    "NO_WINDOW", "shot_is_blank", "grab_shot", "window_rect_for_pid",
    "find_window_by_title", "window_text", "window_rect_for_title",
    "launch_and_shoot",
]

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # 后台进程绝不弹终端

_SWP_NOSIZE_NOMOVE_SHOW = 0x0001 | 0x0002 | 0x0040
_HWND_TOPMOST = -1
_HWND_NOTOPMOST = -2


def shot_is_blank(path: str) -> bool:
    """截图近似纯色 = 空窗口（假证据），用于剔除重截。"""
    try:
        from PIL import Image, ImageStat
        img = Image.open(path).convert("L")
        return ImageStat.Stat(img).stddev[0] < 2.5
    except Exception:
        return False


def grab_shot(path: str, bbox=None) -> bool:
    """截屏（bbox 给定时只截该区域）。"""
    try:
        from PIL import ImageGrab
        img = ImageGrab.grab(bbox=bbox) if bbox else ImageGrab.grab()
        img.save(path)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Win32 窗口查找
# ---------------------------------------------------------------------------
def _user32():
    import ctypes
    return ctypes.windll.user32


def _visible_windows() -> list:
    """[(hwnd, title)]：当前所有可见的顶层窗口。"""
    if os.name != "nt":
        return []
    try:
        import ctypes
        from ctypes import wintypes
        user32 = _user32()
        out = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        def enum(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            n = user32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            title = buf.value
            if title:
                out.append((hwnd, title))
            return True

        user32.EnumWindows(enum, 0)
        return out
    except Exception:
        return []


def find_window_by_title(needles) -> int:
    """按标题子串找可见顶层窗口的 hwnd（任意一个命中即返回），找不到返回 0。"""
    if isinstance(needles, str):
        needles = [needles]
    needles = [str(x) for x in (needles or []) if str(x)]
    if not needles:
        return 0
    for hwnd, title in _visible_windows():
        for n in needles:
            if n in title:
                return int(hwnd)
    return 0


def window_text(hwnd: int) -> str:
    if os.name != "nt" or not hwnd:
        return ""
    try:
        import ctypes
        user32 = _user32()
        n = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        return buf.value
    except Exception:
        return ""


def _rect_of(hwnd: int):
    try:
        import ctypes
        from ctypes import wintypes
        user32 = _user32()
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        if w < 100 or h < 100:
            return None
        return (rect.left, rect.top, rect.right, rect.bottom)
    except Exception:
        return None


def _topmost(hwnd: int, on: bool = True) -> None:
    """把窗口强制置顶（后台进程 SetForegroundWindow 常被拒，故用 TOPMOST）。"""
    if os.name != "nt":
        return
    try:
        user32 = _user32()
        user32.ShowWindow(hwnd, 3)          # SW_MAXIMIZE
        user32.SetWindowPos(hwnd, _HWND_TOPMOST if on else _HWND_NOTOPMOST,
                            0, 0, 0, 0, _SWP_NOSIZE_NOMOVE_SHOW)
        user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


def window_rect_for_title(needles, topmost: bool = True):
    """按标题找窗口并返回其矩形；同时置顶（截完记得调 _topmost(hwnd, False)）。"""
    hwnd = find_window_by_title(needles)
    if not hwnd:
        return None
    if topmost:
        _topmost(hwnd, True)
        time.sleep(0.6)
    return _rect_of(hwnd)


# 兼容旧接口：本机实验按 PID 找 Wireshark 等**自有窗口**的进程
def window_rect_for_pid(pid: int):
    """Windows：找该进程的可见主窗口，置顶并返回其矩形。

    注意：仅对"窗口属于该进程本身"的程序有效（Wireshark / VS Code 编辑器窗口）；
    控制台类（Windows Terminal / conhost）窗口不属于子进程，需用
    `window_rect_for_title()`。
    """
    if os.name != "nt" or not pid:
        return None
    try:
        import ctypes
        from ctypes import wintypes
        user32 = _user32()
        found = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        def enum(hwnd, _lparam):
            p = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
            if p.value == pid and user32.IsWindowVisible(hwnd):
                found.append(hwnd)
                return False
            return True

        user32.EnumWindows(enum, 0)
        if not found:
            return None
        hwnd = found[0]
        _topmost(hwnd, True)
        time.sleep(0.6)
        return _rect_of(hwnd)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 高层：启动可见窗口 → 等标题出现 → 截图
# ---------------------------------------------------------------------------
def launch_and_shoot(argv, title_needles, out_path: str, wait_s: float = 12.0,
                     extra_wait_s: float = 1.5, blank_retry: bool = True,
                     shot_by: str = "auto", settle_s: float = 0.0):
    """启动 argv 指向的可见窗口，等它就绪后只截该窗口。

    `shot_by` 决定"怎么认出我们的窗口"：
      - `title`：只按标题关键词匹配。适合**标题稳定**的程序（VS Code / Wireshark）。
      - `new`  ：按"启动后**新增**的顶层窗口"匹配。适合**标题会被改写**的程序——
                 `ssh -tt` 登录后远端 bash 会发转义序列把标题改成
                 `liyitong@主机: ~`，按标题找必然失手（实测踩过）。
      - `auto` ：两者都用，标题优先。
    `settle_s`：认出窗口后再等几秒（等 MOTD/输出画完再截），避免截到空窗口。
    返回 (ok, info)；info 带实际命中的标题，失败原因也如实记录。
    """
    if os.name != "nt":
        return False, "非 Windows 平台，窗口截图为 Windows 专有实现"
    if not argv:
        return False, "未提供启动命令"
    mode = str(shot_by or "auto").strip().lower()
    if mode not in ("auto", "title", "new"):
        mode = "auto"
    before = {h for h, _ in _visible_windows()}
    proc = None
    try:
        # CREATE_NEW_CONSOLE 是这里的关键：父进程（应用/后台任务）通常自带控制台，
        # 不指定该标志时控制台子进程会**继承**它、开不出新窗口，于是"找不到窗口"。
        # 同时不重定向 stdout/stderr——否则新窗口里看不到任何输出，截图就成了空壳。
        flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
        proc = subprocess.Popen(list(argv), creationflags=flags)
    except Exception as e:
        return False, "启动失败: %s" % e

    hwnd = 0
    deadline = time.time() + max(1.0, float(wait_s))
    while time.time() < deadline:
        if mode in ("auto", "title"):
            h = find_window_by_title(title_needles)
            if h:
                hwnd = h
                break
        if mode in ("auto", "new"):
            fresh = [h for h, _ in _visible_windows() if h not in before]
            if fresh:
                hwnd = fresh[0]
                break
        time.sleep(0.4)

    if not hwnd:
        try:
            proc.terminate()
        except Exception:
            pass
        why = ("按标题 %s" % title_needles) if mode == "title" else "按新增窗口"
        return False, "等不到%s的窗口（%.0fs 超时）" % (why, wait_s)

    title = window_text(hwnd)
    _topmost(hwnd, True)
    wait = max(0.5, float(extra_wait_s)) + max(0.0, float(settle_s))
    time.sleep(wait)
    bbox = _rect_of(hwnd)
    ok = bool(bbox) and grab_shot(out_path, bbox=bbox)
    if ok and blank_retry and shot_is_blank(out_path):
        time.sleep(2.5)
        bbox = _rect_of(hwnd)
        ok = bool(bbox) and grab_shot(out_path, bbox=bbox)
        if ok and shot_is_blank(out_path):
            ok = False
    _topmost(hwnd, False)
    if not ok:
        return False, "窗口已找到（%s）但截图失败或为空白" % title
    # 截完关掉本函数启动的进程，避免留下一堆终端窗口。
    # 注意：VS Code 这类"启动器 + 主程序"的结构，终止启动器不会关掉主窗口（保持连接环境）。
    try:
        proc.terminate()
    except Exception:
        pass
    return True, "已截图：%s" % (title or "(无标题)")
