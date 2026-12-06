# -*- coding: utf-8 -*-
"""reliability 插件：注册可靠度/题面完整度/校准审计服务。"""
from __future__ import annotations
from kernel.plugin import Plugin
from plugins.reliability.service import (  # noqa: F401
    inspect_question, option_fit, options_in_text, assess, risk_of, risk_label,
    recheck_question, apply_recheck, needs_recheck, audit_answers, audit_db,
    answer_label, flag_label, build_calibration_report)


class ReliabilityPlugin(Plugin):
    id = "reliability"
    name = "可靠度"
    version = "1.0.0"
    description = "置信度体系：题面完整度检查 + 答案可靠度评分 + 复答校验 + 校准审计"
    provides = ("reliability",)

    def setup(self, app) -> None:
        app.registry.register_service("reliability", {
            "inspect_question": inspect_question,
            "assess": assess,
            "recheck_question": recheck_question,
            "audit_db": audit_db,
        })
