# -*- coding: utf-8 -*-
"""humanize 插件：注册拟人化引擎服务。"""
from __future__ import annotations
from kernel.plugin import Plugin
from kernel.config import HumanizeConfig
from plugins.humanize.service import Humanizer


class HumanizePlugin(Plugin):
    id = "humanize"
    name = "拟人化引擎"
    version = "1.0.0"
    description = "作答拟人化：正确率控制、随机时延、留空策略"
    provides = ("humanizer",)
    requires = ()
    config_section = "humanize"
    config_defaults = {
        # 注意：这里【不】给 choice_wrong_rate 默认值 —— 缺省时由 Humanizer 按
        # 1 - choice_accuracy 折算（老配置 0.85 → 15%，行为不变），
        # 用户在 GUI 里显式设定后才会写进配置。
        "choice_accuracy": 0.85,
        "choice_random_when_unsure": True,
        "fill_allow_omit": True,
        "fill_style": "student",
        "action_delay_ms": [300, 1200],
        "answer_delay_ms": [800, 2500],
        "unsure_threshold": 0.4,
    }

    def setup(self, app) -> None:
        cfg = app.config.plugin_section("humanize", self.config_defaults)
        kwargs = {k: v for k, v in cfg.items() if k in HumanizeConfig.__dataclass_fields__}
        hz = Humanizer(HumanizeConfig(**kwargs))
        app.registry.register_service("humanizer", hz)
        self.hz = hz