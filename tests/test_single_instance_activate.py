# -*- coding: utf-8 -*-
"""单实例 + "把已有窗口调到前台"回归（用户要求：已在运行就直接把窗口调出来）。

旧行为：第二个实例弹一个 QMessageBox("已在运行") 挡在最前面，
窗口还得用户自己去托盘点——用户明确要求改掉。

A. kernel/single_instance.py 契约：互斥体名与 tools/restart_app.py 一致、
   激活消息 ID 全局稳定可注册、is_running/广播 可用；
B. **叫得出来**：起一个真实平台（非 offscreen）的 Qt 子进程装
   nativeEventFilter + 隐藏顶层窗口，父进程广播激活消息 → 子进程必须收到
   （+ 子进程仍能正常退出，证明过滤器返回 False 没吞消息）；
C. 第二实例链路：
   - 占住互斥体后 `bootstrap.py start` 静默退出 0（**不打印**"正在启动"，
     也不新起 pythonw 进程）；
   - 占住互斥体后 `python main.py` 秒退 0（旧版会弹模态框卡死 → 超时即失败）。
"""
from __future__ import annotations
import ctypes
import os
import subprocess
import sys
import time
import pathlib

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from kernel.single_instance import (        # noqa: E402
    ACTIVATE_MESSAGE, MUTEX_NAME, WINDOW_TITLE,
    activate_message_id, acquire, broadcast_activate, is_running,
)

PASS, FAIL = [], []
_TMP = ROOT / "tests" / "_tmp_activate_si"
_HOLD = []          # 本测试自己占住的互斥体句柄（若真实例没在跑）


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


def _hold_mutex():
    """确保互斥体被占住（真实例在跑就用它，否则本进程自己占一个）。"""
    if is_running():
        return "真实例在跑"
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.restype = ctypes.c_void_p
    k.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    h = k.CreateMutexW(None, False, MUTEX_NAME)
    _HOLD.append((k, h))
    return "测试占位（值=%s）" % bool(h)


def _release_mutex():
    for k, h in _HOLD:
        try:
            k.CloseHandle(ctypes.c_void_p(h))
        except Exception:
            pass
    _HOLD.clear()


def _pythonw_count() -> int:
    try:
        r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq pythonw.exe", "/FO", "CSV", "/NH"],
                           capture_output=True, timeout=25)
        out = (r.stdout or b"").decode("utf-8", "replace") + (r.stderr or b"").decode("utf-8", "replace")
        return out.lower().count("pythonw.exe")
    except Exception:
        return -1


def _run(args, timeout=40, extra_env=None):
    env = dict(os.environ)
    env.pop("DSH_BOOTSTRAP_DRY", None)
    env.pop("QT_QPA_PLATFORM", None)
    if extra_env:
        env.update(extra_env)
    t0 = time.time()
    try:
        r = subprocess.run(args, cwd=str(ROOT), env=env, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        so = e.stdout if isinstance(e.stdout, str) else (e.stdout or b"").decode("utf-8", "replace")
        se = e.stderr if isinstance(e.stderr, str) else (e.stderr or b"").decode("utf-8", "replace")
        return None, so or "", se or "", time.time() - t0
    out = (r.stdout or b"").decode("utf-8", "replace")
    err = (r.stderr or b"").decode("utf-8", "replace")
    return r.returncode, out, err, time.time() - t0


_RECV_SRC = '''
import sys, ctypes
from ctypes import wintypes
ROOT, MARK = sys.argv[1], sys.argv[2]
sys.path.insert(0, ROOT)
from PySide6.QtWidgets import QApplication, QWidget
from PySide6.QtCore import QAbstractNativeEventFilter, QTimer
from kernel.single_instance import activate_message_id

class F(QAbstractNativeEventFilter):
    def nativeEventFilter(self, et, message):
        try:
            if bytes(et) == b"windows_generic_MSG":
                mid = activate_message_id()
                addr = message if isinstance(message, int) else int(message)
                msg = ctypes.cast(addr, ctypes.POINTER(wintypes.MSG)).contents
                if mid and int(msg.message) == mid:
                    with open(MARK, "w", encoding="utf-8") as f:
                        f.write("hit")
        except Exception:
            pass
        return False          # 不吞消息

app = QApplication([])
w = QWidget()                 # 隐藏的顶层窗口也算（HWND_BROADCAST 含不可见顶层窗口）
w.setWindowTitle("DSH activate probe")
w.winId()                     # 强制创建原生 HWND
flt = F()
app.installNativeEventFilter(flt)
QTimer.singleShot(9000, app.quit)
sys.exit(app.exec())
'''


def test_broadcast_reaches_running_app():
    """B. 广播消息真的能被"常驻实例"收到（机制本身回归）。"""
    _TMP.mkdir(exist_ok=True)
    child = _TMP / "_recv.py"
    mark = _TMP / "hit.txt"
    child.write_text(_RECV_SRC, encoding="utf-8")
    if mark.exists():
        mark.unlink()
    env = dict(os.environ)
    env.pop("QT_QPA_PLATFORM", None)          # 必须是真实平台才有原生窗口
    env["DSH_TEST_MODE"] = "1"
    proc = subprocess.Popen([sys.executable, "-X", "utf8", str(child), str(ROOT), str(mark)],
                            cwd=str(ROOT), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.FindWindowW.restype = ctypes.c_void_p
        u.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        hwnd = 0
        for _ in range(100):                  # 等子进程把窗口建出来（最多 10s）
            hwnd = int(u.FindWindowW(None, "DSH activate probe") or 0)
            if hwnd:
                break
            time.sleep(0.1)
        check("探针窗口已创建（原生 HWND）", bool(hwnd), "hwnd=%s" % hwnd)
        got = False
        for _ in range(10):                   # 广播 + 轮询标记（最多 3s）
            broadcast_activate()
            if mark.exists():
                got = True
                break
            time.sleep(0.3)
        check("常驻侧收到激活广播（nativeEventFilter 生效）", got)
        try:
            rc = proc.wait(timeout=12)
        except subprocess.TimeoutExpired:
            rc = None
        check("探针进程正常退出（过滤器未吞消息、未崩）", rc == 0, "rc=%s" % rc)
    finally:
        if proc.poll() is None:
            proc.kill()
        try:
            mark.unlink()
        except Exception:
            pass
        try:
            child.unlink()
        except Exception:
            pass
        try:
            _TMP.rmdir()          # 不留空目录给 git 当噪音
        except Exception:
            pass


def main():
    print("== A. kernel/single_instance.py 契约 ==")
    # tools/restart_app.py 自己写了一份互斥体名（重启时要等这把锁释放）——
    # 直接加载该模块比对真值，避免"字面量漂移"（源码里是转义写法，不能拿字符串搜源码）
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_restart_app_probe", str(ROOT / "tools" / "restart_app.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        tool_mutex = getattr(mod, "MUTEX_NAME", "")
    except Exception as e:
        tool_mutex = "加载失败: %s" % e
    check("互斥体名与 tools/restart_app.py 一致", tool_mutex == MUTEX_NAME,
          "tool=%r ours=%r" % (tool_mutex, MUTEX_NAME))
    mid = activate_message_id()
    check("激活消息可注册（ID 非 0）", bool(mid), mid)
    check("激活消息 ID 稳定（两次一致）", mid == activate_message_id(), mid)
    check("消息名常量就绪", bool(ACTIVATE_MESSAGE))
    check("主窗口标题常量 = ui/main_window.py 的 setWindowTitle",
          WINDOW_TITLE in (ROOT / "ui" / "main_window.py").read_text(encoding="utf-8", errors="replace"),
          WINDOW_TITLE)
    check("is_running / acquire 语义一致",
          (not is_running()) or (acquire() is False), "running=%s" % is_running())

    print("== B. 广播能被常驻实例收到 ==")
    test_broadcast_reaches_running_app()

    print("== C. 第二实例链路（静默唤起，不弹框/不重开） ==")
    if sys.platform != "win32":
        check("仅 Windows 适用", True)
    else:
        how = _hold_mutex()
        print("  （互斥体：%s）" % how)
        try:
            before = _pythonw_count()
            rc, out, err, dt = _run([sys.executable, "-X", "utf8", str(ROOT / "bootstrap.py"), "start"], timeout=40)
            check("bootstrap start 退出 0", rc == 0, "rc=%s out=%s err=%s" % (rc, out[:200], err[:200]))
            check("bootstrap start 不打印任何东西（无「正在启动」/无干跑）",
                  out.strip() == "" and "正在启动" not in out and "干跑" not in out, repr(out[:200]))
            after = _pythonw_count()
            check("没有新起 pythonw 进程（没重开一份）",
                  before < 0 or after < 0 or after <= before, "before=%s after=%s" % (before, after))

            rc2, out2, err2, dt2 = _run([sys.executable, "-X", "utf8", str(ROOT / "main.py")], timeout=40)
            check("main.py 第二实例秒退 0（旧版会弹模态框卡死）", rc2 == 0 and dt2 < 20,
                  "rc=%s dt=%.1fs err=%s" % (rc2, dt2, err2[-200:]))
            check("main.py 第二实例不再提示「已在运行」/无 traceback",
                  "已在运行" not in out2 and "Traceback" not in err2, (out2 + err2)[-200:])
        finally:
            _release_mutex()

    print("== D. 前端「把窗口调出来」的实现存在（端到端另有集成验证） ==")
    main_src = (ROOT / "main.py").read_text(encoding="utf-8", errors="replace")
    check("main.py 装了原生事件过滤器", "installNativeEventFilter" in main_src)
    check("main.py 唤起用 showNormal+raise_+activateWindow",
          all(k in main_src for k in ("showNormal", "raise_", "activateWindow")))
    check("main.py 不再弹「已在运行」的模态框", "QMessageBox.information(None, \"已在运行\"" not in main_src)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    finally:
        _release_mutex()
