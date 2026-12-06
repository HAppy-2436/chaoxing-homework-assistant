# -*- coding: utf-8 -*-
"""P3 插件设置页 → SettingsDialog 回归（offscreen）。

A. 无 registry：只有内置 10 页（个人信息/课程设置/账号与登录/大模型/作答策略/提醒与监视/材料与文档/高级/界面与交互/插件）；
B. 有 registry + 注册页：插件页追加为标签，内容为 factory 产出的 widget，
   load() 被调用、apply() 在保存时被调用并收集变更说明；
C. 注册页抛异常时只跳过该页，不打断设置对话框（其余页仍在）。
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

from PySide6.QtWidgets import QWidget

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


class Section:
    def __init__(self, d):
        self.d = d

    def get(self, k, default=None):
        return self.d.get(k, default)

    def __getattr__(self, name):
        try:
            return self.d[name]
        except KeyError:
            raise AttributeError(name)


class FakeCfg:
    def __init__(self):
        self.d = {
            "account": {"login_mode": "semi", "username": "u", "password": "p",
                        "save_session": True},
            "llm": {"base_url": "https://api.example.com/v1", "api_key": "k",
                    "model": "m1", "temperature": 0.7, "prompt_style": "student"},
            "humanize": {"choice_accuracy": 0.85, "choice_random_when_unsure": False,
                         "fill_allow_omit": True, "fill_style": "student",
                         "action_delay_ms": [300, 1200], "answer_delay_ms": [800, 2500],
                         "unsure_threshold": 0.4},
            "reminder": {"enable": True, "notify_new_tasks": False,
                         "quiet_hours": [23, 7], "check_interval_min": 10,
                         "rules": [{"name": "r1", "notify_hours": [24, 6, 1]}]},
            "status_watch": {"enabled": True, "confirm_steps": "30,120,300,900",
                             "deadline_hours": 24, "interval_minutes": 15,
                             "full_scan_minutes": 120, "quiet_hours": "0,7",
                             "max_pages_per_round": 3},
            "solver": {"skip_on_uncertain": True, "review_before_submit": True},
            "ssh": {"auth": "key", "host": "", "port": 22, "user": "",
                    "password": "", "key_filename": "", "lab_command": ""},
            "selectors": {},
        }

    @property
    def humanize(self):
        return Section(self.d["humanize"])

    @property
    def reminder(self):
        return Section(self.d["reminder"])

    @property
    def solver(self):
        return Section(self.d["solver"])

    @property
    def ssh(self):
        return Section(self.d["ssh"])

    @property
    def selectors(self):
        return self.d["selectors"]

    def get(self, *keys, default=None):
        v = self.d
        for k in keys:
            if not isinstance(v, dict) or k not in v:
                return default
            v = v[k]
        return v

    def set(self, *kv):
        pass

    def save(self):
        return True


class FakeRegistry:
    def __init__(self, pages):
        self._pages = pages

    def settings_pages(self):
        return list(self._pages)


def make_page(title, loaded, applied, bad=False):
    def factory(_app):
        if bad:
            raise RuntimeError("broken factory")
        if callable(loaded):
            loaded.append("factory." + title)
        return _Page(_Widget(title), applied)
    return _Spec(title, factory)


class _Spec:
    def __init__(self, title, factory, group="插件", order=50):
        self.id = title
        self.title = title
        self.group = group
        self.order = order
        self.factory = factory


class _Page:
    def __init__(self, w, applied):
        self._w = w
        self._applied = applied

    def widget(self):
        return self._w

    def load(self):
        self._w._loaded = True

    def apply(self):
        if isinstance(self._applied, list):
            self._applied.append(self._w.title)
            return ["已应用: " + self._w.title]
        return []


class _Widget(QWidget):
    def __init__(self, title, parent=None):
        super().__init__(parent)
        self.title = title


def main():
    from PySide6.QtWidgets import QApplication, QTabWidget
    from ui.settings import SettingsDialog
    app = QApplication.instance() or QApplication([])

    print("== A. 无 registry：仅内置 10 页 ==")
    dlg = SettingsDialog(FakeCfg())
    app.processEvents()
    tabs = dlg.tabs
    check("是 QTabWidget", isinstance(tabs, QTabWidget))
    n = tabs.count()
    check("内置 10 页", n == 10, [tabs.tabText(i) for i in range(n)])
    check("无插件页", getattr(dlg, "plugin_pages", []) == [])

    print("== B. 有 registry + 注册页 ==")
    loaded, applied = [], []
    reg = FakeRegistry([
        make_page("插件设置", loaded, applied),
    ])
    dlg2 = SettingsDialog(FakeCfg(), registry=reg, app="FAKEAPP")
    app.processEvents()
    tabs2 = dlg2.tabs
    n2 = tabs2.count()
    check("内置页仍在(前 10)", n2 == 10 + 1, [tabs2.tabText(i) for i in range(n2)])
    check("插件页追加为标签", n2 > 5 and any(tabs2.tabText(i) == "插件设置" for i in range(n2)),
          [tabs2.tabText(i) for i in range(n2)])
    check("已注册插件页对象", len(dlg2.plugin_pages) == 1, dlg2.plugin_pages)
    # 验证 widget() 被接入（页面对象已构造）
    check("factory 被调用(页面对象存在)", dlg2.plugin_pages[0][1] is not None)

    print("== C. 保存时 apply() 被调用并收集变更说明 ==")
    dlg2._apply_plugin_pages()
    app.processEvents()
    check("apply 被调用", bool(applied), applied)
    check("收集到变更说明", any("插件设置" in x for x in dlg2.applied_notes), dlg2.applied_notes)

    print("== D. 异常页只跳过，不打扰设置 ==")
    reg3 = FakeRegistry([
        make_page("好页", loaded, applied),
        make_page("坏页", loaded, applied, bad=True),
    ])
    dlg3 = SettingsDialog(FakeCfg(), registry=reg3, app=None)
    app.processEvents()
    tabs3 = dlg3.tabs
    names = [tabs3.tabText(i) for i in range(tabs3.count())]
    check("好页被接入", "好页" in names, names)
    check("坏页被跳过(无坏页标签)", "坏页" not in names, names)
    check("内置页不受影响",
          names[:10] == ["个人信息", "课程设置", "账号与登录", "大模型", "作答策略", "提醒与监视",
                         "材料与文档", "高级", "界面与交互", "插件"], names)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()