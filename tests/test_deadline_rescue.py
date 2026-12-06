# -*- coding: utf-8 -*-
"""截止前自动提交（rescue）离线测试：判定、触发、去重、通知、插件注册。

不联网、不启动线程：直接构造 RescueGuard 并注入 now / stub controller。
"""
from __future__ import annotations
import pathlib
import sys
import time
from types import SimpleNamespace

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from kernel.models import Question, QuestionType, Task, TaskStatus, TaskType
from plugins.rescue.service import (ONLINE_TYPES, RESCUE_DEFAULTS, RescueGuard)

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name +
          (("  -- " + str(detail)) if detail and not cond else ""))


class FakeCtrl:
    def __init__(self, tasks=None):
        self.tasks = list(tasks or [])
        self.calls = []
        self.logs = []
        self.busy = False
        self.last_scan_at = time.time()   # 新鲜扫描（新闸要求）
        self.last_scan_ok_ids = set()
        self.llm = SimpleNamespace(ready=True)
        self.progress = {}          # tid -> (answered, total)
        self.questions = {}         # tid -> [Question]
        self._cb = None

    def is_busy(self):
        return self.busy

    def resolve_task_type(self, t):
        tv = getattr(t, "task_type", TaskType.UNKNOWN)
        return str(getattr(tv, "value", tv) or "")

    def task_progress(self, tid):
        return self.progress.get(str(tid), (0, 0))

    def load_questions(self, tid):
        return self.questions.get(str(tid), [])

    def merge_task_extra(self, tid, updates):
        for t in self.tasks:
            if str(t.task_id) == str(tid):
                t.extra = {**dict(t.extra or {}), **dict(updates or {})}
                break

    def watch_log(self, msg, level="info", task_id=""):
        self.logs.append((str(msg), str(level), str(task_id)))

    def one_click_task(self, tid, **kw):
        self.calls.append((str(tid), dict(kw)))
        self._cb = kw.get("on_done")


def make_task(tid="T1", *, ttype=TaskType.CHOICE, left=300.0,
              title="概率论作业", status=TaskStatus.NOT_STARTED, stage="",
              extra=None, course_id="c1") -> Task:
    now = time.time()
    return Task(task_id=tid, title=title, course_id=course_id,
                course_name="概率论与数理统计",
                task_type=ttype, status=status, stage=stage,
                deadline_ts=now + left, deadline="剩 %d 分钟" % (left / 60),
                extra=dict(extra or {}))


def case_evaluate():
    print("== A. 判定边界 ==")
    now = time.time()
    cfg = dict(RESCUE_DEFAULTS)

    def ev(t, **kw):
        g = RescueGuard(FakeCtrl([t]), cfg=cfg, clock=lambda: now)
        return g.evaluate(t, now=now, cfg=dict(cfg, **kw))

    t = make_task()
    d = ev(t)
    check("未开始 + 5 分钟后截止 → 可兜底", d.ok and d.code == "eligible", d)

    d = ev(make_task(stage="answered"))
    check("已有本地进度 → 不碰", not d.ok and d.code == "stage", d)

    d = ev(make_task(status=TaskStatus.SUBMITTED))
    check("已交 → 不碰", not d.ok and d.code == "done", d)

    d = ev(make_task(status=TaskStatus.IN_PROGRESS))
    check("平台显示进行中（用户动过）→ 不碰", not d.ok and d.code == "status", d)

    d = ev(make_task(left=3600))
    check("还很早 → 不碰", not d.ok and d.code == "too_early", d)

    d = ev(make_task(left=-5))
    check("已过截止 → 不碰", not d.ok and d.code == "overdue", d)

    d = ev(make_task(ttype=TaskType.LAB_REPORT))
    check("实验报告 → 永不兜底", not d.ok and d.code == "report_type", d)

    d = ev(make_task(ttype=TaskType.UPLOAD))
    check("上传文件 → 永不兜底", not d.ok and d.code == "report_type", d)

    d = ev(make_task(ttype=TaskType.EXAM))
    check("考试默认不兜底", not d.ok and d.code == "bad_type", d)
    d = ev(make_task(ttype=TaskType.EXAM), include_exams=True)
    check("显式打开 include_exams → 考试也可兜底", d.ok, d)

    d = ev(make_task(ttype=TaskType.UNKNOWN))
    check("类型未知 → 不碰", not d.ok and d.code == "bad_type", d)

    t0 = make_task()
    t0.deadline_ts = 0
    d = ev(t0)
    check("没有截止时间 → 不碰", not d.ok and d.code == "no_deadline", d)

    t1 = make_task(extra={"rescue": {"attempts": 1}})
    d = ev(t1)
    check("已尝试过 → 不重复", not d.ok and d.code == "attempted", d)

    g = RescueGuard(FakeCtrl([t]), cfg=cfg, clock=lambda: now)
    g.ctrl.progress["T1"] = (2, 10)
    d = g.evaluate(t, now=now, cfg=dict(cfg))
    check("库里已有作答记录 → 不碰", not d.ok and d.code == "worked", d)


def case_resource_hint():
    print("== B. 题干资源线索 ==")
    now = time.time()
    cfg = dict(RESCUE_DEFAULTS)

    def ev(t, **kw):
        ctrl = FakeCtrl([t])
        ctrl.questions["T1"] = list(getattr(t, "questions", []) or [])
        g = RescueGuard(ctrl, cfg=cfg, clock=lambda: now)
        return g.evaluate(t, now=now, cfg=dict(cfg, **kw))

    t = make_task(title="请先观看视频再完成")
    d = ev(t)
    check("标题提到视频 → 不兜底", not d.ok and d.code == "resource", d)

    t = make_task()
    t.questions = [Question(qid="1", content="请参考课件第 3 页回答",
                            qtype=QuestionType.SINGLE)]
    d = ev(t)
    check("题干提到课件 → 不兜底", not d.ok and d.code == "resource", d)

    t = make_task(title="材料力学第三次作业")
    t.questions = [Question(qid="1", content="计算图示桁架内力",
                            qtype=QuestionType.SHORT)]
    d = ev(t)
    check("课名含『材料』但题干没有资源要求 → 仍兜底", d.ok, d)

    t = make_task()
    t.questions = [Question(qid="1", content="1+1=?", qtype=QuestionType.SINGLE)]
    d = ev(t)
    check("普通题干 → 兜底", d.ok, d)

    d = ev(t, skip_if_resource_hint=False)
    check("关掉资源判断 → 不看题干", d.ok, d)


def case_tick_and_done():
    print("== C. 触发 / 去重 / 结果落库 ==")
    now = time.time()
    t = make_task()
    ctrl = FakeCtrl([t])
    notes = []
    guard = RescueGuard(ctrl, cfg=dict(RESCUE_DEFAULTS),
                        notify=lambda title, msg: (notes.append((title, msg)), True)[1],
                        clock=lambda: now)
    got = guard.tick(now=now)
    check("巡检命中 1 条", len(got) == 1, got)
    check("调用 one_click（提交模式）", len(ctrl.calls) == 1, ctrl.calls)
    if ctrl.calls:
        tid, kw = ctrl.calls[0]
        check("绑定的是该任务 task_id", tid == "T1", tid)
        check("auto_submit=True 且不停在提交前",
              kw.get("auto_submit") is True and kw.get("stop_before_submit") is False,
              {k: kw.get(k) for k in ("auto_submit", "stop_before_submit")})
        check("把截止时间传给执行器", float(kw.get("deadline_ts") or 0) > 0, kw)
        check("要求执行器先复核平台状态（防重复提交）",
              kw.get("verify_status") is True, {k: kw.get(k) for k in ("verify_status",)})
        check("兜底不接受故意改错（force_full_accuracy）",
              kw.get("force_full_accuracy") is True,
              {k: kw.get(k) for k in ("force_full_accuracy",)})
    check("开始时有系统通知", any("启动" in x[0] for x in notes), notes)
    check("运行中再巡检不重复触发", guard.tick(now=now) == [], ctrl.calls)
    check("状态记为 running", (t.extra.get("rescue") or {}).get("state") == "running",
          t.extra.get("rescue"))

    ctrl._cb(True, {"ok": True, "errors": []})
    check("完成后状态 done", (t.extra.get("rescue") or {}).get("state") == "done",
          t.extra.get("rescue"))
    check("完成后有成功通知", any("完成" in x[0] and "自动提交" in x[0] for x in notes), notes)
    guard.tick(now=now)
    check("完成后不再触发（attempts=1）", len(ctrl.calls) == 1, ctrl.calls)

    # 失败路径
    t2 = make_task(tid="T2", title="线性代数作业")
    ctrl2 = FakeCtrl([t2])
    notes2 = []
    g2 = RescueGuard(ctrl2, cfg=dict(RESCUE_DEFAULTS),
                     notify=lambda title, msg: (notes2.append((title, msg)), True)[1],
                     clock=lambda: now)
    g2.tick(now=now)
    ctrl2._cb(False, {"ok": False, "errors": ["登录失效"]})
    rec = t2.extra.get("rescue") or {}
    check("失败状态落库", rec.get("state") == "failed", rec)
    check("失败原因落库", "登录失效" in str(rec.get("message")), rec)
    check("失败有告警通知", any("失败" in x[0] for x in notes2), notes2)
    check("失败写 warn 日志",
          any(lv == "warn" for _m, lv, _t in ctrl2.logs), ctrl2.logs)


def case_skip_notice():
    print("== D2. 因资源/类型没兜底时仍提醒一次 ==")
    now = time.time()
    t = make_task(title="请先看课件再完成", left=300)
    ctrl = FakeCtrl([t])
    notes = []
    g = RescueGuard(ctrl, cfg=dict(RESCUE_DEFAULTS),
                    notify=lambda title, msg: (notes.append((title, msg)), True)[1],
                    clock=lambda: now)
    g.tick(now=now)
    g.tick(now=now)
    check("资源线索 → 不调用执行器", not ctrl.calls, ctrl.calls)
    check("资源线索 → 提醒一次", len(notes) == 1, notes)
    check("提醒里写明原因",
          notes and "课件" in notes[0][1] and "未" in notes[0][0], notes)
    check("提醒写 warn 日志", any(lv == "warn" for _m, lv, _t in ctrl.logs), ctrl.logs)

    notes2 = []
    g2 = RescueGuard(ctrl, cfg=dict(RESCUE_DEFAULTS, notify_when_skipped=False),
                     notify=lambda title, msg: (notes2.append(title), True)[1],
                     clock=lambda: now)
    g2.tick(now=now)
    check("关闭提醒后不再发通知", not notes2, notes2)


def case_busy_dry_run():
    print("== D. 忙 / 只提醒 / 关闭 ==")
    now = time.time()
    t = make_task()
    ctrl = FakeCtrl([t])
    ctrl.busy = True
    g = RescueGuard(ctrl, cfg=dict(RESCUE_DEFAULTS), clock=lambda: now)
    check("队列忙 → 不插队", g.tick(now=now) == [] and not ctrl.calls, ctrl.calls)

    ctrl.busy = False
    notes = []
    g = RescueGuard(ctrl, cfg=dict(RESCUE_DEFAULTS, dry_run=True),
                    notify=lambda title, msg: (notes.append(title), True)[1],
                    clock=lambda: now)
    g.tick(now=now)
    g.tick(now=now)
    check("只提醒模式不调用执行器", not ctrl.calls, ctrl.calls)
    check("只提醒只发一次通知", len(notes) == 1, notes)

    g = RescueGuard(ctrl, cfg=dict(RESCUE_DEFAULTS, enabled=False), clock=lambda: now)
    check("关闭后不巡检", g.tick(now=now) == [], ctrl.calls)


def case_plugin_manifest():
    print("== E. 插件清单与 worker 注册 ==")
    from plugins.rescue.plugin import RescuePlugin

    check("插件 id/名称", RescuePlugin.id == "rescue" and RescuePlugin.name, RescuePlugin.id)
    check("config_section=rescue", RescuePlugin.config_section == "rescue", "")
    check("默认启用且窗口 10 分钟",
          bool(RESCUE_DEFAULTS.get("enabled")) and int(RESCUE_DEFAULTS["lead_minutes"]) == 10,
          RESCUE_DEFAULTS)
    check("默认类型不含考试",
          "exam" not in (RESCUE_DEFAULTS.get("types") or []), RESCUE_DEFAULTS.get("types"))
    check("默认在线类型齐全",
          set(ONLINE_TYPES) <= set(RESCUE_DEFAULTS.get("types") or []),
          RESCUE_DEFAULTS.get("types"))

    class FakeReg:
        def __init__(self):
            self.workers = []

        def register_worker(self, spec):
            self.workers.append(spec)

    class FakeApp:
        def __init__(self):
            self.registry = FakeReg()
            self.controller = None

        def log_msg(self, *a, **k):
            pass

    app = FakeApp()
    RescuePlugin().setup(app)
    check("注册了一个驻留 worker", len(app.registry.workers) == 1, app.registry.workers)
    if app.registry.workers:
        w = app.registry.workers[0]
        check("worker id=rescue 且 autostart", w.id == "rescue" and w.autostart, w)
        check("worker 有 start/stop", callable(w.start) and callable(w.stop), w)


def case_gates():
    print("== F. 新鲜度 / LLM / 太晚 / 重试 ==")
    now = time.time()
    cfg = dict(RESCUE_DEFAULTS)

    def ev(t, ctrl, **kw):
        g = RescueGuard(ctrl, cfg=dict(cfg, **kw), clock=lambda: now)
        return g.evaluate(t, now=now, cfg=dict(cfg, **kw))

    t = make_task()
    c = FakeCtrl([t])
    c.last_scan_at = 0
    d = ev(t, c)
    check("本次启动没扫描过 → 不兜底", not d.ok and d.code == "no_scan", d)

    c = FakeCtrl([t])
    c.last_scan_at = now - 181 * 60
    d = ev(t, c)
    check("任务表超过 180 分钟没刷新 → 不兜底", not d.ok and d.code == "stale", d)

    c = FakeCtrl([t])
    c.last_scan_ok_ids = {"c2"}
    d = ev(t, c)
    check("这门课最近扫描失败 → 不兜底", not d.ok and d.code == "stale_course", d)

    c = FakeCtrl([t])
    c.llm = SimpleNamespace(ready=False)
    d = ev(t, c)
    check("大模型未配置 → 不兜底", not d.ok and d.code == "llm", d)
    d = ev(t, c, require_llm=False)
    check("显式关掉 LLM 检查 → 可兜底", d.ok, d)

    d = ev(make_task(left=30), FakeCtrl([make_task(left=30)]))
    check("只剩 30 秒 → 来不及，不兜底", not d.ok and d.code == "too_late", d)

    t_nc = make_task(course_id="")
    d = ev(t_nc, FakeCtrl([t_nc]))
    check("没有课程 id（无法复核平台状态）→ 不兜底",
          not d.ok and d.code == "no_course", d)

    t2 = make_task(extra={"rescue": {"attempts": 1, "retryable": True,
                                     "finished_at": now - 10}})
    d = ev(t2, FakeCtrl([t2]))
    check("硬失败后冷却中 → 先不重试", not d.ok and d.code == "cooldown", d)

    t2 = make_task(extra={"rescue": {"attempts": 1, "retryable": True,
                                     "finished_at": now - 61}})
    d = ev(t2, FakeCtrl([t2]))
    check("冷却结束且可重试 → 允许再试", d.ok, d)

    t3 = make_task(extra={"rescue": {"attempts": 1, "retryable": False,
                                     "finished_at": now - 600}})
    d = ev(t3, FakeCtrl([t3]))
    check("不可重试的失败（验证码/页面已有作答）→ 不再试",
          not d.ok and d.code == "attempted", d)

    t4 = make_task(extra={"rescue": {"attempts": 2, "retryable": True,
                                     "finished_at": now - 600}})
    d = ev(t4, FakeCtrl([t4]))
    check("达到尝试上限 → 不再试", not d.ok and d.code == "attempted", d)

    # 崩溃残留的 running：过期后应被标成 interrupted，并按失败重试
    t5 = make_task(tid="T5", extra={"rescue": {"state": "running", "attempts": 1,
                                               "at": now - 400}})
    c5 = FakeCtrl([t5])
    g5 = RescueGuard(c5, cfg=dict(cfg), clock=lambda: now)
    g5.tick(now=now)
    rec = t5.extra.get("rescue") or {}
    check("过期 running 被标记为中断", rec.get("state") == "interrupted", rec)
    check("中断记录可重试", rec.get("retryable") is True, rec)
    d = g5.evaluate(t5, now=now + 61, cfg=dict(cfg))
    check("中断后过冷却可再次兜底", d.ok, d)

    # 执行超时：不能永远占着"运行中"；到点取消并如实收尾
    t6 = make_task(tid="T6")
    c6 = FakeCtrl([t6])
    g6 = RescueGuard(c6, cfg=dict(cfg), clock=lambda: now)
    g6.tick(now=now)
    check("触发后进入运行态", g6._running_tid == "T6", g6._running_tid)
    g6._timeout("T6", 5)
    rec6 = t6.extra.get("rescue") or {}
    check("超时后状态 failed", rec6.get("state") == "failed", rec6)
    check("超时原因写明", "超时" in str(rec6.get("message")), rec6)
    check("超时不可重试", rec6.get("retryable") is False, rec6)
    check("超时后释放运行态", g6._running_tid == "", g6._running_tid)
    c6._cb(True, {"ok": True, "errors": []})   # 迟到的回调不能再改状态
    check("迟到的完成回调被忽略",
          (t6.extra.get("rescue") or {}).get("state") == "failed",
          t6.extra.get("rescue"))


def case_controller_verify():
    print("== G. controller：执行前复核平台状态（防重复提交） ==")
    from plugins.controller.service import Controller
    from kernel.models import Task, TaskType

    c = object.__new__(Controller)
    t = Task(task_id="V1", title="概率论作业", course_id="c1",
             task_type=TaskType.CHOICE, deadline_ts=time.time() + 600)
    c.tasks = [t]
    c._find_task = lambda tid: t if str(tid) == "V1" else None
    c.classifier = SimpleNamespace(classify_task=lambda task: TaskType.CHOICE)
    ran = []
    c._sync_solve = lambda tid, force_full_accuracy=False: (ran.append("solve"), {"ok": True})[1]
    c._sync_fill = lambda tid, submit=False: (ran.append("fill"), {"ok": True})[1]

    def _run(fn, on_done=None, name="x"):
        try:
            r = fn()
            if on_done:
                on_done(True, r)
        except Exception as e:
            if on_done:
                on_done(False, str(e))
    c._run = _run

    box = {}
    c.fresh_task_status = lambda task: "submitted"
    c.one_click_task("V1", verify_status=True,
                     on_done=lambda ok, r: box.update(ok=ok, r=r))
    r = box.get("r") or {}
    check("平台已交 → 拒绝执行", r.get("ok") is False, r)
    check("平台已交 → 不调用 solve/fill", ran == [], ran)
    check("错误写明避免重复提交",
          any("已提交" in str(e) for e in (r.get("errors") or [])), r.get("errors"))

    box.clear(); ran.clear()
    c.fresh_task_status = lambda task: "unknown"
    c.one_click_task("V1", verify_status=True,
                     on_done=lambda ok, r: box.update(ok=ok, r=r))
    r = box.get("r") or {}
    check("状态读不出 → 也不冒险", r.get("ok") is False and ran == [], (r, ran))
    check("错误写明无法确认", any("无法确认" in str(e) for e in (r.get("errors") or [])),
          r.get("errors"))

    box.clear(); ran.clear()
    c.fresh_task_status = lambda task: "open"
    c.one_click_task("V1", verify_status=True,
                     on_done=lambda ok, r: box.update(ok=ok, r=r))
    r = box.get("r") or {}
    check("复核仍是未交 → 正常走作答/回填", r.get("ok") is True and ran == ["solve", "fill"],
          (r, ran))

    # 兜底强制 100% 正确率：只改正确率键，保留其它作用域覆盖
    ov = Controller._force_full_accuracy_override({
        "humanize": {"target_accuracy": 0.85, "fill_style": "student"},
        "solver": {"recheck": False}})
    check("兜底强制 target_accuracy=1.0",
          ov["humanize"]["target_accuracy"] == 1.0
          and ov["humanize"]["choice_wrong_rate"] == 0.0, ov)
    check("兜底保留其它覆盖", ov["humanize"]["fill_style"] == "student"
          and ov["solver"]["recheck"] is False, ov)


def main():
    case_evaluate()
    case_resource_hint()
    case_tick_and_done()
    case_skip_notice()
    case_busy_dry_run()
    case_gates()
    case_controller_verify()
    case_plugin_manifest()
    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()

