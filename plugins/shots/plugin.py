# -*- coding: utf-8 -*-
"""shots 插件：终端输出渲染成「终端风格截图」。"""
from __future__ import annotations
from kernel.plugin import Plugin


class ShotsPlugin(Plugin):
    id = "shots"
    name = "终端截图渲染"
    version = "1.0.0"
    description = "把服务器实验终端输出渲染成黑底等宽字的 PNG 截图"
    provides = ("shots",)
    config_section = "shots"
    config_defaults = {}

    def setup(self, app) -> None:
        from plugins.shots import service  # noqa: F401
        app.registry.register_service("shots", {
            "render_terminal_shot": service.render_terminal_shot,
        })