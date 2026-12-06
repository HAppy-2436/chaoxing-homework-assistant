# -*- coding: utf-8 -*-
"""filler 插件：注册答案回填/提交服务。"""
from __future__ import annotations
from kernel.plugin import Plugin
from plugins.filler.service import Filler, _is_judge_qtype  # noqa: F401


class FillerPlugin(Plugin):
    id = "filler"
    name = "答案回填"
    version = "1.0.0"
    description = "把答案回填到网页（点选项/填 UEditor）+ 保存/提交，双保险校验"
    provides = ("filler",)
    requires = ("browser_session", "humanize", "judge")

    def setup(self, app) -> None:
        def _factory(browser=None, hz=None, selectors=None):
            hz = hz or app.service("humanizer")
            return Filler(browser, hz, selectors or {})
        app.registry.register_service("filler_factory", _factory)