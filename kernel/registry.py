# -*- coding: utf-8 -*-
"""扩展点注册表：插件向宿主贡献能力的唯一入口。

七个扩展点（对应 dsh 式的"插件贡献点"）：
- services        可被其他插件查找使用的能力对象（solver/filler/llm/...）
- commands        工具栏/菜单动作（GUI 外壳动态生成按钮，不再硬编码）
- task_handlers   按动作+任务类型的处理链（solve/fill/submit/report/upload/inspect）
- settings_pages  设置对话框页面（各插件自己的配置 UI）
- workers         后台驻留线程（提醒、状态监视…），生命周期由宿主统一管理
- tray_actions    托盘右键菜单项
- status_widgets  状态栏贡献（可选）
"""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any, Callable, Optional


class _Missing:
    pass

_MISSING = _Missing()


@dataclass(frozen=True)
class Command:
    """一个界面动作（工具栏按钮/菜单项）。"""
    id: str                       # 唯一，如 "task.scan"
    label: str                    # 按钮文案，如 "扫描作业"
    handler: Callable             # handler(ctx) -> None；ctx 由外壳注入（选中任务等）
    group: str = "main"           # main=作答流程 / tools=辅助工具 / menu=菜单
    order: int = 50               # 排序（小在前）
    tooltip: str = ""
    icon: str = ""
    shortcut: str = ""
    enabled_when: Optional[Callable] = None   # enabled_when(ctx) -> (bool, 原因)
    confirm: str = ""             # 非空则点击先弹确认框（含此文案）
    owner: str = ""               # 由 Registry 按 current_owner 自动盖章（哪个插件贡献的）


@dataclass(frozen=True)
class SettingsPage:
    """设置对话框的一页（或一个分组内的一页）。"""
    id: str
    title: str
    factory: Callable             # factory(app) -> SettingsPageWidget
    group: str = "通用"
    order: int = 50
    owner: str = ""               # 贡献者插件 id（Registry 自动盖章）


class SettingsPageWidget:
    """设置页 UI 协议（duck typing）：build 返回 QWidget，load 载入，apply 落盘。

    实现方通常是 Qt 控件；内核不 import Qt，只约定接口。
    """
    def widget(self) -> Any: ...
    def load(self) -> None: ...
    def apply(self) -> list[str]:   # 返回变更说明列表（用于"已保存"反馈）
        return []


@dataclass(frozen=True)
class WorkerSpec:
    """后台驻留任务（提醒线程、监视线程…）。start/stop 由宿主统一调用。"""
    id: str
    start: Callable               # start(app) -> None
    stop: Callable                # stop() -> None
    autostart: bool = True
    description: str = ""
    owner: str = ""               # 贡献者插件 id（Registry 自动盖章）


@dataclass(frozen=True)
class TaskHandler:
    """按任务类型注册的处理链条目。action ∈ solve/fill/submit/report/upload/inspect。"""
    action: str
    handler: Callable             # handler(task, ctx) -> result
    task_types: tuple = ("*",)   # TaskType 值元组，"*" 通配
    order: int = 50
    plugin_id: str = ""


@dataclass(frozen=True)
class TrayAction:
    id: str
    label: str
    handler: Callable
    order: int = 50
    owner: str = ""               # 贡献者插件 id（Registry 自动盖章）


class Registry:
    """扩展点注册表。线程安全（注册集中在装载期，查询随时）。"""

    def __init__(self):
        self._lock = __import__("threading").RLock()
        self._services: dict[str, Any] = {}
        self._commands: list[Command] = []
        self._settings_pages: list[SettingsPage] = []
        self._workers: list[WorkerSpec] = []
        self._task_handlers: dict[str, list[TaskHandler]] = {}
        self._tray_actions: list[TrayAction] = []
        # 装载期由 PluginApp 设置成"当前插件的 id"：之后所有 register_* 调用
        # 自动盖章 owner，于是宿主能回答"这个扩展点是哪个插件贡献的"。
        self.current_owner: str = ""
        self._service_owner: dict[str, str] = {}

    # ---------- services ----------
    def _stamp(self, item):
        """给扩展点条目盖上贡献者。已显式填 owner 的不覆盖。"""
        if not self.current_owner or getattr(item, "owner", "") :
            return item
        try:
            from dataclasses import replace as _replace
            return _replace(item, owner=self.current_owner)
        except Exception:
            return item

    def register_service(self, name: str, obj: Any) -> None:
        with self._lock:
            if name in self._services:
                raise ValueError("服务名冲突: %s（重复注册）" % name)
            self._services[name] = obj
        self._service_owner[name] = self.current_owner

    def get_service(self, name: str, default: Any = _MISSING) -> Any:
        with self._lock:
            if name in self._services:
                return self._services[name]
        if default is _MISSING:
            raise KeyError("服务未注册: %s" % name)
        return default

    def has_service(self, name: str) -> bool:
        with self._lock:
            return name in self._services

    def service_names(self) -> list[str]:
        with self._lock:
            return sorted(self._services)

    def unregister_service(self, name: str) -> None:
        with self._lock:
            self._services.pop(name, None)

    # ---------- commands ----------
    def register_command(self, cmd: Command) -> None:
        with self._lock:
            self._commands.append(self._stamp(cmd))

    def commands(self, group: str | None = None) -> list[Command]:
        with self._lock:
            items = list(self._commands)
        items = [c for c in items if group is None or c.group == group]
        return sorted(items, key=lambda c: (c.order, c.id))

    # ---------- settings ----------
    def register_settings_page(self, page: SettingsPage) -> None:
        with self._lock:
            self._settings_pages.append(self._stamp(page))

    def settings_pages(self) -> list[SettingsPage]:
        with self._lock:
            items = list(self._settings_pages)
        return sorted(items, key=lambda p: (p.group, p.order, p.id))

    # ---------- workers ----------
    def register_worker(self, spec: WorkerSpec) -> None:
        with self._lock:
            self._workers.append(self._stamp(spec))

    def workers(self) -> list[WorkerSpec]:
        with self._lock:
            return list(self._workers)

    # ---------- task handlers ----------
    def register_task_handler(self, h: TaskHandler) -> None:
        with self._lock:
            if not h.plugin_id and self.current_owner:
                from dataclasses import replace as _replace
                h = _replace(h, plugin_id=self.current_owner)
            self._task_handlers.setdefault(h.action, []).append(h)

    def find_task_handlers(self, action: str, task_type: str = "*") -> list[TaskHandler]:
        """返回能处理 (action, task_type) 的 handler，按 order 排序；
        具体类型优先于通配。"""
        with self._lock:
            items = list(self._task_handlers.get(action, ()))
        exact = [h for h in items if task_type in h.task_types]
        wild = [h for h in items if "*" in h.task_types and h not in exact]
        return sorted(exact, key=lambda h: (h.order, h.plugin_id)) + \
            sorted(wild, key=lambda h: (h.order, h.plugin_id))

    # ---------- tray ----------
    def register_tray_action(self, a: TrayAction) -> None:
        with self._lock:
            self._tray_actions.append(self._stamp(a))

    def contributions(self) -> dict:
        """按插件汇总它贡献了哪些扩展点（插件管理界面用）。

        返回 {plugin_id: {"services": [...], "commands": n, "settings_pages": n,
                          "workers": n, "tray_actions": n, "task_handlers": n}}
        """
        out: dict = {}

        def slot(pid):
            return out.setdefault(str(pid or "?"), {
                "services": [], "commands": 0, "settings_pages": 0,
                "workers": 0, "tray_actions": 0, "task_handlers": 0})

        with self._lock:
            for name, pid in self._service_owner.items():
                slot(pid)["services"].append(name)
            for c in self._commands:
                slot(c.owner)["commands"] += 1
            for sp in self._settings_pages:
                slot(sp.owner)["settings_pages"] += 1
            for w in self._workers:
                slot(w.owner)["workers"] += 1
            for t in self._tray_actions:
                slot(t.owner)["tray_actions"] += 1
            for items in self._task_handlers.values():
                for h in items:
                    slot(h.plugin_id)["task_handlers"] += 1
        return out

    def tray_actions(self) -> list[TrayAction]:
        with self._lock:
            items = list(self._tray_actions)
        return sorted(items, key=lambda a: (a.order, a.id))
