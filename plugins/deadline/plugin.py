# -*- coding: utf-8 -*-
"""deadline 插件：注册截止时间解析服务。"""
from __future__ import annotations
from kernel.plugin import Plugin
from plugins.deadline.service import (  # noqa: F401
    try_parse_deadline, parse_deadline, describe_countdown)


class DeadlinePlugin(Plugin):
    id = "deadline"
    name = "截止时间解析"
    version = "1.0.0"
    description = "把『剩余444小时20分钟』等文本转成截止时间戳"
    provides = ("deadline",)

    def setup(self, app) -> None:
        app.registry.register_service("deadline", parse_deadline)