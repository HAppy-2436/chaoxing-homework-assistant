# -*- coding: utf-8 -*-
"""experiment 插件：注册服务器实验模板匹配服务。执行走 ssh 插件。"""
from __future__ import annotations
from kernel.plugin import Plugin
from plugins.experiment.service import (  # noqa: F401
    match_experiment, experiment_names, EXPERIMENTS, PROTO_LAYER_SCRIPT)


class ExperimentPlugin(Plugin):
    id = "experiment"
    name = "服务器实验"
    version = "1.0.0"
    description = "服务器实验模板（协议层抓包等），真实验产出真实数据"
    provides = ("experiment", "experiment_templates")

    def setup(self, app) -> None:
        app.registry.register_service("experiment_templates", {
            "match_experiment": match_experiment,
            "names": experiment_names,
            "experiments": EXPERIMENTS,
        })