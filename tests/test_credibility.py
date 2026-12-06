# -*- coding: utf-8 -*-
"""P0-10 可信度修复离线测试（不碰真实浏览器/网络/配置文件）：

A. 查看作业：view_task 消息如实反映 webbrowser.open 结果，不再误导"勾选显示浏览器"；
B. 登录标签：check_login 三态（True/False/None=未检测），在浏览器线程里真实检测；
C. 浏览器可见性：set_browser_visible 的 quit 收尾在浏览器线程执行（GUI 线程直调安全）；
D. 回填报告"去浏览器看"：open_task_in_browser 走队列（headless=False + goto），
   GUI 不再直接动 Playwright；
E. 刷新按钮：真·重新扫描（tooltip 与行为一致）；
F. 扫描完成后登录标签按真实检测更新（不盲目宣称已登录）。
"""
from __future__ import annotations
import os
import sys
import time
import queue
import threading
import pathlib
from types import SimpleNamespace

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from plugins.controller.service import Controller

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + detail) if detail and not cond else ""))


def wait_until(cond, timeout=3.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


class FakeCfg:
    def __init__(self):
        self.data = {}
        self.saved = 0

    def get(self, section, key=None, default=None):
        return self.data.get((section, key), default)

    def set(self, section, key, value):
        self.data[(section, key)] = value

    def save(self):
        self.saved += 1


def make_min_ctrl():
    """只建单线程任务队列，不加载真实配置/数据库/浏览器。"""
    c = Controller.__new__(Controller)
    c.cfg = FakeCfg()
    c.browser = None
    c.auth = None
    c.scanner = None
    c.on_status_change = None
    c.on_watch_log = None
    c.on_browser_visible = None
    from kernel.jobs import JobQueue
    c._jobs = JobQueue(name="cx-browser-worker",
                       reset_hooks=(c._reset_run_flags,),
                       cancel_hooks=(c._on_cancel_hooks,))
    return c


# ---------- A. 查看作业消息如实 ----------
def case_view_task():
    print("== A. 查看作业消息如实 ==")
    import webbrowser
    c = make_min_ctrl()
    orig = webbrowser.open
    try:
        webbrowser.open = lambda url: True
        got = {}
        c.view_task("http://x", on_done=lambda ok, m: got.update(ok=ok, msg=str(m)))
        check("open 成功能等到回调", wait_until(lambda: "msg" in got))
        check("成功消息如实说系统默认浏览器", "系统默认浏览器" in got.get("msg", ""), got.get("msg", ""))
        check("不再误导『勾选显示浏览器』", "显示浏览器" not in got.get("msg", ""), got.get("msg", ""))

        webbrowser.open = lambda url: False
        got2 = {}
        c.view_task("http://x", on_done=lambda ok, m: got2.update(ok=ok, msg=str(m)))
        check("open 返回 False 如实说没打开", wait_until(lambda: "msg" in got2)
              and "没有打开" in got2.get("msg", ""), got2.get("msg", ""))

        def boom(url):
            raise RuntimeError("no browser")
        webbrowser.open = boom
        got3 = {}
        c.view_task("http://x", on_done=lambda ok, m: got3.update(ok=ok, msg=str(m)))
        check("open 抛错如实说打开失败", wait_until(lambda: "msg" in got3)
              and "打开失败" in got3.get("msg", ""), got3.get("msg", ""))
    finally:
        webbrowser.open = orig


# ---------- B. 登录检测三态（浏览器线程里跑） ----------
def case_check_login():
    print("== B. 登录检测三态 ==")
    c = make_min_ctrl()
    got = {}
    c.check_login(on_done=lambda ok, s: got.update(ok=ok, state=s))
    check("浏览器未启动 → None（未检测）", wait_until(lambda: "state" in got) and got["state"] is None,
          repr(got.get("state")))

    class StubAuth:
        def __init__(self, v):
            self.v = v
            self.thread = None

        def is_logged_in(self):
            self.thread = threading.current_thread().name
            return self.v
    auth = StubAuth(True)
    c.auth = auth
    c.browser = object()
    got2 = {}
    c.check_login(on_done=lambda ok, s: got2.update(ok=ok, state=s))
    check("已登录 → True", wait_until(lambda: "state" in got2) and got2["state"] is True,
          repr(got2.get("state")))
    check("检测发生在浏览器线程（不许 GUI 线程碰 Playwright）",
          auth.thread is not None and auth.thread != threading.current_thread().name
          and auth.thread.endswith("-queue"), repr(auth.thread))

    c.auth = StubAuth(False)
    got3 = {}
    c.check_login(on_done=lambda ok, s: got3.update(ok=ok, state=s))
    check("未登录 → False", wait_until(lambda: "state" in got3) and got3["state"] is False,
          repr(got3.get("state")))


# ---------- C. 浏览器可见性切换：quit 在浏览器线程 ----------
def case_set_visible_thread_safe():
    print("== C. set_browser_visible 线程安全 ==")
    c = make_min_ctrl()

    class StubBrowser:
        def __init__(self):
            self.thread = None

        def quit(self):
            self.thread = threading.current_thread().name
    b = StubBrowser()
    c.browser = b
    c.auth = object()
    c.scanner = object()
    hooks = []
    c.on_browser_visible = lambda v: hooks.append(v)

    caller = threading.current_thread().name
    got = {}
    c.set_browser_visible(True, on_done=lambda ok, m: got.update(ok=ok, msg=str(m)))
    check("quit 等到在浏览器线程执行", wait_until(lambda: b.thread is not None))
    check("quit 不在调用方线程（GUI 直调安全）", b.thread != caller and b.thread.endswith("-queue"),
          "caller=%s quit=%s" % (caller, b.thread))
    check("收尾后引用清空", c.browser is None and c.auth is None and c.scanner is None)
    check("配置落为可见", c.cfg.get("browser", "headless") is False)
    check("可见性回调已通知", hooks == [True], repr(hooks))
    check("完成回调带回结果", wait_until(lambda: "msg" in got), got.get("msg", ""))


# ---------- D. open_task_in_browser 走队列打开 ----------
def case_open_task_in_browser():
    print("== D. open_task_in_browser（回填报告「去浏览器看」） ==")
    c = make_min_ctrl()
    c.cfg.set("browser", "headless", True)   # 起始偏好：隐藏
    rec = {}

    class StubPage:
        def goto(self, url, **kw):
            rec["goto"] = url

    class StubBrowser:
        page = StubPage()
    fake = StubBrowser()

    def fake_ensure(headless=None):
        rec["ensure"] = headless
        c.browser = fake   # 真实 ensure_browser 会设置 self.browser 并返回
        return fake
    c.ensure_browser = fake_ensure
    hooks = []
    c.on_browser_visible = lambda v: hooks.append(v)

    got = {}
    c.open_task_in_browser("http://task/1", on_done=lambda ok, m: got.update(ok=ok, msg=str(m)))
    check("打开动作等到完成", wait_until(lambda: "msg" in got) and got.get("ok") is True,
          got.get("msg", ""))
    check("显式要求可见模式(headless=False)", rec.get("ensure") is False, repr(rec.get("ensure")))
    check("goto 打开的是任务页", rec.get("goto") == "http://task/1", repr(rec.get("goto")))
    # 改版（修复语义混乱）：临时查看页面**不再改写**用户的持久偏好。
    # 原实现会把 headless 永久写成 False —— 用户只是"看一眼"，
    # 设置里的隐藏偏好却被永久改掉，且不恢复。
    check("临时查看不改写持久配置（保持原 headless）",
          c.cfg.get("browser", "headless") is True,
          repr(c.cfg.get("browser", "headless")))
    check("可见性先切可见、用完恢复原设置", hooks == [True, False], repr(hooks))


# ---------- E/F. GUI（offscreen） ----------
def make_stub_ctrl():
    class StubCtrl:
        def __init__(self):
            self.cfg = FakeCfg()
            self.llm = SimpleNamespace(ready=False)
            self.reminder = SimpleNamespace(test_notify=lambda: True)
            self.on_status_change = None
            self.on_watch_log = None
            self.on_browser_visible = None
            self.login_state = True
            self.calls = []

        def start_status_watch(self):
            self.calls.append("start_status_watch")

        def check_login(self, on_done=None):
            self.calls.append("check_login")
            if on_done:
                on_done(True, self.login_state)

        def scan(self, status_cb=None, on_done=None, log=None):
            self.calls.append("scan")
            if on_done:
                on_done(True, [])

        def login(self, status_cb=None, on_done=None):
            self.calls.append("login")
            if on_done:
                on_done(True, "ok")

        def view_task(self, url, on_done=None):
            self.calls.append(("view_task", url))
            if on_done:
                on_done(True, "msg")

        def open_task_in_browser(self, url, on_done=None, keep_visible=None):
            self.calls.append(("open_task_in_browser", url))

        def set_browser_visible(self, visible, on_done=None):
            self.calls.append(("set_browser_visible", visible))

        def save_config(self):
            self.calls.append("save_config")

        def shutdown(self):
            self.calls.append("shutdown")
    return StubCtrl()


def case_gui():
    print("== E/F. GUI（offscreen） ==")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox
    from ui.main_window import MainWindow, FillReportDialog
    from backend import HomeworkAPI
    from kernel.models import Task

    app = QApplication.instance() or QApplication([])
    ctrl = make_stub_ctrl()
    win = MainWindow(HomeworkAPI(ctrl))
    app.processEvents()

    # E. 扫描动作 = 真·重新扫描（动作表是唯一入口）
    act_scan = win.action("_on_scan")
    check("扫描动作提示如实（重新扫描）", "重新扫描" in (act_scan.toolTip() or ""),
          act_scan.toolTip())
    win.run_action("_on_scan")
    app.processEvents()
    check("点扫描真的触发扫描", "scan" in ctrl.calls, repr(ctrl.calls))

    # F. 扫描完成 → 真实检测登录态（三态）
    ctrl.calls.clear()
    ctrl.login_state = None   # 浏览器未启动
    win._scan_done(True, [])
    app.processEvents()
    check("扫描完成走真实检测", "check_login" in ctrl.calls, repr(ctrl.calls))
    check("检测不到登录态时显示『未检测』而不是谎称已登录",
          win.lbl_login.text() == "登录: 未检测", win.lbl_login.text())

    ctrl.login_state = True
    win._refresh_login_state()
    app.processEvents()
    check("检测到已登录才显示『已登录』", win.lbl_login.text() == "登录: 已登录", win.lbl_login.text())

    ctrl.login_state = False
    win._refresh_login_state()
    app.processEvents()
    check("检测到未登录显示『未登录』", win.lbl_login.text() == "登录: 未登录", win.lbl_login.text())

    # 标签三态入口
    win.set_login_state(None)
    check("set_login_state(None) → 未检测", win.lbl_login.text() == "登录: 未检测", win.lbl_login.text())

    # 后台切可见性：菜单里那个同步目标已删（偏好只有一个家 = 设置对话框）。
    # 现在只要求这个回调不炸、且不反向触发一次切换（不回环）。
    if True:
        calls_before = list(ctrl.calls)
        win._on_browser_visible_state(True)
        app.processEvents()
        check("后台切可见性回调不抛异常", True)
        check("该回调不回环触发 set_browser_visible",
              ctrl.calls == calls_before, repr(ctrl.calls))

    # D-GUI. 回填报告『在浏览器中查看作业页』不直接动 Playwright
    task = Task(task_id="w1", title="第一次作业", course_name="测试课", url="http://task/1")
    dlg = FillReportDialog(task, {"items": []}, api=HomeworkAPI(ctrl))
    orig_info = QMessageBox.information
    QMessageBox.information = staticmethod(lambda *a, **k: None)
    try:
        dlg._view_in_browser()
        app.processEvents()
    finally:
        QMessageBox.information = orig_info
    check("回填报告经 open_task_in_browser 打开（走队列）",
          ("open_task_in_browser", "http://task/1") in ctrl.calls, repr(ctrl.calls))
    check("回填报告不再从 GUI 线程调 set_browser_visible",
          not any(isinstance(x, tuple) and x[0] == "set_browser_visible" for x in ctrl.calls),
          repr(ctrl.calls))

    dlg.deleteLater()
    win.deleteLater()
    app.processEvents()


def main():
    case_view_task()
    case_check_login()
    case_set_visible_thread_safe()
    case_open_task_in_browser()
    case_gui()
    # 收尾：case_gui 建的 QApplication 会留下 Qt 线程，
    # 不清理会让解释器退出时挂住（整个 run_all_tests 也会一起卡）。
    try:
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None:
            app.processEvents()
            app.quit()
            app.shutdown()
    except Exception:
        pass
    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)
    # 强制退出：即使还有残留 Qt 线程也不拖住测试汇总
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
