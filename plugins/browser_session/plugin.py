# -*- coding: utf-8 -*-
"""browser_session 插件：注册浏览器工厂服务。

注意：所有 Playwright 操作必须在同一专用线程执行（JobQueue 单线程模型），
本插件只提供浏览器实例的构造与生命周期管理，不自行起线程。
"""
from __future__ import annotations
from kernel.plugin import Plugin
from plugins.browser_session.service import Browser

BROWSER_CFG_DEFAULTS = {
    "headless": True,
    "slow_mo": 0,
    "keep_browser": True,
}


class BrowserSessionPlugin(Plugin):
    id = "browser_session"
    name = "浏览器会话"
    version = "1.0.0"
    description = "Playwright 持久化浏览器会话（登录态、拟人化、截图调试）"
    provides = ("browser", "browser_factory", "browser_session")
    config_section = "browser"
    config_defaults = BROWSER_CFG_DEFAULTS

    def setup(self, app) -> None:
        defaults = BROWSER_CFG_DEFAULTS
        merged = {**defaults, **app.config.plugin_section("browser", {})}

        def _factory(cfg: dict | None = None):
            """构造一个 Browser 实例（不自动 launch）。cfg 覆盖合并默认/插件配置。"""
            c = dict(merged)
            c.update(cfg or {})
            return Browser(c)

        app.registry.register_service("browser_factory", _factory)
        app.registry.register_service("browser_factory_build", _factory)