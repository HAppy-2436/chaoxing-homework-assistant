"""任务状态监视器：事件驱动 + 递进式确认 + 自适应退避的轻量状态检查。

解决「提交后状态不刷新，但又不想狂轮询烧性能」：
- 提交后确认(confirm)：按 30s/2min/5min/15min 递进检查平台是否显示已交/已批，确认即停；
- 临近截止(deadline)：截止前 N 小时内的未完成任务低频跟随，自适应 15→30→60 分钟；
- 周期自动刷新(auto)：每 N 小时静默全量刷新一次任务状态（0=关闭），手动提交也能被发现；
- 只查「值得关心」的任务，按课程聚合、每轮最多 max_pages_per_round 个课程页；
- 免打扰时段整夜休眠；出错/查不到指数退避；线程平时 Event.wait，空闲零 CPU。
"""
from __future__ import annotations
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Optional

from kernel.models import Task, TaskStatus

DONE_STATES = {TaskStatus.SUBMITTED, TaskStatus.GRADED}

DEFAULT_STATUS_WATCH = {
    "enabled": True,
    "confirm_steps": "30,120,300,900",   # 提交后确认时刻（秒）
    "deadline_hours": 24,                # 临近截止关注窗口（小时）
    "interval_minutes": 15,              # 临近截止轻查基础间隔（分钟，自适应 1x→4x）
    "full_scan_minutes": 120,            # 自动全量刷新间隔（分钟，0=关闭）
    "max_pages_per_round": 3,            # 每轮最多查几个课程页
    "quiet_hours": "0,7",                # 夜间休眠时段
    "max_not_found": 8,                  # 查不到次数上限（P2-2：超限退出并告警）
    "not_found_ttl_hours": 24,           # 查不到 TTL 小时（P2-2：超时退出）
    "max_entries_per_round": 10,         # 每轮定向检查条目上限（P2-2：按截止排序防饥饿）
}


def _parse_list(v, cast=int) -> list:
    if isinstance(v, (list, tuple)):
        out = []
        for x in v:
            try:
                out.append(cast(x))
            except Exception:
                pass
        return out
    s = str(v or "").strip()
    if not s:
        return []
    out = []
    for p in s.replace("，", ",").split(","):
        p = p.strip()
        if p:
            try:
                out.append(cast(p))
            except Exception:
                pass
    return out


@dataclass
class WatchEntry:
    task: Optional[Task]
    kind: str                  # confirm | deadline | auto
    attempts: int = 0          # 确认步数（仅真实状态推进，P2-2 与 not_found 拆分）
    not_found: int = 0         # 查不到/解析失败计数（P2-2）
    expires_at: float = 0.0    # 查不到 TTL 上限（P2-2）
    next_at: float = 0.0
    interval: float = 0.0


class StatusWatcher:
    def __init__(self, check_fn: Callable[[list], dict], scan_fn: Callable[[], None] | None = None,
                 on_update: Callable[[dict], None] | None = None,
                 on_log: Callable[[str], None] | None = None,
                 cfg: dict | None = None,
                 now_fn: Callable[[], float] | None = None):
        """
        check_fn(tasks) -> {task_id: status_value}   定向检查（调用方线程语义由调用方决定）
        scan_fn()                                    静默全量刷新（可选）
        on_update({task_id: (old_status, new_status)})  仅在状态变化时回调
        """
        self.check_fn = check_fn
        self.scan_fn = scan_fn
        self.on_update = on_update
        self.on_log = on_log
        self.cfg = {**DEFAULT_STATUS_WATCH, **(cfg or {})}
        self._now = now_fn or time.time
        self._entries: dict[str, WatchEntry] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ---------- 配置 ----------
    @property
    def _confirm_steps(self) -> list:
        steps = _parse_list(self.cfg.get("confirm_steps"))
        return steps or [30, 120, 300, 900]

    @property
    def _max_not_found(self) -> int:
        try:
            return max(1, int(self.cfg.get("max_not_found", 8) or 8))
        except Exception:
            return 8

    @property
    def _not_found_ttl(self) -> float:
        try:
            return max(0.0, float(self.cfg.get("not_found_ttl_hours", 24) or 24)) * 3600
        except Exception:
            return 24 * 3600

    @property
    def _quiet(self) -> tuple:
        q = _parse_list(self.cfg.get("quiet_hours"))
        return (q[0], q[1]) if len(q) >= 2 else (0, 7)

    def _in_quiet(self, now: float) -> bool:
        try:
            h = datetime.fromtimestamp(now).hour
        except Exception:
            return False
        a, b = self._quiet
        return (a <= h < b) if a <= b else (h >= a or h < b)

    # ---------- 关注 ----------
    def watch_confirm(self, task: Task, now: float | None = None):
        """提交后确认：递进式检查平台是否显示已交/已批。"""
        if not self.cfg.get("enabled", True):
            return
        now = self._now() if now is None else now
        steps = self._confirm_steps
        with self._lock:
            self._entries[str(task.task_id)] = WatchEntry(
                task=task, kind="confirm", attempts=0,
                expires_at=now + self._not_found_ttl,
                next_at=now + steps[0], interval=float(steps[0]))

    def watch_deadline(self, task: Task, now: float | None = None):
        """临近截止的未完成任务：低频跟随状态（重复调用幂等）。"""
        if not self.cfg.get("enabled", True):
            return
        now = self._now() if now is None else now
        with self._lock:
            tid = str(task.task_id)
            if tid in self._entries:
                return
            self._entries[tid] = WatchEntry(
                task=task, kind="deadline", attempts=0,
                expires_at=now + self._not_found_ttl,
                next_at=now + 60,
                interval=float(self.cfg.get("interval_minutes", 15) or 15) * 60)

    def unwatch(self, task_id):
        with self._lock:
            self._entries.pop(str(task_id), None)

    def defer_auto(self, now: float | None = None, seconds: float | None = None):
        """把下一次「周期全量刷新」拨到之后（默认完整间隔；seconds 可指定短延迟）。

        为什么需要：
        - 自动刷新下一轮的基准本来是"上一轮到点时间 + 间隔"，扫描本身要几十秒；
        - 更明显的是**手动扫描/启动扫描刚跑完一轮，自动条目仍按原计划在 60 秒后
          再全量扫一遍**（真实浪费：刚扫完又扫）；
        - 浏览器线程正忙（用户在作答/提交）时，自动刷新应短延迟改天再来，
          而不是排队硬等。
        """
        now = self._now() if now is None else now
        with self._lock:
            e = self._entries.get("auto")
            if e is not None:
                e.next_at = now + (float(seconds) if seconds is not None else e.interval)

    def watched(self) -> dict:
        with self._lock:
            return {k: (v.kind, v.attempts) for k, v in self._entries.items()}

    # ---------- 调度 ----------
    def start(self):
        self._stop.clear()
        if self.cfg.get("enabled", True) and self.scan_fn and \
                float(self.cfg.get("full_scan_minutes", 120) or 0) > 0:
            with self._lock:
                if "auto" not in self._entries:
                    self._entries["auto"] = WatchEntry(
                        task=None, kind="auto",
                        next_at=self._now() + 60,
                        interval=float(self.cfg.get("full_scan_minutes", 120) or 120) * 60)
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._loop, daemon=True, name="status-watch")
            self._thread.start()

    def refresh_auto(self, now: float | None = None):
        """配置热更新后按新的 full_scan_minutes 调整"周期自动刷新"条目。

        为什么要它：用户在「设置」里改「自动全量刷新间隔」时只重载了 cfg，
        已建好的 auto 条目还按**旧间隔**跑——改完像没生效（真实困惑点）。
        只在间隔真的变了才重排下一次，避免"每保存一次设置就把自动刷新推后一轮"。
        """
        now = self._now() if now is None else now
        try:
            minutes = float(self.cfg.get("full_scan_minutes", 120) or 0)
        except Exception:
            minutes = 120.0
        enabled = bool(self.cfg.get("enabled", True)) and self.scan_fn and minutes > 0
        with self._lock:
            e = self._entries.get("auto")
            if not enabled:
                self._entries.pop("auto", None)
                return
            new_interval = minutes * 60
            if e is None:
                self._entries["auto"] = WatchEntry(
                    task=None, kind="auto", next_at=now + 60,
                    interval=new_interval)
            elif abs(float(e.interval) - new_interval) > 1e-6:
                e.interval = new_interval
                e.next_at = now + new_interval      # 新间隔从此刻起算

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.poll()
            except Exception:
                pass
            self._stop.wait(10)     # 平时挂起，空闲零 CPU

    def poll(self, now: float | None = None) -> int:
        """执行一轮调度（线程里循环调用；测试里可手动传 now 驱动）。返回本轮实际检查数。"""
        now = self._now() if now is None else now
        # 总开关：暂停后**连已排好的条目也不再执行**（原来只有"新建关注"看 enabled，
        # 暂停按钮按下去周期刷新照样跑——用户以为停了）
        if not self.cfg.get("enabled", True):
            return 0
        if self._in_quiet(now):
            return 0
        with self._lock:
            due = [e for e in self._entries.values() if e.next_at <= now]
        if not due:
            return 0
        n = 0

        # 周期全量刷新（单独一轮）
        for e in [x for x in due if x.kind == "auto"]:
            e.next_at = now + e.interval
            try:
                if self.scan_fn:
                    self.scan_fn()
                    n += 1
            except Exception as ex:
                e.next_at = now + 600
                self._log("自动刷新失败，稍后重试: " + str(ex)[:60], "warn")

        # 定向检查：P2-2 先按截止时间取前 max_entries_per_round 个（消灭饥饿），
        # 再按课程分组，每轮最多 max_pages_per_round 个课程页，多的顺延
        targeted = [x for x in due if x.kind != "auto"]
        targeted.sort(key=lambda x: (float(getattr(x.task, "deadline_ts", 0) or 0), x.next_at))
        try:
            entry_cap = max(1, int(self.cfg.get("max_entries_per_round", 10) or 10))
        except Exception:
            entry_cap = 10
        if len(targeted) > entry_cap:
            for e in targeted[entry_cap:]:
                e.next_at = now + 60
            targeted = targeted[:entry_cap]
        by_course: dict = {}
        for e in targeted:
            by_course.setdefault(str(getattr(e.task, "course_id", "")), []).append(e)
        cap = max(1, int(self.cfg.get("max_pages_per_round", 3) or 3))
        for i, (_cid, entries) in enumerate(by_course.items()):
            if i >= cap:
                for e in entries:
                    e.next_at = now + 60
                continue
            try:
                res = self.check_fn([e.task for e in entries]) or {}
            except Exception as ex:
                for e in entries:
                    e.attempts += 1
                    e.next_at = now + min(300 * (2 ** min(e.attempts, 4)), 3600)
                self._log("状态检查失败(" + str(ex)[:60] + ")，已退避", "warn")
                continue
            n += len(entries)
            for e in entries:
                self._apply(e, res.get(str(e.task.task_id)), now)
        return n

    def _backoff(self, e: WatchEntry, now: float):
        e.next_at = now + min(300 * (2 ** min(e.not_found, 4)), 3600)

    def _expire_check(self, e: WatchEntry, now: float) -> bool:
        """查不到次数/TTL 上限 → 退出并告警。"""
        tid = str(e.task.task_id) if e.task is not None else ""
        if e.not_found >= self._max_not_found or (e.expires_at and now > e.expires_at):
            self._log("《%s》多次查不到任务（可能已删除/关闭），停止监视"
                      % getattr(e.task, "title", tid), "warn", tid)
            self.unwatch(tid)
            return True
        return False

    def _apply(self, e: WatchEntry, status, now: float):
        if e.kind == "auto":
            return
        tid = str(e.task.task_id) if e.task is not None else ""
        if status is None:
            # P2-2：查不到 → not_found 计数（与确认步数拆分，不再提前误报）+ 退避
            e.not_found += 1
            self._backoff(e, now)
            self._expire_check(e, now)
            return
        try:
            new = TaskStatus(status)
        except Exception:
            # P2-2：状态解析失败同样退避（消灭热循环）+ 告警
            e.not_found += 1
            self._backoff(e, now)
            self._log("《%s》状态值无法解析 %r，已退避" % (getattr(e.task, "title", tid), status),
                      "warn", tid)
            self._expire_check(e, now)
            return
        old = getattr(e.task, "status", TaskStatus.NOT_STARTED)
        if new != old:
            e.task.status = new
            if self.on_update:
                try:
                    self.on_update({tid: (old, new)})
                except Exception:
                    pass
        if e.kind == "confirm":
            if new in DONE_STATES:
                self._log("《%s》平台已显示「%s」，确认完成" % (e.task.title, new.label),
                          "info", tid)
                self.unwatch(tid)
                return
            e.attempts += 1
            steps = self._confirm_steps
            if e.attempts >= len(steps):
                self._log("《%s》多次检查平台仍显示「%s」，提交可能未成功" % (e.task.title, new.label),
                          "warn", tid)
                self.unwatch(tid)
            else:
                e.next_at = now + steps[e.attempts]
        elif e.kind == "deadline":
            done = new in DONE_STATES
            ts = float(getattr(e.task, "deadline_ts", 0) or 0)
            past = bool(ts) and now > ts + 1800
            if done or past:
                self.unwatch(tid)
                return
            base = float(self.cfg.get("interval_minutes", 15) or 15) * 60
            if new != old:      # 有变化 → 回到基础间隔
                e.interval = base
                e.next_at = now + base
            else:               # 无变化 → 按当前间隔等待并翻倍（15→30→60，封顶 4x）
                e.next_at = now + e.interval
                e.interval = min(e.interval * 2, base * 4)

    def _log(self, msg: str, level: str = "info", task_id: str = ""):
        """日志/告警回调（P1-6：消息带级别 info/warn/critical，warn+ 由 GUI 弹窗/托盘/行标红）。"""
        if self.on_log:
            for call in (lambda: self.on_log(msg, level, task_id),
                         lambda: self.on_log(msg, level),
                         lambda: self.on_log(msg)):
                try:
                    call()
                    return
                except TypeError:
                    continue
                except Exception:
                    return
