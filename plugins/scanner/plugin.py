# -*- coding: utf-8 -*-
"""scanner 插件：注册任务扫描服务。"""
from __future__ import annotations
from kernel.plugin import Plugin
from plugins.scanner.service import Scanner, COURSE_HOME, COURSE_LIST_BASE  # noqa: F401


class ScannerPlugin(Plugin):
    id = "scanner"
    name = "任务扫描"
    version = "1.0.0"
    description = "遍历课程 iframe 抓取作业与考试任务"
    provides = ("scanner", "scanner_factory")
    requires = ("browser_session", "classifier")

    def setup(self, app) -> None:
        def _factory(browser=None, classifier=None, selectors=None):
            classifier = classifier or app.service("classifier")
            return Scanner(browser, classifier, selectors=selectors or {})
        app.registry.register_service("scanner_factory", _factory)