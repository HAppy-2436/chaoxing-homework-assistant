# -*- coding: utf-8 -*-
"""通知投递：**系统的 Windows 通知**是唯一投递通道，应用内部的只是"回看历史"。

## 为什么要有这个模块

原来有**两套**通知实现，各自演化：

- `plugins/reminder/service.py::_notify_windows`：真正的 Windows 原生通知
  （`windows-toasts` → `win10toast` → PowerShell 托盘气泡，三级回退）——
  **只有截止提醒用它**；
- `ui/tray.py::show_message` → `QSystemTrayIcon.showMessage`（Qt 托盘气泡）——
  作业告警 / 提交确认 / 提交成功 / 托盘菜单报错 / 诊断包导出，全走这条。

后果：同一件"要打扰你的事"，提醒走系统通知（能在别的窗口看到、进 Windows 通知中心），
其它只弹一个 Qt 气泡（窗口一关、图标一收进溢出区就可能谁也看不见）。
用户的判断是对的：**消息通知本身就该走 Windows 通知通道，而不是应用自己的通道。**

所以把原生投递收到这里，`reminder` 与 `ui` 共用一份；应用内的"通知中心"降级为
**历史回看**（原生通知点掉就没了、且原生通知点不进"某条作业"）。

## 约定

- `send(title, message) -> bool`：发一条 Windows 通知，成功 True；**永不抛**。
- `set_backend(fn)`：注入实现（测试用，避免真弹窗/真起进程）。
- 测试进程（`kernel.paths.test_mode()`）**不启用 PowerShell 兜底**：
  它会起子进程、还会 Sleep 7 秒，测试里既慢又脏。
"""
from __future__ import annotations

from typing import Callable, Optional

_APP_NAME = "超星学习通自动化"
_backend: Optional[Callable[[str, str], bool]] = None


def set_backend(fn: Optional[Callable[[str, str], bool]]) -> None:
    """注入投递实现（测试/自检用）。传 None 恢复默认。"""
    global _backend
    _backend = fn if callable(fn) else None


def _in_test() -> bool:
    try:
        from kernel.paths import test_mode
        return bool(test_mode())
    except Exception:
        return False


def _send_powershell_balloon(title: str, message: str) -> bool:
    """最后兜底：PowerShell 起一个临时托盘图标 + ShowBalloonTip。

    **只在真机启用**：它会起子进程并 Sleep 7 秒（保持气泡可见），
    在测试进程里既慢又会污染（所以测试模式直接判失败，让调用方走自己的兜底）。
    """
    if _in_test():
        return False
    try:
        import subprocess
        import base64
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "Add-Type -AssemblyName System.Drawing; "
            "$ni = New-Object System.Windows.Forms.NotifyIcon; "
            "$ni.Icon = [System.Drawing.SystemIcons]::Information; "
            "$ni.Visible = $true; "
            "$ni.ShowBalloonTip(6000, '" + str(title).replace("'", "") + "', '"
            + str(message).replace("'", "") + "', "
            "[System.Windows.Forms.ToolTipIcon]::Info); "
            "Start-Sleep -Seconds 7; $ni.Dispose();"
        )
        enc = base64.b64encode(ps.encode("utf-16-le")).decode("ascii")
        subprocess.run(["powershell", "-NoProfile", "-EncodedCommand", enc],
                       capture_output=True, timeout=15)
        return True
    except Exception:
        return False


def send(title: str, message: str) -> bool:
    """发一条 **Windows 通知**。三级回退；全部失败返回 False（调用方自行兜底）。"""
    title = str(title or "")
    message = str(message or "")
    if _backend is not None:
        try:
            return bool(_backend(title, message))
        except Exception:
            return False
    # 测试进程：**完全不碰系统**（不建 toaster、不起 PowerShell）。
    # 否则跑一次测试就会真弹一堆通知，还可能因为 AUMID/COM 环境缺失而拖慢整套。
    # 注入的 `_backend` 已经在上一步拦下，所以测试仍可断言"投递被调用了"。
    if _in_test():
        return False
    # 1) windows-toasts（requirements.txt 里已声明，Win10/11 原生通知中心通道）
    try:
        from windows_toasts import WindowsToaster, Toast
        toaster = WindowsToaster(_APP_NAME)
        toaster.show_toast(Toast([title, message]))
        return True
    except Exception:
        pass
    # 2) win10toast（可选依赖，没装就跳过）
    try:
        from win10toast import ToastNotifier
        ToastNotifier().show_toast(title, message, duration=8, threaded=True)
        return True
    except Exception:
        pass
    # 3) PowerShell 托盘气泡（无需注册 AUMID，真机上肯定能弹）
    return _send_powershell_balloon(title, message)


__all__ = ["send", "set_backend"]
