# -*- coding: utf-8 -*-
"""后端事件流（Qt-free）：前端订阅运行期状态，而不是往 Controller 上塞属性回调。

## 为什么需要它

分离前，前端是这样拿状态的：

```python
ctrl.on_status_change = self.bus.status_changed.emit      # 属性赋值
ctrl.on_watch_log = self._on_watch_msg
ctrl.on_browser_visible = self.bus.browser_visible.emit
```

三个问题：
1. **单播**：每个字段只能挂一个回调，第二个人想听就覆盖第一个；
2. **隐式契约**：回调签名只在 Controller 里写死，前端只能靠读源码猜；
3. **跨层**：前端不得不持有 Controller 这个"上帝对象"才能接线。

这里改成**主题订阅**：前端 `on(TOPIC_LOG, fn)`，不关心是谁发的。

## 约定

- `emit` 同步派发，**订阅者异常逐个隔离**（一个坏订阅者不能把业务线程搞挂）；
- 主题用点分层级字符串，常量集中在下面，前端不用记字面量；
- 任意线程可 emit/on/off（Controller 的回调大多来自浏览器线程）。
"""
from __future__ import annotations

import threading
import traceback
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

# ---------------------------------------------------------------------------
# 主题清单（前端只需要认这些常量）
# ---------------------------------------------------------------------------
TOPIC_LOG = "log"                    # payload: msg, level, task_id
TOPIC_STATUS = "status"              # payload: msg  —— **一次性操作反馈**（"已保存/已设为"）。
                                     # 不要用它播报"正在做什么"：过程态的家是
                                     # TOPIC_JOB 的 label/progress（前端日志列头那一行）
                                     # 与 TOPIC_LOG；两边各推一份会让同一句话出现两次。
TOPIC_JOB = "job"                    # payload: phase(started/progress/finished), label, progress, ok, msg
TOPIC_TASKS = "tasks"                # payload: tasks(list[Task]), new_tasks(list),
                                     #          source("auto_scan"=周期自动刷新的整表推送；
                                     #                 其余=手动/外部整表变化)
                                     # 任务列表整表变化 —— 前端收到后要重建表格
TOPIC_TASK_CHANGED = "task.changed"  # payload: task_id, changes(dict)
TOPIC_WATCH = "watch"                # payload: msg, level, task_id —— 状态监视器/提醒
TOPIC_BROWSER = "browser.visible"    # payload: visible(bool)
TOPIC_ALERT = "alert"                # payload: msg, level, task_id
TOPIC_NOTIFY = "notify"              # payload: title, msg, task_id

ALL_TOPICS = (
    TOPIC_LOG, TOPIC_STATUS, TOPIC_JOB, TOPIC_TASKS, TOPIC_TASK_CHANGED,
    TOPIC_WATCH, TOPIC_BROWSER, TOPIC_ALERT, TOPIC_NOTIFY,
)


@dataclass
class Subscription:
    """订阅凭据：`off(sub)` 时用。"""
    topic: str
    handler: Callable
    id: int = 0


class BackendEvents:
    """线程安全的主题订阅表。

    用法::

        sub = events.on(TOPIC_LOG, lambda msg, level="info", task_id="": ...)
        events.emit(TOPIC_LOG, msg="扫描完成", level="info", task_id="")

    通配：`on("*", fn)` 收全部主题（诊断包/日志转发用）。
    """

    def __init__(self, on_error: Optional[Callable[[str, Exception], None]] = None):
        self._lock = threading.RLock()
        self._subs: dict[str, list[Subscription]] = {}
        self._next_id = 0
        self._on_error = on_error

    # ---------- 订阅 ----------
    def on(self, topic: str, handler: Callable) -> Subscription:
        if not callable(handler):
            raise TypeError("handler 必须可调用，收到 %r" % (handler,))
        with self._lock:
            self._next_id += 1
            sub = Subscription(topic=topic, handler=handler, id=self._next_id)
            self._subs.setdefault(topic, []).append(sub)
            return sub

    def off(self, sub: Optional[Subscription]) -> None:
        if sub is None:
            return
        with self._lock:
            lst = self._subs.get(sub.topic)
            if lst and sub in lst:
                lst.remove(sub)

    def clear(self) -> None:
        """退订全部（后端 stop() 时调用，避免持有已死前端对象）。"""
        with self._lock:
            self._subs.clear()

    def subscriber_count(self, topic: str | None = None) -> int:
        with self._lock:
            if topic is None:
                return sum(len(v) for v in self._subs.values())
            return len(self._subs.get(topic, ()))

    # ---------- 发布 ----------
    def emit(self, topic: str, **payload: Any) -> int:
        """同步派发，返回成功调用的订阅者数量。异常逐个隔离。"""
        with self._lock:
            targets = list(self._subs.get(topic, ()))
            wild = list(self._subs.get("*", ()))
        called = 0
        for sub in targets + wild:
            try:
                sub.handler(topic=topic, **payload)
                called += 1
            except Exception as e:      # noqa: BLE001 —— 故意广捕：坏订阅者不连坐
                self._report_error("events.emit(%s) 订阅者 %r" % (topic, sub.handler), e)
        return called

    def _report_error(self, where: str, exc: Exception) -> None:
        try:
            if self._on_error:
                self._on_error(where, exc)
        except Exception:
            pass
        # 兜底：没有观察者时也不静默吞掉，留一行 stderr（pythonw 下 stderr 已接日志）
        if self._on_error is None:
            try:
                print("[backend.events] %s: %s" % (where, exc))
            except Exception:
                pass


__all__ = [
    "BackendEvents", "Subscription",
    "TOPIC_LOG", "TOPIC_STATUS", "TOPIC_JOB", "TOPIC_TASKS",
    "TOPIC_TASK_CHANGED", "TOPIC_WATCH", "TOPIC_BROWSER",
    "TOPIC_ALERT", "TOPIC_NOTIFY", "ALL_TOPICS",
]
