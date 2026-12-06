# -*- coding: utf-8 -*-
"""P2-2 离线测试：状态监视修复。

A. 异常状态值 → 退避（不热循环）+ 告警；
B. not_found 与确认步数拆分（不再提前误报）；
C. 查不到次数上限 → 退出并告警；D. TTL 超时退出；
E. 每轮按截止时间取前 cap 个（消灭饥饿）；F. 配置热更新即时生效；
G. 全链路日志落盘 + 轮转。
"""
from __future__ import annotations
import os
import sys
import time
import tempfile
import pathlib

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from kernel.models import Task
from plugins.status_watch.service import StatusWatcher, DEFAULT_STATUS_WATCH
from kernel.event_log import EventLog

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


def base_now():
    import datetime as dt
    return dt.datetime.now().replace(hour=12, minute=0, second=0, microsecond=0).timestamp()


def main():
    now = base_now()

    print("== A. 异常状态值退避 ==")
    logs = []
    w = StatusWatcher(lambda ts: {str(t.task_id): "怪状态XYZ" for t in ts},
                      on_log=lambda *a: logs.append(a),
                      cfg={})
    t1 = Task(task_id="T1", title="作业一")
    w.watch_confirm(t1, now=now)
    e = w._entries["T1"]
    e.next_at = now + 1      # 立即到期
    w.poll(now=now + 1)
    e = w._entries["T1"]
    check("解析失败 → 退避（next_at 推后）", e.next_at > now + 60, str(e.next_at - now))
    check("解析失败 → 告警", any("无法解析" in a[0] for a in logs), repr(logs))
    check("解析失败不消耗确认步数", e.attempts == 0, str(e.attempts))
    seen = []
    w2 = StatusWatcher(lambda ts: (seen.append(1), {str(t.task_id): "怪状态XYZ" for t in ts})[1],
                       cfg={})
    w2.watch_confirm(Task(task_id="T2", title="X"), now=now)
    for k in range(3):
        en = w2._entries["T2"]
        en.next_at = now + 1
        w2.poll(now=now + 1 + k * 3600)
    check("退避后不再高频访问（3 轮只查 3 次）", len(seen) == 3, str(len(seen)))

    print("== B. not_found 与确认步数拆分 ==")
    logs3 = []
    w3 = StatusWatcher(lambda ts: {str(t.task_id): None for t in ts},
                       on_log=lambda *a: logs3.append(a),
                       cfg={"confirm_steps": "30,120,300,900"})
    w3.watch_confirm(Task(task_id="T3", title="Y"), now=now)
    for k in range(3):
        en = w3._entries["T3"]
        en.next_at = now + 1
        w3.poll(now=now + 1 + k * 3600)
    en = w3._entries.get("T3")
    check("查不到不消耗确认步数", en is not None and en.attempts == 0,
          repr((en and en.attempts, en and en.not_found)))
    check("查不到不提前误报", not any("提交可能未成功" in a[0] for a in logs3), repr(logs3))

    print("== C/D. 查不到上限/TTL 退出 ==")
    logs4 = []
    w4 = StatusWatcher(lambda ts: {str(t.task_id): None for t in ts},
                       on_log=lambda *a: logs4.append(a),
                       cfg={"max_not_found": 3, "not_found_ttl_hours": 24})
    w4.watch_confirm(Task(task_id="T4", title="Z"), now=now)
    for k in range(4):
        if "T4" in w4._entries:
            w4._entries["T4"].next_at = now + 1
        w4.poll(now=now + 1 + k * 3600)
    check("查不到 3 次后退出", "T4" not in w4.watched())
    check("退出时告警", any("多次查不到" in a[0] for a in logs4), repr(logs4))
    # TTL 超时：第一次查不到即退出
    logs5 = []
    w5 = StatusWatcher(lambda ts: {str(t.task_id): None for t in ts},
                       on_log=lambda *a: logs5.append(a),
                       cfg={"max_not_found": 100, "not_found_ttl_hours": 1})
    w5.watch_confirm(Task(task_id="T5", title="W"), now=now - 7200)   # 已过 TTL
    w5._entries["T5"].next_at = now + 1
    w5.poll(now=now + 1)
    check("TTL 超时退出", "T5" not in w5.watched())

    print("== E/F. 防饥饿 + 热更新 ==")
    got = []
    cfg6 = {**DEFAULT_STATUS_WATCH, "max_entries_per_round": 5, "max_pages_per_round": 99}
    w6 = StatusWatcher(lambda ts: (got.extend(str(t.task_id) for t in ts),
                                   {str(t.task_id): "submitted" for t in ts})[1],
                       cfg=cfg6)
    for i in range(20):
        ti = Task(task_id="N%02d" % i, title="作业%d" % i,
                  course_id="C%02d" % i, deadline_ts=now + (20 - i) * 60)
        w6.watch_deadline(ti, now=now)
    w6.poll(now=now + 61)
    check("一轮只查 cap 个", len(got) == 5, str(len(got)))
    check("按截止最近优先", got == ["N19", "N18", "N17", "N16", "N15"], repr(got))
    got.clear()
    w6.cfg = {**DEFAULT_STATUS_WATCH, "max_entries_per_round": 2, "max_pages_per_round": 99}
    w6.poll(now=now + 130)   # 热更新后下一轮生效
    check("热更新即时生效", len(got) == 2, str(len(got)))

    print("== G. 全链路日志落盘 + 轮转 ==")
    d = pathlib.Path(tempfile.mkdtemp(prefix="evlog_"))
    el = EventLog(d / "logs" / "app.log", max_bytes=200)
    el.append("第一条日志", "warn")
    p = d / "logs" / "app.log"
    check("日志落盘", p.exists() and "第一条日志" in p.read_text(encoding="utf-8"))
    for i in range(20):
        el.append("填充日志行 %d" % i)
    check("超限后轮转", (d / "logs" / "app.log.1").exists())
    check("新日志继续写", "填充日志行" in p.read_text(encoding="utf-8"))

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
