# -*- coding: utf-8 -*-
"""PluginApp：插件宿主 —— 发现、装载、依赖排序、生命周期、故障隔离。

职责边界：内核只管"装得上、跑得起、挂不连坐"，不碰任何业务。
业务能力全部来自 plugins/ 目录里各插件的注册（见 kernel.registry）。
"""
from __future__ import annotations
import importlib
import importlib.util
import inspect
import sys
import traceback
from pathlib import Path
from typing import Any, Optional

from kernel.events import EventBus
from kernel.registry import Registry, WorkerSpec
from kernel.plugin import Plugin
from kernel.config import load_config, AppConfig
from kernel.event_log import EventLog
from kernel.paths import PLUGINS_DIR, LOGS_DIR, ensure_data_dirs


class PluginLoadError(Exception):
    pass


class PluginApp:
    def __init__(self, config: AppConfig | None = None,
                 plugins_dir: Path | str | None = None,
                 log: EventLog | None = None):
        ensure_data_dirs()
        self.config = config or load_config()
        self.log = log or EventLog(LOGS_DIR / "app.log")
        self.events = EventBus(on_error=self._on_bus_error)
        self.registry = Registry()
        self.plugins_dir = Path(plugins_dir) if plugins_dir else PLUGINS_DIR
        # 临时/外部目录用唯一合成包名，避免与项目真实 plugins 包名冲突；
        # 项目默认 plugins 目录才用 "plugins.*" 作为模块名。
        if self.plugins_dir.resolve() == Path(PLUGINS_DIR).resolve():
            self.base_mod = "plugins"
        else:
            self.base_mod = "__dsiplug_%d" % id(self)
        self.plugins: list[Plugin] = []            # 装载成功的插件（拓扑序）
        self.failed: dict[str, str] = {}           # id -> 错误摘要（故障隔离，不连坐）
        self.disabled: set[str] = set()
        self.db = None                             # 共享存储，宿主在 load() 前注入
        self.scopes = None                         # 设置作用域服务（load() 里建，服务名 scopes）
        self._started = False
        self._started_workers: list[WorkerSpec] = []   # P3：已 autostart 的驻留 worker

    # ---------- 服务快捷访问 ----------
    def service(self, name: str, default: Any = None) -> Any:
        try:
            return self.registry.get_service(name)
        except KeyError:
            return default

    def require_service(self, name: str) -> Any:
        return self.registry.get_service(name)

    def log_msg(self, msg: str, level: str = "info"):
        self.log.append(msg, level)

    def emit(self, topic: str, **payload):
        return self.events.emit(topic, **payload)

    def on(self, topic: str, handler):
        return self.events.on(topic, handler)

    def _on_bus_error(self, where: str, exc: Exception):
        self.log_msg("事件处理异常 %s: %s" % (where, exc), "error")

    # ---------- 发现 ----------
    def discover(self) -> list[tuple[str, type[Plugin]]]:
        """扫 plugins/ 下每个含 plugin.py 的目录，返回 (目录名, Plugin 类)。"""
        found: list[tuple[str, type[Plugin]]] = []
        if not self.plugins_dir.is_dir():
            return found
        for entry in sorted(self.plugins_dir.iterdir()):
            if not entry.is_dir() or entry.name.startswith(("_", ".")):
                continue
            pfile = entry / "plugin.py"
            if not pfile.is_file():
                continue
            try:
                cls = self._load_plugin_class(entry)
                if cls is not None:
                    found.append((entry.name, cls))
            except Exception as e:
                self.failed[entry.name] = "发现失败: %s" % e
                self.log_msg("插件 %s 发现失败: %s\n%s" % (entry.name, e,
                             traceback.format_exc(limit=4)), "error")
        return found

    def _load_plugin_class(self, entry: Path) -> type[Plugin] | None:
        """导入 <base_mod>.<name>.plugin 并找出 Plugin 子类。"""
        mod_name = "%s.%s.plugin" % (self.base_mod, entry.name)
        if mod_name in sys.modules:
            mod = sys.modules[mod_name]
        else:
            # 手工建立父包（base 与插件目录），使 plugin.py 内的相对/绝对包导入都可用
            self._ensure_parent_pkg(entry)
            spec = importlib.util.spec_from_file_location(mod_name, entry / "plugin.py")
            if spec is None or spec.loader is None:
                raise PluginLoadError("无法加载 %s" % (entry / "plugin.py"))
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod
            spec.loader.exec_module(mod)
        # 优先模块级 PLUGIN，其次唯一 Plugin 子类
        cls = getattr(mod, "PLUGIN", None)
        if isinstance(cls, type) and issubclass(cls, Plugin):
            return cls
        if isinstance(cls, Plugin):
            return type(cls)
        cands = [c for _, c in inspect.getmembers(mod, inspect.isclass)
                 if issubclass(c, Plugin) and c is not Plugin
                 and c.__module__ == mod.__name__]
        if len(cands) == 1:
            return cands[0]
        if not cands:
            self.log_msg("插件 %s 的 plugin.py 未定义 Plugin 子类，跳过" % entry.name, "warn")
            return None
        raise PluginLoadError("plugin.py 定义了多个 Plugin 子类且无 PLUGIN 变量")

    def _ensure_parent_pkg(self, entry: Path):
        """确保 <base_mod> 与 <base_mod>.<name> 作为可导入的包存在（含 __path__）。"""
        from types import ModuleType
        base = self.base_mod
        if base not in sys.modules or not hasattr(sys.modules[base], "__path__"):
            bp = ModuleType(base)
            bp.__path__ = [str(self.plugins_dir)]
            bp.__package__ = base
            sys.modules[base] = bp
        pkg_name = "%s.%s" % (base, entry.name)
        if pkg_name not in sys.modules or not hasattr(sys.modules[pkg_name], "__path__"):
            pp = ModuleType(pkg_name)
            pp.__path__ = [str(entry)]
            pp.__package__ = pkg_name
            sys.modules[pkg_name] = pp

    # ---------- 装载 ----------
    def load(self) -> list[Plugin]:
        """发现 → 过滤启停名单 → 依赖拓扑排序 → 实例化 + setup（逐个故障隔离）。"""
        self._init_scopes()
        found = self.discover()
        wanted = self._enabled_filter()
        by_id: dict[str, type[Plugin]] = {}
        for dirname, cls in found:
            pid = getattr(cls, "id", "") or dirname
            if pid in wanted or (not wanted and dirname not in self._disabled_set()):
                by_id[pid] = cls
            else:
                self.disabled.add(pid)
        # 依赖解析：requires 可指向插件 id 或其 provides
        provider: dict[str, str] = {}      # 服务名/插件id -> 插件id
        for pid, cls in by_id.items():
            provider[pid] = pid
            for s in getattr(cls, "provides", ()) or ():
                provider[s] = pid
        order = self._topo_sort(by_id, provider)
        for pid in order:
            cls = by_id[pid]
            try:
                inst = cls()
                inst.app = self
                if not inst.id:
                    inst.id = pid
                self.registry.current_owner = pid      # 让扩展点归属可查
                try:
                    inst.setup(self)
                    self._register_plugin_specs(inst)
                finally:
                    self.registry.current_owner = ""
                self.plugins.append(inst)
                self.log_msg("插件已装载: %s v%s" % (inst.id, inst.version))
            except Exception as e:
                self.failed[pid] = "setup 失败: %s" % e
                self.log_msg("插件 %s setup 失败（已隔离，不影响其它插件）: %s\n%s" % (
                    pid, e, traceback.format_exc(limit=6)), "error")
        self.emit("plugins.loaded", plugins=[p.id for p in self.plugins],
                  failed=dict(self.failed))
        return self.plugins

    # ---------- 设置作用域 ----------
    def _init_scopes(self) -> None:
        """建作用域服务并注册为 `scopes`（插件在 setup 里即可取用）。

        必须在插件 setup 之前建好：插件要用它解析/登记自己的可覆盖设置项。
        db 可能还没注入（独立进程/单测）——ScopeService 会把课程层降级为空，
        解析仍正确。
        """
        try:
            from kernel.scopes import ScopeService
            if self.registry.has_service("scopes"):
                self.scopes = self.registry.get_service("scopes")
                return
            svc = ScopeService(self.config, db=self.db)
            self.registry.current_owner = "kernel"
            try:
                self.registry.register_service("scopes", svc)
            finally:
                self.registry.current_owner = ""
            self.scopes = svc
        except Exception as e:
            self.scopes = None
            self.log_msg("作用域服务初始化失败（设置仍按全局生效）: %s" % e, "warn")

    def _register_plugin_specs(self, inst: Plugin) -> None:
        """把插件 manifest 里声明的 `scope_specs` 登记进作用域服务。

        additive：单个声明出错只跳过它，绝不连坐插件装载。
        """
        specs = getattr(inst, "scope_specs", ()) or ()
        if not specs or self.scopes is None:
            return
        for spec in specs:
            try:
                self.scopes.register(spec)
            except Exception as e:
                self.log_msg("插件 %s 的设置项声明无效（已跳过）: %s" % (inst.id, e), "warn")

    def _disabled_set(self) -> set[str]:
        meta = self.config.plugins or {}
        return set(meta.get("disabled") or [])

    def _enabled_filter(self) -> set[str]:
        """config.plugins.enabled 非空 = 白名单模式。"""
        meta = self.config.plugins or {}
        return set(meta.get("enabled") or [])

    def _topo_sort(self, by_id: dict[str, type[Plugin]],
                   provider: dict[str, str]) -> list[str]:
        """按 requires 依赖排序；循环依赖/缺失依赖 → 相关插件记 failed 并剔除。"""
        deps: dict[str, set[str]] = {}
        for pid, cls in by_id.items():
            need = set()
            for r in getattr(cls, "requires", ()) or ():
                dep = provider.get(r)
                if dep is None:
                    self.failed[pid] = "缺少依赖: %s" % r
                    self.log_msg("插件 %s 缺少依赖 %s，已禁用" % (pid, r), "error")
                    break
                if dep != pid:
                    need.add(dep)
            else:
                deps[pid] = need
        for pid in list(by_id):
            if pid not in deps:
                by_id.pop(pid, None)
        order: list[str] = []
        state: dict[str, int] = {}   # 0=未访问 1=访问中 2=完成

        def visit(n: str, chain: list[str]):
            st = state.get(n, 0)
            if st == 2:
                return
            if st == 1:
                cycle = " -> ".join(chain + [n])
                raise PluginLoadError("插件循环依赖: %s" % cycle)
            state[n] = 1
            for m in sorted(deps.get(n, ())):
                if m in deps:
                    visit(m, chain + [n])
            state[n] = 2
            order.append(n)

        try:
            for pid in sorted(deps):
                visit(pid, [])
        except PluginLoadError as e:
            self.log_msg(str(e), "error")
        return order

    # ---------- 生命周期 ----------
    def start(self) -> None:
        for p in self.plugins:
            self.registry.current_owner = p.id      # start 也可能注册扩展点
            try:
                p.start(self)
            except Exception as e:
                self.failed[p.id] = "start 失败: %s" % e
                self.log_msg("插件 %s start 失败（已隔离）: %s\n%s" % (
                    p.id, e, traceback.format_exc(limit=6)), "error")
            finally:
                self.registry.current_owner = ""
        self._start_workers()   # P3：启动插件注册的 autostart 驻留 worker
        self._started = True
        self.emit("plugins.started")

    def _start_workers(self):
        """启动 registry 里 autostart=True 的驻留 worker（start(app)，跳过已启动的）。"""
        started = {w.id for w in self._started_workers}
        for spec in self.registry.workers():
            if spec.id in started or not spec.autostart:
                continue
            try:
                spec.start(self)
                self._started_workers.append(spec)
                self.log_msg("worker 已启动: %s" % spec.id, "info")
            except Exception as e:
                self.log_msg("worker %s 启动失败: %s" % (spec.id, e), "error")

    def shutdown(self) -> None:
        for spec in reversed(self._started_workers):
            try:
                spec.stop()
            except Exception as e:
                self.log_msg("worker %s 停止异常: %s" % (spec.id, e), "warn")
        self._started_workers = []
        for p in reversed(self.plugins):
            try:
                p.shutdown(self)
            except Exception as e:
                self.log_msg("插件 %s shutdown 异常: %s" % (p.id, e), "warn")
        self._started = False
        self.emit("plugins.shutdown")

    # ---------- 插件查询 ----------
    def plugin(self, pid: str) -> Optional[Plugin]:
        for p in self.plugins:
            if p.id == pid:
                return p
        return None

    def status(self) -> dict:
        """宿主/诊断用：各插件装载状态一览。"""
        return {
            "loaded": [{"id": p.id, "name": p.name, "version": p.version}
                       for p in self.plugins],
            "disabled": sorted(self.disabled),
            "failed": dict(self.failed),
        }
