# -*- coding: utf-8 -*-
"""HomeworkAPI：前端的**唯一后端入口**（Qt-free）。

## 这个文件解决什么问题

分离前，`ui/` 直接抓着编排中枢 `Controller`（2900 行的上帝对象）用，共 64 个
属性/方法、112 处调用，其中 8 处直接捅内部实现：

| 前端原来的写法 | 问题 |
|---|---|
| `ctrl._run(fn, cb, "materials")` | 私有方法，签名随时可改 |
| `ctrl._template_lib_dir()` | 存储细节泄漏到界面 |
| `ctrl.db.upsert_task({...}, only=("extra",))` | 前端自己拼库层参数 |
| `ctrl.db.kv_get / kv_set` | 同上 |
| `ctrl.classifier.classify_task(t)` | 绕过编排直取子服务 |
| `ctrl.llm.ready` | 同上 |
| `ctrl.hz.cfg = ...` / `ctrl.watcher.cfg[...]` | 直接改子对象内部状态 |
| `ctrl.browser.page.goto(...)` | 直捅 Playwright 对象 |

现在全部收进这个类。调用方（ui/、headless 脚本、未来的 Web 前端）**只认
`HomeworkAPI`**，不再持有 Controller，也不再 import `plugins.*`。

## 三条硬约定

1. **无 Qt**：只依赖 kernel/ 与 plugins/ 的纯 Python 对象，不 import PySide6；
2. **不用 `__getattr__` 转发**：能力全部显式列出。改后端时 IDE 与
   `tests/test_backend_api.py`（扫描 ui/ 里每个 `ctrl.X` 断言本类都有）会立刻报断链；
3. **异常不穿透**：查询类失败返回空值（`[]`/`None`/`False`），动作类失败返回
   布尔/结果对象；真正的异常由后端记日志 + 走事件流。前端不会因为后端字段改名而白屏。

## 分区

    A 生命周期/运行时   B 配置       C 任务与登录   D 作答与核对   E 回填与提交
    F 报告与文档        G 材料       H 分类与一键   I 实验与服务器  J 监控与通知
    K 数据杂项          K2 设置作用域（全局/课程/单任务）        L 能力自述
"""
from __future__ import annotations

import threading
from typing import Any, Callable, Optional

from backend.events import (
    BackendEvents, Subscription,
    TOPIC_LOG, TOPIC_STATUS, TOPIC_JOB, TOPIC_TASKS, TOPIC_TASK_CHANGED,
    TOPIC_WATCH, TOPIC_BROWSER, TOPIC_ALERT, TOPIC_NOTIFY, ALL_TOPICS,
)


class HomeworkAPI:
    """编排能力的稳定门面。构造后即可直接用；`wire()` 由 Backend.start() 驱动。"""

    def __init__(self, controller, events: BackendEvents | None = None,
                 on_error: Callable[[str, Exception], None] | None = None):
        self._ctrl = controller
        self.events = events or BackendEvents()
        self._lock = threading.RLock()
        self._on_error = on_error
        self._wired = False
        # on_done 回调的投递器（默认直接调用）。GUI 侧会换成"排回主线程"，
        # 见 set_callback_dispatcher：后端不 import Qt，所以只能由前端注入。
        self._dispatcher: Callable[..., Any] | None = None

    def set_callback_dispatcher(self, fn: Callable[..., Any] | None) -> None:
        """注入 on_done 的投递器（前端专用，后端不懂 Qt）。

        为什么需要：`on_done` 由 JobQueue 的 worker 线程回调，而前端回调里
        大量存在 `self.table.xxx / QMessageBox / show_banner` 这类 **Qt 控件**
        操作。Qt 只允许在 GUI 线程碰控件，worker 线程里碰它是未定义行为——
        真实表现就是"自动化跑到一半/完成时**闪退**"（0xC0000005，日志空白）。

        投递器签名：`fn(callback, *args, **kwargs)`，由前端决定"就地调用还是排队"。
        """
        self._dispatcher = fn if callable(fn) else None

    def _dispatch(self, cb: Callable, *args: Any, **kwargs: Any) -> Any:
        """把回调交给投递器（没装投递器 → 就地调用，保持无 GUI 场景语义）。"""
        if self._dispatcher is None:
            return cb(*args, **kwargs)
        return self._dispatcher(cb, *args, **kwargs)

    # =====================================================================
    # 接线：把 Controller 的三根"属性回调"接到事件流上（幂等，只做一次）
    # =====================================================================
    def wire(self) -> "HomeworkAPI":
        with self._lock:
            if self._wired:
                return self
            self._wired = True
        try:
            c = self._ctrl
            c.on_status_change = self._on_status_change
            c.on_watch_log = self._on_watch_log
            c.on_browser_visible = self._on_browser_visible
            # 周期自动刷新结束 → 整表推送（前端据此刷新作业列表；见 TOPIC_TASKS）
            c.on_tasks_changed = self._on_tasks_changed
        except Exception as e:
            self._report("api.wire", e)
        return self

    def _on_status_change(self, changes: dict) -> None:
        self.events.emit(TOPIC_TASK_CHANGED, changes=dict(changes or {}), task_id="")

    def _on_tasks_changed(self, tasks: list, new_tasks: list | None = None) -> None:
        """后端自动刷新（周期全量扫描）把整表推给前端。

        `source="auto_scan"` 让前端能区分"后台自动刷新"与其它整表变化，
        避免和手动扫描的 on_done → tasks_ready 那条路重复刷新。
        """
        self.events.emit(TOPIC_TASKS, tasks=list(tasks or []),
                         new_tasks=list(new_tasks or []), source="auto_scan")

    def _on_watch_log(self, msg: str, level: str = "info", task_id: str = "") -> None:
        self.events.emit(TOPIC_WATCH, msg=str(msg), level=str(level),
                         task_id=str(task_id or ""))

    def _on_browser_visible(self, visible: bool) -> None:
        self.events.emit(TOPIC_BROWSER, visible=bool(visible))

    # =====================================================================
    # 订阅糖（前端不用 import backend.events 也能用）
    #
    # 注意：事件总线是用 `handler(topic=..., **payload)` 调订阅者的，
    # 所以这里**必须做一层适配**，否则按 docstring 写 `handler(msg, level, task_id)`
    # 的调用方会因为多出一个 `topic` 关键字而抛 TypeError
    # （真实踩过：headless 扫描时所有日志/状态事件都被这层错配吃掉，
    #   扫描跑完了却一条进度都看不到）。
    # =====================================================================
    def on(self, topic: str, handler: Callable) -> Subscription:
        """订阅主题，返回凭据（`off()` 用）。主题常量见 `backend.events`。

        这是**原始订阅**：`handler(topic=..., 其余按 payload)`。
        想要固定签名请用下面的 on_log/on_status/… 便捷方法。

        下面的便捷订阅**一律以关键字参数调用 handler**（`handler(msg=..., level=...)`）——
        不要改成位置传参：那样 `msg` 会被塞进调用方的第一个形参（曾经因此让
        整个 headless 扫描打出 78 行空白日志）。
        """
        return self.events.on(topic, handler)

    def off(self, sub: Optional[Subscription]) -> None:
        self.events.off(sub)

    def on_log(self, handler: Callable) -> Subscription:
        """handler(msg, level='info', task_id='')"""
        def _h(topic="", msg="", level="info", task_id="", **_kw):
            handler(msg=msg, level=level, task_id=task_id)
        return self.on(TOPIC_LOG, _h)

    def on_status(self, handler: Callable) -> Subscription:
        """handler(msg) —— 状态栏一行字"""
        def _h(topic="", msg="", **_kw):
            handler(msg=msg)
        return self.on(TOPIC_STATUS, _h)

    def on_job(self, handler: Callable) -> Subscription:
        """handler(phase, label='', ok=None, msg='')；phase ∈ started/finished"""
        def _h(topic="", phase="", label="", ok=None, msg="", **_kw):
            handler(phase=phase, label=label, ok=ok, msg=msg)
        return self.on(TOPIC_JOB, _h)

    def on_tasks(self, handler: Callable) -> Subscription:
        """handler(tasks, new_tasks=[], source='manual') —— 任务列表整表变化

        `source == "auto_scan"` 表示这是**周期自动刷新**推送的整表（后端自己
        发现的新作业也在这个 payload 的 new_tasks 里）；手动扫描仍走各动作的
        on_done，不重复推这条事件。
        """
        def _h(topic="", tasks=None, new_tasks=None, source="manual", **_kw):
            handler(tasks=list(tasks or []), new_tasks=list(new_tasks or []),
                    source=str(source))
        return self.on(TOPIC_TASKS, _h)

    def on_task_changed(self, handler: Callable) -> Subscription:
        """handler(changes) —— 状态监视发现任务状态变化（后台线程）"""
        def _h(topic="", changes=None, task_id="", **_kw):
            handler(changes=dict(changes or {}))
        return self.on(TOPIC_TASK_CHANGED, _h)

    def on_watch(self, handler: Callable) -> Subscription:
        """handler(msg, level='info', task_id='') —— 监视器/提醒的消息"""
        def _h(topic="", msg="", level="info", task_id="", **_kw):
            handler(msg=msg, level=level, task_id=task_id)
        return self.on(TOPIC_WATCH, _h)

    def on_browser_visible(self, handler: Callable) -> Subscription:
        """handler(visible) —— 浏览器可见性被后台改动"""
        def _h(topic="", visible=False, **_kw):
            handler(visible=bool(visible))
        return self.on(TOPIC_BROWSER, _h)

    def on_notify(self, handler: Callable) -> Subscription:
        """handler(title, msg, task_id='') —— 需要弹给用户的通知"""
        def _h(topic="", title="", msg="", task_id="", **_kw):
            handler(title=title, msg=msg, task_id=task_id)
        return self.on(TOPIC_NOTIFY, _h)

    # =====================================================================
    # A. 生命周期 / 运行时
    # =====================================================================
    def is_busy(self) -> bool:
        """是否有执行中/排队中的任务（前端据此置灰动作按钮）。"""
        try:
            return bool(self._ctrl.is_busy())
        except Exception as e:
            self._report("api.is_busy", e)
            return False

    def job_status(self) -> dict:
        """当前任务进度快照 {busy,name,label,progress,queued,+计时字段}。永不抛。"""
        try:
            return dict(self._ctrl.job_status() or {})
        except Exception as e:
            self._report("api.job_status", e)
            return {"busy": False, "name": None, "label": "", "progress": "",
                    "queued": 0, "started_at": 0.0, "updated_at": 0.0,
                    "elapsed": 0.0, "idle": 0.0, "step": 0}

    def cancel(self) -> int:
        """取消：丢排队任务 + 打断当前任务的可中断等待。返回丢弃的排队数。"""
        try:
            return int(self._ctrl.cancel())
        except Exception as e:
            self._report("api.cancel", e)
            return 0

    def shutdown(self) -> None:
        """停止后台线程/浏览器/库连接。可重复调用。"""
        try:
            self.events.clear()
        except Exception:
            pass
        try:
            self._ctrl.shutdown()
        except Exception as e:
            self._report("api.shutdown", e)

    def browser_visible(self) -> bool:
        """自动化浏览器当前是否可见（单一真相入口；前端别自己算 headless 取反）。"""
        try:
            return bool(self._ctrl.browser_visible())
        except Exception as e:
            self._report("api.browser_visible", e)
            return False

    def set_browser_visible(self, visible: bool, on_done=None) -> None:
        """显示/隐藏自动化浏览器（会自动重启浏览器）。"""
        self._call(self._ctrl.set_browser_visible, bool(visible),
                   on_done=on_done, job="浏览器可见性")

    def ensure_browser(self, headless=None):
        """确保浏览器已启动（一般不必直接调，动作方法内部会调）。"""
        try:
            return self._ctrl.ensure_browser(headless=headless)
        except Exception as e:
            self._report("api.ensure_browser", e)
            return None

    def open_url_in_browser(self, url: str) -> bool:
        """在自动化浏览器里打开 URL（替代前端直捅 Playwright 对象）。"""
        try:
            self._ctrl.ensure_browser()
            page = getattr(getattr(self._ctrl, "browser", None), "page", None)
            if page is None:
                return False
            page.goto(str(url), wait_until="domcontentloaded")
            return True
        except Exception as e:
            self._report("api.open_url_in_browser", e)
            return False

    def start_status_watch(self) -> None:
        """启动状态监视线程（提交后确认 + 临近截止跟随）。幂等。"""
        try:
            self._ctrl.start_status_watch()
        except Exception as e:
            self._report("api.start_status_watch", e)

    def pause_status_watch(self, paused: bool) -> bool:
        """暂停/恢复状态监视（托盘开关用）。

        暂停同样管住「周期自动全量刷新」：poll() 里的总开关会拦住所有已排期条目；
        恢复时按当前间隔重排下一轮（refresh_auto），不会立刻把攒下的轮次一起补跑。
        """
        try:
            w = self._ctrl.watcher
            w.cfg["enabled"] = not bool(paused)
            fn = getattr(w, "refresh_auto", None)
            if callable(fn):
                fn()
            self.events.emit(TOPIC_STATUS,
                             msg="已暂停状态监视" if paused else "已恢复状态监视")
            return True
        except Exception as e:
            self._report("api.pause_status_watch", e)
            return False

    def status_watch_paused(self) -> bool:
        try:
            return not bool(getattr(self._ctrl.watcher, "cfg", {}).get("enabled", True))
        except Exception:
            return False

    def run(self, fn: Callable, on_done=None, name: str = "worker") -> None:
        """把同步工作排进浏览器线程（唯一允许的"执行器"入口）。"""
        self._call(self._ctrl._run, fn, on_done=on_done, job=name,
                   pass_kwargs={"name": name})

    # =====================================================================
    # B. 配置
    # =====================================================================
    @property
    def config(self):
        """AppConfig 视图（Qt-free 领域对象）。主要给设置页读；写请走 set_setting。"""
        return self._ctrl.cfg

    def get_setting(self, *keys: str, default: Any = None) -> Any:
        """get_setting("llm", "model", default="") —— 逐级读配置。"""
        try:
            return self._ctrl.cfg.get(*keys, default=default)
        except Exception as e:
            self._report("api.get_setting", e)
            return default

    def set_setting(self, *keys_and_value: Any) -> None:
        """set_setting("startup", "auto_scan", True) —— 只写内存（落盘再调 save_config）。"""
        try:
            self._ctrl.cfg.set(*keys_and_value)
        except Exception as e:
            self._report("api.set_setting", e)

    def settings_snapshot(self, *, redact: bool = True) -> dict:
        """整份配置快照（默认脱敏），供设置页/诊断包使用。"""
        try:
            raw = dict(self._ctrl.cfg.raw or {})
        except Exception as e:
            self._report("api.settings_snapshot", e)
            return {}
        return _redact(raw) if redact else raw

    def save_config(self) -> bool:
        """落盘并热重载（LLM/拟人化/监视器等按新配置重建）。"""
        try:
            self._ctrl.save_config()
            self.events.emit(TOPIC_STATUS, msg="配置已保存")
            return True
        except Exception as e:
            self._report("api.save_config", e)
            return False

    def reload_config(self) -> bool:
        """只重载不落盘。"""
        try:
            self._ctrl.reload_config()
            return True
        except Exception as e:
            self._report("api.reload_config", e)
            return False

    def apply_settings(self, values: dict, *, save: bool = True) -> bool:
        """批量写配置。values 形如 {("section","key"): value} 或 {"section": {"key": v}}。"""
        try:
            for k, v in (values or {}).items():
                if isinstance(k, (tuple, list)):
                    self._ctrl.cfg.set(*k, v)
                elif isinstance(v, dict):
                    for k2, v2 in v.items():
                        self._ctrl.cfg.set(str(k), str(k2), v2)
                else:
                    self._ctrl.cfg.set(str(k), v)
            if save:
                self._ctrl.save_config()
            return True
        except Exception as e:
            self._report("api.apply_settings", e)
            return False

    def target_accuracy(self, task=None) -> float:
        """当前生效的「整卷目标正确率」（1.0 = 不做任何改错）。

        传 `task` 时按 本作业 → 课程 → 全局 解析；不传时是全局口径（旧行为）。
        """
        if task is not None:
            try:
                return float(self.get_effective("humanize", "target_accuracy",
                                                task=task, default=1.0) or 1.0)
            except Exception:
                pass
        try:
            return float(getattr(getattr(self._ctrl, "hz", None), "target_accuracy", 1.0) or 1.0)
        except Exception:
            return 1.0

    def set_target_accuracy(self, acc: float, task=None) -> bool:
        """设置目标正确率。

        - 传 `task`：**只作用于这条作业**（写 task.extra.overrides）；
        - 不传：写全局配置（旧行为，设置页/全局入口用）。
        """
        if task is not None:
            return self.set_target_accuracy_for(task, acc)
        try:
            acc = max(0.0, min(1.0, float(acc)))
            cfg = self._ctrl.cfg
            cfg.set("humanize", "target_accuracy", round(acc, 4))
            cfg.set("humanize", "choice_wrong_rate", round(1.0 - acc, 4))
            cfg.set("humanize", "choice_accuracy", round(acc, 4))
            cfg.save()
            if getattr(self._ctrl, "hz", None) is not None:
                self._ctrl.hz.cfg = cfg.humanize
            self.events.emit(TOPIC_STATUS, msg="目标正确率已设为 %d%%" % round(acc * 100))
            return True
        except Exception as e:
            self._report("api.set_target_accuracy", e)
            return False

    # =====================================================================
    # C. 任务与登录
    # =====================================================================
    def load_cached_tasks(self) -> list:
        """从本地库读历史任务（不联网）。失败返回 []。"""
        try:
            return list(self._ctrl.load_cached_tasks() or [])
        except Exception as e:
            self._report("api.load_cached_tasks", e)
            return []

    def scan(self, on_done=None) -> None:
        """重新扫描全部课程作业/考试（联网）。"""
        # **不传 status_cb**：扫描自己的 `say()` 已经把同一句话写进 `log`，
        # 再推一份到状态栏就是"同一句话在两个地方"（用户报障：
        # 列头写「识别作业形式 · 1/21 · 已运行 5 秒」，状态栏又写
        # 「正在识别作业形式、抓取作业内容…」）。过程解说只走日志 + 作业进度。
        self._call(self._ctrl.scan, on_done=on_done, job="扫描作业",
                   pass_kwargs={"log": self._log_sink()})

    def login(self, on_done=None) -> None:
        """登录超星（自动填账号；遇验证码需人工在浏览器完成）。"""
        # 登录的 `say()` 只走 status_cb（没有独立的 log 通道），所以这里把它接到
        # **日志**上：过程解说进日志，不占状态栏（状态栏只留一次性操作反馈）。
        self._call(self._ctrl.login, on_done=on_done, job="登录",
                   pass_kwargs={"status_cb": self._log_sink()})

    def check_login(self, on_done=None) -> None:
        """查询登录状态。on_done(ok, state)。"""
        self._call(self._ctrl.check_login, on_done=on_done, job="检查登录")

    def view_task(self, url: str, on_done=None) -> None:
        """在浏览器打开任务的原始页面。"""
        self._call(self._ctrl.view_task, str(url), on_done=on_done, job="查看作业页")

    def open_task_in_browser(self, url: str, on_done=None, keep_visible=None) -> None:
        """打开任务页面并保持浏览器可见（回填后人工确认用）。"""
        self._call(self._ctrl.open_task_in_browser, str(url), on_done=on_done,
                   job="打开作业页", pass_kwargs={"keep_visible": keep_visible})

    def task_progress(self, task_id: str) -> tuple:
        """(已作答题数, 总题数)。失败给 (0, 0)。"""
        try:
            got = self._ctrl.task_progress(str(task_id))
            if isinstance(got, tuple) and len(got) == 2:
                return int(got[0] or 0), int(got[1] or 0)
        except Exception as e:
            self._report("api.task_progress", e)
        return 0, 0

    def set_stage(self, task_id: str, stage: str) -> None:
        """推进任务阶段（scanned→solved→checked→filled→submitted…）。"""
        try:
            self._ctrl.set_stage(str(task_id), str(stage), log=self._log_sink())
        except Exception as e:
            self._report("api.set_stage", e)

    def task_by_id(self, task_id: str):
        """在内存任务表里按 id 找 Task；找不到给 None。"""
        try:
            for t in (self._ctrl.tasks or []):
                if str(getattr(t, "task_id", "")) == str(task_id):
                    return t
        except Exception as e:
            self._report("api.task_by_id", e)
        return None

    def is_task_running(self, task_id: str) -> bool:
        """某个任务此刻是否正在执行（表格里显示"运行中"用）。"""
        try:
            return bool(self._ctrl.is_task_running(str(task_id)))
        except Exception:
            return False

    def cached_task_ids(self) -> list:
        """已缓存任务 id 列表（轻量，给前端做增量刷新）。"""
        return [str(getattr(t, "task_id", "")) for t in self.load_cached_tasks()]

    # =====================================================================
    # D. 作答与核对
    # =====================================================================
    def solve_task(self, task_id: str, on_done=None) -> None:
        """自动作答（调用大模型）。答案落库，随后用 load_answers 取。"""
        self._call(self._ctrl.solve_task, str(task_id), on_done=on_done, job="自动作答",
                   pass_kwargs={"log": self._log_sink()})

    def fetch_questions_for(self, task_id: str, on_done=None) -> None:
        """从答题页抓取题目（含图片题 OCR）。"""
        self._call(self._ctrl.fetch_questions_for, str(task_id),
                   on_done=on_done, job="抓取题目",
                   pass_kwargs={"log": self._log_sink()})

    def load_questions(self, task_id: str) -> list:
        """已抓取的题目列表。"""
        try:
            return list(self._ctrl.load_questions(str(task_id)) or [])
        except Exception as e:
            self._report("api.load_questions", e)
            return []

    def load_answers(self, task_id: str) -> list:
        """已生成的答案列表。"""
        try:
            return list(self._ctrl.load_answers(str(task_id)) or [])
        except Exception as e:
            self._report("api.load_answers", e)
            return []

    def save_answers(self, task_id: str, answers: list) -> bool:
        """把人工核对后的答案写回库。"""
        try:
            self._ctrl.save_answers(str(task_id), list(answers or []))
            return True
        except Exception as e:
            self._report("api.save_answers", e)
            return False

    def classify_task(self, task):
        """按标题/题干判定作业形式，返回 `kernel.models.TaskType`。

        **返回枚举而不是字符串**：界面要拿它做 (类型, 标签, 值) 三件事，
        转成 str 会在界面上炸（"str has no attribute label"）。
        """
        try:
            return self._ctrl.classifier.classify_task(task)
        except Exception as e:
            self._report("api.classify_task", e)
            try:
                from kernel.models import TaskType
                return TaskType.UNKNOWN
            except Exception:
                return None

    def llm_ready(self) -> bool:
        """大模型是否已配置可用（前端决定要不要显示"未配置"提示）。"""
        try:
            return bool(self._ctrl.llm.ready)
        except Exception:
            return False

    # =====================================================================
    # E. 回填与提交
    # =====================================================================
    def fill_task(self, task_id: str, answers: list | None = None, submit: bool = False,
                  on_done=None, confirm_overwrite: bool = False,
                  skip_refill: bool = False) -> None:
        """把答案回填超星答题页（默认只存草稿，submit=True 才提交）。"""
        self._call(self._ctrl.fill_task, str(task_id), on_done=on_done,
                   job="提交" if submit else "回填网页",
                   pass_kwargs={"answers": answers, "submit": bool(submit),
                                "confirm_overwrite": bool(confirm_overwrite),
                                "skip_refill": bool(skip_refill),
                                "log": self._log_sink()})

    def resume_submit(self, task_id: str, on_done=None) -> None:
        """回填后被打断（如需人工过验证码）→ 从这里接着提交。"""
        self._call(self._ctrl.resume_submit, str(task_id), on_done=on_done, job="确认提交",
                   pass_kwargs={"log": self._log_sink()})

    def submit_file(self, task_id: str, file_path: str, on_done=None) -> None:
        """上传文档类作业的成品文件并提交（程序生成的报告走这条）。"""
        self._call(self._ctrl.submit_file, str(task_id), str(file_path),
                   on_done=on_done, job="上传文档",
                   pass_kwargs={"log": self._log_sink()})

    def submit_report_file(self, task_id: str, file_path: str,
                           on_done=None) -> None:
        """把用户**已完成**的报告/文档提交到指定作业。

        `task_id` 必须指向那一份作业（拖入时取拖到/选中的行），文件与目标
        一一绑定，绝不从"最近上传过的文件"里猜。结果 dict 含
        submitted / unconfirmed / need_captcha / msg / screenshot。
        """
        self._call(self._ctrl.submit_report_file, str(task_id), str(file_path),
                   on_done=on_done, job="提交报告",
                   pass_kwargs={"log": self._log_sink(), "source": "user"})

    # =====================================================================
    # F. 报告与文档
    # =====================================================================
    def gen_report(self, task_id: str, requirements: str = "", on_done=None) -> None:
        """生成书面报告（走报告模板 + 材料）。"""
        self._call(self._ctrl.gen_report, str(task_id),
                   on_done=on_done, job="生成报告",
                   pass_kwargs={"requirements": str(requirements or "")})

    def gen_lab_report(self, task_id: str, requirements: str = "", on_done=None) -> None:
        """生成实验报告（含抓包数据/图表）。"""
        self._call(self._ctrl.gen_lab_report, str(task_id),
                   on_done=on_done, job="生成实验报告",
                   pass_kwargs={"requirements": str(requirements or "")})

    def plan_experiment(self, task_id: str, on_done=None) -> None:
        """为任务规划实验步骤（给向导用）。"""
        self._call(self._ctrl.plan_experiment, str(task_id), on_done=on_done, job="规划实验")

    def template_library_dir(self) -> str:
        """报告模板库目录（前端"打开模板目录"用）。"""
        try:
            return str(self._ctrl._template_lib_dir())
        except Exception as e:
            self._report("api.template_library_dir", e)
            return ""

    def template_list(self) -> list:
        """模板库里的 .doc/.docx 文件名（按名排序）。"""
        try:
            lib = str(self._ctrl._template_lib_dir())
            import os as _os
            return sorted(x for x in _os.listdir(lib)
                          if x.lower().endswith((".doc", ".docx"))
                          and _os.path.isfile(_os.path.join(lib, x)))
        except Exception as e:
            self._report("api.template_list", e)
            return []

    def template_rules(self) -> dict:
        """读模板规则（config/templates/rules.yaml）→ {rules: [...], errors: [...]}。"""
        try:
            from plugins.lab_report.rules import load_rules
            lib = str(self._ctrl._template_lib_dir())
            rules, errs = load_rules(lib)
            return {"rules": [r.get("raw") or {k: v for k, v in r.items() if k != "raw"}
                              for r in rules],
                    "errors": errs, "dir": lib}
        except Exception as e:
            self._report("api.template_rules", e)
            return {"rules": [], "errors": [str(e)[:80]], "dir": ""}

    def save_template_rules(self, rules: list) -> tuple:
        """写回模板规则文件。→ (ok, msg)

        规则文件是用户资产（哪门课用哪份模板），写入前先原子替换，
        不合法条目由 rules.load_rules 在读取端跳过并报错，不会让界面崩。
        """
        try:
            import os as _os
            import yaml
            lib = str(self._ctrl._template_lib_dir())
            _os.makedirs(lib, exist_ok=True)
            path = _os.path.join(lib, "rules.yaml")
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                yaml.safe_dump({"rules": list(rules or [])}, f,
                               allow_unicode=True, sort_keys=False)
            _os.replace(tmp, path)
            return True, "模板规则已保存（共 %d 条）" % len(rules or [])
        except Exception as e:
            self._report("api.save_template_rules", e)
            return False, "保存失败：%s" % str(e)[:80]

    # =====================================================================
    # G. 材料
    # =====================================================================
    def fetch_materials(self, task, on_done=None) -> None:
        """解析任务的在线附件/材料（同步工作 → 自动排进浏览器线程）。"""
        sink = self._log_sink()
        self.run(lambda: self._ctrl.fetch_materials(task, log=sink),
                 on_done=on_done, name="解析材料")

    def list_materials(self, task) -> list:
        """已关联到该任务的材料清单。"""
        try:
            return list(self._ctrl.list_materials(task) or [])
        except Exception as e:
            self._report("api.list_materials", e)
            return []

    def attach_local_materials(self, task_id: str, paths: list, on_done=None) -> None:
        """把本地文件关联为任务材料。"""
        self._call(self._ctrl.attach_local_materials, str(task_id),
                   on_done=on_done, job="关联本地材料",
                   pass_kwargs={"paths": list(paths or [])})

    def remove_materials(self, task_id: str, names: list, on_done=None) -> None:
        """解除任务与材料的关联。"""
        self._call(self._ctrl.remove_materials, str(task_id), on_done=on_done,
                   job="解除材料关联", pass_kwargs={"names": list(names or [])})

    def course_materials(self, task_id: str, on_done=None) -> None:
        """列出该课程资料区的可关联文件。"""
        self._call(self._ctrl.course_materials, str(task_id), on_done=on_done, job="列课程资料")

    def bind_course_files(self, task_id: str, names: list, to_library: bool = False,
                          shared: bool = False, keep_files: bool = True, on_done=None,
                          hrefs: dict | None = None, download_only: bool = False) -> None:
        """把课程资料文件绑定为任务材料（可选同时入库 / 只下载到文件夹）。

        hrefs：清单阶段拿到的 {文件名: 链接或行信息}，供直连下载用。
        download_only=True：只下载到 data/course_files，不解析、不关联（把文件
        交给 DSH 写报告时必须用这档——不需要提取文字）。"""
        self._call(self._ctrl.bind_course_files, str(task_id), on_done=on_done,
                   job="绑定课程资料",
                   pass_kwargs={"names": list(names or []), "to_library": bool(to_library),
                                "shared": bool(shared), "keep_files": bool(keep_files),
                                "hrefs": dict(hrefs or {}),
                                "download_only": bool(download_only)})

    def shot_result_page(self, task_id: str, url: str = "", on_done=None) -> None:
        """给任务结果页截屏并入库（报告配图用）。"""
        self._call(self._ctrl.shot_result_page, str(task_id), on_done=on_done,
                   job="结果页截图", pass_kwargs={"url": str(url or "")})

    # ---- 材料库（跨任务共享的"那一份"）----
    def matlib_files(self) -> list:
        """材料库全部文件。"""
        try:
            return list(self._ctrl.matlib_files() or [])
        except Exception as e:
            self._report("api.matlib_files", e)
            return []

    def matlib_shared(self) -> list:
        """材料库里标记为"共享"的文件（所有课程都用）。"""
        try:
            return list(self._ctrl.matlib_shared() or [])
        except Exception as e:
            self._report("api.matlib_shared", e)
            return []

    def matlib_course_files(self, course_id: str = "") -> list:
        """某门课的课程材料（这门课每次作业都自动带上）。"""
        if not course_id:
            return []
        try:
            return list(self._ctrl.matlib_course_files(course_id) or [])
        except Exception as e:
            self._report("api.matlib_course_files", e)
            return []

    def matlib_course_ids(self) -> list:
        """存了课程材料的课程 id。"""
        try:
            return list(self._ctrl.matlib_course_ids() or [])
        except Exception as e:
            self._report("api.matlib_course_ids", e)
            return []

    def matlib_shared_for(self, task) -> list:
        """某任务实际会带的公共材料 = 课程材料 + 通用材料。"""
        try:
            return list(self._ctrl.matlib_shared_for(task) or [])
        except Exception as e:
            self._report("api.matlib_shared_for", e)
            return []

    def matlib_add(self, paths, shared: bool = False, course_id: str = "") -> dict:
        """加文件进材料库（给了 course_id 就归这门课）。"""
        try:
            return dict(self._ctrl.matlib_add(paths, shared=bool(shared),
                                              course_id=str(course_id or "")) or {})
        except Exception as e:
            self._report("api.matlib_add", e)
            return {}

    def matlib_remove(self, names) -> dict:
        """从材料库删文件（三档归属都会被清）。"""
        try:
            return dict(self._ctrl.matlib_remove(names) or {})
        except Exception as e:
            self._report("api.matlib_remove", e)
            return {}

    def matlib_set_shared(self, names, shared: bool = True, course_id: str = "") -> dict:
        """切换材料归属：给了 course_id → 课程材料；否则 shared=True 通用、False 实验。"""
        try:
            return dict(self._ctrl.matlib_set_shared(names, shared=bool(shared),
                                                     course_id=str(course_id or "")) or {})
        except Exception as e:
            self._report("api.matlib_set_shared", e)
            return {}

    def matlib_best_match(self, task) -> str:
        """给任务挑一份最合适的库内材料（找不到给空串）。"""
        try:
            return str(self._ctrl.matlib_best_match(task) or "")
        except Exception as e:
            self._report("api.matlib_best_match", e)
            return ""

    def matlib_bind_all(self, on_done=None) -> None:
        """把所有任务自动绑上最合适的库内材料。"""
        self._call(self._ctrl.matlib_bind_all, on_done=on_done, job="批量绑定材料")

    # =====================================================================
    # H. 分类与一键完成
    # =====================================================================
    def inspect_task_type(self, task_id: str, on_done=None) -> None:
        """打开作业页用大模型重新识别作业形式。"""
        self._call(self._ctrl.inspect_task_type, str(task_id), on_done=on_done, job="识别类型")

    def auto_classify_tasks(self, task_ids=None, only_unknown: bool = True,
                            with_content: bool = False, on_done=None) -> None:
        """批量识别作业形式（默认只处理未识别的）；with_content 时顺手抓第一次的作业内容。"""
        self._call(self._ctrl.auto_classify_tasks, on_done=on_done, job="批量识别类型",
                   pass_kwargs={"task_ids": task_ids, "only_unknown": bool(only_unknown),
                                "with_content": bool(with_content),
                                "log": self._log_sink()})

    def one_click_task(self, task_id: str, *, stop_before_submit: bool = False,
                       auto_submit: bool = True, on_done=None) -> None:
        """一键完成：作答 → 核对 → 回填 →（可选）提交。"""
        self._call(self._ctrl.one_click_task, str(task_id), on_done=on_done,
                   job="一键完成",
                   pass_kwargs={"stop_before_submit": bool(stop_before_submit),
                                "auto_submit": bool(auto_submit),
                                "log": self._log_sink()})

    # =====================================================================
    # I. 实验与服务器
    # =====================================================================
    def experiment_catalog(self) -> list:
        """内置实验目录。"""
        try:
            return list(self._ctrl.experiment_catalog() or [])
        except Exception as e:
            self._report("api.experiment_catalog", e)
            return []

    def experiment_problems(self) -> list:
        """实验题目/故障清单。"""
        try:
            return list(self._ctrl.experiment_problems() or [])
        except Exception as e:
            self._report("api.experiment_problems", e)
            return []

    def match_experiment_for(self, task_id: str, min_score: int = 0) -> tuple:
        """给任务匹配内置实验，返回 (spec, score, reason)。"""
        try:
            got = self._ctrl.match_experiment_for(str(task_id), min_score=int(min_score))
            if isinstance(got, tuple) and len(got) == 3:
                return got
        except Exception as e:
            self._report("api.match_experiment_for", e)
        return None, 0, ""

    def run_experiment(self, task_id: str, experiment_id: str = "", *,
                       targets: dict | None = None, on_done=None) -> None:
        """跑一个实验（本机 Wireshark / 服务器 tcpdump，按实验定义）。"""
        self._call(self._ctrl.run_experiment, str(task_id), on_done=on_done,
                   job="运行实验",
                   pass_kwargs={"experiment_id": str(experiment_id or ""), "targets": targets,
                                "log": self._log_sink()})

    def run_auto_experiment(self, task_id: str, *, targets: dict | None = None,
                            on_done=None) -> None:
        """**AI 规划并执行**实验（没有可用实验定义时的兜底路径）。"""
        self._call(self._ctrl.run_auto_experiment, str(task_id),
                   on_done=on_done, job="AI 规划实验",
                   pass_kwargs={"targets": targets, "log": self._log_sink()})

    def run_local_experiment(self, task_id: str, on_done=None) -> None:
        """本机实验（Wireshark）。"""
        self._call(self._ctrl.run_local_experiment, str(task_id),
                   on_done=on_done, job="本机实验",
                   pass_kwargs={"log": self._log_sink()})

    def run_lab_on_server(self, task_id: str, cmd: str = "", on_done=None) -> None:
        """在 SSH 服务器上跑实验命令（tcpdump 等）。"""
        self._call(self._ctrl.run_lab_on_server, str(task_id), on_done=on_done,
                   job="服务器实验", pass_kwargs={"cmd": str(cmd or ""),
                                                 "log": self._log_sink()})

    def ssh_test(self, on_done=None) -> None:
        """测试 SSH 连通性。"""
        self._call(self._ctrl.ssh_test, on_done=on_done, job="测试服务器")

    # =====================================================================
    # J. 监控与通知
    # =====================================================================
    def test_notify(self) -> bool:
        """发一条测试通知（Windows 通知 / 托盘气泡）。"""
        try:
            return bool(self._ctrl.reminder.test_notify())
        except Exception as e:
            self._report("api.test_notify", e)
            return False

    def notify(self, title: str, msg: str, task_id: str = "") -> int:
        """前端要弹通知时统一走事件流（托盘/横幅都订阅这里）。"""
        return self.events.emit(TOPIC_NOTIFY, title=str(title), msg=str(msg),
                                task_id=str(task_id or ""))

    def emit_log(self, msg: str, level: str = "info", task_id: str = "") -> int:
        """把前端产生的一条日志送进同一条管线（写盘 + 前端展示口径一致）。"""
        return self.events.emit(TOPIC_LOG, msg=str(msg), level=str(level),
                                task_id=str(task_id or ""))

    def write_log(self, msg: str, level: str = "info") -> bool:
        """把一条日志**直接写进后端日志文件**（data/logs/app.log）。

        界面自己的日志只活在内存里，跑完就没了；需要事后查证的诊断信息
        （例如界面上的异常）走这里落盘。
        """
        try:
            self._ctrl.app.log.append(str(msg), str(level))
            return True
        except Exception:
            try:
                self._ctrl._event_log.append(str(msg), str(level))
                return True
            except Exception as e:
                self._report("api.write_log", e)
                return False

    def publish_tasks(self, tasks: list, new_tasks: list | None = None,
                      source: str = "manual") -> int:
        """后端推送任务列表快照给前端。

        source="auto_scan" 是周期自动刷新；new_tasks 只带本轮新增的任务，
        前端用它在列表里定位/提示"老师新布置了哪些"。
        """
        return self.events.emit(TOPIC_TASKS, tasks=list(tasks or []),
                                new_tasks=list(new_tasks or []), source=str(source))

    # ---- 个人信息 / 课表（领域对象由后端创建，前端只编辑字段）----
    def profile(self):
        """个人信息 + 课表（已 load）。前端编辑后交回 `save_profile` 落盘。"""
        try:
            from plugins.profile.service import Profile
            p = Profile()
            try:
                p.load()
            except Exception:
                pass
            return p
        except Exception as e:
            self._report("api.profile", e)
            return None

    def new_course(self, **fields):
        """建一条课程记录（后端持有领域模型，前端不 import plugins）。"""
        try:
            from plugins.profile.service import Course
            keys = Course.__dataclass_fields__
            return Course(**{k: v for k, v in fields.items() if k in keys})
        except Exception as e:
            self._report("api.new_course", e)
            return None

    def save_profile(self, profile) -> bool:
        """把前端编辑好的个人信息/课表落盘。"""
        try:
            return bool(profile.save())
        except Exception as e:
            self._report("api.save_profile", e)
            return False

    def parse_schedule_text(self, text: str) -> tuple:
        """粘贴的课表文本 → (courses, errs)。"""
        try:
            from plugins.profile.service import Profile
            return Profile.parse_schedule_text(str(text or ""))
        except Exception as e:
            self._report("api.parse_schedule_text", e)
            return [], [str(e)]

    def import_schedule_file(self, path: str) -> tuple:
        """课表文件（csv/xlsx/docx/图片）→ (courses, errs)。"""
        try:
            p = self.profile()
            if p is None:
                return [], ["个人信息模块不可用"]
            return p.import_schedule_file(str(path))
        except Exception as e:
            self._report("api.import_schedule_file", e)
            return [], [str(e)]

    # ---- 开机自启 ----
    def autostart_enabled(self) -> bool:
        try:
            from plugins.autostart.service import status
            return bool(status())
        except Exception:
            return False

    def set_autostart(self, on: bool) -> bool:
        """注册/注销开机自启（HKCU Run 键）。"""
        try:
            from plugins.autostart import service as au
            if on:
                au.enable()
            else:
                au.disable()
            return True
        except Exception as e:
            self._report("api.set_autostart", e)
            return False

    # ---- 连接测试（同步；前端自己放到工作线程里跑，别卡界面）----
    def test_llm(self, ns) -> tuple:
        """测试大模型连通性。ns 含 base_url/api_key/model/temperature/timeout。返回 (ok, msg)。

        `ns` 通常来自设置页表单（只有主模型那几栏），所以这里测的就是"你填的这一套"。
        若配置里带了备用链且**主模型失败、备用答上了**，把这件事说出来——
        否则用户会以为"我填的这个地址是通的"。
        """
        try:
            from plugins.llm.service import LLMClient
            res = LLMClient(ns).test_connection()
            if res.ok:
                head = "连接成功，模型 %s" % (getattr(res, "provider", "")
                                            or getattr(ns, "model", "?") or "?")
                if getattr(res, "note", ""):
                    head = res.note
                return True, "%s：%s" % (head, str(res.raw or res.data or "")[:60])
            return False, str(res.error)[:160]
        except Exception as e:
            self._report("api.test_llm", e)
            return False, str(e)[:160]

    def test_ssh(self, cfg: dict) -> tuple:
        """测试服务器 SSH 连通性。返回 (ok, msg)。"""
        try:
            from plugins.ssh.service import SSHClient
            return SSHClient.from_config(dict(cfg or {})).test()
        except Exception as e:
            self._report("api.test_ssh", e)
            return False, str(e)[:160]

    # ---- 存储管理 ----
    def storage_usage(self) -> list:
        """各存储区占用明细（含 key/label/size）。"""
        try:
            from plugins.storage import service as storage
            return list(storage.usage() or [])
        except Exception as e:
            self._report("api.storage_usage", e)
            return []

    def storage_clean(self, key: str, keep_latest: int = 0) -> dict:
        """清理某个存储区（保留最近 keep_latest 份）。"""
        try:
            from plugins.storage import service as storage
            return dict(storage.clean(str(key), keep_latest=int(keep_latest)) or {})
        except Exception as e:
            self._report("api.storage_clean", e)
            return {}

    def storage_clean_process_files(self) -> dict:
        """清理中间产物（截图/临时文件等）。"""
        try:
            from plugins.storage import service as storage
            return dict(storage.clean_process_files() or {})
        except Exception as e:
            self._report("api.storage_clean_process_files", e)
            return {}

    def storage_repair_paths(self) -> int:
        """修复库里指向已不存在文件的记录。"""
        try:
            from plugins.storage import service as storage
            return int(storage.repair_paths())
        except Exception as e:
            self._report("api.storage_repair_paths", e)
            return 0

    def storage_fmt_size(self, n) -> str:
        """字节数 → 人类可读（"1.2 MB"）。"""
        try:
            from plugins.storage import service as storage
            return str(storage.fmt_size(n))
        except Exception:
            return str(n)

    def run_on_server(self, cmd: str, on_done=None) -> None:
        """在服务器执行任意命令（实验辅助）。"""
        self._call(self._ctrl.run_on_server, str(cmd or ""), on_done=on_done,
                   job="服务器命令", pass_kwargs={"log": self._log_sink()})

    def ensure_ssh(self) -> bool:
        """确保 SSH 配置就绪。"""
        try:
            self._ctrl.ensure_ssh()
            return True
        except Exception as e:
            self._report("api.ensure_ssh", e)
            return False

    def find_wireshark(self) -> tuple:
        """定位本机 Wireshark/tshark。返回 (wireshark_exe, tshark_exe)，找不到给空串。"""
        try:
            from plugins.local_exp.service import find_wireshark
            ws, ts = find_wireshark()
            return str(ws or ""), str(ts or "")
        except Exception as e:
            self._report("api.find_wireshark", e)
            return "", ""

    def match_experiment(self, *args, **kwargs):
        """给任务匹配内置实验定义（找不到给 None）。"""
        try:
            from plugins.experiment import service as lab_experiments
            return lab_experiments.match_experiment(*args, **kwargs)
        except Exception as e:
            self._report("api.match_experiment", e)
            return None

    # ---- 诊断与校准（前端不再直接 import plugins.diagnostics / plugins.reliability ----
    def export_diagnostics(self) -> tuple:
        """生成诊断包（日志 + 脱敏配置 + 任务快照）。返回 (ok, path, err)。"""
        try:
            from plugins.diagnostics.service import build_diag_bundle
            ok, path, err = build_diag_bundle(db=getattr(self._ctrl, "db", None))
            return bool(ok), str(path or ""), str(err or "")
        except Exception as e:
            self._report("api.export_diagnostics", e)
            return False, "", str(e)

    def calibration_report(self, task_id: str = "") -> tuple:
        """答案校准报告（AI 答案 vs 你核对后的最终答案）。返回 (text, report)。

        拿不到数据库时返回 (None, None)，前端据此提示而不是崩。
        """
        try:
            db = getattr(self._ctrl, "db", None)
            if db is None:
                return None, None
            from plugins.reliability.service import build_calibration_report
            text, rep = build_calibration_report(db, str(task_id or ""))
            return text, rep
        except Exception as e:
            self._report("api.calibration_report", e)
            return None, None

    def db_path(self) -> str:
        """本地数据库文件路径（诊断/提示用；不暴露连接对象）。"""
        try:
            return str(getattr(self._ctrl.db, "path", "") or "")
        except Exception:
            return ""

    # =====================================================================
    # K. 数据杂项（原先前端直接捅 db 的三处）
    # =====================================================================
    def set_task_extra(self, task_id: str, extra: dict,
                       task_type: str | None = None) -> bool:
        """只更新任务的 extra 字段（保证不覆盖其它列）。

        `task_type` 给了就**顺带把那一列也写上**：手动改形式时 `extra` 和列
        必须一起变，否则下次扫描按列回填会把类型打回旧值（列与 extra 分叉）。
        仍然只动这两列，不碰 status/stage/deadline。
        """
        try:
            cols = ["extra"]
            row = {"task_id": str(task_id), "extra": dict(extra or {})}
            if task_type is not None:
                cols.append("task_type")
                row["task_type"] = str(task_type)
            self._ctrl.db.upsert_task(row, only=tuple(cols))
            return True
        except Exception as e:
            self._report("api.set_task_extra", e)
            return False

    def kv_get(self, key: str, default: Any = None) -> Any:
        """读键值（UI 偏好等）。"""
        try:
            return self._ctrl.db.kv_get(str(key), default)
        except Exception as e:
            self._report("api.kv_get", e)
            return default

    def kv_set(self, key: str, value: Any) -> bool:
        """写键值。"""
        try:
            self._ctrl.db.kv_set(str(key), value)
            return True
        except Exception as e:
            self._report("api.kv_set", e)
            return False

    # =====================================================================
    # K2. 设置作用域（全局 → 课程 → 单任务）
    # =====================================================================
    @property
    def scopes(self):
        """作用域服务（宿主装了用宿主的；控制器兜底自建）。没有则返回 None。"""
        try:
            return self._ctrl.scopes
        except Exception as e:
            self._report("api.scopes", e)
            return None

    def _as_task(self, task):
        """把 Task / task_id / None 统一成 Task 对象（查不到返回 None）。"""
        if task is None or not isinstance(task, str):
            return task
        try:
            return self._ctrl._find_task(task)
        except Exception:
            return None

    @staticmethod
    def _split_kv(keys_and_value) -> tuple:
        """把两种调用风格统一成 (key_tuple, value)：

            set_xxx(("humanize", "target_accuracy"), 0.8)   # 键元组
            set_xxx("humanize", "target_accuracy", 0.8)     # 逐级
        """
        *keys, value = keys_and_value
        if len(keys) == 1 and isinstance(keys[0], (list, tuple)):
            return tuple(keys[0]), value
        return tuple(keys), value

    @staticmethod
    def _flat_keys(keys) -> tuple:
        """清除键：同理接受 ("a","b") 或 "a.b" / ("a.b",)。"""
        if len(keys) == 1 and isinstance(keys[0], (list, tuple)):
            return tuple(keys[0])
        return tuple(keys)

    def scope_specs(self) -> list:
        """可覆盖设置项清单（设置页/课程设置页按 group 渲染）。"""
        svc = self.scopes
        if svc is None:
            return []
        out = []
        try:
            for s in svc.specs():
                out.append({"key": s.dotted, "label": s.display(),
                            "group": s.group or "其它",
                            "kind": getattr(s.kind, "__name__", "str"),
                            "scopes": list(s.scopes), "secret": bool(s.secret),
                            "hint": s.hint, "default": s.default})
        except Exception as e:
            self._report("api.scope_specs", e)
        return out

    def get_effective(self, *keys: str, task=None, default: Any = None) -> Any:
        """取生效值：本作业 > 课程 > 全局 > 内置默认。"""
        svc = self.scopes
        t = self._as_task(task)
        if svc is None:
            return self.get_setting(*keys, default=default)
        try:
            return svc.value(keys, task=t, default=default)
        except Exception as e:
            self._report("api.get_effective", e)
            return default

    def effective_source(self, *keys: str, task=None) -> str:
        """生效值来自哪一级（界面显示「跟随全局」/「课程：X」/「本作业」）。"""
        svc = self.scopes
        if svc is None:
            return "全局配置"
        try:
            return svc.effective(keys, task=self._as_task(task)).source
        except Exception as e:
            self._report("api.effective_source", e)
            return ""

    def effective_map(self, task=None) -> dict:
        """所有已登记设置项对某条作业的生效值 + 来源。→ {dotted: {...}}"""
        svc = self.scopes
        if svc is None:
            return {}
        out = {}
        try:
            t = self._as_task(task)
            for s in svc.specs():
                r = svc.effective(s.key, task=t)
                out[s.dotted] = {"value": r.value, "scope": r.scope,
                                 "source": r.source, "secret": bool(s.secret),
                                 "label": s.display(), "group": s.group or "其它"}
        except Exception as e:
            self._report("api.effective_map", e)
        return out

    def course_effective_map(self, course_id: str) -> dict:
        """某门课每项设置的生效值 + 来源（课程设置页用）。→ {dotted: {...}}"""
        svc = self.scopes
        if svc is None:
            return {}
        out = {}
        try:
            for s in svc.specs():
                if not s.allows("course"):
                    continue
                r = svc.effective(s.key, course_id=course_id)
                out[s.dotted] = {"value": r.value, "scope": r.scope,
                                 "source": r.source, "secret": bool(s.secret),
                                 "label": s.display(), "group": s.group or "其它",
                                 "kind": getattr(s.kind, "__name__", "str"),
                                 "hint": s.hint}
        except Exception as e:
            self._report("api.course_effective_map", e)
        return out

    def task_overrides(self, task=None) -> dict:
        """本作业层已覆盖的键。"""
        svc = self.scopes
        if svc is None:
            return {}
        try:
            return svc.task_overrides(self._as_task(task))
        except Exception as e:
            self._report("api.task_overrides", e)
            return {}

    def set_task_setting(self, task, *keys_and_value: Any) -> tuple:
        """把某设置写进**本作业**（只影响这条作业）。

        → (ok, msg)。写内存后立刻持久化 `task.extra`；持久化失败会如实返回 False，
        避免"界面显示改好了、重启就没了"。
        """
        svc = self.scopes
        t = self._as_task(task)
        if svc is None or t is None:
            return False, "作用域服务不可用或没有选中作业"
        key, value = self._split_kv(keys_and_value)
        try:
            ok, msg = svc.set_task_value(t, key, value)
        except Exception as e:
            self._report("api.set_task_setting", e)
            return False, "保存失败：%s" % str(e)[:80]
        if not ok:
            return False, msg
        if not self._persist_task_extra(t):
            return False, "已改（本次会话生效），但写入数据库失败"
        self.events.emit(TOPIC_TASK_CHANGED, task_id=str(getattr(t, "task_id", "")))
        return True, msg

    def clear_task_setting(self, task, *keys: str) -> tuple:
        """本作业层恢复继承（课程 → 全局）。"""
        svc = self.scopes
        t = self._as_task(task)
        if svc is None or t is None:
            return False, "作用域服务不可用或没有选中作业"
        try:
            ok, msg = svc.clear_task_value(t, self._flat_keys(keys))
        except Exception as e:
            self._report("api.clear_task_setting", e)
            return False, "清除失败：%s" % str(e)[:80]
        if ok:
            self._persist_task_extra(t)
        return ok, msg

    def clear_task_overrides(self, task) -> bool:
        """清掉本作业的全部覆盖（整条恢复继承）。"""
        svc = self.scopes
        t = self._as_task(task)
        if svc is None or t is None:
            return False
        try:
            svc.clear_task(t)
            return self._persist_task_extra(t)
        except Exception as e:
            self._report("api.clear_task_overrides", e)
            return False

    def course_overrides(self, course_id: str) -> dict:
        svc = self.scopes
        if svc is None:
            return {}
        try:
            return svc.course_overrides(course_id)
        except Exception as e:
            self._report("api.course_overrides", e)
            return {}

    def set_course_setting(self, course_id: str, *keys_and_value: Any) -> tuple:
        """把某设置写进**课程**层（这门课的所有作业生效）。→ (ok, msg)"""
        svc = self.scopes
        if svc is None:
            return False, "作用域服务不可用"
        key, value = self._split_kv(keys_and_value)
        try:
            return svc.set_course_value(course_id, key, value)
        except Exception as e:
            self._report("api.set_course_setting", e)
            return False, "保存失败：%s" % str(e)[:80]

    def clear_course_setting(self, course_id: str, *keys: str) -> tuple:
        """课程层恢复继承全局。"""
        svc = self.scopes
        if svc is None:
            return False, "作用域服务不可用"
        try:
            return svc.clear_course_value(course_id, self._flat_keys(keys))
        except Exception as e:
            self._report("api.clear_course_setting", e)
            return False, "清除失败：%s" % str(e)[:80]

    def clear_course_overrides(self, course_id: str) -> bool:
        svc = self.scopes
        if svc is None:
            return False
        try:
            return svc.clear_course(course_id)
        except Exception as e:
            self._report("api.clear_course_overrides", e)
            return False

    def list_courses(self) -> list:
        """课程清单（课程设置页左栏）：[{course_id, name, teacher, class_id}]。"""
        svc = self.scopes
        if svc is None:
            return []
        try:
            return svc.course_list()
        except Exception as e:
            self._report("api.list_courses", e)
            return []

    def target_accuracy_for(self, task=None) -> float:
        """某条作业**当前生效**的整卷目标正确率。"""
        try:
            return float(self.get_effective("humanize", "target_accuracy",
                                            task=task, default=1.0) or 1.0)
        except Exception:
            return 1.0

    def set_target_accuracy_for(self, task, acc: float) -> bool:
        """只改这条作业的目标正确率（不动全局、不动其它课）。"""
        try:
            acc = max(0.0, min(1.0, float(acc)))
        except Exception:
            return False
        ok, msg = self.set_task_setting(task, ("humanize", "target_accuracy"), acc)
        if ok:
            self.events.emit(TOPIC_STATUS, msg="本作业目标正确率已设为 %d%%"
                             % round(acc * 100))
        else:
            self.events.emit(TOPIC_STATUS, msg="目标正确率设置失败：%s" % msg)
        return ok

    def _persist_task_extra(self, task) -> bool:
        try:
            self._ctrl.db.upsert_task(
                {"task_id": str(getattr(task, "task_id", "")),
                 "extra": dict(getattr(task, "extra", None) or {})}, only=("extra",))
            return True
        except Exception as e:
            self._report("api._persist_task_extra", e)
            return False

    # =====================================================================
    # L. 能力自述（前端据此渲染"哪些入口当前可用"）
    # =====================================================================
    def describe(self) -> dict:
        """后端能力与健康状态一览。"""
        return {
            "busy": self.is_busy(),
            "llm_ready": self.llm_ready(),
            "browser_visible": self.browser_visible(),
            "status_watch_paused": self.status_watch_paused(),
            "target_accuracy": self.target_accuracy(),
            "cached_tasks": len(self.cached_task_ids()),
            "experiments": len(self.experiment_catalog()),
            "services": self.service_names(),
            "topics": list(ALL_TOPICS),
        }

    def service_names(self) -> list:
        """已注册的后端服务名（诊断/自检用）。"""
        try:
            return list(self._ctrl.app.registry.service_names())
        except Exception:
            return []

    # ---- 插件扩展点（前端据此动态生成菜单/设置页，而不是硬编码） ----
    def _registry(self):
        try:
            return self._ctrl.app.registry
        except Exception:
            return None

    def plugin_commands(self, groups=("menu", "tools")) -> list:
        """插件注册的界面动作（Command：id/label/group/order/tooltip/handler）。"""
        reg = self._registry()
        if reg is None:
            return []
        try:
            cmds = list(reg.commands())
        except Exception as e:
            self._report("api.plugin_commands", e)
            return []
        if groups:
            cmds = [c for c in cmds if getattr(c, "group", "") in groups]
        return sorted(cmds, key=lambda c: (getattr(c, "group", ""),
                                           getattr(c, "order", 50),
                                           getattr(c, "label", "")))

    def plugin_settings_pages(self) -> list:
        """插件注册的设置页（SettingsPage：id/title/group/order/factory）。"""
        reg = self._registry()
        if reg is None:
            return []
        try:
            return sorted(reg.settings_pages(),
                          key=lambda p: (getattr(p, "group", ""),
                                         getattr(p, "order", 50),
                                         getattr(p, "title", "")))
        except Exception as e:
            self._report("api.plugin_settings_pages", e)
            return []

    def plugin_tray_actions(self) -> list:
        """插件注册的托盘菜单项（TrayAction：id/label/order/handler）。"""
        reg = self._registry()
        if reg is None:
            return []
        try:
            return sorted(reg.tray_actions(),
                          key=lambda a: (getattr(a, "order", 50), getattr(a, "id", "")))
        except Exception as e:
            self._report("api.plugin_tray_actions", e)
            return []

    def plugin_backend(self):
        """注入给插件设置页 factory 的对象（就是本门面：插件也只该认门面）。"""
        return self

    def plugin_status(self) -> dict:
        """插件装载状态（loaded/disabled/failed）。"""
        try:
            return dict(self._ctrl.app.status())
        except Exception as e:
            self._report("api.plugin_status", e)
            return {"loaded": [], "disabled": [], "failed": {}}

    # ------------------------------------------------------------------
    # 插件管理（界面「插件管理…」用）：名录 / 启停 / 配置段读写
    # ------------------------------------------------------------------
    def plugin_catalog(self) -> list:
        """全部插件的完整名录（含未装载的），按 id 排序。

        每条：
            id / name / version / description
            requires / provides
            status       : "loaded" | "disabled" | "failed"
            error        : 装载失败原因（status=failed 时）
            config_section / config_defaults
            config       : 该段的当前值（默认值与用户覆盖合并后的结果）
            state        : {"loaded": bool, "disabled": bool, "failed": str}
            contributes  : {"services": [...], "commands": n, "settings_pages": n,
                            "workers": n, "tray_actions": n, "task_handlers": n}

        为什么要"含未装载的"：被停用/装载失败的插件在 `app.plugins` 里根本不存在，
        只看已装载的就无法把它们列出来、也就无法重新启用。
        """
        try:
            host = self._ctrl.app
        except Exception as e:
            self._report("api.plugin_catalog", e)
            return []
        try:
            contrib = {}
            try:
                contrib = host.registry.contributions()
            except Exception:
                contrib = {}
            loaded = {p.id: p for p in (host.plugins or [])}
            failed = dict(getattr(host, "failed", {}) or {})
            disabled = set(getattr(host, "disabled", set()) or set())
            out = []
            for dirname, cls in host.discover():
                pid = str(getattr(cls, "id", "") or dirname)
                inst = loaded.get(pid)
                if inst is not None:
                    status = "loaded"
                elif pid in failed:
                    status = "failed"
                elif pid in disabled:
                    status = "disabled"
                else:
                    status = "unknown"
                section = str(getattr(cls, "config_section", "") or "")
                defaults = dict(getattr(cls, "config_defaults", {}) or {})
                values = {}
                if section:
                    try:
                        values = dict(self.get_setting(section, default={}) or {})
                    except Exception:
                        values = {}
                out.append({
                    "id": pid,
                    "name": str(getattr(cls, "name", "") or pid),
                    "version": str(getattr(cls, "version", "") or ""),
                    "description": str(getattr(cls, "description", "") or ""),
                    "requires": list(getattr(cls, "requires", ()) or ()),
                    "provides": list(getattr(cls, "provides", ()) or ()),
                    "status": status,
                    "error": str(failed.get(pid, "")),
                    "config_section": section,
                    "config_defaults": defaults,
                    "config": values,
                    "state": {"loaded": inst is not None,
                              "disabled": pid in disabled,
                              "failed": str(failed.get(pid, ""))},
                    "contributes": contrib.get(pid, {
                        "services": [], "commands": 0, "settings_pages": 0,
                        "workers": 0, "tray_actions": 0, "task_handlers": 0}),
                })
            out.sort(key=lambda d: d["id"])
            return out
        except Exception as e:
            self._report("api.plugin_catalog", e)
            return []

    def set_plugin_enabled(self, plugin_id: str, enabled: bool) -> bool:
        """启用/停用插件（写 config.plugins.disabled）。**重启后生效**。

        为什么是重启生效：插件在启动时完成发现/setup/start，运行期拆装会牵扯
        worker 与已注册服务，风险远大于收益。所以这里只落配置 + 如实说明。
        """
        try:
            pid = str(plugin_id or "")
            cur = list(self.get_setting("plugins", "disabled", default=[]) or [])
            if enabled:
                cur = [x for x in cur if str(x) != pid]
            elif pid not in [str(x) for x in cur]:
                cur.append(pid)
            self.set_setting("plugins", "disabled", cur)
            self.save_config()
            return True
        except Exception as e:
            self._report("api.set_plugin_enabled", e)
            return False

    def set_plugin_config(self, section: str, values: dict) -> bool:
        """把某个插件的配置段整体写回并保存（值类型已在界面侧按默认值归一）。"""
        try:
            sec = str(section or "")
            if not sec:
                return False
            cur = dict(self.get_setting(sec, default={}) or {})
            for k, v in dict(values or {}).items():
                cur[str(k)] = v
            self.set_setting(sec, cur)
            self.save_config()
            return True
        except Exception as e:
            self._report("api.set_plugin_config", e)
            return False

    # =====================================================================
    # 内部工具
    # =====================================================================
    def _log_sink(self) -> Callable:
        """默认日志接收器：转成 TOPIC_LOG 事件（前端订阅一次即全量接管）。"""
        def _sink(msg, level: str = "info", task_id: str = ""):
            self.events.emit(TOPIC_LOG, msg=str(msg), level=str(level),
                             task_id=str(task_id or ""))
        return _sink

    def _status_sink(self) -> Callable:
        """状态接收器：转成 TOPIC_STATUS。

        **只用于"一次性操作反馈"**（已保存 / 已设为 / 已暂停这类"做完了"的话）。
        **过程解说不要走这里**：那属于"当前任务在做什么"，家在前端日志列头那一行 +
        TOPIC_LOG（见 `scan`/`login` 的注释——曾经两边各推一份，界面上同一句话出现两次）。
        """
        def _sink(msg):
            self.events.emit(TOPIC_STATUS, msg=str(msg))
        return _sink

    def _call(self, fn: Callable, *args, on_done=None, job: str = "",
              pass_kwargs: dict | None = None) -> None:
        """统一"动作"入口。

        - 包一层 on_done，把「谁完成了」广播成 TOPIC_JOB（原来只能单播给一个人）；
        - `pass_kwargs` 承载 fn 的其余关键字参数——**绝不能把它写成 on_done**；
        - 后端异常在这里被兜住并转为 (False, msg) 回调 + 事件，不穿透到前端。
        """
        label = job or getattr(fn, "__name__", "任务") or "任务"

        def _done(ok=True, result=None, *a, **kw):
            text = "" if result is None else str(result)
            self.events.emit(TOPIC_JOB, phase="finished", label=label,
                             ok=bool(ok), msg=text[:500])
            if on_done is not None:
                try:
                    # **统一投递**：前端会在这里把回调排回 GUI 线程（Qt 控件只能主线程碰）
                    self._dispatch(on_done, ok, result, *a, **kw)
                except Exception as e:
                    self._report("api.on_done(%s)" % label, e)

        self.events.emit(TOPIC_JOB, phase="started", label=label, ok=None, msg="")
        try:
            fn(*args, on_done=_done, **(pass_kwargs or {}))
        except Exception as e:
            self._report("api.%s" % getattr(fn, "__name__", "call"), e)
            _done(False, "后端调用失败：%s" % e)

    def _report(self, where: str, exc: Exception) -> None:
        """后端异常的唯一出口：写日志 + 发事件，绝不穿透到前端。"""
        try:
            if self._on_error:
                self._on_error(where, exc)
        except Exception:
            pass
        try:
            self.events.emit(TOPIC_LOG, msg="%s: %s" % (where, exc), level="error", task_id="")
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 帮助函数
# ---------------------------------------------------------------------------
_SECRET_HINTS = ("password", "passwd", "api_key", "apikey", "token", "secret",
                 "key_filename", "pwd")
_MASK = "***"


def _redact(raw: dict) -> dict:
    """递归脱敏：键名命中敏感词的字符串值换成 ***（诊断包/日志用）。"""
    def walk(node):
        if isinstance(node, dict):
            out = {}
            for k, v in node.items():
                if isinstance(v, str) and v and any(h in str(k).lower() for h in _SECRET_HINTS):
                    out[k] = _MASK
                else:
                    out[k] = walk(v)
            return out
        if isinstance(node, list):
            return [walk(x) for x in node]
        return node
    try:
        return walk(dict(raw or {}))
    except Exception:
        return {}


__all__ = ["HomeworkAPI", "ALL_TOPICS",
           "TOPIC_LOG", "TOPIC_STATUS", "TOPIC_JOB", "TOPIC_TASKS",
           "TOPIC_TASK_CHANGED", "TOPIC_WATCH", "TOPIC_BROWSER",
           "TOPIC_ALERT", "TOPIC_NOTIFY"]
