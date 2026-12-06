# -*- coding: utf-8 -*-
"""P1-3 离线测试：长任务进度 / 取消 / 排队可视化（不碰网络/真实 LLM）。

A. Humanizer 可中断等待（interrupt 提前唤醒，reset 恢复）；
B. Solver 逐题进度回调 + 取消（stop 后立即停止）；
C. Controller.cancel：丢弃排队项（on_done 如实告知）、中断当前、新任务不受影响；
D. Controller.job_status 快照（label/progress/queued）；
E. GUI（offscreen）：状态栏进度文案 + 取消按钮。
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

from kernel.models import Question, QuestionType
from plugins.humanize.service import Humanizer
from plugins.solver.service import Solver

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


class FakeCfg:
    def __init__(self):
        self.d = {}

    def get(self, *keys, default=None):
        v = self.d
        for k in keys:
            if not isinstance(v, dict) or k not in v:
                return default
            v = v[k]
        return v

    def set(self, *keys_and_value):
        *keys, val = keys_and_value
        v = self.d
        for k in keys[:-1]:
            v = v.setdefault(k, {})
        v[keys[-1]] = val

    def save(self):
        return True


def hcfg(action=(0, 0), answer=(0, 0)):
    return SimpleNamespace(choice_accuracy=1.0, choice_random_when_unsure=False,
                           fill_allow_omit=True, fill_style="student",
                           action_delay_ms=list(action), answer_delay_ms=list(answer),
                           unsure_threshold=0.4)


class FixedLLM:
    def answer_question(self, *a, **kw):
        return SimpleNamespace(ok=True, error="", data={"answer": "42", "reason": ""}, confidence=0.9)


def case_humanizer():
    print("== A. 可中断等待 ==")
    hz = Humanizer(hcfg(action=(20000, 20000)))   # 20 秒拟人停顿
    t0 = time.time()
    th = threading.Thread(target=hz.think, daemon=True)
    th.start()
    time.sleep(0.15)
    hz.interrupt()
    th.join(timeout=1.5)
    dt = time.time() - t0
    check("interrupt 后 1.5s 内返回（不必等 20 秒）", not th.is_alive() and dt < 2, "%.2fs" % dt)
    check("interrupt 后等待保持唤醒", hz._evt.is_set())
    hz.reset()
    check("reset 后恢复可等待", not hz._evt.is_set())
    hz2 = Humanizer(hcfg(action=(0, 0)))
    t0 = time.time()
    hz2.think()
    check("零延迟不卡", time.time() - t0 < 1)


def case_solver():
    print("== B. 逐题进度 + 取消 ==")
    qs = [Question(qid=str(i), content="1+1=?", qtype=QuestionType.FILL, blanks=1)
          for i in range(5)]
    got_prog = []
    s = Solver(FixedLLM(), Humanizer(hcfg()), {})
    out = s.solve_task(qs, progress=lambda i, n: got_prog.append((i, n)))
    check("逐题进度回调 1..5", got_prog == [(1, 5), (2, 5), (3, 5), (4, 5), (5, 5)], repr(got_prog))
    check("5 题全部作答", len(out) == 5, str(len(out)))

    s2 = Solver(FixedLLM(), Humanizer(hcfg()), {})
    s2.stop()
    logs = []
    out2 = s2.solve_task(qs, log=logs.append)
    check("取消后一题不作答", out2 == [], repr(out2))
    check("取消有日志说明", any("取消" in m for m in logs), repr(logs))
    s2.reset_stop()
    out3 = s2.solve_task(qs)
    check("reset 后可继续作答", len(out3) == 5)


def case_controller():
    print("== C/D. 取消 + 进度快照 ==")
    from plugins.controller.service import Controller

    events = {"stop": [], "interrupt": 0, "reset": 0}

    class StubSolver:
        def stop(self):
            events["stop"].append(1)

        def reset_stop(self):
            events["reset"] += 1

    class StubHz:
        def interrupt(self):
            events["interrupt"] += 1

        def reset(self):
            pass

    c = Controller.__new__(Controller)
    c.cfg = FakeCfg()
    c.tasks = []
    c._lock = threading.Lock()
    c.on_status_change = None
    c.on_watch_log = None
    c.solver = StubSolver()
    c.hz = StubHz()
    from kernel.jobs import JobQueue
    c._jobs = JobQueue(name="browser",
                       reset_hooks=(c._reset_run_flags,),
                       cancel_hooks=(c._on_cancel_hooks,))

    hold = threading.Event()
    first_done = {}
    c._run(lambda: hold.wait(5), lambda ok, r: first_done.update(ok=ok), "long")
    time.sleep(0.1)
    check("执行中 is_busy", c.is_busy())
    st = c.job_status()
    check("job_status 带 name", st.get("name") == "long", repr(st))
    check("job_status busy", st.get("busy") is True)

    got = []
    c._run(lambda: "never", lambda ok, r: got.append((ok, str(r))), "q2")
    c._run(lambda: "never", lambda ok, r: got.append((ok, str(r))), "q3")
    time.sleep(0.05)
    check("排队数可见", c.job_status().get("queued") == 2, repr(c.job_status()))

    n = c.cancel()
    time.sleep(0.2)
    check("cancel 丢弃 2 个排队项", n == 2, repr(n))
    check("被丢弃项如实收到『已取消』",
          len(got) == 2 and all(ok is False and "取消" in msg for ok, msg in got), repr(got))
    check("cancel 中断当前 solver", bool(events["stop"]), repr(events["stop"]))
    check("cancel 打断拟人等待", events["interrupt"] == 1, repr(events["interrupt"]))
    hold.set()
    time.sleep(0.3)
    check("当前任务自行结束", first_done.get("ok") is True, repr(first_done))

    # 新任务不受上次取消影响
    res = {}
    c._run(lambda: "fine", lambda ok, r: res.update(ok=ok, r=r), "new")
    time.sleep(0.2)
    check("取消后新任务正常执行", res.get("ok") is True and res.get("r") == "fine", repr(res))
    check("新任务开始时恢复状态", events["reset"] >= 1, repr(events["reset"]))
    check("空闲时 job_status 不忙", c.job_status().get("busy") is False)

    # 扫描进度标签
    c2 = Controller.__new__(Controller)
    c2.cfg = FakeCfg()
    from kernel.jobs import JobQueue
    c2._jobs = JobQueue(name="probe")
    c2._jobs.set_progress("scan", "2/20")
    check("label/progress 快照", (c2.job_status()["label"], c2.job_status()["progress"])
          == ("scan", "2/20"), repr(c2.job_status()))


def case_gui():
    print("== E. GUI 状态栏进度/取消（offscreen） ==")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from ui.main_window import MainWindow
    from backend import HomeworkAPI

    class StubCtrl:
        def __init__(self):
            self.cfg = FakeCfg()
            self.llm = SimpleNamespace(ready=False)
            self.reminder = SimpleNamespace(test_notify=lambda: True)
            self.on_status_change = None
            self.on_watch_log = None
            self.on_browser_visible = None
            self.st = {"busy": False, "label": "", "progress": "", "queued": 0}
            self.cancelled = 0

        def start_status_watch(self):
            pass

        def is_busy(self):
            return self.st["busy"]

        def job_status(self):
            return dict(self.st)

        def task_progress(self, task_id):
            return (0, 0)

        def cancel(self):
            self.cancelled += 1
            return 1

    app = QApplication.instance() or QApplication([])
    ctrl = StubCtrl()
    win = MainWindow(HomeworkAPI(ctrl))
    app.processEvents()

    check("空闲无运行文案", win.lbl_run.text() == "", repr(win.lbl_run.text()))
    check("空闲：取消动作置灰", not win.action_enabled("_on_cancel"))

    ctrl.st = {"busy": True, "label": "正在作答《高数作业》", "progress": "3/10", "queued": 1}
    win._update_actions()
    app.processEvents()
    check("运行文案『正在作答《X》 3/10 · 排队 1』",
          win.lbl_run.text() == "正在作答《高数作业》 · 3/10 · 排队 1", repr(win.lbl_run.text()))
    check("运行中：取消动作可用", win.action_enabled("_on_cancel"))

    check("点取消动作调用后端 cancel", win.run_action("_on_cancel") and ctrl.cancelled == 1,
          repr(ctrl.cancelled))
    check("取消有日志反馈", "取消" in win.log.toPlainText(), win.log.toPlainText()[-60:])

    ctrl.st = {"busy": False, "label": "", "progress": "", "queued": 0}
    win._update_actions()
    check("结束后文案清空", win.lbl_run.text() == "", repr(win.lbl_run.text()))


def main():
    case_humanizer()
    case_solver()
    case_controller()
    case_gui()
    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
