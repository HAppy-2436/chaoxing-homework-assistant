# -*- coding: utf-8 -*-
"""classifier 插件入口：把 Classifier 注册为内核服务 `classifier`。

依赖：kernel.models（领域语言）；可选配置段 `classification.type_hints`。
"""
from __future__ import annotations
from kernel.plugin import Plugin
from plugins.classifier.service import Classifier


class ClassifierPlugin(Plugin):
    id = "classifier"
    name = "任务分类器"
    version = "1.0.0"
    description = "按标题/题型/页面自动归类作业与考试"
    provides = ("classifier",)
    config_section = "classification"
    config_defaults = {"type_hints": {}}

    def setup(self, app):
        hints = app.config.get("classification", "type_hints", default={}) or {}
        app.registry.register_service("classifier", Classifier(hints))

    def reload(self, app):
        """配置热更新：重建分类器（供设置保存后调用）。"""
        hints = app.config.get("classification", "type_hints", default={}) or {}
        app.registry.unregister_service("classifier")
        app.registry.register_service("classifier", Classifier(hints))