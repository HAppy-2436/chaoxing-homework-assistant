# -*- coding: utf-8 -*-
"""status_watch 插件：注册状态监视服务。"""
from __future__ import annotations
from kernel.plugin import Plugin
from plugins.status_watch.service import StatusWatcher, DEFAULT_STATUS_WATCH  # noqa: F401


class StatusWatchPlugin(Plugin):
    id = "status_watch"
    name = "状态监视"
    version = "1.0.0"
    description = "事件驱动 + 递进确认 + 自适应退避的任务状态检查线程"
    provides = ("status_watcher", "status_watch")
    config_section = "status_watch"
    config_defaults = DEFAULT_STATUS_WATCH

    def setup(self, app) -> None:
        merged = dict(DEFAULT_STATUS_WATCH)
        merged.update(app.config.plugin_section("status_watch", {}))
        # 工厂：StatusWatcher(scan_fn, on_update, ...) 由调用方显式传关键回调
        def _factory(check_fn=None, on_update=None, on_log=None, cfg=None, **kw):
            return StatusWatcher(check_fn, on_update=on_update, on_log=on_log,
                                 cfg=cfg or dict(merged), **kw)
        app.registry.register_service("status_watcher_factory", _factory)