# -*- coding: utf-8 -*-
"""materials 插件：注册材料库服务。MaterialLibrary(db) 由调用方显式构造。"""
from __future__ import annotations
from kernel.plugin import Plugin
from plugins.materials.service import MaterialLibrary, match_score  # noqa: F401
from plugins.materials import attachments


class MaterialsPlugin(Plugin):
    id = "materials"
    name = "材料库"
    version = "1.0.0"
    description = "附件下载 + 材料库自动匹配绑定"
    provides = ("materials", "materials_factory", "attachments", "attachments_downloader")

    def setup(self, app) -> None:
        def _factory(db=None):
            return MaterialLibrary(db or app.db)
        app.registry.register_service("materials_factory", _factory)
        app.registry.register_service("attachments_downloader", attachments.download_attachments)