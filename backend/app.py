# -*- coding: utf-8 -*-
"""Backend：无 Qt 的后端运行时 —— kernel + plugins 全栈的唯一组装点。

## 为什么单独有这个类

分离前，"组装后端"这段逻辑长在 `main.py` 里，和 Qt 窗口创建缠在一起：

```python
# main.py（旧）
app = QApplication(sys.argv)          # ← 先起 GUI
host = PluginApp(plugins_dir=PLUGINS_DIR)
host.db = Database(_db_path); host.load()
ctrl = host.controller
win = MainWindow(ctrl); tray = Tray(win, ctrl)   # ← 后端能力当天就绑死在窗口上
host.start()
```

后果：**后端没法脱离 GUI 存在**——想跑一次无头扫描、写个脚本批量作答、
或拿后端做接口测试，都得先把 QApplication 建起来。

现在这段搬到 `Backend`：

- 不 import PySide6（`tests/test_backend_api.py` 用 import 钩子强制验证）；
- 不做任何 GUI 决定（不建窗口、不装主题、不吞 `--autostart`）；
- 只给三个入口：`start()` / `stop()` / `api`。

`main.py` 现在只是"建 QApplication + 建 Backend + 把 api 交给窗口"，
是这一段的三行胶水；`python -m backend` 则完全跳过 Qt。

## 生命周期

    Backend(...)  构造：只读配置、建 Database、PluginApp.load() 装插件
    start()       启动：跑各插件 start() 钩子 + 拉起驻留 worker（提醒/监视）
    stop()        停止：Controller.shutdown() + 宿主 shutdown()（可重复调用）
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional

from kernel.app import PluginApp
from kernel.config import load_config
from kernel.db import Database
from kernel.paths import BASE_DIR, PLUGINS_DIR, resolve_db_path

from backend.api import HomeworkAPI
from backend.events import BackendEvents


def _abs_db_path(cfg, override: str | Path | None = None) -> str:
    """把 storage.db_path 解析成最终库路径（相对项目根 → 绝对）。

    统一走 `kernel.paths.resolve_db_path`：环境变量覆盖 `DSH_DB_PATH` 与
    "测试不得打开生产库"的护栏都在那一处收口，避免多套口径各解析各的。
    """
    raw = override if override is not None else cfg.get("storage", "db_path", default="data/app.db")
    return resolve_db_path(raw)


class Backend:
    """后端运行时。构造即完成插件装配；`start()` 后业务能力全部可用。"""

    def __init__(self, config_path: str | Path | None = None,
                 plugins_dir: str | Path | None = None,
                 db_path: str | Path | None = None,
                 config=None):
        # 1) 配置：显式路径 > 注入的 AppConfig > 项目默认 config.yaml
        if config is not None:
            self.config = config
        elif config_path:
            self.config = load_config(Path(config_path))
        else:
            self.config = load_config()

        # 2) 宿主：装插件（setup 阶段各插件注册服务与扩展点）
        self.host = PluginApp(config=self.config,
                              plugins_dir=Path(plugins_dir) if plugins_dir else PLUGINS_DIR)
        self.host.db = Database(_abs_db_path(self.config, db_path))
        self.host.load()

        # 3) 控制器：controller 插件正常应已挂上 app.controller；装失败则退化自建
        self.controller = getattr(self.host, "controller", None)
        if self.controller is None:
            from plugins.controller.service import Controller
            self.controller = Controller(app=self.host)
            self.host.controller = self.controller
            self.host.log_msg("controller 插件未装载，已退化为独立 Controller", "warn")

        # 4) 事件流 + 门面：前端只认 api
        self.events = BackendEvents(on_error=self._on_bus_error)
        self.api = HomeworkAPI(self.controller, events=self.events,
                               on_error=self._on_api_error)
        self.api.wire()

        self._started = False
        self._stopped = False

    # ---------- 生命周期 ----------
    def start(self) -> "Backend":
        """启动：插件 start() 钩子 + 驻留 worker（提醒/状态监视）。"""
        if self._started:
            return self
        self.host.start()
        self._started = True
        return self

    def stop(self) -> None:
        """停止：控制器 + 宿主。可重复调用，绝不抛。"""
        if self._stopped:
            return
        self._stopped = True
        try:
            self.api.shutdown()
        except Exception as e:
            self._on_api_error("backend.stop.api", e)
        try:
            self.host.shutdown()
        except Exception as e:
            self._on_api_error("backend.stop.host", e)
        self._started = False

    # 兼容 with 语句（脚本/测试里最省心的用法）
    def __enter__(self) -> "Backend":
        return self.start()

    def __exit__(self, *_exc) -> None:
        self.stop()

    # ---------- 自述 ----------
    def status(self) -> dict:
        """后端健康快照（headless 自检 / 诊断包 / 前端启动横幅都用它）。"""
        st = {"started": self._started, "db": str(getattr(self.host.db, "path", "")),
              "config": str(getattr(self.config, "path", "")),
              "plugins": self.host.status()}
        try:
            st["api"] = self.api.describe()
        except Exception as e:
            st["api"] = {"error": str(e)}
        return st

    def problems(self) -> list:
        """可供人读的"哪儿不对"清单（空 = 后端完全健康）。"""
        out: list[str] = []
        st = self.host.status()
        failed = st.get("failed") or {}
        for pid, why in failed.items():
            out.append("插件 %s 装载失败：%s" % (pid, why))
        if not st.get("loaded"):
            out.append("没有任何插件装载成功（plugins/ 目录不对？）")
        if getattr(self.host, "controller", None) is None:
            out.append("controller 插件未装载（已退化自建，功能可能不全）")
        try:
            if not self.api.llm_ready():
                out.append("大模型未配置（自动作答/报告不可用，其余功能正常）")
        except Exception:
            pass
        return out

    # ---------- 内部 ----------
    def _on_bus_error(self, where: str, exc: Exception) -> None:
        try:
            self.host.log_msg("后端事件异常 %s: %s" % (where, exc), "error")
        except Exception:
            pass

    def _on_api_error(self, where: str, exc: Exception) -> None:
        try:
            self.host.log_msg("后端调用异常 %s: %s" % (where, exc), "error")
        except Exception:
            pass

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return "<Backend started=%s plugins=%d>" % (
            self._started, len(getattr(self.host, "plugins", ()) or ()))


def create_backend(**kwargs: Any) -> Backend:
    """一行拿到可直接用的后端（headless 脚本/测试最常用）。"""
    return Backend(**kwargs)


__all__ = ["Backend", "create_backend"]
