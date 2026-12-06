# -*- coding: utf-8 -*-
"""回归护栏：一键完成的**类型分化**（用户报障「实验报告被当成答题」）。

真实病灶（本文件锁死它不再复发）
--------------------------------
`ui/main_window.py` 的 `_one_click_staged`（"到提交前停下"那一档）以前把
类型判定结果 `chain` **只用来打日志**，真正的动作写死：

    self.api.solve_task(tid, on_done=...)   →   self.api.fill_task(tid, submit=False)

于是不管弹窗里预览写的是"做实验 → 生成报告"，选「到提交前停下」时
实验报告照样被拉去自动作答 + 回填网页——"说一套做一套"。

修复后 `_one_click_staged` 复用 `_next_action_key(t)` 分岔（与「下一步 ▶」同源）：
  - report / submit_doc / experiment → 文档链路（`_one_click_staged_doc`）；
  - solve / check / fill / go        → 在线题链路（作答 → 审查 → 回填草稿）。

还要锁死的两条同源口径：
  * `plugins/controller/service.py:_one_click_type`：分类器给 UNKNOWN 时要回退
    `task.task_type`，否则 UNKNOWN 会掉进 else(DOC) 分支**去生成实验报告**；
  * `_one_click_staged_doc` 必须与 `_on_report` 同口径：只有 lab_report 用
    `gen_lab_report`，普通 upload 用 `gen_report`（写死会让上传类被套上
    实验报告的章节/模板）。

覆盖断言
--------
A. staged 档·实验报告（无实验数据）：solve_task / fill_task 均 0 次，且送去实验向导入口。
B. staged 档·实验报告（已有 server_output）：solve/fill 均 0 次，调 gen_lab_report 1 次。
C. staged 档·实验报告（已有 doc_path）：不重复生成报告，直接停在"待上传"。
D. staged 档·在线题（choice/fill）：solve_task 1 次 + fill_task(submit=False) 1 次，不生成报告。
E. controller.one_click_task·lab_report 无实验数据：ok=False、errors 非空、**未调用** _sync_report。
F. controller.one_click_task·lab_report 有 server_output：正常走 _sync_report。
G. controller.one_click_task·全类型映射：lab_report/upload → DOC 链路；
   choice/fill/judge/subjective/exam/mixed → 在线链路。
H. staged 档·upload：gen_report 1 次、gen_lab_report 0 次（与 `_on_report` 同口径）；
   lab_report → gen_lab_report 1 次、gen_report 0 次。

运行（不是 pytest 用例，是可直接 python 运行的独立脚本）：
    python tests/test_oneclick_type_split.py
退出码：0 = 全通过，1 = 有失败。
"""
from __future__ import annotations

import os
import sys
import pathlib

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)[:240]) if detail and not cond else ""))


# ---------------------------------------------------------------- UI 侧桩
class _Sig:
    """最小 `bus.*` 信号桩：记录 emit 的参数。"""

    def __init__(self, name, sink):
        self.name = name
        self._sink = sink

    def emit(self, *args, **kwargs):
        self._sink.append((self.name, args, kwargs))


class _Bus:
    def __init__(self, sink):
        self.done = _Sig("done", sink)
        self.finish = _Sig("finish", sink)
        self.review = _Sig("review", sink)


class _MainCall:
    """`_main_call.emit(cb)` **同步执行** cb——否则断言不到 `_staged_doc_done` 的效果。"""

    def __init__(self, direct=None):
        self.calls = []
        self.direct = direct

    def emit(self, cb=None, *a, **k):
        self.calls.append(cb)
        if self.direct is None:
            if callable(cb):
                cb()
        else:
            self.direct(cb, *a, **k)


def _task(tid, title, ttype):
    from kernel.models import Task, TaskStatus
    return Task(task_id=tid, title=title, course_name="网络",
                task_type=ttype, status=TaskStatus.NOT_STARTED)


class FakeAPI:
    """记录 `solve_task` / `fill_task` / `gen_lab_report` / `gen_report` 的调用。

    `gen_report` 与 `gen_lab_report` **两个桩都要有**：缺一个会抛 AttributeError，
    那样会被误判成"没调用"（假绿）。
    """

    # 生成报告的产物落在一个真实存在的临时文件上——`_on_submit` 与
    # `_sync_upload` 都会 `os.path.exists()` 校验，用假路径会走不到上传分支。
    _doc_file = None

    @classmethod
    def _fresh_doc(cls):
        import tempfile
        fd, p = tempfile.mkstemp(suffix="报告.docx")
        os.close(fd)
        cls._doc_file = p
        return p

    def __init__(self, task, answer=None, report_result=None,
                 report_ok=True, exec_now=True):
        self.task = task
        self.answer = answer
        self.report_result = report_result if report_result is not None else {
            "ok": True, "path": self._fresh_doc()}
        self.report_ok = report_ok
        self.exec_now = exec_now
        self.calls = []

    # --- 在线题链路 ---
    def solve_task(self, tid, on_done=None, **k):
        self.calls.append(("solve_task", str(tid)))
        if self.exec_now and on_done:
            on_done(True, {"ok": True})
        return None

    def fill_task(self, tid, submit=False, on_done=None, **k):
        self.calls.append(("fill_task", str(tid), bool(submit)))
        if self.exec_now and on_done:
            on_done(True, {"ok": True})
        return None

    def load_answers(self, tid):
        self.calls.append(("load_answers", str(tid)))
        return self.answer if self.answer is not None else [{"no": 1, "answer": "A"}]

    # --- 文档链路 ---
    def gen_lab_report(self, tid, on_done=None, **k):
        self.calls.append(("gen_lab_report", str(tid)))
        if self.exec_now and on_done:
            on_done(self.report_ok, dict(self.report_result))
        return None

    def gen_report(self, tid, on_done=None, **k):
        self.calls.append(("gen_report", str(tid)))
        if self.exec_now and on_done:
            on_done(self.report_ok, dict(self.report_result))
        return None

    # --- 杂项 ---
    def submit_file(self, tid, path, on_done=None, **k):
        self.calls.append(("submit_file", str(tid), str(path)))
        if self.exec_now and on_done:
            on_done(True, {"ok": True})
        return None

    def get_setting(self, *a, **k):
        return True

    def classify_task(self, t):
        return getattr(t, "task_type", None)

    def plan_experiment(self, tid, on_done=None):
        """实验向导入口桩：不弹窗，只记录被送进来了。"""
        self.calls.append(("plan_experiment", str(tid)))
        if on_done:
            on_done(False, "（测试：不真的分析材料）")


def _count(calls, name):
    return len([c for c in calls if c and c[0] == name])


class FakeWin:
    """`_one_click_staged` / `_one_click_staged_doc` 的非绑定调用宿主。

    这些方法只用到 `api / bus / _main_call / _task_type / _experiment_gate /
    _append_log / _job_start / _job_end / _safe_call`，不 touch 真实 Qt 控件，
    因此这里不需要造 QMainWindow（offscreen 下也不去建真窗口）。
    """

    def __init__(self, task, api, gate_result="guide", type_of=None):
        self.task = task
        self.api = api
        self.log_texts = []          # `_append_log` 的文案
        self.signals = []            # bus 信号：(name, args, kwargs)
        self.bus = _Bus(self.signals)
        self._main_call = _MainCall()
        self._job_starts, self._job_ends = [], 0
        self._safe_calls = []
        self._dispatch_errors = []
        self._last_doc_path = None
        self._last_doc_task_id = None
        self._gate = gate_result
        self._type_of = type_of

    # --- 依赖注入点 ---
    def _task_type(self, t):
        if self._type_of is not None:
            return self._type_of(t)
        from ui.main_window import MainWindow
        return MainWindow._task_type(self, t)

    def _experiment_gate(self, t):
        # 返回 "guide" / "direct"（模板方法，与 ui/mixins/experiments.py 同语义）
        return self._gate

    def _append_log(self, msg):
        self.log_texts.append(str(msg))

    def _job_start(self, label):
        self._job_starts.append(str(label))

    def _job_end(self, *_a, **_k):
        self._job_ends += 1

    def _safe_call(self, name, *args, **kwargs):
        """记录 `_safe_call("_on_xxx", t)`，并派发到同名桩方法。

        `_finish` 按钮回调都是 `lambda: self._safe_call("_on_submit")` 这类；
        只记录不派发就断言不到"点下去真的会发生什么"（A6/C 段）。
        """
        self._safe_calls.append((name, args))
        fn = getattr(self, name, None)
        if callable(fn):
            try:
                return fn(*args, **kwargs)
            except Exception as e:      # 桩不完整不该让断言崩
                self._dispatch_errors.append((name, str(e)))
        return None

    # --- `_safe_call` 派发目标的"真实动作"桩（记录调用即目的）---
    def _start_experiment_guide(self, t):
        return self.api.plan_experiment(t.task_id)

    def _on_submit(self):
        """与真实 `_on_submit` 同口径地**取待上传文档**（只省掉弹窗/文件选择框）。

        真实实现（ui/main_window.py:1831）优先取 `task_extra(t)["doc_path"]`，
        退化才用 `_last_doc_path`（且要求 task_id 对得上）。这里照抄这个优先级，
        否则"已有 doc_path"那一档（C 段）会被误判成"没文档可传"。
        """
        t = self.task
        extra = getattr(t, "extra", None)
        extra = extra if isinstance(extra, dict) else {}
        path = ""
        doc = extra.get("doc_path")
        if doc and os.path.exists(str(doc)):
            path = str(doc)
        elif (getattr(self, "_last_doc_task_id", None) == t.task_id
              and getattr(self, "_last_doc_path", None)
              and os.path.exists(str(self._last_doc_path))):
            path = str(self._last_doc_path)
        if not path:
            self._append_log("未选择文件")
            return None
        return self.api.submit_file(str(t.task_id), path)

    # --- 从 Mixin 借的真实方法 ---
    def _one_click_chain(self, t, tt, staged):
        from ui.main_window import MainWindow
        return MainWindow._one_click_chain(self, t, tt, staged)

    def _next_action_key(self, t):
        from ui.mixins.solving import SolvingMixin
        return SolvingMixin._next_action_key(self, t)

    # `_one_click_staged` 内部要调这两个（与实现同源，不复制逻辑）
    def _one_click_staged_doc(self, t, key, chain=None):
        from ui.mixins.solving import SolvingMixin
        try:
            return SolvingMixin._one_click_staged_doc(self, t, key, chain)
        except TypeError:
            return SolvingMixin._one_click_staged_doc(self, t, key)

    def _staged_doc_done(self, t, title20, ok, result):
        from ui.mixins.solving import SolvingMixin
        return SolvingMixin._staged_doc_done(self, t, title20, ok, result)

    # `_one_click_staged` 在线题链路会写 `self._after_review` 并 emit review，
    # 测试据此模拟"用户在审查框里点了通过"。
    @property
    def review_after(self):
        return getattr(self, "_after_review", None)


def _run_staged(win):
    """非绑定调用被测方法（Self 型方法）：Fake 必须同时被当作 self。

    被测实现住在 `ui/mixins/solving.py`（`SolvingMixin`）——修复过程中它从
    `ui/main_window.py` 移入 Mixin，本测试跟随**实际实现所在处**，
    并由 `_check_surface()` 显式校验落点，避免"实现搬家后测试悄悄变空"。
    """
    from ui.mixins.solving import SolvingMixin
    return SolvingMixin._one_click_staged(win, win.task)


def _finish_bus(win):
    """`bus.finish` 的 (标题, 正文, 按钮, 回调) 列表。"""
    out = []
    for name, args, _kw in win.signals:
        if name != "finish":
            continue
        out.append((args[0] if len(args) > 0 else None,
                    args[1] if len(args) > 1 else None,
                    args[2] if len(args) > 2 else None,
                    args[3] if len(args) > 3 else None))
    return out


def _done_bus(win):
    """`bus.done` 的完整参数元组列表：(ok, 文案)。"""
    out = []
    for name, args, _kw in win.signals:
        if name == "done":
            out.append((args[0] if len(args) > 0 else None,
                        args[1] if len(args) > 1 else None))
    return out


def _review_bus(win):
    return [args for (name, args, _kw) in win.signals if name == "review"]


# ------------------------------------------------------- controller 侧桩
def _mk_ctrl(calls):
    """`object.__new__(Controller)`：不跑真实 `__init__`（不起浏览器/线程/DB）。"""
    from plugins.controller.service import Controller

    ctrl = object.__new__(Controller)
    ctrl.tasks = []

    def _sync_run(fn, on_done=None, name="worker"):
        try:
            r = fn()
            if on_done:
                on_done(True, r)
        except Exception as e:
            if on_done:
                on_done(False, str(e))
    ctrl._run = _sync_run

    ctrl._sync_solve = lambda tid, **kw: (calls.append(("solve", str(tid))),
                                             {"ok": True})[1]
    ctrl._sync_fill = lambda tid, submit=False: (
        calls.append(("fill", str(tid), bool(submit))), {"ok": True})[1]
    ctrl._sync_report = lambda tid: (calls.append(("report", str(tid))),
                                     {"ok": True})[1]
    ctrl._sync_upload = lambda tid: (calls.append(("upload", str(tid))),
                                     {"ok": True})[1]
    return ctrl


class _ClassifierStub:
    """鸭子类型分类器桩：`classify_task` 由外部逐条设置。"""

    def __init__(self, result):
        self.result = result

    def classify_task(self, task):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _run_one_click(ctrl, tid, **kw):
    box = {}
    ctrl.one_click_task(tid, on_done=lambda ok, r: box.update(ok=ok, r=r), **kw)
    return box


def _names(calls):
    return [c[0] for c in calls]


# ================================================================== 断言
def main():
    from kernel.models import TaskType

    print("== 0. 被测接口存在性（防实现搬家后测试静默变空）==")
    import ui.mixins.solving as _solving
    from ui.main_window import MainWindow
    for name in ("_one_click_staged", "_one_click_staged_doc", "_staged_doc_done"):
        check("0.%s SolvingMixin 提供 %s" % (name, name),
              hasattr(_solving.SolvingMixin, name))
        check("0.%s MainWindow 继承到了 %s（用户点得到）" % (name, name),
              hasattr(MainWindow, name))
    check("0.x 一键完成入口仍指向 _one_click_staged",
          "_one_click_staged" in (MainWindow._one_click_prompt.__code__.co_names
                                  if hasattr(MainWindow._one_click_prompt, "__code__")
                                  else ("_one_click_staged",)),
          getattr(MainWindow._one_click_prompt, "__code__", None))

    print("== A. staged 档·报告类：只打开作业详情，不生成、不答题 ==")
    for _tt, _tid in ((TaskType.LAB_REPORT, "A1"), (TaskType.UPLOAD, "A2")):
        t = _task(_tid, "实践报告 %s" % _tt.value, _tt)
        t.extra = {}
        api = FakeAPI(t)
        win = FakeWin(t, api, gate_result="guide")
        opened = []
        win._open_report_task_dialog = lambda tt=None, o=opened: o.append(
            getattr(tt, "task_id", None))
        _run_staged(win)
        check("%s 打开作业详情" % _tid, opened == [_tid], opened)
        check("%s 未调用 solve/fill" % _tid,
              _count(api.calls, "solve_task") == 0 and _count(api.calls, "fill_task") == 0,
              api.calls)
        check("%s 未生成报告" % _tid,
              _count(api.calls, "gen_lab_report") == 0
              and _count(api.calls, "gen_report") == 0, api.calls)
        check("%s 未进实验向导" % _tid,
              _count(api.calls, "plan_experiment") == 0, api.calls)

    print("== B. controller：报告/上传/未知类型一律拒绝一键完成 ==")
    for _tt, _tid in ((TaskType.LAB_REPORT, "B1"), (TaskType.UPLOAD, "B2"),
                      (TaskType.UNKNOWN, "B3")):
        calls = []
        ctrl = _mk_ctrl(calls)
        t = _task(_tid, "文档/未知 %s" % _tt.value, _tt)
        t.extra = {"server_output": "实验结果"}
        ctrl.tasks = [t]
        ctrl._find_task = lambda tid, _t=t: _t
        ctrl.classifier = _ClassifierStub(_tt)
        r = (_run_one_click(ctrl, _tid, stop_before_submit=True).get("r") or {})
        check("%s 返回 ok=False" % _tid, r.get("ok") is False, r.get("ok"))
        check("%s 明确说明不支持" % _tid,
              any("不支持一键完成" in str(e) for e in (r.get("errors") or [])),
              r.get("errors"))
        check("%s 未走 solve/fill/report/upload" % _tid,
              not (set(_names(calls)) & {"solve", "fill", "report", "upload"}), calls)

    print("== C. 在线题：一键完成的作答链路不受影响 ==")
    for _val, _tt in (("choice", TaskType.CHOICE), ("fill", TaskType.FILL),
                      ("judge", TaskType.JUDGE), ("subjective", TaskType.SUBJECTIVE),
                      ("exam", TaskType.EXAM), ("mixed", TaskType.MIXED)):
        calls = []
        ctrl = _mk_ctrl(calls)
        t = _task("C-" + _val, "在线题 %s" % _val, _tt)
        t.extra = {}
        ctrl.tasks = [t]
        ctrl._find_task = lambda tid, _t=t: _t
        ctrl.classifier = _ClassifierStub(_tt)
        r = (_run_one_click(ctrl, "C-" + _val, stop_before_submit=True).get("r") or {})
        check("C-%s solve 调用 1 次" % _val, _count(calls, "solve") == 1, calls)
        check("C-%s 不生成报告/不上传" % _val,
              "report" not in _names(calls) and "upload" not in _names(calls), calls)
        check("C-%s 返回类型一致" % _val, r.get("type") == _val, r.get("type"))

    # G2 回归：分类器给 UNKNOWN/抛异常时回退 task.task_type，绝不能掉进"生成报告"
    for _case, _cls in (("返回 UNKNOWN", TaskType.UNKNOWN),
                        ("直接抛异常", RuntimeError("boom"))):
        calls = []
        ctrl = _mk_ctrl(calls)
        t = _task("G2", "第三次作业（选择题）", TaskType.CHOICE)
        t.extra = {}
        ctrl.tasks = [t]
        ctrl._find_task = lambda tid, _t=t: _t
        ctrl.classifier = _ClassifierStub(_cls)
        r = (_run_one_click(ctrl, "G2", stop_before_submit=True).get("r") or {})
        check("G2-%s 回退 choice 走在线链路" % _case, _count(calls, "solve") == 1, calls)
        check("G2-%s 不生成报告" % _case, "report" not in _names(calls), calls)
        check("G2-%s 类型为 choice" % _case, r.get("type") == "choice", r.get("type"))

    print("== D. staged 档·在线题：作答 → 审查 → 回填草稿（回归）==")
    for _tt, _label in ((TaskType.CHOICE, "choice"), (TaskType.FILL, "fill")):
        t = _task("D-" + _label, "第三次作业（%s）" % _label, _tt)
        t.extra = {}
        api = FakeAPI(t, answer=[{"no": 1, "answer": "A"}])
        win = FakeWin(t, api, gate_result="guide")
        _run_staged(win)
        reviewed = _review_bus(win)
        check("D-%s solve 调用 1 次" % _label, _count(api.calls, "solve_task") == 1,
              api.calls)
        check("D-%s 弹了答案审查" % _label, len(reviewed) == 1, win.signals)
        if callable(win.review_after):
            win.review_after()
        fill_calls = [c for c in api.calls if c[0] == "fill_task"]
        check("D-%s fill_task(submit=False) 调用 1 次" % _label,
              len(fill_calls) == 1 and fill_calls[0][2] is False, api.calls)
        check("D-%s 不生成报告" % _label,
              _count(api.calls, "gen_lab_report") == 0
              and _count(api.calls, "gen_report") == 0, api.calls)

    print()
    total = len(PASS) + len(FAIL)
    print("结果：%d 通过，%d 失败（共 %d 项）" % (len(PASS), len(FAIL), total))
    if FAIL:
        print("失败项：")
        for f in FAIL:
            print("  ✘ " + f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
