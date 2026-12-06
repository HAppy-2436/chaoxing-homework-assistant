# -*- coding: utf-8 -*-
"""内核（kernel）：稳定的小平台层，不含任何业务逻辑。

组成：
- paths      项目路径常量
- config     分层配置（原子写、损坏自愈、环境变量覆盖）
- models     共享领域模型（Task/Question/Answer/...，插件间通用语言）
- events     事件总线（跨插件解耦通信）
- registry   扩展点注册表（services/commands/task_handlers/settings_pages/workers/...）
- plugin     Plugin 基类与 manifest 声明
- app        PluginApp：插件发现/装载/依赖排序/生命周期/故障隔离
- jobs       后台任务（单线程顺序执行器 + 托管线程）
- db         共享 SQLite 存储（WAL 并发安全）
- event_log  全链路事件日志落盘
"""
from kernel.plugin import Plugin
from kernel.app import PluginApp
from kernel.events import EventBus
from kernel.registry import Registry, Command, SettingsPage, WorkerSpec, TaskHandler

__all__ = [
    "Plugin", "PluginApp", "EventBus", "Registry",
    "Command", "SettingsPage", "WorkerSpec", "TaskHandler",
]
