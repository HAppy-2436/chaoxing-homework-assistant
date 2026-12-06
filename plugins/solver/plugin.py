# -*- coding: utf-8 -*-
"""solver 插件：注册答题引擎工厂。"""
from __future__ import annotations
from kernel.plugin import Plugin
from plugins.solver.service import Solver  # noqa: F401


class SolverPlugin(Plugin):
    id = "solver"
    name = "答题引擎"
    version = "1.0.0"
    description = "自动作答：LLM → 净化 → 拟人化 → 最终答案"
    provides = ("solver",)
    requires = ("llm", "humanize", "answer_clean")

    def setup(self, app) -> None:
        # Solver 由调用方显式构造（llm/humanizer 来自服务）；这里注册工厂便于按需创建
        def _factory(llm=None, hz=None, cfg=None):
            llm = llm or app.service("llm")
            hz = hz or app.service("humanizer")
            return Solver(llm, hz, cfg)
        app.registry.register_service("solver_factory", _factory)