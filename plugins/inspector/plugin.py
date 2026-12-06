# -*- coding: utf-8 -*-
"""inspector 插件入口：把页面信号采集能力注册为内核服务 `inspect_page`。"""
from __future__ import annotations
from kernel.plugin import Plugin
from plugins.inspector.service import inspect_page


class InspectorPlugin(Plugin):
    id = "inspector"
    name = "页面信号采集"
    version = "1.0.0"
    description = "从已打开的任务页面采集 DOM 构成信号，供分类器判定任务类型"
    provides = ("inspect_page",)

    def setup(self, app):
        app.registry.register_service("inspect_page", inspect_page)