# -*- coding: utf-8 -*-
"""Plugin 基类与 manifest 声明。

每个插件 = 一个目录 plugins/<id>/，入口是 plugin.py，暴露一个 Plugin 子类
（模块级变量 `PLUGIN` 指向类或实例；缺省取模块内唯一 Plugin 子类）。

manifest 字段即类属性：
- id               插件唯一标识（小写+下划线），也是目录名
- name/version     显示名与语义化版本
- description      一句话说明
- requires         依赖：其他插件的 id 或其 provides 的服务名（装载期拓扑排序）
- provides         本插件承诺提供的服务名（供依赖解析；setup 里 register_service 兑现）
- config_section   本插件在 config.yaml 里的顶层段名（如 "llm"、"reminder"）
- config_defaults  该段默认值（用户覆盖优先）

生命周期（宿主 PluginApp 调用）：
1. setup(app)    注册服务/命令/设置页/task handler/worker —— 只注册，不开线程
2. start(app)    启动后台 worker（此时全部插件已 setup 完毕，服务可安全互查）
3. shutdown(app) 逆序停机清理
"""
from __future__ import annotations
from typing import Any, ClassVar


class Plugin:
    # ---- manifest ----
    id: ClassVar[str] = ""
    name: ClassVar[str] = ""
    version: ClassVar[str] = "1.0.0"
    description: ClassVar[str] = ""
    requires: ClassVar[tuple] = ()          # 插件 id 或服务名
    provides: ClassVar[tuple] = ()          # 本插件提供的服务名
    config_section: ClassVar[str] = ""      # config.yaml 顶层段
    config_defaults: ClassVar[dict] = {}
    scope_specs: ClassVar[tuple] = ()       # 可被课程/单任务覆盖的设置项声明
                                            # （kernel.scopes.SettingSpec 元组）；
                                            # 声明了就自动进作用域解析与课程设置页

    # ---- 运行期（宿主注入）----
    app: Any = None

    # ---- 生命周期 ----
    def setup(self, app) -> None:
        """注册扩展点贡献。此时不得启动线程/连接外部资源。"""

    def start(self, app) -> None:
        """全部插件 setup 完毕后调用：启动后台 worker、建立连接等。"""

    def shutdown(self, app) -> None:
        """逆序停机。必须幂等、快速、绝不抛异常穿透。"""

    # ---- 便捷访问（子类直接用）----
    @property
    def config(self) -> dict:
        """本插件的配置段（config_section 段 + config_defaults 合并）。"""
        if not self.app:
            return dict(self.config_defaults)
        return self.app.config.plugin_section(self.config_section or self.id,
                                              self.config_defaults)

    @property
    def registry(self):
        return self.app.registry

    @property
    def events(self):
        return self.app.events

    @property
    def db(self):
        return self.app.db

    @property
    def scopes(self):
        """设置作用域服务（全局/课程/单任务三级解析）。未装载时返回 None。"""
        try:
            return getattr(self.app, "scopes", None) or self.service("scopes")
        except Exception:
            return None

    def service(self, name: str, default=None):
        return self.app.service(name, default)

    def log(self, msg: str, level: str = "info"):
        self.app.log_msg("[%s] %s" % (self.id, msg), level)

    def emit(self, topic: str, **payload):
        return self.events.emit(topic, **payload)

    def __repr__(self) -> str:
        return "<Plugin %s v%s>" % (self.id or "?", self.version)
