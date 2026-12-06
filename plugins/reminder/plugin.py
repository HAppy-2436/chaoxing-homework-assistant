# -*- coding: utf-8 -*-
"""reminder 插件：注册提醒服务。ReminderService 由调用方显式构造（需 db/on_log）。"""
from __future__ import annotations
from kernel.plugin import Plugin
from kernel.registry import WorkerSpec
from plugins.reminder.service import ReminderService  # noqa: F401

REMINDER_CFG_DEFAULTS = {
    "enabled": False,
    "rule_hours": [24, 2, 1],
    "new_task": True,
    "quiet_begin": "23:00",
    "quiet_end": "7:00",
    "scan_interval_s": 900,
}


class ReminderPlugin(Plugin):
    id = "reminder"
    name = "到期提醒"
    version = "1.0.0"
    description = "截止前多次提醒 + 新任务提醒 + 免打扰时段"
    provides = ("reminder", "reminder_factory")
    requires = ()
    config_section = "reminder"
    config_defaults = REMINDER_CFG_DEFAULTS

    def setup(self, app) -> None:
        def _factory(db=None, cfg=None, on_log=None, **kw):
            merged = dict(REMINDER_CFG_DEFAULTS)
            merged.update(cfg or {})
            return ReminderService(merged, db or app.db, on_log=on_log, **kw)
        app.registry.register_service("reminder_factory", _factory)
        # P3：作为宿主托管的驻留 worker —— start() 由 PluginApp 统一拉起提醒线程，
        # 取代 main.py 里对 ctrl.start_reminders() 的特判；shutdown 反向 stop。
        started: list = []          # 记住 start 时拿到的 controller，供 stop 兜底

        def _start(host) -> None:
            ctrl = getattr(host, "controller", None)
            if ctrl is None or not hasattr(ctrl, "start_reminders"):
                return
            ctrl.start_reminders()
            started.append(ctrl)

        def _stop() -> None:
            # 提醒线程由 Controller.shutdown() 统一 stop+join，此处兜底置位。
            for ctrl in started:
                try:
                    ctrl.stop_reminders()
                except Exception:
                    pass
            started.clear()

        app.registry.register_worker(WorkerSpec(
            id="reminder",
            description="到期/新任务轮询提醒",
            start=_start,
            stop=_stop,
        ))