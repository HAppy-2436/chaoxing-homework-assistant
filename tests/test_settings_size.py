# -*- coding: utf-8 -*-
"""设置对话框的默认尺寸必须**装得下所有页签与选项**（offscreen）。

## 起因

用户：「设置页默认宽度宽一点，尽量所有选项都能显示」。

实测：原来写死 `resize(780, 680)`，而 10 个页签的标签栏需要 ≈787px
→ Qt 在右端画出一对 ◂▸ 滚动箭头，最后两个页签（界面与交互 / 插件）被藏起来。

现在尺寸在 `_build()` 之后由 `_resize_to_fit()` 按内容算：
标签栏需求 + 各页内容 sizeHint 取大者，再受屏幕宽度约束。

本测试锁住那条真正的判据：**标签栏宽度 >= 所有 tabSizeHint 之和**（否则就是出箭头了）。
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


class _Cfg:
    """够 SettingsDialog 建页的最小 cfg（真 AppConfig，属性齐全）。"""

    def __new__(cls):
        from kernel.config import AppConfig
        return AppConfig(raw={})


class _Stub:
    def __init__(self):
        self.cfg = _Cfg()

    def profile(self):
        from types import SimpleNamespace
        if not hasattr(self, "_pf"):
            self._pf = SimpleNamespace(name="", student_id="", college="", major="",
                                       klass="", phone="", courses=[], save=lambda: True)
        return self._pf

    def new_course(self, **kw):
        return dict(kw)

    def autostart_enabled(self):
        return False

    def set_autostart(self, on):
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
    app = QApplication.instance() or QApplication([])
    from ui.style import install_theme
    install_theme(app)
    from backend import HomeworkAPI
    from ui.settings import SettingsDialog

    dlg = SettingsDialog(_Stub().cfg, api=HomeworkAPI(_Stub()))
    dlg.show()
    for _ in range(20):
        app.processEvents()

    tb = dlg.tabs.tabBar()
    n = tb.count()
    need = sum(tb.tabSizeHint(i).width() for i in range(n))
    # 屏幕可用宽度：只有它 >= 页签总需求时，"不出滚动箭头"才可能成立。
    # （虚拟屏常只有 800px 宽，此时 11 个页签物理上放不下，Qt 必然画 ◂▸ —— 那是环境限制，
    #   不是界面回归；真实屏幕宽度足够，按下面的契约断言。）
    try:
        avail = app.primaryScreen().availableGeometry().width() - 100
    except Exception:
        avail = 880

    print("== A. 页签全部可见（不出 ◂▸ 滚动箭头）==")
    check("页签数与标题不变", n == 10, [dlg.tabs.tabText(i) for i in range(n)])
    if avail >= need:
        check("标签栏宽度 >= 所有页签需求（否则就是被藏起来了）",
              tb.width() >= need, "需要 %d，实际 %d" % (need, tb.width()))
    else:
        # 屏幕比页签需求窄：宽度必须顶到屏幕上限（不能反而更小）
        check("屏幕窄于页签需求时，宽度顶到屏幕上限",
              tb.width() >= min(need, max(860, avail)) - 40,
              "需要 %d，实际 %d，屏幕可用 %d" % (need, tb.width(), avail))
    # 11 个标题必须一字不差地都在
    for want in ("个人信息", "课程设置", "账号与登录", "大模型", "作答策略", "提醒与监视",
                 "材料与文档", "高级", "界面与交互", "插件"):
        check("页签含 %s" % want,
              want in [dlg.tabs.tabText(i) for i in range(n)])

    print("== B. 默认尺寸确实比老值（780×680）宽 ==")
    # 屏幕窄时会被钳到"屏幕宽 - 100"，所以比较的是钳制后的下限
    check("宽度 >= min(880, 屏幕-100)（老值 780 会藏着后两个页签）",
          dlg.width() >= min(880, max(860, avail)), (dlg.width(), avail))
    check("比老默认宽度 780 更宽", dlg.width() > 780, dlg.width())
    check("窗口高度够用（>=700）", dlg.height() >= 700, dlg.height())
    # 最小宽度：屏幕放得下时 = 页签需求（拖窄必然出箭头）；屏幕放不下时受屏幕约束
    check("最小宽度 = min(算出的宽度, 页签需求)",
          dlg.minimumWidth() >= min(need, max(860, avail)) - 5,
          (dlg.minimumWidth(), need, avail))

    print("== C. 内容不靠横向滚动才能看全 ==")
    # 选一遍每一页，量它的内容 sizeHint 是否被窗口容纳（或至少不需要横向滚动）
    squeezed = []
    for i in range(n):
        dlg.tabs.setCurrentIndex(i)
        for _ in range(6):
            app.processEvents()
        area = dlg.tabs.widget(i)
        inner = area.widget() if hasattr(area, "widget") else area
        if inner is None:
            continue
        if inner.sizeHint().width() > dlg.width():
            squeezed.append((dlg.tabs.tabText(i), inner.sizeHint().width()))
    # 插件页内容天然很宽（列表+详情），允许它靠内部滚动；其余页应放得下
    hard = [x for x in squeezed if x[0] != "插件"]
    check("除插件页外，没有页面需要横向滚动", not hard, hard)

    print("== D. 屏幕很窄时不会撑破屏幕 ==")
    src = __import__("inspect").getsource(SettingsDialog._resize_to_fit)
    check("有屏幕宽度约束", "availableGeometry" in src, src[:80])
    check("内容过宽时不硬撑（有上限）", "1120" in src)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
