# -*- coding: utf-8 -*-
"""answer_clean 插件：注册答案净化服务。"""
from __future__ import annotations
from kernel.plugin import Plugin
from plugins.answer_clean.service import clean_value  # noqa: F401


class AnswerCleanPlugin(Plugin):
    id = "answer_clean"
    name = "答案净化"
    version = "1.0.0"
    description = "把 LLM 输出里的思考过程/格式噪声剥掉，只留可提交答案"
    provides = ("answer_clean", "clean_value")
    requires = ("judge",)   # _clean_judge 走 judge.parse_judge

    def setup(self, app) -> None:
        app.registry.register_service("answer_clean", clean_value)
        app.registry.register_service("clean_value", clean_value)