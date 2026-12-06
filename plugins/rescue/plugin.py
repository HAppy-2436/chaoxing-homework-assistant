# -*- coding: utf-8 -*-
"""rescue 插件：截止前自动提交守卫（临近截止时自动完成在线题并提交）。

它是宿主托管的驻留 worker（`WorkerSpec`），不占用 UI 线程：
- 每 `check_interval_s` 秒看一遍控制器里的本地任务表（不联网）；
- 命中"剩余 ≤ lead_minutes、未开始、在线题、无资源线索"的任务就调用
  `controller.one_click_task(..., auto_submit=True)`；
- 开始/成功/失败都发系统通知 + 写运行日志，失败会进界面的告警横幅。

测试进程（`DSH_TEST_MODE`）不启动线程：单测直接构造 RescueGuard 调 tick()。
"""
from __future__ import annotations

from kernel.plugin import Plugin
from kernel.registry import WorkerSpec
from plugins.rescue.service import RESCUE_DEFAULTS, RescueGuard  # noqa: F401


class RescuePlugin(Plugin):
    id = "rescue"
    name = "截止前自动提交"
    version = "1.0.0"
    description = "作业快截止且还没开始时，自动完成并提交在线题（题干要求看资源时只提醒）"
    provides = ("rescue",)
    requires = ("controller",)
    config_section = "rescue"
    config_defaults = RESCUE_DEFAULTS

    def setup(self, app) -> None:
        guard_holder: list = []

        def _start(host) -> None:
            try:
                from kernel.paths import test_mode
                if test_mode():
                    host.log_msg("截止前自动提交：测试进程不启动自动提交线程", "info")
                    return
            except Exception:
                pass
            ctrl = getattr(host, "controller", None)
            if ctrl is None:
                host.log_msg("截止前自动提交：controller 未就绪，跳过启动", "warn")
                return
            guard = RescueGuard(
                ctrl,
                cfg=lambda: host.config.plugin_section("rescue", RESCUE_DEFAULTS),
            )
            guard.start()
            guard_holder.append(guard)
            try:
                cfg = guard.config()
                host.log_msg(
                    "截止前自动提交已启动：剩余 ≤ %s 分钟、每 %s 秒检查；类型=%s%s"
                    % (cfg.get("lead_minutes"), cfg.get("check_interval_s"),
                       "/".join(cfg.get("types") or []),
                       "（只提醒，不提交）" if cfg.get("dry_run") else ""), "info")
            except Exception:
                pass

        def _stop() -> None:
            while guard_holder:
                try:
                    guard_holder.pop().stop()
                except Exception:
                    pass

        app.registry.register_worker(WorkerSpec(
            id="rescue",
            description="临期作业自动完成并提交",
            start=_start,
            stop=_stop,
        ))


PLUGIN = RescuePlugin
