# -*- coding: utf-8 -*-
"""托盘瘦身契约（用户取舍 A）。

**改版说明**：原先是"托盘消费插件扩展点（registry.tray_actions）"，
把 diagnostics 的「导出诊断包」等插件动作并进托盘。审计发现托盘 8 项里
6 项与齿轮重复，是"菜单乱"的主要来源，于是托盘只保留"窗口/进程"级的 4 项：

    今日待办(N) · 显示主界面 · 暂停监视 · 退出

插件贡献的托盘动作**不再并入**（它的家在「插件 ▸」）。
本文件锁住这个契约：无论有没有宿主、有没有插件贡献，托盘恒为这 4 项。
"""
from __future__ import annotations
import os
import sys
import pathlib

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from types import SimpleNamespace

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


class FakeCfg:
    def __init__(self):
        self.d = {}

    def get(self, *keys, default=None):
        v = self.d
        for k in keys:
            if not isinstance(v, dict) or k not in v:
                return default
            v = v[k]
        return v

    def set(self, *keys_and_value):
        *keys, val = keys_and_value
        v = self.d
        for k in keys[:-1]:
            v = v.setdefault(k, {})
        v[keys[-1]] = val

    def save(self):
        return True


class StubCtrl:
    """无宿主：没有 app 属性 → 托盘不应接入任何插件项。"""

    def __init__(self):
        self.cfg = FakeCfg()
        self.llm = SimpleNamespace(ready=False)
        self.reminder = SimpleNamespace(test_notify=lambda: True)
        self.watcher = SimpleNamespace(cfg={"enabled": True})

    def start_status_watch(self):
        pass

    def is_busy(self):
        return False

    def job_status(self):
        return {"busy": False, "label": "", "progress": "", "queued": 0}

    def task_progress(self, task_id):
        return (0, 0)

    def shutdown(self):
        pass


def main():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import tempfile
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])

    from ui.main_window import MainWindow
    from backend import HomeworkAPI
    from ui.tray import Tray

    CANON = ["今日待办(0)", "显示主界面", "暂停监视", "退出"]

    print("== A. 无宿主：托盘恒为 4 项 ==")
    win0 = MainWindow(HomeworkAPI(StubCtrl()))
    app.processEvents()
    tray0 = Tray(win0, HomeworkAPI(StubCtrl()))
    app.processEvents()
    texts0 = [a.text() for a in tray0.menu.actions() if not a.isSeparator()]
    check("托盘就是这 4 项", texts0 == CANON, repr(texts0))

    print("== B. 有宿主：插件托盘动作进菜单且可触发 ==")
    from kernel.app import PluginApp
    from kernel.paths import PLUGINS_DIR
    from kernel.db import Database
    host = PluginApp(plugins_dir=PLUGINS_DIR)
    host.db = Database(tempfile.mktemp(suffix=".db"))
    host.load()
    check("插件装载无失败", not host.failed, str(host.failed))
    ctrl = getattr(host, "controller", None)
    check("宿主暴露 controller", ctrl is not None)

    win = MainWindow(HomeworkAPI(ctrl))
    app.processEvents()
    tray = Tray(win, HomeworkAPI(ctrl))
    win.tray = tray
    app.processEvents()
    texts = [a.text() for a in tray.menu.actions() if not a.isSeparator()]
    check("有宿主时托盘仍是那 4 项（插件的托盘贡献不再并入）",
          texts == CANON, repr(texts))
    check("插件的「导出诊断包」不进托盘（它的家在 插件 ▸）",
          "导出诊断包" not in texts, repr(texts))
    # 插件托盘扩展点还在注册表里（内核能力没删），只是托盘不再消费它 —— 这点要说清
    try:
        n_contrib = len(host.registry.tray_actions())
    except Exception:
        n_contrib = 0
    check("内核的托盘扩展点仍然存在（只是 UI 不再并入）", n_contrib >= 1, n_contrib)

    print("== C. 插件的托盘贡献不会污染托盘（哪怕它是坏的）==")
    from kernel.registry import TrayAction

    def boom(window, ctrl_):
        raise RuntimeError("plugin-action-boom")
    host.registry.register_tray_action(TrayAction(id="t.boom", label="坏动作",
                                                  handler=boom, order=99))
    tray2 = Tray(win, HomeworkAPI(ctrl))
    app.processEvents()
    texts2 = [a.text() for a in tray2.menu.actions() if not a.isSeparator()]
    check("坏动作也不进托盘", "坏动作" not in texts2, repr(texts2))
    check("托盘仍恒为那 4 项", texts2 == CANON, repr(texts2))

    try:
        ctrl.shutdown()
        host.shutdown()
    except Exception:
        pass

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
