"""Windows 通知提醒服务（需求3）。

- 用 windows-toasts 发原生通知，失败则退回 win10toast / PowerShell toast。
- 支持自定义规则：截止前 N 小时多次提醒、新任务出现提醒、免打扰时段。
- 后台线程按间隔扫描，结合 Database.reminders 去重，避免重复打扰。
"""
from __future__ import annotations
import time
import threading
from datetime import datetime, timedelta
from typing import Callable, Optional
from kernel.models import Task, TaskStatus


# 「交过」= 平台已交/已评分（本地 stage 只是本机进度，不代表平台已收）
_DONE_STATUS = {TaskStatus.SUBMITTED, TaskStatus.GRADED}


def is_submitted(task) -> bool:
    """任务是否已经交过（已交/已评分）——交过的不再催截止。

    status 可能是枚举也可能只是库里的字符串（"submitted"/"graded"）：
    TaskStatus 继承 str，两种形态都能比中。
    """
    try:
        st = getattr(task, "status", None)
        if st is None:
            return False
        if st in _DONE_STATUS:
            return True
        return str(getattr(st, "value", st)).lower() in ("submitted", "graded")
    except Exception:
        return False


# ---------- 通知后端：统一走 kernel.notify（系统 Windows 通知） ----------
def _notify_windows(title: str, message: str) -> bool:
    """发 Windows 原生通知。

    实现已收口到 `kernel.notify.send`——原来这里有一份私有实现，
    而界面侧（作业告警/提交确认/提交成功）走的是另一套 Qt 托盘气泡，
    同一类"要打扰用户的事"却有两个通道（用户指出：**通知就该走系统通道**）。
    现在两边共用同一份三级回退：windows-toasts → win10toast → PowerShell 气泡。
    """
    try:
        from kernel.notify import send
        return bool(send(title, message))
    except Exception:
        return False


class ReminderService:
    MAX_ATTEMPTS = 3        # P2-1：通知失败重试上限
    COOLDOWN_SEC = 3600     # 同一任务 1 小时内只弹一次（防轰炸）
    MAX_PER_ROUND = 3       # 单轮最多弹 3 条

    def __init__(self, cfg: dict, db, notify: Callable | None = None,
                 on_log: Callable[[str], None] | None = None,
                 hours_for: Callable[[Task], list] | None = None):
        self.cfg = cfg or {}
        self.db = db
        self.notify = notify or _notify_windows
        self.on_log = on_log   # P2-1：配置/发送异常要告警，不再静默
        # 作用域钩子：返回该任务生效的提醒节点（课程/本作业覆盖），空=沿用全局规则
        self.hours_for = hours_for
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.on_new_task: Optional[Callable[[Task], None]] = None
        self._known_ids: set[str] = set()
        self._seeded = False
        self._last_alert: dict[str, float] = {}   # task_id → 上次弹出时间（冷却）

    def _warn(self, msg: str):
        if self.on_log:
            try:
                self.on_log("提醒: " + str(msg))
            except Exception:
                pass

    # ---------- 免打扰（P2-1：解析安全化） ----------
    def _in_quiet_hours(self, now: datetime | None = None) -> bool:
        qh = self.cfg.get("quiet_hours") or []
        try:
            if len(qh) != 2:
                return False
            start, end = int(qh[0]) % 24, int(qh[1]) % 24
        except Exception:
            self._warn("免打扰时段配置非法已忽略: %r" % (qh,))
            return False
        h = (now or datetime.now()).hour
        if start <= end:
            return start <= h < end
        return h >= start or h < end   # 跨午夜

    # ---------- 规则计算：为每个任务生成提醒时刻 ----------
    def schedule_for_task(self, task: Task):
        if not self.cfg.get("enable", True):
            return
        if not getattr(task, "deadline_ts", None):
            return
        # 已交（已交/已评分）的任务不再排截止提醒——交过就不用催了
        if is_submitted(task):
            return
        rules = self.cfg.get("rules") or []
        if not isinstance(rules, list):
            self._warn("提醒规则配置非法（应为列表），已忽略: %r" % (rules,))
            return
        # 作用域覆盖：课程/本作业若指定了提醒节点，就用它替掉规则里的提前量
        # （只换节点，不换规则名——"新任务出现"这类规则本来就没有提前量）
        override = []
        if self.hours_for is not None:
            try:
                override = [x for x in (self.hours_for(task) or []) if x is not None]
            except Exception:
                override = []
        now = time.time()
        rescue_done = False   # P2-1：近截止补救按任务去重（一任务只补一条）
        for rule in rules:
            if not isinstance(rule, dict):
                continue
            name = str(rule.get("name", "rule"))
            # 只在"本来就设了提前量"的规则上替换（"新任务出现"这类规则没有节点，
            # 覆盖不能凭空给它造出截止提醒）
            raw_hours = rule.get("notify_hours", [])
            hours_list = override if (override and raw_hours) else raw_hours
            if not isinstance(hours_list, list):
                self._warn("提醒提前量配置非法已跳过: %r" % (hours_list,))
                continue
            for h in hours_list:
                try:
                    hf = float(h)
                except Exception:
                    self._warn("提醒提前量非法已跳过: %r" % (h,))
                    continue
                fire_at = task.deadline_ts - hf * 3600
                if fire_at < now:
                    # P2-1：进入视野时已不足提前量 → 立即补发"即将截止"（按任务去重）
                    if rescue_done or self.db.has_any_reminder(str(task.task_id)):
                        continue
                    rescue_done = True
                    fire_at = now
                self.db.upsert_reminder(str(task.task_id), name, hf, fire_at)

    def schedule_all(self, tasks: list[Task]):
        if not self._seeded:
            # P2-1：新旧判断以 DB 为基线（重启不漏、首轮不误报"新任务"）
            self._seeded = True
            try:
                for row in self.db.list_tasks():
                    tid = row.get("task_id") if isinstance(row, dict) else getattr(row, "task_id", None)
                    if tid is not None:
                        self._known_ids.add(str(tid))
            except Exception:
                pass
            self.drop_submitted_reminders(tasks)
        # 新任务提醒
        for t in tasks:
            is_new = str(t.task_id) not in self._known_ids and self._known_ids != set()
            if is_new and self._on_new_enabled():
                try:
                    ok = bool(self.notify("发现新任务", f"{t.course_name} · {t.title}"))
                except Exception:
                    ok = False
                if not ok:
                    self._warn("新任务通知发送失败")
                if self.on_new_task:
                    try:
                        self.on_new_task(t)
                    except Exception:
                        pass
            self._known_ids.add(str(t.task_id))
            self.schedule_for_task(t)

    def drop_submitted_reminders(self, tasks: list[Task]) -> int:
        """清掉「已交任务」还挂在队列里的待发提醒（升级前排下的历史遗留）。

        返回清掉的条数。只在启动第一轮做一次，避免旧队列再冒"即将截止"。
        """
        subs = [str(t.task_id) for t in (tasks or []) if is_submitted(t)]
        if not subs:
            return 0
        n = 0
        for tid in subs:
            try:
                n += self.db.drop_pending_reminders(tid)
            except Exception as e:
                self._warn("清理已交任务的历史提醒失败: " + str(e)[:60])
        if n:
            self._warn("已清理 %d 条已交任务的历史提醒（交过不再催）" % n)
        return n

    def _on_new_enabled(self) -> bool:
        v = self.cfg.get("notify_new_tasks", None)   # P2-1：设置开关入口
        if v is not None:
            return bool(v)
        for rule in self.cfg.get("rules") or []:
            if isinstance(rule, dict) and rule.get("on_new"):
                return True
        return False

    # ---------- 触发（P2-1：失败不标记已发，重试带上限） ----------
    def _task_from_db(self, task_id: str):
        """调用方没给任务对象时，从库里查它的状态（用于判断"是不是已经交了"）。"""
        try:
            for row in self.db.list_tasks():
                if str(row.get("task_id")) == str(task_id):
                    t = Task(task_id=str(task_id),
                             title=str(row.get("title") or ""),
                             course_name=str(row.get("course_name") or ""))
                    t.status = row.get("status") or ""
                    return t
        except Exception:
            pass
        return None

    def fire_pending(self, tasks_by_id: dict[str, Task] | None = None,
                     now: float | None = None):
        now = time.time() if now is None else now
        rows = self.db.pending_reminders(now)
        if not rows:
            return
        # 同任务多条到期提醒合并为一条（防一轮连弹轰炸）；冷却期内整组压掉
        by_task: dict[str, list] = {}
        for r in rows:
            by_task.setdefault(r["task_id"], []).append(r)
        sent = 0
        for tid, rs in by_task.items():
            if self._in_quiet_hours():
                continue   # 免打扰，留到下个检查点
            if now - self._last_alert.get(tid, 0) < self.COOLDOWN_SEC:
                for r in rs:
                    self.db.mark_reminder(r["id"])   # 冷却期内的直接压掉不弹
                continue
            if sent >= self.MAX_PER_ROUND:
                break   # 一轮最多弹几条，剩下的下轮再说
            r = rs[0]
            t = (tasks_by_id or {}).get(r["task_id"])
            if t is None:
                t = self._task_from_db(r["task_id"])
            if t is not None and is_submitted(t):
                # 已经交了 → 这条"即将截止"作废（不再弹）
                for r2 in rs:
                    self.db.mark_reminder(r2["id"])
                continue
            if t:
                hl = t.hours_left
                left = f"还有 {hl:.1f} 小时" if hl is not None else str(t.deadline)
                title, msg = "作业即将截止", f"{t.title}（{t.course_name}）\n{left}"
            else:
                title, msg = "作业提醒", f"任务 {r['task_id']} 即将截止"
            ok = False
            try:
                ok = bool(self.notify(title, msg))
            except Exception as e:
                self._warn("通知发送异常: " + str(e)[:60])
            if ok:
                self._last_alert[tid] = now
                for r2 in rs:
                    self.db.mark_reminder(r2["id"])   # 同任务其余压掉
                sent += 1
            else:
                n = self.db.bump_reminder_attempt(r["id"])
                if n >= self.MAX_ATTEMPTS:
                    for r2 in rs:
                        self.db.mark_reminder(r2["id"])   # 上限后放弃，避免无限重试
                    self._warn("通知多次失败已放弃: %s" % tid)

    # ---------- 后台线程 ----------
    def _interval(self) -> float:
        try:
            v = float(self.cfg.get("check_interval_min", 10))
            if v <= 0:
                raise ValueError(v)
        except Exception:
            self._warn("检查间隔配置非法已回退 10 分钟: %r"
                       % (self.cfg.get("check_interval_min"),))
            v = 10.0
        return v * 60

    def start(self, fetch_tasks: Callable[[], list[Task]]):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()

        def loop():
            while not self._stop.is_set():
                try:
                    tasks = fetch_tasks() or []
                    self.schedule_all(tasks)
                    self.fire_pending({t.task_id: t for t in tasks})
                except Exception as e:
                    self._warn("提醒轮询异常: " + str(e)[:80])
                self._stop.wait(self._interval())   # P2-1：每轮动态解析（不再静默死线程）

        self._thread = threading.Thread(target=loop, daemon=True, name="reminder")
        self._thread.start()

    def stop(self):
        self._stop.set()

    # 供 GUI 手动测试通知
    def test_notify(self, title="测试通知", message="提醒服务工作正常"):
        return self.notify(title, message)
