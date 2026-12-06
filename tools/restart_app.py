# -*- coding: utf-8 -*-
"""改代码后自动重启（托盘常驻模式）。

用途：Agent/开发者在改完 `ui/` 或 `plugins/` 的代码后，调用本脚本即可让
正在托盘常驻的程序用上新代码——不必手动去托盘右键退出再双击启动。

用法：
    python tools/restart_app.py              # 重启（默认：托盘常驻，不弹主窗口）
    python tools/restart_app.py --show       # 重启并显示主窗口（自己想看界面时）
    python tools/restart_app.py --status     # 只看状态，不重启
    python tools/restart_app.py --wait 8     # 启动后等 N 秒做存活确认（默认 6）

行为：
 1. 结束正在运行的实例（按命令行精确匹配 main.py，绝不误杀测试进程）；
 2. 等单实例互斥体释放（main.py 用 Global\\ChaoxingHomeworkAuto_SI 防多开）；
 3. 用 pythonw 分离控制台重新拉起（与 启动.bat 的启动方式一致）；
 4. 确认新进程存活，否则打印 data/logs/app.log 末尾便于排查。

退出码：0 成功；1 启动失败；2 当前没有实例在跑（已直接拉起）。
"""
from __future__ import annotations
import os
import subprocess
import sys
import time

# 中文 Windows 控制台是 GBK，直接 print "✔/✘" 会 UnicodeEncodeError——
# 结果是**重启其实成功了，却因为打印成功信息而崩、退出码变 1**（真实踩过）。
# 与 run_all_tests.py 同样处理：把 stdout/stderr 切到 UTF-8。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN_PY = os.path.join(BASE_DIR, "main.py")
APP_LOG = os.path.join(BASE_DIR, "data", "logs", "app.log")

MUTEX_NAME = "Global\\ChaoxingHomeworkAuto_SI"


def _is_our_instance(cmd: str) -> bool:
    """命令行是不是**本程序**的实例（而不是别的项目的 main.py）。

    真实事故（2026-10-20）：旧实现只要求命令行包含 "main.py"，于是把用户另一个
    项目（桌面\\二胡）里 `python main.py --audio ...` 的进程一起 kill 了。
    现在按"本项目的 main.py 绝对路径"匹配；相对路径启动（启动.bat 用的是
    `python main.py`）则只认"main.py 后面的参数全是开关"——别的项目通常带
    输入文件路径参数，据此排除。
    """
    norm = str(cmd or "").replace("\\", "/").lower().strip()
    if not norm:
        return False
    if "/tests/" in norm or "/tools/" in norm or "run_all_tests" in norm:
        return False
    norm_main = MAIN_PY.replace("\\", "/").lower()
    if norm_main in norm:
        return True
    parts = [p for p in norm.split() if p]
    if "main.py" not in parts:
        return False
    tail = parts[parts.index("main.py") + 1:]
    # 相对启动：允许 `main.py`、`main.py --autostart` 这类；带非开关参数的不是本程序
    return all(p.startswith("-") for p in tail)


def _running_instances() -> list[dict]:
    """找出正在运行的本程序实例。

    只认本程序的 main.py（见 `_is_our_instance`）——**绝不误杀测试进程、
    也绝不误杀别的项目**（tools/run_all_tests.py、tests/test_*.py 也是
    python，别的项目也可能有 main.py）。

    实现说明：不用 QueryFullProcessImageNameW（它只给 exe 路径，拿不到
    命令行参数）。统一走一次 WMI 查询拿全部进程命令行，既准确又快；
    PowerShell 输出按 UTF-8 解码并容错，避免中文路径触发 GBK 解码异常。
    """
    out = []
    ps = (
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.Name -match '^python" + "w?\\.exe$' } | "
        "ForEach-Object { \"$($_.ProcessId)`t$($_.CommandLine)\" }"
    )
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, timeout=25)
        text = (r.stdout or b"").decode("utf-8", "replace")
    except Exception:
        return out

    for line in text.splitlines():
        if "\t" not in line:
            continue
        pid_s, cmd = line.split("\t", 1)
        cmd = cmd.strip()
        if not _is_our_instance(cmd):
            continue
        try:
            pid = int(pid_s.strip())
        except Exception:
            continue
        out.append({"pid": pid, "cmd": cmd})
    return out


def _window_pid() -> list[int]:
    """按主窗口标题取本程序 PID（相对路径启动、命令行认不出时的兜底）。

    窗口标题是本程序唯一的；隐藏到托盘时 FindWindow 一样找得到。
    """
    try:
        sys.path.insert(0, BASE_DIR)
        from kernel.single_instance import find_main_window
        hwnd = find_main_window()
        if not hwnd:
            return []
        import ctypes
        pid = ctypes.wintypes.DWORD(0)
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return [int(pid.value)] if pid.value else []
    except Exception:
        return []



def _kill(pids: list[int]) -> None:
    for pid in pids:
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                           capture_output=True, timeout=15)
        except Exception:
            pass


def _mutex_free() -> bool:
    """单实例互斥体是否已释放（能创建且不是 ALREADY_EXISTS 即空闲）。"""
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.CreateMutexW(None, False, MUTEX_NAME)
        already = k32.GetLastError() == 183
        if h:
            k32.CloseHandle(h)
        return not already
    except Exception:
        return True


def _tail(path: str, n: int = 25) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return "".join(f.readlines()[-n:])
    except Exception:
        return "(读不到日志)"


def main() -> int:
    args = sys.argv[1:]
    show = "--show" in args
    status_only = "--status" in args
    wait_s = 6
    if "--wait" in args:
        try:
            wait_s = int(args[args.index("--wait") + 1])
        except Exception:
            pass

    running = _running_instances()
    # 兜底：从相对路径启动（启动.bat 的 `python main.py`）时命令行里没有
    # 本项目的绝对路径，靠主窗口标题精确捞到 PID，绝不按 "main.py" 乱杀。
    for _pid in _window_pid():
        if not any(r["pid"] == _pid for r in running):
            running.append({"pid": _pid, "cmd": "（按主窗口标题识别）"})
    if status_only:
        if running:
            print("运行中：")
            for r in running:
                print("  PID %s  %s" % (r["pid"], r["cmd"][:100]))
        else:
            print("当前没有运行中的实例。")
        print("单实例锁：", "空闲" if _mutex_free() else "被占用")
        return 0

    # 1) 结束旧实例
    if running:
        pids = [r["pid"] for r in running]
        print("发现运行中的实例：%s —— 正在结束…" % ", ".join(str(p) for p in pids))
        _kill(pids)
        # 2) 等锁释放（最多 15s）
        for _ in range(30):
            if _mutex_free() and not _running_instances():
                break
            time.sleep(0.5)
        else:
            print("⚠ 旧实例可能没退干净；仍继续启动（单实例锁会自动兜底）。")
    else:
        print("当前没有运行中的实例，直接启动。")

    # 3) 重新拉起（pythonw 分离控制台，与 启动.bat 一致）
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.exists(pyw):
        pyw = sys.executable
    cmd = [pyw, MAIN_PY]
    if not show:
        cmd.append("--autostart")   # 托盘常驻，不弹主窗口
    env = dict(os.environ)
    env.pop("QT_QPA_PLATFORM", None)   # 确保不是 offscreen（那是测试用的）
    try:
        subprocess.Popen(cmd, cwd=BASE_DIR, env=env,
                         creationflags=0x00000008 | 0x08000000,  # DETACHED|NO_WINDOW
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL)
    except Exception as e:
        print("✘ 启动失败：%s" % e)
        return 1

    # 4) 存活确认
    time.sleep(max(1, wait_s))
    now = _running_instances()
    if now:
        mode = "主窗口" if show else "托盘常驻"
        print("✔ 已重启（%s）：PID %s" % (mode, ", ".join(str(r["pid"]) for r in now)))
        return 0

    print("✘ 启动后未发现进程存活 —— 日志末尾：")
    print(_tail(APP_LOG))
    return 1


if __name__ == "__main__":
    sys.exit(main())
