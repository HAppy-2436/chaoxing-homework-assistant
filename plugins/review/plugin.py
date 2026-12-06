# -*- coding: utf-8 -*-
"""review 插件：注册核对单服务。"""
from __future__ import annotations
from kernel.plugin import Plugin
from plugins.review.service import (  # noqa: F401
    source_label, answer_text, question_stem, question_full, question_options_text,
    question_images, question_ocr,
    image_ocr_map, iter_review_rows, image_data_uri, build_review_sheet,
    save_review_sheet, save_review_sheet_ex, build_fill_report_html,
    save_fill_report, save_fill_report_ex)


class ReviewPlugin(Plugin):
    id = "review"
    name = "核对单"
    version = "1.0.0"
    description = "答案/回填核对单导出（HTML 自包含）"
    provides = ("review",)

    def setup(self, app) -> None:
        app.registry.register_service("review", {
            "build_review_sheet": build_review_sheet,
            "iter_review_rows": iter_review_rows,
        })