# -*- coding: utf-8 -*-
"""autostart 插件：Windows 开机自启动（托盘常驻）。"""
from __future__ import annotations
from kernel.plugin import Plugin


class AutostartPlugin(Plugin):
    id = "autostart"
    name = "开机自启动"
    version = "1.0.0"
    description = "Windows 开机自动启动并常驻托盘（HKCU Run 键，免管理员）"
    provides = ("autostart",)
    config_section = "autostart"
    config_defaults = {}

    def setup(self, app) -> None:
        from plugins.autostart import service  # noqa: F401
        app.registry.register_service("autostart", {
            "enable": service.enable,
            "disable": service.disable,
            "status": service.status,
            "command": service.command,
        })