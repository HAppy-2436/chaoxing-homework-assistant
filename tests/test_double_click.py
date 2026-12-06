# -*- coding: utf-8 -*-
"""双击作业行的行为：可配置 + 文案与代码同源（offscreen，不联网）。

## 为什么会有这个文件

用户问：「双击任务的行为到底是啥？请改成允许设置页自定义」。

查下来发现**文档与代码长期不一致**：实际行为一直是**执行「下一步」**
（`_on_row_double_clicked` → `_on_next_step`），但三处都写成了"查看内容"：
shell 的界面示意图、`_show_task_content` 的 docstring、README。

所以这里锁两件事：
A. 五种可配行为各自分发到正确的动作；
B. 「文案与代码同源」—— 设置页下拉的文案取自 `MainWindow.DOUBLE_CLICK_CHOICES`，
   并且界面示意图不再声称"双击=看内容"（防止文档再漂移）。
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
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("DSH_TEST_MODE", "1")

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)) if detail and not cond else ""))


class StubCtrl:
    """真 `AppConfig` + 假 profile。

    用真 AppConfig 是因为整套设置页（作答/提醒/…）要读 `cfg.humanize` 等属性；
    用假 profile 是因为 `SettingsDialog._save()` 会走 `profile.save()` →
    写真实 `data/profile.yaml` —— 测试绝不能碰真实文件。
    """

    def __init__(self):
        from kernel.config import AppConfig
        self.cfg = AppConfig(raw={})

    def is_busy(self):
        return False

    def job_status(self):
        return {"busy": False, "label": "", "progress": "", "queued": 0}

    def task_progress(self, task_id):
        return (0, 0)

    def start_status_watch(self):
        pass

    def load_cached_tasks(self):
        return []

    @property
    def classifier(self):
        from plugins.classifier.service import Classifier
        if not hasattr(self, "_clf"):
            self._clf = Classifier()
        return self._clf

    # ---- 设置页需要的最小接口（全都不落真实文件）----
    def profile(self):
        from types import SimpleNamespace
        if not hasattr(self, "_pf"):
            self._pf = SimpleNamespace(name="", student_id="", college="", major="",
                                       klass="", phone="", courses=[],
                                       save=lambda: True)
        return self._pf

    def new_course(self, **kw):
        return dict(kw)

    def autostart_enabled(self):
        return False

    def set_autostart(self, on):
        self.autostart_called = bool(on)
        return True

    def plugin_catalog(self):
        return []

    def plugin_commands(self):
        return []

    def plugin_settings_pages(self):
        return []

    def plugin_tray_actions(self):
        return []

    def test_notify(self):
        return True


def main():
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import Qt
    app = QApplication.instance() or QApplication([])
    from backend import HomeworkAPI
    from kernel.models import Task, TaskStatus
    from ui.main_window import MainWindow

    ctrl = StubCtrl()
    win = MainWindow(HomeworkAPI(ctrl))
    win._set_tasks([Task(task_id="D1", course_name="课", title="选择题作业",
                         status=TaskStatus.NOT_STARTED)])
    for _ in range(6):
        app.processEvents()

    print("== A. 取值表：唯一来源，设置页与代码同源 ==")
    choices = MainWindow.DOUBLE_CLICK_CHOICES
    keys = [k for k, _l, _t in choices]
    check("五种可选行为", len(choices) == 5, keys)
    check("键名集合正确",
          keys == ["next", "detail", "browser", "oneclick", "none"], keys)
    check("每项都带文案与说明", all(l and t for _k, l, t in choices))
    check("默认值是 next（保持既有行为，不偷偷改）",
          MainWindow._DOUBLE_CLICK_DEFAULT == "next", MainWindow._DOUBLE_CLICK_DEFAULT)

    print("== B. 分发：每种设置都打到正确的动作 ==")
    fired = []
    win._on_next_step = lambda: fired.append("next")
    win._show_task_content = lambda *a: fired.append("detail")
    win._on_view_task = lambda *a: fired.append("browser")
    win._m_one_click = lambda: fired.append("oneclick")

    item = win.table.item(0, 0)
    check("表格里有可双击的行", item is not None)

    def dbl(value):
        fired.clear()
        ctrl.cfg.raw = {}
        if value is not None:
            ctrl.cfg.set("ui", "double_click", value)
        win._on_row_double_clicked(item)
        app.processEvents()
        return list(fired)

    check("未设置 → 默认执行「下一步」", dbl(None) == ["next"], dbl(None))
    check("next → 下一步", dbl("next") == ["next"])
    check("detail → 查看作业内容", dbl("detail") == ["detail"])
    check("browser → 打开原网页", dbl("browser") == ["browser"])
    check("oneclick → 一键完成", dbl("oneclick") == ["oneclick"])
    check("none → 什么都不做", dbl("none") == [], dbl("none"))
    check("认不出的值 → 回落默认（配置被手改坏也不炸）",
          dbl("这是乱填的") == ["next"], dbl("这是乱填的"))
    check("空值 → 回落默认", dbl("") == ["next"], dbl(""))

    print("== C. 设置页：下拉项来自同一张表，保存能落盘 ==")
    from ui.settings import SettingsDialog
    dlg = SettingsDialog(ctrl.cfg, api=HomeworkAPI(ctrl))
    labels = [dlg.double_click.itemText(i) for i in range(dlg.double_click.count())]
    check("下拉项数 = 取值表项数", len(labels) == len(choices), labels)
    check("下拉文案逐条来自 DOUBLE_CLICK_CHOICES",
          labels == [l for _k, l, _t in choices], labels)
    # 选一项 → 保存 → 写进 ui.double_click
    idx = [k for k, _l, _t in choices].index("detail")
    dlg.double_click.setCurrentIndex(idx)
    dlg._save()
    check("保存写入 ui.double_click=detail",
          ctrl.cfg.get("ui", "double_click", default=None) == "detail",
          ctrl.cfg.get("ui", "double_click", default=None))
    check("保存后双击行为确实变了（端到端）",
          dbl("detail") == ["detail"])

    print("== D. 启动自动扫描：有界面了，且默认值与实际行为一致 ==")
    dlg2 = SettingsDialog(ctrl.cfg, api=HomeworkAPI(ctrl))
    check("有「启动后自动登录并扫描」开关", hasattr(dlg2, "auto_scan"))
    # 键缺失时，main_window._auto_start 用 default=True（即会扫）；
    # 设置页必须显示同一个默认，否则会出现"没勾却在扫"的鬼状态。
    import inspect
    src = inspect.getsource(MainWindow._auto_start)
    check("程序侧默认是 True", "default=True" in src, src[:120])
    ctrl.cfg.raw = {}
    dlg3 = SettingsDialog(ctrl.cfg, api=HomeworkAPI(ctrl))
    check("键缺失时设置页也显示勾选（与程序侧一致）", dlg3.auto_scan.isChecked())
    check("没有编造死开关 startup.show_window",
          "show_window" not in (ctrl.cfg.get("startup", default={}) or {}))

    print("== E. 文案不再与代码漂移 ==")
    shell_src = (ROOT / "ui" / "shell.py").read_text(encoding="utf-8")
    check("界面示意图不再写『双击=看内容』", "双击=看内容" not in shell_src)
    check("空状态文案说明双击可配置", "界面与交互" in shell_src)
    mw_src = (ROOT / "ui" / "main_window.py").read_text(encoding="utf-8")
    check("_show_task_content 的 docstring 不再谎称『双击任务』",
          '"双击任务：查看爬下来的内容' not in mw_src)
    check("双击处理函数 docstring 写明默认=下一步",
          "默认 = 执行该任务当前的『下一步』" in mw_src)
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    check("README 不再说双击=查看作业内容",
          "双击 = 查看作业内容" not in readme and "双击=查看作业内容" not in readme)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
