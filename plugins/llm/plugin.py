# -*- coding: utf-8 -*-
"""llm 插件：注册 LLM 客户端服务与扩展命令。"""
from __future__ import annotations
from typing import Optional

from kernel.plugin import Plugin
from kernel.config import LLMConfig
from plugins.llm.service import LLMClient


class LLMPlugin(Plugin):
    id = "llm"
    name = "LLM 大模型"
    version = "1.0.0"
    description = "OpenAI 兼容协议大模型客户端与提示词管理（答题/报告撰写）"
    provides = ("llm", "llm_client")
    requires = ()
    config_section = "llm"
    config_defaults = {
        "base_url": "https://api.openai.com/v1",
        "api_key": "",
        "model": "gpt-4o-mini",
        "temperature": 0.7,
        "timeout": 60,
        "prompt_style": "student",
        "fallback": [],
    }

    def setup(self, app) -> None:
        cfg = app.config.plugin_section("llm", self.config_defaults)
        llm = LLMClient(LLMConfig(**{k: v for k, v in cfg.items()
                                     if k in LLMConfig.__dataclass_fields__}))
        app.registry.register_service("llm", llm)
        app.registry.register_service("llm_client", llm)
        self.llm = llm

    def status(self) -> dict:
        return {
            "id": self.id,
            "ready": getattr(self.llm, "ready", False),
            "model": getattr(self.llm, "cfg", None) and self.llm.cfg.model or "",
        }