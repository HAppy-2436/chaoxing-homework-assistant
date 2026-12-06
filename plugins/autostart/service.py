# -*- coding: utf-8 -*-
"""开机自启动（Windows）：写 HKCU Run 键，登录后自动常驻托盘（免管理员）。

- `enable()/disable()/status()`：开启/关闭/查询；
- 命令 = pythonw main.py --autostart（--autostart → 启动即隐藏到托盘）；
- 测试保护：offscreen（测试环境）下不写注册表，除非显式 DSH_UI_PERSIST=1。
"""
from __future__ import annotations
import os
import sys
from pathlib import Path

from kernel.paths import BASE_DIR

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "ChaoxingHomeworkAuto"


def _writable() -> bool:
    """offscreen（测试）下默认不写注册表；DSH_UI_PERSIST=1 显式开启。"""
    if os.environ.get("DSH_UI_PERSIST") == "1":
        return True
    return os.environ.get("QT_QPA_PLATFORM") != "offscreen"


def command() -> str:
    """自启动命令（带引号路径 + --autostart 隐藏启动）。"""
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    target = pyw if pyw.exists() else exe
    main_py = BASE_DIR / "main.py"
    return '"%s" "%s" --autostart' % (target, main_py)


def _winreg():
    import winreg
    return winreg


def enable() -> tuple:
    """开启开机自启。→ (ok, msg)。"""
    if sys.platform != "win32":
        return (False, "仅支持 Windows")
    if not _writable():
        return (True, "dry-run（测试环境，不写注册表）")
    try:
        winreg = _winreg()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, VALUE_NAME, 0, winreg.REG_SZ, command())
        return (True, "已开启开机自启动")
    except Exception as e:
        return (False, "开启失败: " + str(e))


def disable() -> tuple:
    """关闭开机自启。→ (ok, msg)。"""
    if sys.platform != "win32":
        return (False, "仅支持 Windows")
    if not _writable():
        return (True, "dry-run（测试环境，不写注册表）")
    try:
        winreg = _winreg()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as k:
            try:
                winreg.DeleteValue(k, VALUE_NAME)
            except FileNotFoundError:
                pass
        return (True, "已关闭开机自启动")
    except Exception as e:
        return (False, "关闭失败: " + str(e))


def status() -> bool:
    """是否已开启开机自启。"""
    if sys.platform != "win32":
        return False
    try:
        winreg = _winreg()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_READ) as k:
            winreg.QueryValueEx(k, VALUE_NAME)
        return True
    except Exception:
        return False