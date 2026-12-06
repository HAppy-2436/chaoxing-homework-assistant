# -*- coding: utf-8 -*-
"""P2-1 离线测试：提醒系统修复与体验。

A. 去重键 (task_id, rule, hours) + UPSERT（±10 分钟漂移、已通知永不重复）；
B. 近截止补救：进入视野已不足提前量 → 立即补发（按任务去重）；
C. 通知失败不标记已发，重试带上限；
D. 「新任务」开关 + DB 基线（重启不漏/首轮不误报）；
E. 配置解析安全化（非法值回退+告警，不抛不静默死）。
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
from plugins.reminder.service import ReminderService
from kernel.db import Database

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


def mkdb():
    d = pathlib.Path(tempfile.mkdtemp(prefix="remdb_"))
    return Database(d / "app.db")


def svc(cfg, db, sent, ok=True, warns=None):
    def notify(title, message):
        sent.append((title, message))
        return ok
    return ReminderService(cfg, db, notify=notify,
                           on_log=warns.append if warns is not None else None)


def main():
    now = time.time()

    print("== A. 去重 / UPSERT ==")
    db = mkdb()
    sent = []
    cfg = {"enable": True, "rules": [{"name": "r1", "notify_hours": [2]}]}
    s = svc(cfg, db, sent)
    t1 = Task(task_id="T1", title="作业一", course_name="高数", deadline_ts=now + 3 * 3600)
    for _ in range(3):
        s.schedule_for_task(t1)
    check("重复排程不产生重复提醒", len(db.pending_reminders(now + 3 * 3600)) == 1)
    # ±10 分钟漂移去重 / 大漂移更新
    db.upsert_reminder("T1", "r1", 2.0, t1.deadline_ts - 2 * 3600 + 300)
    check("±10min 漂移内不新增",
          len(db.pending_reminders(now + 3 * 3600)) == 1)
    db.upsert_reminder("T1", "r1", 2.0, t1.deadline_ts - 2 * 3600 + 1800)
    check("大漂移只更新不新增", len(db.pending_reminders(now + 3 * 3600)) == 1)
    # 触发一次 → 已通知 → 永不重复（now 推进到提醒时刻之后）
    s.fire_pending({"T1": t1}, now=t1.deadline_ts - 2 * 3600 + 1801)
    check("触发后发 1 条", len(sent) == 1, repr(sent))
    check("触发后已标记",
          db.pending_reminders(t1.deadline_ts) == [])
    s.schedule_for_task(t1)
    check("已通知的 key 不再排程", db.pending_reminders(t1.deadline_ts) == [])

    print("== B. 近截止补救（按任务去重） ==")
    db2 = mkdb()
    sent2 = []
    s2 = svc({"enable": True, "rules": [{"name": "r1", "notify_hours": [4, 2, 1]}]},
             db2, sent2)
    t2 = Task(task_id="T2", title="作业二", course_name="英语",
              deadline_ts=now + 0.5 * 3600)   # 剩 30 分钟
    s2.schedule_for_task(t2)
    pend = db2.pending_reminders(now + 1)
    check("剩30分钟的任务必有提醒", len(pend) == 1, repr(pend))
    check("多规则过期只补一条（按任务去重）",
          len(db2.pending_reminders(now + 3600)) == 1)
    s2.fire_pending({"T2": t2})
    check("补救提醒内容为即将截止",
          sent2 and "即将截止" in sent2[0][0], repr(sent2))
    # 已有历史提醒的任务不再补救
    s2.schedule_for_task(t2)
    check("补救后不再重复", db2.pending_reminders(now + 3600) == [])
    t3 = Task(task_id="T3", title="作业三", course_name="物理",
              deadline_ts=now + 0.25 * 3600)
    db2.add_reminder("T3", "old", now - 100)     # 历史提醒（旧式，hours=NULL）
    s2.schedule_for_task(t3)
    t3_rows = [r for r in db2.pending_reminders(now + 1) if r["task_id"] == "T3"]
    check("已有提醒的任务不再补救（只有旧的那条）", len(t3_rows) == 1, repr(t3_rows))

    print("== C. 通知失败重试带上限 ==")
    db3 = mkdb()
    sent3 = []
    s3 = svc({"enable": True, "rules": [{"name": "r1", "notify_hours": [2]}]},
             db3, sent3, ok=False)
    t4 = Task(task_id="T4", title="作业四", course_name="化学",
              deadline_ts=now + 3600)
    s3.schedule_for_task(t4)
    s3.fire_pending({"T4": t4})
    check("失败不标记已发", len(db3.pending_reminders(now + 3600)) == 1)
    check("失败计数 +1", db3.pending_reminders(now + 3600)[0]["attempts"] == 1)
    s3.fire_pending({"T4": t4})
    s3.fire_pending({"T4": t4})
    check("达到上限后放弃", db3.pending_reminders(now + 3600) == [])
    check("重试 3 次", len(sent3) == 3, str(len(sent3)))
    # 中途成功 → 立即标记
    db4 = mkdb()
    sent4 = []
    s4 = svc({"enable": True, "rules": [{"name": "r1", "notify_hours": [2]}]},
             db4, sent4, ok=False)
    t5 = Task(task_id="T5", title="作业五", course_name="生物", deadline_ts=now + 3600)
    s4.schedule_for_task(t5)
    s4.fire_pending({"T5": t5})          # 失败
    s4.ok = None
    s4.notify = lambda title, message: (sent4.append((title, message)), True)[1]
    s4.fire_pending({"T5": t5})          # 成功
    check("中途成功即标记", db4.pending_reminders(now + 3600) == [] and len(sent4) == 2)

    print("== D. 新任务开关 + DB 基线 ==")
    db5 = mkdb()
    sent5 = []
    s5 = svc({"enable": True, "rules": [], "notify_new_tasks": False}, db5, sent5)
    a = Task(task_id="A1", title="旧任务", course_name="课")
    s5.schedule_all([a])
    b = Task(task_id="B1", title="新任务", course_name="课")
    s5.schedule_all([a, b])
    check("首轮不误报新任务", all("新任务" not in t[0] for t in sent5), repr(sent5))
    check("开关关闭不通知新任务", not any("发现新任务" in t[0] for t in sent5), repr(sent5))
    sent5.clear()
    s5.cfg["notify_new_tasks"] = True
    c = Task(task_id="C1", title="又一个新任务", course_name="课")
    s5.schedule_all([a, b, c])
    check("开关打开后通知新任务", any("发现新任务" in t[0] for t in sent5), repr(sent5))

    # DB 基线：重启后已知任务不算新
    db5.upsert_task({"task_id": "A1", "title": "旧任务", "course_name": "课"})
    db5.upsert_task({"task_id": "B1", "title": "新任务", "course_name": "课"})
    sent6 = []
    s6 = svc({"enable": True, "rules": [], "notify_new_tasks": True}, db5, sent6)
    d1 = Task(task_id="D1", title="真正的新任务", course_name="课")
    s6.schedule_all([a, b, d1])
    new_msgs = [t for t in sent6 if "发现新任务" in t[0]]
    check("DB 基线：重启不漏不错报", len(new_msgs) == 1 and "D1" not in str(new_msgs)
          and "真正的新任务" in str(new_msgs), repr(new_msgs))

    print("== E. 配置解析安全化 ==")
    warns = []
    s7 = svc({"enable": True, "rules": "bad", "quiet_hours": ["a", "b"],
              "check_interval_min": "xx", "notify_hours": [1]}, mkdb(), [], warns=warns)
    t7 = Task(task_id="E1", title="作业E", deadline_ts=now + 3600)
    try:
        s7.schedule_for_task(t7)
        ok1 = True
    except Exception as e:
        ok1 = False
        print("    schedule 抛错:", e)
    check("rules 非法不抛", ok1)
    check("quiet_hours 非法不抛且忽略", s7._in_quiet_hours() is False)
    check("非法配置有告警（不静默）", any("非法" in w for w in warns), repr(warns))
    check("间隔非法回退 600s", abs(s7._interval() - 600) < 1e-6, str(s7._interval()))
    warns.clear()
    s8 = svc({"enable": True, "rules": [{"name": "r", "notify_hours": ["x", 1]}]},
             mkdb(), [], warns=warns)
    s8.schedule_for_task(Task(task_id="E2", title="F", deadline_ts=now + 7200))
    check("提前量非法值跳过并告警",
          any("提前量非法" in w for w in warns), repr(warns))

    print("== F. 防轰炸（同任务批量到期只弹一条）==")
    import os as _os
    import tempfile as _tf
    import time as _time
    from kernel.db import Database as _DB
    from plugins.reminder.service import ReminderService as _RS
    _db2 = _DB(_os.path.join(_tf.mkdtemp(), "r.db"))
    for _i in range(5):
        _db2.upsert_reminder("T1", "rule%d" % _i, float(_i), _time.time() - 60)
    _calls = []

    def _fake_notify(t, m):
        _calls.append(t)
        return True
    _svc = _RS({"enable": True}, _db2, notify=_fake_notify)
    _svc.fire_pending({"T1": None}, now=_time.time())
    check("5 条到期只弹 1 条", len(_calls) == 1, _calls)
    _svc.fire_pending({"T1": None}, now=_time.time() + 60)
    check("冷却期内不重弹", len(_calls) == 1, _calls)
    check("压掉的提醒不再 pending",
          _db2.pending_reminders(_time.time() + 1) == [],
          _db2.pending_reminders(_time.time() + 1))

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
