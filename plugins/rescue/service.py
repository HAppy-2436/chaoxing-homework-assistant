# -*- coding: utf-8 -*-
"""截止前自动提交：作业快截止、还没开始做时，自动完成并提交（仅在线题）。

## 为什么需要它

用户真实事故：一份概率论作业一直没注意到，截止后才发现，直接零分。
截止提醒只能"叫醒你"，叫不醒就还是没交。这个守卫在**剩余时间进入窗口**
（默认 10 分钟）且任务**一点没动过**时，把整条链路跑完并提交。

## 安全边界（每一条都有原因，别随手指掉）

1. **只碰没开始的**：`stage` 非空（已作答/已核对/已回填）或库里已有作答记录
   → 不兜底。用户已经做了一部分时替他提交，比不提交更糟。
2. **只碰在线题**：选择/填空/判断/简答/混合；实验报告、上传文件类永不兜底
   （它们需要真实材料，自动生成的空壳没有意义）。考试默认也不碰
   （`include_exams` 可开，但不推荐）。
3. **题干提到资源就不碰**：题干里出现 PPT/课件/附件/视频/阅读材料/链接等，
   说明光靠模型答不对；此时只提醒、不提交，把决定权交还给人。
4. **每项只尝试一次**：状态写进 `task.extra["rescue"]` 并落库，重启也不重试；
   避免"失败一次就无限重试"把页面搞乱、把作业交两遍。
5. **队列忙就等**：用户正在跑别的任务时不插队；下一个 tick 再试。
6. **截止前留余量**：剩余不足 30 秒直接放弃，不做注定迟到的提交。
7. **全程出声**：开始、成功、失败都发系统通知 + 写运行日志；失败走 warn，
   界面会出告警横幅。
8. **测试进程不启动**：`DSH_TEST_MODE` 下线程不跑，只允许单测直接调 `tick()`。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

# 报告型（永不兜底）：实验报告 / 上传文件
_REPORT_TYPES = ("lab_report", "upload")

# 只有这些类型的作业可以"自动做完"（考试默认另算）
ONLINE_TYPES = ("choice", "fill", "judge", "subjective", "mixed")

# 题干里的"资源线索"：命中就不兜底，只提醒。
# 标题里只认强线索（"材料力学"这种课名不能被当成"要读材料"）。
TITLE_STRONG_WORDS = (
    "ppt", "课件", "幻灯片", "讲义", "附件", "视频", "录播", "微课",
    "观看", "网课", "慕课", "二维码", "扫码", "网址", "http://", "https://",
)
CONTENT_WORDS = (
    "ppt", "课件", "幻灯片", "讲义", "附件", "视频", "录播", "微课",
    "观看", "网课", "慕课", "二维码", "扫码", "网址", "http://", "https://",
    "阅读材料", "参考资料", "教材", "课本", "参考书", "文献", "材料",
    "实验指导", "任务书", "下载", "链接", "录音",
)

RESCUE_DEFAULTS = {
    "enabled": True,
    "lead_minutes": 10,          # 剩余 ≤ 10 分钟时触发
    "check_interval_s": 30,      # 每 30 秒巡一次（只看本地时间戳，不联网）
    "types": list(ONLINE_TYPES),  # 允许兜底的作业形式
    "include_exams": False,       # 考试默认不兜底（不推荐打开）
    "skip_if_resource_hint": True,
    "resource_keywords": list(CONTENT_WORDS),
    "notify_when_skipped": True,  # 因题干要求资源/类型未知而没兜底时，仍提醒一次
    "dry_run": False,             # True=只提醒，不提交（首次上手可先用它看效果）
    # ---- 容错/防重复提交 ----
    "max_attempts": 2,            # 硬失败（登录/浏览器/网络）允许再试一次；1=关闭重试
    "retry_delay_s": 60,          # 失败后至少等这么久再重试
    "max_data_age_minutes": 180,  # 本地任务表超过这么久没全量扫描 → 不兜底
    "min_lead_seconds": 90,       # 剩余不足 90 秒才开始 → 放弃
    "require_llm": True,          # 大模型没配置就不开工
    "execution_timeout_s": 600,   # 单次兜底最长跑多久（到点取消，防卡死）
    "force_full_accuracy": True,  # 兜底时忽略"整卷正确率"的故意改错
}

_DONE_STATUS = {"submitted", "graded"}


def _status_value(task) -> str:
    st = getattr(task, "status", "")
    return str(getattr(st, "value", st) or "").lower()


def _extra(task) -> dict:
    try:
        fn = getattr(task, "safe_extra", None)
        if callable(fn):
            got = fn()
            if isinstance(got, dict):
                return got
    except Exception:
        pass
    ex = getattr(task, "extra", None)
    return ex if isinstance(ex, dict) else {}


@dataclass
class Decision:
    """一次评估的结论（纯数据，便于单测逐条断言）。"""
    ok: bool
    code: str
    reason: str = ""
    left_s: float = 0.0
    hint: str = ""


class RescueGuard:
    """截止前自动提交守卫。线程只做"看表 + 触发"，真正的作答提交在任务队列里跑。"""

    def __init__(self, ctrl, cfg=None,
                 notify: Optional[Callable[[str, str], bool]] = None,
                 log: Optional[Callable[..., None]] = None,
                 clock: Callable[[], float] = time.time):
        self.ctrl = ctrl
        self._cfg = cfg if cfg is not None else {}
        if notify is None:
            # 默认走 Windows 原生通知（与提醒/告警同一通道）；测试可显式注入
            try:
                from kernel.notify import send as _send
                notify = _send
            except Exception:
                notify = None
        self.notify = notify
        self.log_cb = log
        self.clock = clock
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._running_tid = ""
        self._running_meta: dict = {}
        self._dry_notified: set = set()
        self._skip_notified: set = set()
        self._finished_tids: set = set()   # 已收尾的本次尝试（忽略迟到回调）
        self._run_seq: int = 0             # 每次触发递增；迟到回调按序号丢弃
        self._running_seq: int = 0
        self._timer: Optional[threading.Timer] = None

    # ---------- 配置 ----------
    def config(self) -> dict:
        try:
            cfg = self._cfg() if callable(self._cfg) else self._cfg
        except Exception:
            cfg = {}
        merged = dict(RESCUE_DEFAULTS)
        if isinstance(cfg, dict):
            merged.update(cfg)
        return merged

    # ---------- 输出 ----------
    def _log(self, msg: str, level: str = "info", task_id: str = ""):
        if self.log_cb:
            try:
                self.log_cb(msg, level, task_id)
            except TypeError:
                try:
                    self.log_cb(msg)
                except Exception:
                    pass
            except Exception:
                pass
        fn = getattr(self.ctrl, "watch_log", None)
        if callable(fn):
            try:
                fn("截止前自动提交：" + str(msg), level, str(task_id or ""))
            except Exception:
                pass

    def _notify(self, title: str, msg: str) -> bool:
        if not self.notify:
            return False
        try:
            return bool(self.notify(title, msg))
        except Exception:
            return False

    # ---------- 判定（纯函数：给 now/cfg，不碰线程） ----------
    def _task_type(self, task) -> str:
        fn = getattr(self.ctrl, "resolve_task_type", None)
        if callable(fn):
            try:
                return str(fn(task) or "").lower()
            except Exception:
                pass
        tv = getattr(task, "task_type", "")
        return str(getattr(tv, "value", tv) or "").lower()

    def _questions(self, task) -> list:
        qs = getattr(task, "questions", None) or []
        if qs:
            return list(qs)
        fn = getattr(self.ctrl, "load_questions", None)
        if callable(fn):
            try:
                return list(fn(str(getattr(task, "task_id", ""))) or [])
            except Exception:
                return []
        return []

    def _resource_hint(self, task, cfg: dict) -> str:
        """题干/标题里有没有"得先看某个资源才能答"的线索。"""
        if not cfg.get("skip_if_resource_hint", True):
            return ""
        title = str(getattr(task, "title", "") or "").lower()
        for kw in TITLE_STRONG_WORDS:
            if kw in title:
                return kw
        words = cfg.get("resource_keywords") or CONTENT_WORDS
        texts = []
        for q in self._questions(task):
            if isinstance(q, dict):
                texts.append(str(q.get("content") or ""))
            else:
                texts.append(str(getattr(q, "content", "") or ""))
        low = "\n".join(texts).lower()
        for kw in words:
            k = str(kw or "").strip().lower()
            if k and k in low:
                return k
        return ""

    def _attempt_state(self, task) -> dict:
        rec = _extra(task).get("rescue")
        return rec if isinstance(rec, dict) else {}

    def evaluate(self, task, now: Optional[float] = None, cfg: Optional[dict] = None) -> Decision:
        """评估一条任务现在该不该兜底。所有 skip 都带 code，方便测试与日志。"""
        cfg = cfg or self.config()
        now = float(self.clock() if now is None else now)
        tid = str(getattr(task, "task_id", "") or "")

        if _status_value(task) in _DONE_STATUS:
            return Decision(False, "done", "平台已交")
        # 只有"确实没开始"的平台状态才碰：in_progress 说明用户点开过/动过，
        # 替他提交会覆盖他可能没保存的作答。
        st = _status_value(task)
        if st not in ("", "not_started"):
            return Decision(False, "status", "平台状态是「%s」，不是未开始" % st)
        stage = str(getattr(task, "stage", "") or "")
        if stage:
            return Decision(False, "stage", "本地已有进度：%s" % stage)
        try:
            deadline = float(getattr(task, "deadline_ts", 0) or 0)
        except Exception:
            deadline = 0.0
        if deadline <= 0:
            return Decision(False, "no_deadline", "没有截止时间")
        left = deadline - now
        if left <= 0:
            return Decision(False, "overdue", "已过截止时间")
        try:
            lead_min = float(cfg.get("lead_minutes", 10) or 10)
        except Exception:
            lead_min = 10.0
        if left > lead_min * 60.0:
            return Decision(False, "too_early", "还没进入窗口（剩 %.0f 分钟）" % (left / 60.0),
                            left_s=left)

        try:
            min_lead = float(cfg.get("min_lead_seconds", 90) or 0)
        except Exception:
            min_lead = 90.0
        if left < min_lead:
            return Decision(False, "too_late",
                            "只剩 %.0f 秒，来不及完成，不自动提交" % max(left, 0), left_s=left)

        # ---- 数据新鲜度：不许拿几小时前的缓存去自动提交 ----
        try:
            age_limit = float(cfg.get("max_data_age_minutes", 180) or 0)
        except Exception:
            age_limit = 180.0
        if age_limit > 0:
            last_scan = float(getattr(self.ctrl, "last_scan_at", 0) or 0)
            if last_scan <= 0:
                return Decision(False, "no_scan",
                                "本次启动还没成功扫描过，不自动提交", left_s=left)
            if now - last_scan > age_limit * 60.0:
                return Decision(
                    False, "stale",
                    "本地任务表已 %.0f 分钟未刷新，不自动提交（请先扫描）"
                    % ((now - last_scan) / 60.0), left_s=left)
            ok_ids = getattr(self.ctrl, "last_scan_ok_ids", None)
            cid = str(getattr(task, "course_id", "") or "")
            if ok_ids and cid and cid not in set(ok_ids):
                return Decision(False, "stale_course",
                                "这门课最近一次扫描失败/没扫到，不自动提交", left_s=left)

        # ---- 大模型没配置就不开工（省一次无谓尝试） ----
        if cfg.get("require_llm", True):
            ready = True
            fn_ready = getattr(self.ctrl, "llm_ready", None)
            if callable(fn_ready):
                try:
                    ready = bool(fn_ready())
                except Exception:
                    ready = False
            else:
                llm = getattr(self.ctrl, "llm", None)
                try:
                    ready = bool(getattr(llm, "ready", True))
                except Exception:
                    ready = True
            if not ready:
                return Decision(False, "llm", "大模型未配置，不自动提交", left_s=left)

        tv = self._task_type(task)
        allow = set(str(x) for x in (cfg.get("types") or ONLINE_TYPES))
        if cfg.get("include_exams"):
            allow.add("exam")
        if tv in _REPORT_TYPES:
            return Decision(False, "report_type", "报告/上传类不自动提交", left_s=left)
        if tv not in allow:
            return Decision(False, "bad_type", "类型「%s」不在自动提交范围" % (tv or "未知"),
                            left_s=left)
        if not str(getattr(task, "course_id", "") or ""):
            # 没有课程 id 就无法做"平台状态复核"，也就无法保证不重复提交。
            return Decision(False, "no_course",
                            "任务没有课程 id，无法复核平台状态，不自动提交", left_s=left)

        rec = self._attempt_state(task)
        try:
            attempts = int(rec.get("attempts") or 0)
        except Exception:
            attempts = 0
        try:
            max_attempts = int(cfg.get("max_attempts", 2) or 2)
        except Exception:
            max_attempts = 2
        last_at = 0.0
        try:
            last_at = float(rec.get("finished_at") or rec.get("at") or 0)
        except Exception:
            last_at = 0.0
        if attempts:
            # 本进程正在跑的任务由 `_running_tid` 在 tick 里挡；这里遇到 running
            # 只可能是上次进程崩溃留下的陈旧状态：超过 5 分钟视为中断。
            if str(rec.get("state") or "") == "running" and now - last_at < 300:
                return Decision(False, "in_flight", "上一轮自动提交仍在运行", left_s=left)
            # 旧记录/未知记录默认**不重试**：只有明确 retryable=True（本次新写的
            # 硬失败/中断）才允许再试，避免拿历史状态重复提交。
            if rec.get("retryable") is not True:
                return Decision(False, "attempted",
                                "上次失败不可自动重试（%s）" % str(rec.get("message") or "")[:60],
                                left_s=left)
            if attempts >= max_attempts:
                return Decision(False, "attempted",
                                "已尝试 %d 次（上限 %d）" % (attempts, max_attempts),
                                left_s=left)
            try:
                retry_delay = float(cfg.get("retry_delay_s", 60) or 0)
            except Exception:
                retry_delay = 60.0
            if last_at and now - last_at < retry_delay:
                return Decision(False, "cooldown",
                                "上次失败 %.0f 秒前，等待重试间隔"
                                % max(now - last_at, 0), left_s=left)

        # 已经答过一部分（库里有答案）也不碰
        fn = getattr(self.ctrl, "task_progress", None)
        if callable(fn):
            try:
                n_done, n_all = fn(tid)
                if int(n_done or 0) > 0:
                    return Decision(False, "worked", "已有 %d 题作答记录" % int(n_done),
                                    left_s=left)
            except Exception:
                pass

        hint = self._resource_hint(task, cfg)
        if hint:
            return Decision(False, "resource", "题干提到需要先看「%s」" % hint,
                            left_s=left, hint=hint)
        return Decision(True, "eligible", "剩 %.1f 分钟，可以自动提交" % (left / 60.0), left_s=left)

    # ---------- 触发 ----------
    def _start_record(self, task, state: str, attempts: int, extra: dict | None = None) -> dict:
        rec = {"state": state, "attempts": attempts, "at": self.clock(),
               "deadline": float(getattr(task, "deadline_ts", 0) or 0)}
        rec.update(extra or {})
        fn = getattr(self.ctrl, "merge_task_extra", None)
        if callable(fn):
            try:
                fn(str(getattr(task, "task_id", "")), {"rescue": rec})
            except Exception:
                pass
        return rec

    def _trigger(self, task, decision: Decision, cfg: dict) -> bool:
        tid = str(getattr(task, "task_id", "") or "")
        title = str(getattr(task, "title", "") or "")[:40]
        rec = self._attempt_state(task)
        try:
            attempts = int(rec.get("attempts") or 0) + 1
        except Exception:
            attempts = 1
        if cfg.get("dry_run"):
            if tid not in self._dry_notified:
                self._dry_notified.add(tid)
                msg = ("只提醒、不提交：%s 将在 %.0f 分钟后截止，届时会自动完成并提交"
                       "（当前设置不会真的提交）。" % (title, decision.left_s / 60.0))
                self._notify("截止前自动提交（只提醒）", msg)
                self._log(msg, "info", tid)
            return False

        self._running_tid = tid
        self._finished_tids.discard(tid)   # 新一次尝试，允许收尾
        self._run_seq += 1
        seq = self._run_seq
        self._running_seq = seq
        started = self.clock()
        self._running_meta = {"title": title, "deadline": decision.left_s,
                              "attempts": attempts, "started_at": started}
        self._start_record(task, "running", attempts,
                           {"decision": decision.reason,
                            "started_at": started})
        msg = ("《%s》剩 %.0f 分钟截止且还没开始，已启动自动完成并提交。"
               % (title, decision.left_s / 60.0))
        self._notify("截止前自动提交启动", msg)
        self._log(msg, "warn", tid)

        def _say(m):
            self._log(str(m), "info", tid)

        def _done(ok, res):
            self._finished(tid, ok, res, seq)

        try:
            self.ctrl.one_click_task(
                tid, stop_before_submit=False, auto_submit=True,
                deadline_ts=float(getattr(task, "deadline_ts", 0) or 0),
                verify_status=True,
                force_full_accuracy=bool(cfg.get("force_full_accuracy", True)),
                log=_say, on_done=_done)
        except Exception as e:
            self._finished(tid, False, {"ok": False, "errors": [str(e)[:160]]}, seq)
            return True
        if self._running_tid != tid:
            return True                  # 已同步结束（测试桩/极快失败）
        # 看门狗：浏览器/模型卡住时不能永远占着 _running_tid；到点取消并收尾。
        try:
            budget = float(cfg.get("execution_timeout_s", 600) or 600)
        except Exception:
            budget = 600.0
        budget = max(60.0, min(budget, max(decision.left_s - 20.0, 60.0)))
        try:
            self._timer = threading.Timer(budget, lambda: self._timeout(tid, budget, seq))
            self._timer.daemon = True
            self._timer.start()
        except Exception:
            self._timer = None
        return True

    def _timeout(self, tid: str, budget: float, seq: int = 0) -> None:
        """单次兜底超时：取消当前任务并如实收尾（不重试，时间已不够）。"""
        if self._running_tid != tid or (seq and seq != self._running_seq):
            return
        try:
            self.ctrl.cancel()
        except Exception:
            pass
        self._finished(tid, False, {
            "ok": False,
            "errors": ["自动提交执行超时（%.0f 秒未结束），已取消；请人工处理" % budget],
            "retryable": False,
        }, seq)

    # 这些失败重试也没用：验证码要人、页面已有作答不能覆盖、平台已交、
    # 类型不支持、剩余时间已不够。
    _NON_RETRY_MARKS = (
        "验证码", "页面已有作答", "平台状态复核：这条作业已提交",
        "不支持一键完成", "已过截止", "距截止只剩", "距截止不足",
        "来不及", "已提交，取消自动提交",
    )

    def _finished(self, tid: str, ok, res, seq: int = 0):
        # 迟到/重复回调：序号对不上、同一个 tid 已经收过尾，或当前正跑着
        # **另一条**任务 → 一律忽略，别把状态改回去。
        if seq and seq != self._running_seq:
            return
        if self._running_tid != tid:
            if self._running_tid or tid in self._finished_tids:
                return
        if self._timer is not None:
            try:
                self._timer.cancel()
            except Exception:
                pass
            self._timer = None
        meta = dict(self._running_meta or {})
        title = meta.get("title") or tid
        res = res if isinstance(res, dict) else {}
        biz_ok = bool(ok) and (res.get("ok") is not False)
        errors = [str(x) for x in (res.get("errors") or []) if str(x).strip()]
        reason = "；".join(errors[:3]) if errors else ""
        retryable = (not biz_ok) and not any(
            k in reason for k in self._NON_RETRY_MARKS)
        if res.get("retryable") is False:
            retryable = False
        record = {
            "state": "done" if biz_ok else "failed",
            "attempts": int(meta.get("attempts") or 1),
            "at": meta.get("started_at") or self.clock(),
            "finished_at": self.clock(),
            "ok": bool(biz_ok),
            "retryable": bool(retryable),
            "message": (reason if reason else "已完成并提交"),
        }
        fn = getattr(self.ctrl, "merge_task_extra", None)
        if callable(fn):
            try:
                prev = {}
                for t in list(getattr(self.ctrl, "tasks", []) or []):
                    if str(getattr(t, "task_id", "")) == tid:
                        prev = self._attempt_state(t)
                        break
                rec = dict(prev)
                rec.update(record)
                fn(tid, {"rescue": rec})
            except Exception:
                pass
        if biz_ok:
            msg = "《%s》已自动完成并提交（等待平台确认）。" % title
            self._notify("截止前自动提交完成", msg)
            self._log(msg, "info", tid)
        else:
            reason2 = reason or "未返回原因"
            try:
                attempts_now = int(record.get("attempts") or 1)
                max_attempts = int(self.config().get("max_attempts", 2) or 2)
            except Exception:
                attempts_now, max_attempts = 1, 2
            if retryable and attempts_now < max_attempts:
                msg = ("《%s》自动提交未完成：%s。将在 %.0f 秒后自动重试（第 %d/%d 次）。"
                       % (title, reason2[:100], float(self.config().get("retry_delay_s", 60) or 60),
                          attempts_now + 1, max_attempts))
            else:
                msg = "《%s》自动提交未完成：%s。请立即手动处理。" % (title, reason2[:120])
            self._notify("截止前自动提交失败", msg)
            self._log(msg, "warn", tid)
        self._running_tid = ""
        self._running_meta = {}
        self._finished_tids.add(tid)

    # ---------- 巡检 ----------
    def _recover_interrupted(self, now: float) -> None:
        """把上次进程崩溃留下的 `running` 状态标成 interrupted。

        否则用户重启后要么永远不再尝试（attempts 已计），要么状态永远显示
        "正在兜底"。超过 5 分钟没有结束就视为中断；仍按失败记录，允许按
        max_attempts 重试。
        """
        if self._running_tid:
            return
        for t in list(getattr(self.ctrl, "tasks", []) or []):
            rec = self._attempt_state(t)
            if str(rec.get("state") or "") != "running":
                continue
            try:
                at = float(rec.get("at") or 0)
            except Exception:
                at = 0.0
            if at and now - at < 300:
                continue
            tid = str(getattr(t, "task_id", "") or "")
            upd = dict(rec)
            upd.update({"state": "interrupted", "finished_at": now,
                        "retryable": True,
                        "message": "上次自动提交被中断（程序退出/崩溃）"})
            fn = getattr(self.ctrl, "merge_task_extra", None)
            if callable(fn):
                try:
                    fn(tid, {"rescue": upd})
                except Exception:
                    pass
            self._log("检测到中断的自动提交尝试，已标记为可重试：%s" % tid, "warn", tid)

    def tick(self, now: Optional[float] = None) -> list:
        """巡一遍任务；返回本轮判定为"可兜底"的 [(task, Decision)]。"""
        cfg = self.config()
        if not cfg.get("enabled", True):
            return []
        if self._running_tid:
            return []
        try:
            busy = bool(self.ctrl.is_busy())
        except Exception:
            busy = False
        if busy:
            return []
        now = float(self.clock() if now is None else now)
        self._recover_interrupted(now)
        tasks = []
        try:
            tasks = list(getattr(self.ctrl, "tasks", []) or [])
        except Exception:
            tasks = []
        cands = []
        all_dec = []
        for t in tasks:
            try:
                d = self.evaluate(t, now, cfg)
            except Exception:
                continue
            all_dec.append((t, d))
            if d.ok:
                cands.append((t, d))
        # 因为"题干要求先看资源 / 类型没识别"而没兜底的，也在窗口内提醒一次：
        # 不提交不等于装作没看见，用户仍需要知道"只剩 8 分钟了"。
        if cfg.get("notify_when_skipped", True):
            for t, d in all_dec:
                if d.code in ("resource", "bad_type", "llm", "stale") and d.left_s > 0:
                    self._notify_skip_once(t, d)
        cands.sort(key=lambda x: (x[1].left_s, str(getattr(x[0], "task_id", ""))))
        for t, d in cands:
            if self._running_tid:
                break
            self._trigger(t, d, cfg)
            # 非只提醒模式一次只启动一个；只提醒模式可以一次提醒完
            if not cfg.get("dry_run"):
                break
        return cands

    def _notify_skip_once(self, task, d: Decision) -> None:
        tid = str(getattr(task, "task_id", "") or "")
        if not tid or tid in self._skip_notified:
            return
        self._skip_notified.add(tid)
        title = str(getattr(task, "title", "") or "")[:40]
        if d.code == "resource":
            msg = ("《%s》还剩 %.0f 分钟；题干提到需要先看「%s」，"
                   "按设置不自动提交，请手动完成。" % (title, d.left_s / 60.0, d.hint))
        elif d.code == "llm":
            msg = ("《%s》还剩 %.0f 分钟，但大模型未配置，未自动提交，请手动完成。"
                   % (title, d.left_s / 60.0))
        elif d.code == "stale":
            msg = ("《%s》还剩 %.0f 分钟，但本地任务表太久没刷新，未自动提交；"
                   "请先在主界面按 F5 扫描。" % (title, d.left_s / 60.0))
        else:
            msg = ("《%s》还剩 %.0f 分钟，但作业形式未识别/不在自动提交范围，"
                   "未自动提交，请手动确认。" % (title, d.left_s / 60.0))
        self._notify("截止前自动提交（未执行）", msg)
        self._log(msg, "warn", tid)

    # ---------- 线程 ----------
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="rescue",
                                        daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                interval = float(self.config().get("check_interval_s", 30) or 30)
            except Exception:
                interval = 30.0
            if self._stop.wait(max(5.0, interval)):
                break
            try:
                self.tick()
            except Exception as e:
                self._log("巡检出错：%s" % str(e)[:160], "warn")

    def stop(self) -> None:
        self._stop.set()
        if self._timer is not None:
            try:
                self._timer.cancel()
            except Exception:
                pass
            self._timer = None
        th = self._thread
        if th is not None:
            try:
                th.join(timeout=3)
            except Exception:
                pass
        self._thread = None
