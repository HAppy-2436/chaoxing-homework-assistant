# -*- coding: utf-8 -*-
"""P2-3 离线测试：扫描提速与进度。

A. _wait_items 短超时+快轮询（出现即走 / 超时兜底）；
B. 截止文本优先取含"截止/剩余"的行；
C. 未知状态保留旧值（已交不回退成未交），真实变化照常上报；
D. 单条解析失败计数。
"""
from __future__ import annotations
import os
import sys
import time
import threading
import pathlib
from types import SimpleNamespace

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from kernel.models import Task, TaskStatus
from plugins.scanner.service import Scanner

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


class FakeEl:
    def __init__(self, data="", text=""):
        self._data = data
        self._text = text

    def get_attribute(self, name):
        return {"data": self._data, "onclick": "", "href": ""}.get(name, "")

    def inner_text(self):
        return self._text

    def evaluate(self, *a, **k):
        return ""


class BadEl:
    def get_attribute(self, name):
        raise RuntimeError("boom")

    def inner_text(self):
        raise RuntimeError("boom")


def mk_scanner():
    s = Scanner.__new__(Scanner)
    s.sel = {"work_match": "work/task"}
    s._parse_errors = 0
    return s


COURSE = SimpleNamespace(course_id="C1", name="高数", class_id="9", cpi="1")


def main():
    print("== A. _wait_items ==")
    s = mk_scanner()
    t0 = time.time()
    got = s._wait_items(lambda: ["x"], timeout_s=8.0)
    el = time.time() - t0
    check("元素出现即刻返回（不再固定 sleep）", got == ["x"] and el < 0.5, "%.2fs" % el)
    t0 = time.time()
    got = s._wait_items(lambda: [], timeout_s=0.6)
    el = time.time() - t0
    check("超时兜底返回空", got == [] and 0.5 <= el < 3.0, "%.2fs" % el)

    print("== B. 截止行优先 ==")
    s = mk_scanner()
    el1 = FakeEl("work/task?workId=123&classId=9",
                 "线性代数作业\n单选 5 题\n剩余 5 天 3 小时\n截止时间：2026-10-01 12:00")
    t = s._parse_work_item(el1, COURSE)
    check("优先取『截止』行", t is not None and "截止时间" in t.deadline, repr(t and t.deadline))
    el2 = FakeEl("work/task?workId=124&classId=9",
                 "作业二\n截止时间：2026-10-02 08:00\n剩余 6 天")
    t2 = s._parse_work_item(el2, COURSE)
    check("无歧义『截止』行照常", t2 is not None and "截止时间" in t2.deadline, repr(t2 and t2.deadline))

    print("== C. 未知状态保留旧值 ==")
    s = mk_scanner()
    el3 = FakeEl("work/task?workId=125&classId=9", "作业三\n截止时间：2026-10-03 08:00")
    t3 = s._parse_work_item(el3, COURSE)
    check("无状态关键词 → 标记未知", (t3.extra or {}).get("status_unknown") is True,
          repr(t3.extra))
    el4 = FakeEl("work/task?workId=126&classId=9", "作业四\n已交\n截止时间：2026-10-04 08:00")
    t4 = s._parse_work_item(el4, COURSE)
    check("有状态关键词 → 不标记", not (t4.extra or {}).get("status_unknown"),
          repr(t4.extra))
    check("状态解析正确", t4.status == TaskStatus.SUBMITTED, repr(t4.status))

    from plugins.controller.service import Controller
    c = Controller.__new__(Controller)
    c._lock = threading.Lock()
    notes = []
    c._notify_status = lambda ch: notes.append(ch)
    c.tasks = [Task(task_id="W1", title="作业", status=TaskStatus.SUBMITTED)]
    merged = Task(task_id="W1", title="作业", status=TaskStatus.NOT_STARTED,
                  extra={"status_unknown": True})
    ch = c._merge_tasks([merged])
    check("已交任务不回退成未交", merged.status == TaskStatus.SUBMITTED, repr(merged.status))
    check("保留旧值不产生状态变化", ch == {} and not notes, repr((ch, notes)))
    real = Task(task_id="W1", title="作业", status=TaskStatus.NOT_STARTED)   # 真实"未交"
    ch2 = c._merge_tasks([real])
    check("真实状态变化照常上报",
          ch2 == {"W1": (TaskStatus.SUBMITTED, TaskStatus.NOT_STARTED)}, repr(ch2))

    print("== D. 解析失败计数 ==")
    s = mk_scanner()
    out = s._parse_work_item(BadEl(), COURSE)
    out2 = s._parse_work_item(BadEl(), COURSE)
    check("坏条目返回 None", out is None and out2 is None)
    check("解析失败计数累计", s._parse_errors == 2, str(s._parse_errors))

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
