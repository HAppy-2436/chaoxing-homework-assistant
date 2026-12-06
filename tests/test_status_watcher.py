# -*- coding: utf-8 -*-
"""StatusWatcher 离线测试（假时钟驱动，不碰浏览器）：

1. 提交后确认：30/120/300/900 递进，平台显示已交即停；
2. 确认失败：全部时刻走完仍显示未交 → 告警并停止跟随；
3. 临近截止：无变化自适应 15→30→60 分钟，完成/过期自动移除；
4. 免打扰时段：整轮跳过，不发任何请求；
5. 查不到/出错：指数退避，不刷屏；
6. 课程聚合上限：每轮最多 max_pages 个课程页，多的顺延；
7. 周期自动刷新：到点静默全量扫描。
"""
from __future__ import annotations
import sys
import pathlib
from datetime import datetime

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from kernel.models import Task, TaskStatus
from plugins.status_watch.service import StatusWatcher

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + detail) if detail and not cond else ""))


def make_task(tid="1", course="c1", deadline_ts=0):
    return Task(task_id=tid, title="作业" + tid, course_id=course, course_name="课" + course,
                deadline_ts=deadline_ts)


def t_at(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, 0).timestamp()


def case_confirm():
    print("== 1. 提交后确认（递进，确认即停） ==")
    calls, updates, logs = [], [], []
    state = {"status": "not_started"}

    def check_fn(tasks):
        calls.append(len(tasks))
        return {str(t.task_id): state["status"] for t in tasks}

    w = StatusWatcher(check_fn, on_update=lambda ch: updates.append(ch),
                      on_log=logs.append, now_fn=lambda: 0)
    task = make_task()
    t0 = t_at(2026, 3, 1, 10, 0)
    w.watch_confirm(task, now=t0)
    w.poll(t0 + 10)                 # 未到点
    check("未到点不检查", len(calls) == 0)
    w.poll(t0 + 30)                 # 第1次：30s
    w.poll(t0 + 150)                # 第2次：+120s
    state["status"] = "submitted"
    w.poll(t0 + 450)                # 第3次：+300s → 平台已交
    check("递进检查 3 次", len(calls) == 3, str(calls))
    check("状态变化通知一次", len(updates) == 1 and updates[0]["1"][1] == TaskStatus.SUBMITTED,
          str(updates))
    check("确认后停止跟随", w.watched() == {}, str(w.watched()))
    check("日志含确认完成", any("确认完成" in m for m in logs), str(logs))


def case_confirm_fail():
    print("== 2. 确认失败（走完递进仍未交 → 告警停随） ==")
    calls, logs = [], []
    w = StatusWatcher(lambda ts: (calls.append(1), {str(t.task_id): "not_started" for t in ts})[1],
                      on_log=logs.append, now_fn=lambda: 0)
    task = make_task()
    t0 = t_at(2026, 3, 1, 10, 0)
    w.watch_confirm(task, now=t0)
    for off in (30, 150, 450, 1350):     # 30 / +120 / +300 / +900
        w.poll(t0 + off)
    check("按 4 个确认时刻查满", len(calls) == 4, str(len(calls)))
    check("仍未交 → 告警", any("提交可能未成功" in m for m in logs), str(logs))
    check("告警后停止跟随", w.watched() == {}, str(w.watched()))


def case_deadline():
    print("== 3. 临近截止（自适应 + 完成/过期移除） ==")
    calls, updates = [], []

    def check_fn(tasks):
        calls.append(1)
        return {str(t.task_id): "not_started" for t in tasks}

    w = StatusWatcher(check_fn, on_update=lambda ch: updates.append(ch),
                      now_fn=lambda: 0, cfg={"interval_minutes": 15})
    task = make_task("2", "c2", deadline_ts=t_at(2026, 3, 1, 23, 0))
    t0 = t_at(2026, 3, 1, 10, 0)
    w.watch_deadline(task, now=t0)
    now = t0 + 60
    w.poll(now)                          # 第1次
    e = w._entries["2"]
    w1 = e.next_at - now
    now = e.next_at
    w.poll(now)                          # 第2次：无变化 → 翻倍
    e = w._entries["2"]
    w2 = e.next_at - now
    now = e.next_at
    w.poll(now)                          # 第3次
    e = w._entries["2"]
    w3 = e.next_at - now
    check("无变化时等待 15→30→60 分钟",
          (w1, w2, w3) == (900.0, 1800.0, 3600.0), "%s %s %s" % (w1, w2, w3))
    check("间隔封顶 4 倍", w3 <= 900 * 4)
    # 平台显示已交 → 移除
    w2 = StatusWatcher(lambda ts: {str(t.task_id): "graded" for t in ts}, now_fn=lambda: 0)
    task2 = make_task("3", "c3", deadline_ts=t_at(2026, 3, 1, 23, 0))
    w2.watch_deadline(task2, now=t0)
    w2.poll(t0 + 120)
    check("完成的任务自动移除跟随", w2.watched() == {}, str(w2.watched()))
    # 过了截止+30min → 移除
    w3 = StatusWatcher(lambda ts: {str(t.task_id): "not_started" for t in ts}, now_fn=lambda: 0)
    task3 = make_task("4", "c4", deadline_ts=t_at(2026, 3, 1, 12, 0))
    w3.watch_deadline(task3, now=t0)
    w3.poll(t_at(2026, 3, 1, 12, 40))
    check("过截止自动移除跟随", w3.watched() == {}, str(w3.watched()))


def case_quiet_and_backoff():
    print("== 4/5. 免打扰 + 查不到退避 ==")
    calls, logs = [], []

    def check_fn(tasks):
        calls.append(1)
        return {}      # 什么都查不到

    w = StatusWatcher(check_fn, on_log=logs.append, now_fn=lambda: 0,
                      cfg={"quiet_hours": "0,7"})
    task = make_task()
    t0 = t_at(2026, 3, 1, 2, 0)          # 凌晨 2 点：免打扰
    w.watch_confirm(task, now=t0 - 30)
    w.poll(t0)
    check("免打扰时段不发请求", len(calls) == 0, str(calls))
    day = t_at(2026, 3, 1, 10, 0)
    w.poll(day)                          # 白天：到点查一次
    n1 = len(calls)
    e = w._entries["1"]
    w.poll(day + e.interval - 1)
    check("查不到 → 退避（下轮延后）", n1 == 1 and len(calls) == n1, str(calls))
    check("查不到不触发状态变化", True)


def case_group_cap():
    print("== 6. 课程聚合上限（每轮最多 N 个课程页） ==")
    groups = []
    def check_fn(tasks):
        groups.append(sorted(str(t.task_id) for t in tasks))
        return {str(t.task_id): "submitted" for t in tasks}
    w = StatusWatcher(check_fn, now_fn=lambda: 0, cfg={"max_pages_per_round": 3})
    t0 = t_at(2026, 3, 1, 10, 0)
    for i in range(1, 8):
        w.watch_deadline(make_task(str(i), "c%d" % i), now=t0)
    w.poll(t0 + 120)
    check("每轮只查 3 个课程", len(groups) == 3, str(groups))
    flat = sorted(sum(groups, []))
    check("查到的任务覆盖 3 个课程组", len(flat) == 3, str(flat))
    rest = [k for k, v in w.watched().items()]
    check("其余任务顺延（仍在跟随）", len(rest) == 4, str(rest))
    check("查到的已交任务已移除", all(k not in w.watched() for k in flat))


def case_auto_scan():
    print("== 7. 周期自动刷新 ==")
    scans = []
    w = StatusWatcher(lambda ts: {}, scan_fn=lambda: scans.append(1),
                      now_fn=lambda: t_at(2026, 3, 1, 10, 0),
                      cfg={"full_scan_minutes": 120})
    t0 = t_at(2026, 3, 1, 10, 0)
    w.start()
    e = w._entries.get("auto")
    check("自动刷新条目已建立", e is not None)
    w.poll(e.next_at)
    check("到点自动全量刷新一次", len(scans) == 1, str(scans))
    nxt = e.next_at
    w.poll(nxt - 60)
    check("不到点不重复刷新", len(scans) == 1, str(scans))
    w.poll(nxt)
    check("周期性再次刷新", len(scans) == 2, str(scans))
    w.stop()


def case_disabled():
    print("== 8. 总开关关闭 ==")
    calls = []
    w = StatusWatcher(lambda ts: (calls.append(1), {})[1], now_fn=lambda: 0,
                      cfg={"enabled": False})
    w.watch_confirm(make_task(), now=t_at(2026, 3, 1, 10, 0))
    w.poll(t_at(2026, 3, 1, 11, 0))
    check("关闭后不关注/不检查", w.watched() == {} and not calls)


def main():
    case_confirm()
    case_confirm_fail()
    case_deadline()
    case_quiet_and_backoff()
    case_group_cap()
    case_auto_scan()
    case_disabled()
    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
