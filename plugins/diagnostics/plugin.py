# -*- coding: utf-8 -*-
"""diagnostics 插件：注册诊断服务 + 托盘「导出诊断包」动作。"""
from __future__ import annotations
from kernel.plugin import Plugin
from kernel.registry import TrayAction, Command
from plugins.diagnostics.service import redact_config, build_diag_bundle  # noqa: F401


class DiagnosticsPlugin(Plugin):
    id = "diagnostics"
    name = "诊断包"
    version = "1.0.0"
    description = "打包日志 + 脱敏配置 + 最近任务快照为 zip"
    provides = ("diagnostics",)

    def setup(self, app) -> None:
        def _bundle(out_dir=None, db=None, config_path=None, **kw):
            return build_diag_bundle(out_dir=out_dir, db=db or app.db,
                                     config_path=config_path, **kw)
        app.registry.register_service("diagnostics", {
            "redact_config": redact_config,
            "build_diag_bundle": _bundle,
        })
        app.registry.register_tray_action(TrayAction(
            id="diagnostics.export",
            label="导出诊断包",
            handler=self._export_from_tray,
            order=80,
        ))
        app.registry.register_command(Command(
            id="diagnostics.export",
            label="导出诊断包",
            handler=self._export_from_menu,
            group="tools",
            order=10,
        ))

    @staticmethod
    def _export_from_menu(window):
        """主窗口「插件 ▸」命令：ctx 即主窗口，转发到窗口既有的导出入口。"""
        fn = getattr(window, "_export_diagnostics", None)
        if callable(fn):
            fn()

    @staticmethod
    def _export_from_tray(window, ctrl):
        """托盘动作：交给主窗口既有的诊断导出入口（保持行为一致）。"""
        if window is None:
            return
        fn = getattr(window, "_export_diagnostics", None)
        if callable(fn):
            fn()
            return
        # 兜底：直接打包并提示
        host = getattr(ctrl, "app", None)
        svc = host.service("diagnostics") if host is not None else None
        if isinstance(svc, dict) and callable(svc.get("build_diag_bundle")):
            res = svc["build_diag_bundle"]()
            msg = res.get("path") if isinstance(res, dict) else str(res)
            try:
                window.tray.show_message("诊断包已导出", str(msg or ""))
            except Exception:
                pass