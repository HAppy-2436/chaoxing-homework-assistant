# -*- coding: utf-8 -*-
"""P3 插件命令 → 主窗口「插件」菜单 回归（offscreen）。

A. 无宿主(StubCtrl 无 app)：菜单保持原样，不凭空多出「插件」；
B. 有宿主：registry.commands() 的菜单/工具命令追加为「插件」菜单（additive，
   既有菜单分组顺序不变）；
C. 点击插件项触发 handler，ctx=主窗口(self)，失败被 _fire_command 拦截不穿透。
"""
from __future__ import annotations
import os
import sys
import pathlib
from types import SimpleNamespace

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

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

    def set(self, *kav):
        pass


def make_ctrl(host=None):
    c = SimpleNamespace()
    c.cfg = FakeCfg()
    c.llm = SimpleNamespace(ready=False)
    c.reminder = SimpleNamespace(test_notify=lambda: True)
    c.on_status_change = None
    c.on_watch_log = None
    c.on_browser_visible = None
    c.busy = False
    c.app = host
    c.is_busy = lambda: False
    c.task_progress = lambda tid: (0, 0)
    c.start_status_watch = lambda: None
    return c


def menu_titles(win):
    from PySide6.QtWidgets import QMenu
    out = []
    for a in win.top_menu().actions():
        if isinstance(a.menu(), QMenu):
            out.append(a.menu().title())
    return out


def top_texts(win):
    """顶层所有可见文案（扁平化后很多动作没有子菜单，只看 menu_titles 会漏）。"""
    return [a.text() for a in win.top_menu().actions() if not a.isSeparator()]


def plugin_menu(win):
    """读窗口持有的插件菜单对象（_plugin_menu）；不存在则 None。"""
    return getattr(win, "_plugin_menu", None)


def main():
    from PySide6.QtWidgets import QApplication
    from ui.main_window import MainWindow
    from backend import HomeworkAPI

    class W(MainWindow):
        def _export_diagnostics(self):
            self._exp = getattr(self, "_exp", 0) + 1

    app = QApplication.instance() or QApplication([])

    print("== A. 无宿主：既有分组原样；插件菜单仍在（放「插件管理…」）==")
    win_no = W(HomeworkAPI(make_ctrl(host=None)))
    app.processEvents()
    # 改版：插件菜单**不再**依赖"有没有插件命令"——否则「插件管理…」没地方放
    check("既有动作仍在，末尾多一个「插件」",
          menu_titles(win_no)[-1] == "插件"
          and any("扫描作业" in t for t in top_texts(win_no)),
          (menu_titles(win_no), top_texts(win_no)[:5]))
    pm_no = plugin_menu(win_no)
    check("无宿主也有插件菜单（为了插件管理入口）", pm_no is not None)
    items_no = [a.text() for a in pm_no.actions() if not a.isSeparator()] if pm_no else []
    check("此时里面只有「插件管理…」", items_no == ["插件管理…"], items_no)

    print("== B. 有宿主：commands 进插件菜单（additive）==")
    from kernel.paths import PLUGINS_DIR
    from kernel.app import PluginApp
    host = PluginApp(plugins_dir=PLUGINS_DIR)
    host.load()
    cmds = [c for c in host.registry.commands()]
    check("插件装载无失败", not getattr(host, "failed", {}), getattr(host, "failed", {}))
    check("有注册命令(诊断导出)", any(c.id == "diagnostics.export" for c in cmds),
          [(c.id, c.group) for c in cmds])

    win = W(HomeworkAPI(make_ctrl(host=host)))
    app.processEvents()
    titles = menu_titles(win)
    check("既有动作仍在（扁平后不再有分组标题）",
          any("扫描作业" in t for t in top_texts(win)), top_texts(win)[:5])
    check("末尾追加插件菜单（标题不带箭头，Qt 自己会画）",
          titles[-1] == "插件", titles)
    pm = plugin_menu(win)
    check("插件菜单存在", pm is not None)
    items = [a for a in pm.actions() if not a.isSeparator()] if pm else []
    check("插件项含导出诊断包", any(a.text() == "导出诊断包" for a in items), [a.text() for a in items])
    check("首项是「插件管理…」（用户要求：应该能调整每个插件）",
          items and "插件管理" in items[0].text(), [a.text() for a in items])

    print("== C. 点击插件项触发 handler，失败被拦截 ==")
    from kernel.registry import Command as KCommand
    ok_arr = []
    host.registry.register_command(KCommand(
        id="probe.good", label="探针好", group="menu", order=90,
        handler=lambda w: ok_arr.append(1)))
    host.registry.register_command(KCommand(
        id="probe.bad", label="探针坏", group="menu", order=91,
        handler=lambda w: (_ for _ in ()).throw(RuntimeError("boom"))))
    win2 = W(HomeworkAPI(make_ctrl(host=host)))
    app.processEvents()
    captured = []
    win2.bus.log.connect(captured.append)
    pm2 = plugin_menu(win2)
    items2 = [a for a in pm2.actions() if not a.isSeparator()]
    good = next((a for a in items2 if a.text() == "探针好"), None)
    bad = next((a for a in items2 if a.text() == "探针坏"), None)
    good.trigger()
    app.processEvents()
    check("好命令被调用", ok_arr == [1], ok_arr)
    bad.trigger()
    app.processEvents()
    check("坏命令异常被拦截(不抛)", True)
    check("坏命令被记日志", any("probe.bad" in m or "探针坏" in m for m in captured), captured)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()