# -*- coding: utf-8 -*-
"""全链路事件日志落盘（P2-2/P2-8）：watcher / reminder / 关键操作写 data/logs/app.log。

- 简单大小轮转：app.log 超 max_bytes → app.log.1（只保留一份历史）；
- 线程安全（watcher/reminder/worker 多线程并发写）；
- 写失败静默（日志绝不能把主流程搞挂）。
"""
from __future__ import annotations
import os
import time
import threading


class EventLog:
    def __init__(self, path, max_bytes: int = 2 * 1024 * 1024):
        # 唯一收口点：测试进程若指向用户真实 data/logs → 换临时日志（见 kernel/paths.py）
        try:
            from kernel.paths import guard_log_path
            path = guard_log_path(path)
        except Exception:
            path = str(path)
        self.path = str(path)
        self.max_bytes = int(max_bytes)
        self._lock = threading.Lock()

    def append(self, msg: str, level: str = "info"):
        try:
            d = os.path.dirname(self.path)
            if d:
                os.makedirs(d, exist_ok=True)
            line = "%s [%s] %s\n" % (
                time.strftime("%Y-%m-%d %H:%M:%S"), str(level).upper(), str(msg))
            with self._lock:
                self._rotate_if_needed()
                with open(self.path, "a", encoding="utf-8", errors="replace") as f:
                    f.write(line)
        except Exception:
            pass

    def _rotate_if_needed(self):
        try:
            if self.max_bytes > 0 and os.path.exists(self.path) and \
                    os.path.getsize(self.path) >= self.max_bytes:
                old = self.path + ".1"
                if os.path.exists(old):
                    os.remove(old)
                os.replace(self.path, old)
        except Exception:
            pass
