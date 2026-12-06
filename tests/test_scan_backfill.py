# -*- coding: utf-8 -*-
"""扫描后「顺手抓第一次作业内容」的回归测试。

用户的要求：作业布置下来基本不会改，所以**第一次扫描时顺便把内容都爬了**，
后续使用就顺畅了。

锁定这几条：
A. 库里已有题目 → 连页面都不开（第二次以后的扫描不因此变慢）；
B. 没题目、已识别过类型的普通作业 → 开一次页面并抓题入库；
C. 报告/上传类（页面上没有答题表单）→ 不开页、不抓，也不报失败；
D. 「识别类型」和「抓内容」共用同一次开页（goto 恰好 1 次，不是 2 次）；
E. with_content=False（手动批量重新识别）→ 行为与以前完全一致，不抓内容。
"""
from __future__ import annotations
import os
import sys
import pathlib
from types import SimpleNamespace

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)[:200]) if detail and not cond else ""))


_OK_INFO = {"ok": True, "blocked": "", "radio": 0, "checkbox": 0, "textarea": 0,
            "text_input": 0, "file_input": 0, "select": 0, "choice_like": 10,
            "body": "一. 单选题（共10题，100分）", "title": "作业", "url": ""}


def main():
    from plugins.controller.service import Controller
    from kernel.models import Task, TaskType, TaskStatus, Question, QuestionType

    def mk(tid, title, auto_type="", with_questions=False, ttype=TaskType.UNKNOWN):
        t = Task(task_id=tid, title=title, course_id="c1", course_name="课程",
                 url="https://example.invalid/work?workId=" + tid,
                 status=TaskStatus.NOT_STARTED, task_type=ttype)
        t.extra = {"auto_type": auto_type} if auto_type else {}
        return t

    def run(ctrl, tasks, with_content=True, only_unknown=True):
        calls = {"goto": [], "harvest": []}

        class _Page:
            def goto(self, url, **kw):
                calls["goto"].append(url)
        ctrl.tasks = list(tasks)
        ctrl.browser = SimpleNamespace(page=_Page())
        ctrl.ensure_browser = lambda *a, **k: None
        ctrl._ensure_logged_in = lambda log=None: True
        ctrl._cancelled = lambda: False

        import plugins.inspector.service as insp
        old = insp.inspect_page
        insp.inspect_page = lambda page: dict(_OK_INFO)

        def fake_harvest(task, log=None, wait_s=8.0):
            calls["harvest"].append(task.task_id)
            return [Question(qid="0", content="1. 题干", qtype=QuestionType.SINGLE,
                             options=[{"label": "A", "key": "A", "text": "甲"}], raw={})]
        ctrl._harvest_on_open_page = fake_harvest

        box = {}
        ctrl._run = lambda fn, on_done=None, name="": box.update(res=fn())
        try:
            ctrl.auto_classify_tasks([t.task_id for t in tasks],
                                     only_unknown=only_unknown,
                                     with_content=with_content, log=lambda m: None)
        finally:
            insp.inspect_page = old
        return box.get("res") or {}, calls

    ctrl = Controller()

    print("== A. 已有题目的任务：一次页面都不开 ==")
    ta = mk("A1", "第一章自测题", auto_type="choice")
    ctrl.db.replace_questions("A1", [{"qid": "0", "content": "x", "qtype": 0}])
    res, calls = run(ctrl, [ta], with_content=True)
    check("已有内容 → 不开页", calls["goto"] == [], calls["goto"])
    check("已有内容 → 不抓", calls["harvest"] == [], calls["harvest"])
    check("统计为 0", res.get("content_fetched") == 0 and res.get("checked") == 0, res)

    print("== B. 没题目、已识别过类型：开一次页并抓题入库 ==")
    tb = mk("B1", "第二章自测题", auto_type="choice")
    res, calls = run(ctrl, [tb], with_content=True)
    check("开了一次页", len(calls["goto"]) == 1, calls["goto"])
    check("抓了一次内容", calls["harvest"] == ["B1"], calls["harvest"])
    check("题目已落库", len(ctrl.db.list_questions("B1")) == 1,
          ctrl.db.list_questions("B1"))
    check("题目写回内存任务", len(getattr(tb, "questions", []) or []) == 1, tb.questions)
    check("汇总：新抓 1 条", res.get("content_fetched") == 1
          and res.get("content_questions") == 1, res)

    print("== C. 报告类：不开页、不抓、不算失败 ==")
    tc = mk("C1", "第七次(Socket编程)实践报告", auto_type="lab_report",
            ttype=TaskType.LAB_REPORT)
    res, calls = run(ctrl, [tc], with_content=True)
    check("报告类 → 不开页", calls["goto"] == [], calls["goto"])
    check("报告类 → 不抓", calls["harvest"] == [], calls["harvest"])
    check("报告类 → 不算失败", res.get("failed") == 0, res)

    print("== D. 未识别 + 没题目：识别与抓内容共用一次开页 ==")
    td = mk("D1", "第三章自测题")          # 无 auto_type、无题目
    res, calls = run(ctrl, [td], with_content=True)
    check("goto 恰好 1 次（不是 2 次）", len(calls["goto"]) == 1, calls["goto"])
    check("类型已识别", (td.extra or {}).get("auto_type") == "choice", td.extra)
    check("内容也抓到了", len(ctrl.db.list_questions("D1")) == 1)
    check("汇总：检查 1 条 + 新抓 1 条",
          res.get("checked") == 1 and res.get("content_fetched") == 1, res)

    print("== E. with_content=False（手动批量重新识别）行为不变 ==")
    te = mk("E1", "第四章自测题")
    res, calls = run(ctrl, [te], with_content=False)
    check("仍然识别类型", (te.extra or {}).get("auto_type") == "choice", te.extra)
    check("但不抓内容", calls["harvest"] == [] and len(ctrl.db.list_questions("E1")) == 0,
          calls["harvest"])

    print("== F. 有内容但没识别过：只识别，不重复抓 ==")
    tf = mk("F1", "第五章自测题")
    ctrl.db.replace_questions("F1", [{"qid": "0", "content": "y", "qtype": 0}])
    res, calls = run(ctrl, [tf], with_content=True)
    check("开页做识别", len(calls["goto"]) == 1, calls["goto"])
    check("不重复抓内容", calls["harvest"] == [], calls["harvest"])

    print("== G. 测试不污染用户真实日志（app.log） ==")
    from kernel.paths import LOGS_DIR
    from kernel.event_log import EventLog
    el = EventLog(LOGS_DIR / "app.log")
    check("测试进程写的不是用户真实 app.log",
          pathlib.Path(el.path).resolve() != (LOGS_DIR / "app.log").resolve(), el.path)
    el.append("测试不该出现在用户日志里", level="warn")
    real = LOGS_DIR / "app.log"
    body = real.read_text(encoding="utf-8", errors="replace") if real.exists() else ""
    check("真实 app.log 里没有这条测试日志", "测试不该出现在用户日志里" not in body)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + " / ".join(FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
