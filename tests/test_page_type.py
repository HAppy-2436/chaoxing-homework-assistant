# -*- coding: utf-8 -*-
"""页面级类型识别回归（治"只靠标题识别不行"）。

A. classify_inspection：要求文本/题目构成/提交方式 三种信号各就各位；
B. inspect_page：DOM 采样（FakePage），失败不抛异常；
C. Controller.inspect_task_type：打开页面识别 → 纠正并持久化 auto_type；
   手动类型（manual_type）绝不覆盖；
D. classify_task 优先级：manual_type > auto_type(页面) > 题目 > 标题；
E. 作答解析出题目后自动纠正（_refine_type_by_questions）。
"""
from __future__ import annotations
import os
import sys
import threading
import pathlib

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


def wait_result(ctrl, fn, timeout=30):
    box = {}
    ev = threading.Event()

    def done(ok, res):
        box["ok"], box["res"] = ok, res
        ev.set()
    fn(on_done=done)
    ev.wait(timeout)
    return box


def main():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from plugins.classifier.service import Classifier
    from kernel.models import Task, TaskType
    c = Classifier()

    print("== A. classify_inspection（纯逻辑）==")
    check("要求文本『撰写实践报告』→ lab_report",
          c.classify_inspection({"body": "请撰写计算机网络实践报告，包含分层结构分析"}) == TaskType.LAB_REPORT)
    check("纯选择题页 → choice",
          c.classify_inspection({"radio": 10, "checkbox": 3}) == TaskType.CHOICE)
    check("选择+简答混合 → mixed",
          c.classify_inspection({"radio": 5, "textarea": 2}) == TaskType.MIXED)
    check("纯文本答题 → subjective",
          c.classify_inspection({"textarea": 1, "text_input": 1}) == TaskType.SUBJECTIVE)
    check("纯文件上传 → upload",
          c.classify_inspection({"file_input": 1}) == TaskType.UPLOAD)
    check("无任何信号 → unknown", c.classify_inspection({}) == TaskType.UNKNOWN)
    check("报告文本优先于思考题",
          c.classify_inspection({"body": "完成实验报告，附思考题", "radio": 3}) == TaskType.LAB_REPORT)

    print("== B. inspect_page（DOM 采样）==")
    from plugins.inspector.service import inspect_page

    class FakePage:
        def __init__(self, data=None, boom=False):
            self.data, self.boom = data, boom

        def evaluate(self, js):
            if self.boom:
                raise RuntimeError("JS 执行失败")
            return self.data
    info = inspect_page(FakePage({"radio": 4, "body": "x"}))
    check("采样成功打 ok 标记", info.get("ok") is True and info.get("radio") == 4, info)
    info2 = inspect_page(FakePage(boom=True))
    check("采样失败不抛异常", info2.get("ok") is False and info2.get("error"), info2)

    print("== C. Controller.inspect_task_type ==")
    from plugins.controller.service import Controller
    ctrl = Controller()
    t = Task(task_id="PT1", title="第一次(Protocol Layer)", course_name="计算机网络实践",
             url="http://x/1")
    t.task_type = TaskType.UNKNOWN
    ctrl.tasks = [t]

    class FakeBrowser:
        class page:
            @staticmethod
            def goto(url, **kw):
                FakeBrowser.gone = url
        def __init__(self):
            pass
    fb = FakeBrowser()
    ctrl.browser = fb
    ctrl.ensure_browser = lambda *a, **k: None

    import plugins.inspector.service as insp
    orig_insp = insp.inspect_page
    insp.inspect_page = lambda page, **k: {
        "ok": True, "body": "请撰写计算机网络实践第一次 Protocol Layer 实践报告",
        "radio": 0, "file_input": 1}
    try:
        box = wait_result(ctrl, lambda on_done: ctrl.inspect_task_type("PT1", on_done=on_done))
    finally:
        insp.inspect_page = orig_insp
    res = box.get("res") if box.get("ok") else None
    check("inspect_task_type 成功", bool(res) and res.get("ok"), box)
    if res:
        check("类型已纠正为 lab_report", t.task_type == TaskType.LAB_REPORT, t.task_type)
        check("auto_type 已持久化", (t.extra or {}).get("auto_type") == "lab_report",
              t.extra)
        check("信号摘要有内容", bool(res.get("signals")), res.get("signals"))

    print("== D. 优先级：manual > auto_type > 题目 > 标题 ==")
    t2 = Task(task_id="PT2", title="实验报告", course_name="课",
              extra={"auto_type": "choice"})
    check("auto_type(页面) 覆盖标题", c.classify_task(t2) == TaskType.CHOICE)
    t3 = Task(task_id="PT3", title="实验报告", course_name="课",
              extra={"auto_type": "choice", "manual_type": "upload"})
    check("manual_type 最优先", c.classify_task(t3) == TaskType.UPLOAD)

    print("== E. 作答后按题型自动纠正 ==")
    from kernel.models import Question, QuestionType
    t4 = Task(task_id="PT4", title="第一次作业", course_name="课")
    t4.task_type = TaskType.UNKNOWN
    t4.questions = [Question(qid="q1", content="x", qtype=QuestionType.SINGLE, options=[]),
                    Question(qid="q2", content="y", qtype=QuestionType.SINGLE, options=[])]
    ctrl._refine_type_by_questions(t4)
    check("题目全单选 → choice", t4.task_type == TaskType.CHOICE, t4.task_type)
    t5 = Task(task_id="PT5", title="x", course_name="课", extra={"manual_type": "exam"})
    t5.task_type = TaskType.EXAM
    t5.questions = t4.questions
    ctrl._refine_type_by_questions(t5)
    check("手动类型不被题型纠正", t5.task_type == TaskType.EXAM, t5.task_type)

    ctrl.shutdown()

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
