# -*- coding: utf-8 -*-
"""事件总线：插件之间唯一的横向通信渠道（解耦神器）。

约定：
- 主题用点分层级字符串，如 `task.scanned`、`answer.solved`、`submit.done`、`log`；
- 订阅用 `on(topic, handler)`，通配符 `"*"` 收所有事件（诊断/日志插件用）；
- `emit(topic, **payload)` 同步派发，处理器异常被隔离（绝不把发布方搞挂）；
- 线程安全：任意线程可 emit/subscribe。
"""
from __future__ import annotations
import threading
import traceback
from dataclasses import dataclass, field
from typing import Any, Callable, Optional


@dataclass
class Subscription:
    """订阅凭据，off() 时用。"""
    topic: str
    handler: Callable
    once: bool = False
    id: int = 0


class EventBus:
    def __init__(self, on_error: Optional[Callable[[str, Exception], None]] = None):
        self._subs: dict[str, list[Subscription]] = {}
        self._lock = threading.RLock()
        self._next_id = 0
        self._on_error = on_error   # (where, exc) -> None，异常观察者（默认打日志）

    # ---------- 订阅 ----------
    def on(self, topic: str, handler: Callable) -> Subscription:
        """订阅主题；topic='*' 接收全部。返回凭据。"""
        sub = Subscription(topic=topic, handler=handler)
        with self._lock:
            self._next_id += 1
            sub.id = self._next_id
            self._subs.setdefault(topic, []).append(sub)
        return sub

    def once(self, topic: str, handler: Callable) -> Subscription:
        sub = Subscription(topic=topic, handler=handler, once=True)
        with self._lock:
            self._next_id += 1
            sub.id = self._next_id
            self._subs.setdefault(topic, []).append(sub)
        return sub

    def off(self, sub: Subscription | None) -> None:
        if sub is None:
            return
        with self._lock:
            lst = self._subs.get(sub.topic)
            if lst and sub in lst:
                lst.remove(sub)

    # ---------- 发布 ----------
    def emit(self, topic: str, **payload: Any) -> int:
        """同步派发，返回实际调用的处理器数量。异常逐个隔离。"""
        with self._lock:
            targets = list(self._subs.get(topic, ()))
            wild = list(self._subs.get("*", ()))
            # once 型在这里摘除
            for s in targets:
                if s.once:
                    self._subs.get(topic, []).remove(s)
            for s in wild:
                if s.once and s.topic == "*":
                    self._subs.get("*", []).remove(s)
        called = 0
        for sub in targets + wild:
            try:
                sub.handler(topic=topic, **payload)
                called += 1
            except Exception as e:
                self._report_error("events.emit(%s) 订阅者 %r" % (topic, sub.handler), e)
        return called

    def _report_error(self, where: str, exc: Exception):
        try:
            if self._on_error:
                self._on_error(where, exc)
            else:
                print("[events] %s 异常: %s\n%s" % (where, exc, traceback.format_exc(limit=4)))
        except Exception:
            pass
