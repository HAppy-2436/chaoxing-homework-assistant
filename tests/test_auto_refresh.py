# -*- coding: utf-8 -*-
"""周期自动刷新「作业列表」回归测试（离线，不碰浏览器/网络）。

## 锁定的真实缺陷（2026-10-20 用户反馈）

> "这个项目从来都不自己刷新作业列表吗？老师新布置了作业这里面都没有，
>  还得手动 F5。"

实际不是"不扫"：status_watch 每 `full_scan_minutes`（默认 120 分钟，7:00–23:00）
确实在后台全量扫描，日志里 10-20 11:00 / 15:00 的「状态自动更新」就是它跑的；
它也确实把新作业写进了 `Controller.tasks` 和数据库。**断点在于：它没有
on_done 接收方**——整表刷新只挂在"手动扫描完成 → `_scan_done` → `tasks_ready`
→ `_set_tasks`"这条 GUI 自己发起的链路上。于是后台扫到的新作业永远不出现在
表格里，直到用户按 F5。

修复后的链路（本文件逐段看守）：

    StatusWatcher.poll → Controller._auto_scan
        → _scan_work(source="auto") → _publish_tasks()
        → on_tasks_changed(tasks, new_tasks)          （A）
        → api._on_tasks_changed → TOPIC_TASKS(source=auto_scan)  （C）
        → MainWindow._on_tasks_pushed → _set_tasks()  （D：新行真的出现）
        + 系统通知/横幅提示新作业；非 auto 来源不重复刷新（E）

另外锁住：任何一轮全量扫描结束都把自动刷新重新计时（B），避免"刚扫完又扫"。
"""
from __future__ import annotations
import os
import sys
import pathlib
import threading
from types import SimpleNamespace

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)) if detail and not cond else ""))


def make_task(tid: str, title: str = "", course: str = "计算机网络") -> "Task":
    from kernel.models import Task
    return Task(task_id=tid, title=title or ("作业" + str(tid)),
                course_name=course)


# ---------------------------------------------------------------------------
# A. Controller：自动刷新结束必须推送整表 + 说清新增；手动扫描不推
# ---------------------------------------------------------------------------
class _FakeScanner:
    """最小扫描器桩：两门课，任务列表由 self.works 决定。"""

    def __init__(self, works):
        self.works = works

    def get_courses(self, log=None):
        from kernel.models import Course
        return [Course(course_id="c1", class_id="", cpi="", name="计算机网络"),
                Course(course_id="c2", class_id="", cpi="", name="密码学")]

    def get_tasks(self, course, log=None):
        return list(self.works.get(course.course_id, []))


def _make_scan_controller(works):
    """绕过 __init__ 造一个只够跑 _scan_work 的 Controller（不碰浏览器/库）。"""
    from plugins.controller.service import Controller
    c = object.__new__(Controller)
    c.tasks, c.courses = [], []
    c._lock = threading.Lock()
    c.scanner = _FakeScanner(works)
    c.db = SimpleNamespace(upsert_course=lambda d: None,
                           upsert_task=lambda d: None)
    c.reminder = SimpleNamespace(schedule_all=lambda ts: None)
    c.ensure_browser = lambda *a, **k: None
    c._ensure_logged_in = lambda log=None: True
    c._robust = lambda fn, log=None, label="操作", tries=2, headless=None: fn()
    c._cancelled = lambda: False
    c._set_progress = lambda label=None, progress=None: None
    c._task_row = lambda t: {"task_id": t.task_id, "title": t.title}
    c._watch_deadlines = lambda ts: None
    c._notify_status = lambda changes: None
    c.pushed, c.logs, c.deferred = [], [], []
    c.on_tasks_changed = lambda tasks, new: c.pushed.append((list(tasks), list(new)))
    c._watch_log = lambda msg, level="info", task_id="": c.logs.append(str(msg))
    c.watcher = SimpleNamespace(defer_auto=lambda: c.deferred.append(1))
    return c


def case_controller_publish():
    print("== A. Controller：自动刷新整表推送 ==")
    works = {"c1": [make_task("T1"), make_task("T2")]}
    c = _make_scan_controller(works)

    # A1. 首次自动扫描（此前一条任务都没有）：推送整表但**不误报"新增"**
    c._scan_work(None, None, source="auto")
    check("A1 首次自动扫描推了整表", len(c.pushed) == 1 and len(c.pushed[0][0]) == 2,
          str(c.pushed))
    check("A2 首次加载不算'新增'（不弹假新作业）", c.pushed[0][1] == [],
          str(c.pushed[0][1]))
    check("A3 首次加载日志说成首次加载",
          any("首次加载" in m for m in c.logs), str(c.logs))
    check("A4 扫描结束把下一轮自动刷新重新计时", c.deferred == [1], str(c.deferred))

    # A5. 第二轮：老师新布置了一条 → 必须出现在 new_tasks 且日志点名
    works["c2"] = [make_task("T3", "老师刚布置的新作业", "密码学")]
    c.pushed.clear()
    c.logs.clear()
    c._scan_work(None, None, source="auto")
    check("A5 新作业进 new_tasks",
          [t.task_id for t in (c.pushed[0][1] if c.pushed else [])] == ["T3"],
          str(c.pushed))
    check("A6 整表仍是全量（旧+新）",
          {t.task_id for t in (c.pushed[0][0] if c.pushed else [])} == {"T1", "T2", "T3"},
          str(c.pushed))
    check("A7 日志点名新作业（用户能看到它学到了什么）",
          any("新增 1 个作业" in m and "老师刚布置的新作业" in m for m in c.logs),
          str(c.logs))

    # A8. 完全没有变化 → 不再重建表格（避免每 2 小时把用户排序/滚动位置打回默认）
    c.pushed.clear()
    c.logs.clear()
    c._scan_work(None, None, source="auto")
    check("A8 没有变化时不推整表（不无谓重建）", c.pushed == [], str(c.pushed))
    check("A9 没有变化也有日志可查", any("没有变化" in m for m in c.logs), str(c.logs))

    # A8b. 只有状态变化（无新作业）→ 照样推整表，日志说明是状态/截止更新
    from kernel.models import TaskStatus
    works["c1"] = [make_task("T1"), make_task("T2")]
    works["c1"][0].status = TaskStatus.SUBMITTED   # 平台侧状态变了（扫描返回新对象）
    c.pushed.clear()
    c.logs.clear()
    c._scan_work(None, None, source="auto")
    check("A8b 状态变化时推整表", len(c.pushed) == 1, str(c.pushed))
    check("A8c 状态变化不算'新增作业'", c.pushed[0][1] == [], str(c.pushed))
    check("A8d 日志说明是状态/截止更新",
          any("状态/截止有更新" in m for m in c.logs), str(c.logs))

    # A10. 手动扫描（source=manual）不推整表 —— 它走 on_done→tasks_ready，别刷两遍
    c2 = _make_scan_controller({"c1": [make_task("M1")]})
    c2._scan_work(None, None)          # 默认 source="manual"
    check("A10 手动扫描不走自动推送（避免双刷）", c2.pushed == [], str(c2.pushed))
    check("A11 手动扫描也重新计时", c2.deferred == [1], str(c2.deferred))

    # A12. 自动扫描入口：必须把 source="auto" 传进 _scan_work，并先落一条开始日志
    c3 = object.__new__(__import__(
        "plugins.controller.service", fromlist=["Controller"]).Controller)
    seen, logs = [], []
    c3._jobs = SimpleNamespace(is_busy=lambda: False)
    c3._watch_log = lambda msg, level="info", task_id="": logs.append(str(msg))
    c3._blocking = lambda fn, timeout=600: fn()
    c3._scan_work = lambda say=None, log=None, source="manual": (
        seen.append(source), seen.append(log))
    c3._auto_scan()
    check("A12 _auto_scan 用 source=auto 走扫描", seen[:1] == ["auto"], str(seen))
    check("A13 自动扫描开始有日志（不再完全静默）",
          any("开始扫描作业列表" in m for m in logs), str(logs))
    check("A13b 自动扫描把 log 回调传进去（课程失败不再静默）",
          callable(seen[1]) if len(seen) > 1 else False, str(seen))

    # A14. 浏览器线程正忙（用户在作答/提交）→ 本轮跳过并 10 分钟后再来，
    #      不排队硬等 600 秒（旧行为会在用户任务结束后"补跑"一次奇怪扫描）
    c4 = object.__new__(__import__(
        "plugins.controller.service", fromlist=["Controller"]).Controller)
    defer_calls, logs4, scans4 = [], [], []
    c4._jobs = SimpleNamespace(is_busy=lambda: True)
    c4._watch_log = lambda msg, level="info", task_id="": logs4.append(str(msg))
    c4.watcher = SimpleNamespace(
        defer_auto=lambda now=None, seconds=None: defer_calls.append(seconds))
    c4._blocking = lambda fn, timeout=600: scans4.append(1)
    c4._auto_scan()
    check("A14 忙时跳过本轮扫描", scans4 == [], str(scans4))
    check("A15 忙时 10 分钟后再试", defer_calls == [600], str(defer_calls))
    check("A16 忙时日志说明跳过原因",
          any("跳过" in m for m in logs4), str(logs4))

    # A17. 扫描结果为空但本地有任务（登录失效/页面异常）→ 不得清空任务表，
    #      按失败处理（手动路径会弹"扫描失败"、自动路径会退避重试）
    class _EmptyCourseScanner(_FakeScanner):
        def get_courses(self, log=None):
            return []       # 登录页/异常页的典型返回：一门课都没有，且不抛错

    c5 = _make_scan_controller({})
    c5.scanner = _EmptyCourseScanner({})
    c5.tasks = [make_task("KEEP1")]
    c5.logs.clear()
    raised = None
    try:
        c5._scan_work(None, None, source="auto")
    except Exception as e:      # noqa: BLE001 —— 期望它明确失败
        raised = e
    check("A17 空扫描按失败处理（不静默清空）", isinstance(raised, RuntimeError),
          repr(raised))
    check("A18 空扫描后本地任务仍在（不清表）",
          [t.task_id for t in c5.tasks] == ["KEEP1"], str(c5.tasks))
    check("A19 空扫描有 warn 级日志",
          any("扫描异常" in m for m in c5.logs), str(c5.logs))
    check("A20 空扫描不推送空表给前端", c5.pushed == [], str(c5.pushed))


# ---------------------------------------------------------------------------
# B. StatusWatcher：扫描结束后自动刷新重新计时（别刚扫完又扫）
# ---------------------------------------------------------------------------
def case_watcher_defer():
    print("== B. 自动刷新周期重新计时 ==")
    from plugins.status_watch.service import StatusWatcher

    def t_at(y, mo, d, h, mi):
        import datetime
        return datetime.datetime(y, mo, d, h, mi).timestamp()

    t0 = t_at(2026, 3, 1, 10, 0)
    scans = []
    w = StatusWatcher(lambda ts: {}, scan_fn=lambda: scans.append(1),
                      now_fn=lambda: t0, cfg={"full_scan_minutes": 120})
    w.start()
    e = w._entries["auto"]
    w.poll(e.next_at)
    check("B1 到点自动刷新一次", len(scans) == 1, str(scans))
    ended = t0 + 120            # 假装扫了 2 分钟才结束
    w.defer_auto(now=ended)
    check("B2 结束后重新计时 = now + 间隔",
          abs(e.next_at - (ended + 120 * 60)) < 1e-6, repr(e.next_at))
    w.poll(e.next_at - 30)
    check("B3 重计时后不到点不扫", len(scans) == 1, str(scans))
    w.poll(e.next_at)
    check("B4 到点照常扫", len(scans) == 2, str(scans))
    # 幂等 + 没有 auto 条目时不炸（关掉周期刷新的场景）
    w.defer_auto()
    w.defer_auto()
    w2 = StatusWatcher(lambda ts: {}, scan_fn=None)
    w2.defer_auto(now=t0)
    check("B5 defer_auto 幂等且无条目时安全", True)
    w.stop()

    # B6. 设置里改了间隔：热更新后按新间隔跑（不必重启）
    scans2 = []
    w3 = StatusWatcher(lambda ts: {}, scan_fn=lambda: scans2.append(1),
                       now_fn=lambda: t0, cfg={"full_scan_minutes": 120})
    w3.start()
    e3 = w3._entries["auto"]
    w3.cfg["full_scan_minutes"] = 30
    w3.refresh_auto(now=t0)
    check("B6 改间隔后 auto 间隔跟着变", abs(e3.interval - 30 * 60) < 1e-6,
          repr(e3.interval))
    w3.poll(t0 + 30 * 60 + 1)
    check("B7 改间隔后按新间隔到点扫描", len(scans2) == 1, str(scans2))
    w3.cfg["full_scan_minutes"] = 0
    w3.refresh_auto(now=t0)
    check("B8 间隔=0 等于关闭自动刷新（条目移除）", w3._entries.get("auto") is None,
          repr(w3._entries))

    # B9. 总开关暂停后：到点也不扫（原来暂停只影响"新建关注"，周期刷新照跑）
    scans3 = []
    w4 = StatusWatcher(lambda ts: {}, scan_fn=lambda: scans3.append(1),
                       now_fn=lambda: t0, cfg={"full_scan_minutes": 120})
    w4.start()
    w4.cfg["enabled"] = False
    w4.poll(t0 + 3600)
    check("B9 暂停监视后周期自动刷新也随之暂停", scans3 == [], str(scans3))
    w4.cfg["enabled"] = True
    w4.poll(t0 + 7200)
    check("B10 恢复监视后继续正常刷新", len(scans3) == 1, str(scans3))
    w4.stop()
    w3.stop()


# ---------------------------------------------------------------------------
# C. HomeworkAPI：wire() 把 on_tasks_changed 接到 TOPIC_TASKS（source=auto_scan）
# ---------------------------------------------------------------------------
class _FakeCfg:
    def __init__(self):
        # 与生产 config.yaml 同口径：提醒服务开着"发现新任务"系统通知，
        # 所以自动刷新这边不该再重复弹一条（F1/F3 看守）
        self.d = {"ui": {"tray_hint_done": True},
                  "reminder": {"notify_new_tasks": True}}

    def get(self, *keys, default=None):
        v = self.d
        for k in keys:
            if not isinstance(v, dict) or k not in v:
                return default
            v = v[k]
        return v

    def set(self, *kv):
        *ks, val = kv
        v = self.d
        for k in ks[:-1]:
            v = v.setdefault(k, {})
        v[ks[-1]] = val

    def save(self):
        return True


class _StubCtrl:
    """MainWindow 初始化需要的最小控制器桩（与既有 UI 测试同款口径）。"""

    def __init__(self):
        self.cfg = _FakeCfg()
        self.llm = SimpleNamespace(ready=False)
        self.on_status_change = None
        self.on_watch_log = None
        self.on_browser_visible = None
        self.on_tasks_changed = None

    def start_status_watch(self):
        pass

    def is_busy(self):
        return False

    def job_status(self):
        return {"busy": False, "label": "", "progress": "", "queued": 0}

    def task_progress(self, tid):
        return (0, 0)

    def load_cached_tasks(self):
        return []

    def shutdown(self):
        pass


def case_api_wire():
    print("== C. API 事件接线 ==")
    from backend.api import HomeworkAPI
    from backend.events import TOPIC_TASKS

    ctrl = _StubCtrl()
    api = HomeworkAPI(ctrl)
    api.wire()
    got = []

    def handler(tasks, new_tasks=None, source="manual"):     # 严格按 docstring 写
        got.append((list(tasks), list(new_tasks or []), source))

    api.on_tasks(handler)
    t1, t2 = make_task("T1"), make_task("T2", "新作业")
    ctrl.on_tasks_changed([t1, t2], [t2])
    check("C1 wire() 把 Controller 回调接到 TOPIC_TASKS", len(got) == 1, str(got))
    check("C2 source 标成 auto_scan（前端据此区分手动/自动）",
          got and got[0][2] == "auto_scan", str(got))
    check("C3 推送里带整表与新增",
          got and len(got[0][0]) == 2 and [t.task_id for t in got[0][1]] == ["T2"],
          str(got))
    check("C4 走的就是 TOPIC_TASKS 主题",
          api.events.subscriber_count(TOPIC_TASKS) >= 1, "")

    raw = []
    api.on(TOPIC_TASKS, lambda topic="", **kw: raw.append(topic))
    api.publish_tasks([t1])
    check("C5 publish_tasks 默认 source=manual 且主题不变",
          raw == [TOPIC_TASKS] and got[-1][2] == "manual"
          and got[-1][1] == [], str((raw, got[-1])))


# ---------------------------------------------------------------------------
# D/E. MainWindow：自动刷新整表推送 → 新行出现 + 通知/横幅；非 auto 不重刷
# ---------------------------------------------------------------------------
def case_gui_refresh():
    print("== D. 主窗口：自动刷新后列表自己更新 ==")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import tempfile
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    # 别写用户真实 QSettings，也别往仓库里留目录（用系统临时目录）
    tmp = tempfile.mkdtemp(prefix="hw_qs_auto_refresh_")
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)

    from ui.main_window import MainWindow
    from backend.api import HomeworkAPI

    app = QApplication.instance() or QApplication([])
    ctrl = _StubCtrl()
    api = HomeworkAPI(ctrl)
    api.wire()
    win = MainWindow(api)
    app.processEvents()

    old = make_task("OLD1", "旧作业")
    new = make_task("NEW1", "老师刚布置的新作业", "密码学")
    ctrl.on_tasks_changed([old, new], [new])      # ← 后台自动刷新推来的整表
    app.processEvents()

    check("D1 自动刷新后表格行数=2（新作业真的出现了）", win.table.rowCount() == 2,
          str(win.table.rowCount()))
    check("D2 新作业在 _by_id 里（可点开/可操作）", "NEW1" in getattr(win, "_by_id", {}),
          repr(list(getattr(win, "_by_id", {}).keys())))
    check("D3 弹了『发现新作业』通知（后台/别的窗口也能看到）",
          any("发现新作业" in str(n.get("title", "")) for n in win._notifications),
          repr(win._notifications[-2:]))
    b = (getattr(win, "_banners", {}) or {}).get("auto_scan")
    check("D4 主窗口有自动刷新横幅提示", b is not None, repr(getattr(win, "_banners", {})))
    check("D5 通知里点名了新作业",
          any("老师刚布置的新作业" in str(n.get("msg", "")) for n in win._notifications),
          repr(win._notifications[-2:]))

    # E. 非 auto_scan 来源（手动扫描自己会 tasks_ready）不能被这里再刷一遍
    api.publish_tasks([old], source="manual")
    app.processEvents()
    check("E1 手动来源的整表推送不触发自动刷新路径（仍 2 行）",
          win.table.rowCount() == 2, str(win.table.rowCount()))
    # 后端明确推来空表（平台上任务都没了）→ 界面也要清空，避免控制器/界面分叉
    ctrl.on_tasks_changed([], [])
    app.processEvents()
    check("E2 空整表推送会清空列表（与控制器保持一致）", win.table.rowCount() == 0,
          str(win.table.rowCount()))

    # F. 新任务通知只进通知中心，不再重复发系统 toast（reminder 已发过）
    class _TraySpy:
        def __init__(self):
            self.msgs = []

        def show_message(self, title, msg, task_id=""):
            self.msgs.append((title, msg))

    tray = _TraySpy()
    win.tray = tray
    newer = make_task("NEW2", "又一条新作业", "密码学")
    ctrl.on_tasks_changed([old, new, newer], [newer])
    app.processEvents()
    check("F1 提醒服务在发新任务通知时，自动刷新不再重复弹系统通知",
          tray.msgs == [], str(tray.msgs))
    check("F2 但通知中心仍有记录",
          any("发现新作业" in str(n.get("title", "")) for n in win._notifications),
          repr(win._notifications[-2:]))

    # F3. 用户关掉提醒服务的新任务通知时 → 自动刷新这边兜底弹一条（不至于完全没提示）
    tray.msgs.clear()
    ctrl.cfg.set("reminder", "notify_new_tasks", False)
    third = make_task("NEW3", "第三条新作业", "密码学")
    ctrl.on_tasks_changed([old, new, newer, third], [third])
    app.processEvents()
    check("F3 提醒通知关闭时由自动刷新兜底弹系统通知",
          any("发现新作业" in str(t[0]) for t in tray.msgs), str(tray.msgs))
    win.tray = None


def main():
    case_controller_publish()
    case_watcher_defer()
    case_api_wire()
    case_gui_refresh()
    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
