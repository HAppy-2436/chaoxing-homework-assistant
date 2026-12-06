# -*- coding: utf-8 -*-
"""auth 插件：注册登录服务。

依赖 browser_session 提供的 Browser 实例；登录操作在 JobQueue 单线程上执行。
"""
from __future__ import annotations
from kernel.plugin import Plugin
from plugins.auth.service import Auth

ACCOUNT_CFG_DEFAULTS = {
    "username": "",
    "password": "",
    "login_mode": "semi",
}


class AuthPlugin(Plugin):
    id = "auth"
    name = "登录"
    version = "1.0.0"
    description = "超星自动登录 + 手动辅助（验证码/扫码），持久化登录态"
    provides = ("auth", "auth_factory")
    requires = ("browser_session",)
    config_section = "account"
    config_defaults = ACCOUNT_CFG_DEFAULTS

    def setup(self, app) -> None:
        merged = dict(ACCOUNT_CFG_DEFAULTS)
        merged.update(app.config.plugin_section("account", {}))

        def _factory(browser=None, selectors=None):
            """构造 Auth(browser, cfg, selectors)。默认从 account 段取凭据。"""
            return Auth(browser, dict(merged), selectors=selectors or {})
        app.registry.register_service("auth_factory", _factory)