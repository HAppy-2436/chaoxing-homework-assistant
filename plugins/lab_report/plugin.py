# -*- coding: utf-8 -*-
"""lab_report 插件：注册实验报告服务。
word_ops 作为独立子进程入口（plugins.lab_report.word_ops），挂起不拖死 GUI。
"""
from __future__ import annotations
from kernel.plugin import Plugin
from plugins.lab_report.writer import (  # noqa: F401
    Writer, docx_to_pdf, doc_header_text, copy_template_info_block,
    render_exemplar, audit_docx, append_shots_to_md)


class LabReportPlugin(Plugin):
    id = "lab_report"
    name = "实验报告"
    version = "1.0.0"
    description = "实验报告分章撰写 + Word/PDF 排版（子进程防挂起）"
    provides = ("lab_report", "writer", "report_writer")
    requires = ("llm",)

    def setup(self, app) -> None:
        def _writer(llm=None):
            return Writer(llm or app.service("llm"))
        app.registry.register_service("report_writer", _writer)