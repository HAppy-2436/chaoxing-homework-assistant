# -*- coding: utf-8 -*-
"""storage 插件：过程文件管理 + 项目可迁移。"""
from __future__ import annotations
from kernel.plugin import Plugin


class StoragePlugin(Plugin):
    id = "storage"
    name = "文件与存储管理"
    version = "1.0.0"
    description = "过程文件统计/清理、路径相对化（换盘可迁移）、失效路径修复"
    provides = ("storage",)
    config_section = "storage"
    config_defaults = {}

    def setup(self, app) -> None:
        from plugins.storage import service  # noqa: F401
        app.registry.register_service("storage", {
            "usage": service.usage,
            "clean": service.clean,
            "clean_process_files": service.clean_process_files,
            "to_rel": service.to_rel,
            "to_abs": service.to_abs,
            "repair_paths": service.repair_paths,
            "fmt_size": service.fmt_size,
        })