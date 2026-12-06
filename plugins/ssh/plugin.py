# -*- coding: utf-8 -*-
"""ssh 插件：注册 SSH 客户端服务。SSHClient.from_config(cfg) 由调用方显式构造。"""
from __future__ import annotations
from kernel.plugin import Plugin
from plugins.ssh.service import SSHClient, KNOWN_HOSTS  # noqa: F401

SSH_CFG_DEFAULTS = {
    "host": "",
    "port": 22,
    "user": "",
    "auth": "key",
    "password": "",
    "key_filename": "",
    "timeout": 15,
    "lab_command": "",
}


class SSHCClientPlugin(Plugin):
    id = "ssh"
    name = "服务器 SSH"
    version = "1.0.0"
    description = "SSH 客户端：远程执行实验命令、上传/下载文件"
    provides = ("ssh", "ssh_factory")
    config_section = "ssh"
    config_defaults = SSH_CFG_DEFAULTS

    def setup(self, app) -> None:
        merged = dict(SSH_CFG_DEFAULTS)
        merged.update(app.config.plugin_section("ssh", {}))

        def _factory(cfg: dict | None = None):
            return SSHClient.from_config(dict(merged) if cfg is None
                                         else {**dict(merged), **cfg})
        app.registry.register_service("ssh_factory", _factory)