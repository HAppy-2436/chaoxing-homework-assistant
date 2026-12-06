# -*- coding: utf-8 -*-
"""controller 插件：把编排中枢 Controller 挂到宿主上。

阶段2 的桥接：在 app 上暴露唯一的 `app.controller` (Controller 实例)，
供 GUI 外壳 /main.py 直接操作；同时注册 `controller_factory` 服务以便
按需重建（换账号/重建会话时由外壳调用）。
"""
from __future__ import annotations
from kernel.plugin import Plugin
from plugins.controller.service import Controller


class ControllerPlugin(Plugin):
    id = "controller"
    name = "主控制器"
    version = "1.0.0"
    description = "串联浏览器/登录/扫描/分类/答题/撰写/提醒的单一编排入口"
    provides = ("controller", "controller_factory")
    requires = (
        # 供 Controller 依赖的核心服务（Controller 主要从 config 自建，
        # 声明依赖只是保证必须的插件确实装载）
        "llm", "classifier", "humanizer", "solver", "browser_session",
        "auth", "scanner", "filler", "report_writer", "reminder",
        "status_watch", "storage", "document", "materials", "ssh",
        "shots", "local_exp", "experiment", "profile", "inspector",
    )

    def setup(self, app):
        ctrl = Controller(
            app=app,
            extract_many=self._extract(app, "many"),
            extract_file_cached=self._extract(app, "file_cached"),
            attachments=self._service(app, "attachments_downloader"),
        )
        app.controller = ctrl

        def _factory(app):
            return ctrl
        app.registry.register_service("controller_factory", _factory)

    def shutdown(self, app):
        ctrl = getattr(app, "controller", None)
        if ctrl is not None:
            try:
                ctrl.shutdown()
            except Exception:
                pass

    # ---------- helpers ----------
    @staticmethod
    def _service(app, name: str):
        """从注册表取服务；缺省返回 None（Controller 会退化自建）。"""
        try:
            return app.service(name)
        except Exception:
            return None

    @staticmethod
    def _extract(app, key: str):
        """从 document 注册的 extract 服务包里取单项；缺省 None（Controller 退化自建）。"""
        try:
            svc = app.service("extract")
            if isinstance(svc, dict) and callable(svc.get(key)):
                return svc[key]
        except Exception:
            pass
        return None