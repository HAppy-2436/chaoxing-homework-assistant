# -*- coding: utf-8 -*-
"""local_exp 插件：本机协议层实验（真抓包 + 真 Wireshark 截图）。"""
from __future__ import annotations
from kernel.plugin import Plugin


class LocalExpPlugin(Plugin):
    id = "local_exp"
    name = "本机协议层实验"
    version = "1.0.0"
    description = "tshark 真抓包 + 真 Wireshark 自动截屏的实验执行"
    provides = ("local_exp",)
    config_section = "local_exp"
    config_defaults = {}

    def setup(self, app) -> None:
        from plugins.local_exp import service  # noqa: F401
        app.registry.register_service("local_exp", {
            "run_protocol_experiment": service.run_protocol_experiment,
            "find_wireshark": service.find_wireshark,
        })