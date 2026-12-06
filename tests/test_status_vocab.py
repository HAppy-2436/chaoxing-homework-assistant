# -*- coding: utf-8 -*-
"""离线测试：平台作业列表的**状态词表**与"没读到状态"的处理。

背景（真实事故，2026-10-17）：《第二章自测题》在平台上是「已完成」（已提交且已判分，
35/35），但扫描器的状态词表只认 已交/已批/待批/逾期/未交/未完成，
「已完成」落在词表外 → 被当成"页面没给状态" → 保留旧值「未交」：
界面于是显示「35/35 · 已提交·待确认」+「未交」，自相矛盾；
状态监视还把它翻回未交并告警"提交可能未成功"。

A. 词表：已完成/未开始/待批阅/待重做/未交/已过期 都要认出来；
B. 优先读平台自己的 `.status` 元素（标题里的词不误判）；
C. 词表外的词 → 标记未知 + 把平台原文存进 extra（可见，不静默）；
D. 定向状态检查**不得**把"没读到状态"上报成"未交"（防降级）。
"""
from __future__ import annotations
import pathlib
import sys
from types import SimpleNamespace

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from kernel.models import Course, Task, TaskStatus          # noqa: E402
from plugins.scanner.service import Scanner                 # noqa: E402

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)) if detail and not cond else ""))


class FakeEl:
    """作业条目替身：data 给 workId，text 是整行文本，status 是 .status 元素文本。"""

    def __init__(self, data="", text="", status=""):
        self._data = data
        self._text = text
        self._status = status

    def get_attribute(self, name):
        return {"data": self._data, "onclick": "", "href": ""}.get(name, "")

    def inner_text(self):
        return self._text

    def evaluate(self, js, *a, **k):
        return self._status if ".status" in str(js) else ""


def mk_scanner():
    s = Scanner.__new__(Scanner)
    s.sel = {"work_match": "work/task"}
    s._parse_errors = 0
    return s


COURSE = SimpleNamespace(course_id="266811011", name="计算机网络",
                         class_id="154284963", cpi="482497399")


CASES = [
    # (行文本, 期望状态, 期望"识别成功")
    ("第二章自测题\n\n已完成\n\n智能分析\n剩余48小时6分钟", TaskStatus.SUBMITTED, True),
    ("第三章自测题\n\n未开始", TaskStatus.NOT_STARTED, True),
    ("第二章作业\n\n待批阅\n\n剩余48小时6分钟", TaskStatus.SUBMITTED, True),
    ("第一次（Protocol Layer）实践报告\n\n待重做\n\n作答记录", TaskStatus.NOT_STARTED, True),
    ("第三次(IPv4)实践报告\n\n未交\n\n剩余228小时6分钟", TaskStatus.NOT_STARTED, True),
    ("某作业\n\n已过期", TaskStatus.OVERDUE, True),
    ("神秘作业\n\n怪词XYZ", TaskStatus.NOT_STARTED, False),
]


def main():
    print("== A. 状态词表（实测词：未开始/未交/待批阅/已完成/待重做/已过期） ==")
    s = mk_scanner()
    for i, (text, want_status, want_known) in enumerate(CASES):
        el = FakeEl("work/task?workId=%d&classId=154284963" % (900 + i), text)
        t = s._parse_work_item(el, COURSE)
        got_known = not bool((t.extra or {}).get("status_unknown"))
        title = text.splitlines()[0]
        check("《%s》→ %s（识别=%s）" % (title, want_status.value, want_known),
              t is not None and t.status == want_status and got_known == want_known,
              repr((t and t.status, t and t.extra)))

    print("== B. 优先读平台自己的 .status 元素 ==")
    s = mk_scanner()
    el = FakeEl("work/task?workId=1001&classId=154284963",
                "未完成实验二\n\n已完成\n\n剩余3小时", status="已完成")
    t = s._parse_work_item(el, COURSE)
    check("标题含「未完成」但 .status=已完成 → 已交",
          t is not None and t.status == TaskStatus.SUBMITTED
          and not (t.extra or {}).get("status_unknown"),
          repr((t and t.status, t and t.extra)))
    el2 = FakeEl("work/task?workId=1002&classId=154284963",
                 "第二章自测题\n\n已完成\n\n剩余3小时", status="未开始")
    t2 = s._parse_work_item(el2, COURSE)
    check(".status=未开始 时不被整行文本里的「已完成」带跑",
          t2 is not None and t2.status == TaskStatus.NOT_STARTED, repr(t2 and t2.status))

    print("== C. 词表外的词要留痕（不静默） ==")
    s = mk_scanner()
    el = FakeEl("work/task?workId=1003&classId=154284963", "神秘作业\n\n批改中\n\n剩余1天")
    t = s._parse_work_item(el, COURSE)
    check("标记未知", bool((t.extra or {}).get("status_unknown")), repr(t.extra))
    check("extra 里存了平台原文", "批改中" in str((t.extra or {}).get("status_raw")),
          repr(t.extra))

    print("== D. 定向状态检查不把「没读到」上报成「未交」 ==")
    from plugins.controller.service import Controller
    c = Controller.__new__(Controller)
    c.ensure_browser = lambda: None
    c._ensure_logged_in = lambda *a, **k: None
    c.courses = [Course(course_id="C1", class_id="9", cpi="1",
                        name="计算机网络", url="http://course.example/x")]
    c._blocking = lambda fn, timeout=300: fn()
    known = Task(task_id="W1", title="第二章作业", course_id="C1",
                 status=TaskStatus.SUBMITTED)
    unknown = Task(task_id="W2", title="第二章自测题", course_id="C1",
                   status=TaskStatus.NOT_STARTED,
                   extra={"status_unknown": True, "status_raw": "？"})
    c.scanner = SimpleNamespace(
        get_tasks=lambda course, include_exam=False: [known, unknown],
        get_courses=lambda: c.courses)
    out = c._check_task_statuses([known, unknown])
    check("已交任务照常上报", out.get("W1") == "submitted", repr(out))
    check("未识别状态不上报（不会被翻成未交）", "W2" not in out, repr(out))

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
