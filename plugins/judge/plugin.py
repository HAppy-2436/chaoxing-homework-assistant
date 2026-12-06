# -*- coding: utf-8 -*-
"""judge 插件：注册判断题解析服务。"""
from __future__ import annotations
from kernel.plugin import Plugin
from plugins.judge.service import parse_judge  # noqa: F401


class JudgePlugin(Plugin):
    id = "judge"
    name = "判断题解析"
    version = "1.0.0"
    description = "判断题答案解析（否定感知、边界匹配）"
    provides = ("judge",)

    def setup(self, app) -> None:
        app.registry.register_service("judge", parse_judge)