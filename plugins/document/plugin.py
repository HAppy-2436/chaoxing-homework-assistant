# -*- coding: utf-8 -*-
"""document 插件：文档内容抽取（OCR + 文件提取器）。"""
from __future__ import annotations
from kernel.plugin import Plugin


class DocumentPlugin(Plugin):
    id = "document"
    name = "文档内容抽取"
    version = "1.0.0"
    description = "本地 OCR + 附件文件内容提取（PPT/Word/PDF/TXT/图片）"
    provides = ("ocr", "extract")
    config_section = "extractor"
    config_defaults = {
        "max_bytes": 80 * 1024 * 1024,
        "max_pages": 200,
        "max_seconds": 60,
    }

    def setup(self, app) -> None:
        from plugins.document.service import configure_limits
        cfg = app.config.plugin_section("extractor", {}) or {}
        configure_limits(
            max_bytes=cfg.get("max_bytes"),
            max_pages=cfg.get("max_pages"),
            max_seconds=cfg.get("max_seconds"),
        )
        app.registry.register_service("ocr", {
            "available": _import("ocr_available"),
            "image": _import("ocr_image"),
            "bytes": _import("ocr_bytes"),
        })
        app.registry.register_service("extract", {
            "file": _import("extract_file"),
            "file_cached": _import("extract_file_cached"),
            "many": _import("extract_many"),
        })


def _import(name):
    import plugins.document.service as _s
    return getattr(_s, name)