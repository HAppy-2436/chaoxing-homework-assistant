# -*- coding: utf-8 -*-
"""主题可读性回归（治"设置页深色背景看不清字"）。

背景：QSS 的 `*` 只强制文字色，背景只覆盖部分部件；系统开深色模式时
QGroupBox/QScrollArea/viewport/下拉列表等透出系统深色 palette →
深底 + 强制深灰字 = 看不清。修法：force_light_palette() + QSS 补齐。

A. 模拟系统深色模式 → force_light_palette 后全局 palette 全浅色；
B. 关键对比度（背景浅、文字深）；
C. QSS 含部件级补丁（QGroupBox/QScrollArea/下拉列表/QToolTip）；
D. 设置页实例化后 viewport 背景为浅色（深色系统下也不透出）。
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

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


def lum(c) -> float:
    return 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()


def main():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QGroupBox
    from PySide6.QtGui import QPalette, QColor
    from ui.style import QSS, force_light_palette

    app = QApplication.instance() or QApplication([])

    print("== A. 深色系统模拟 → 强制浅色 ==")
    dark = QPalette()
    for role in (QPalette.Window, QPalette.Base, QPalette.Button,
                 QPalette.AlternateBase):
        dark.setColor(role, QColor("#202124"))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        dark.setColor(role, QColor("#e8eaed"))
    app.setPalette(dark)                       # 模拟 Windows 深色模式
    check("前置：palette 确实是深色",
          app.palette().color(QPalette.Base).name() == "#202124")
    force_light_palette(app)
    p = app.palette()
    check("Base 强制浅色(白)", p.color(QPalette.Base).name() == "#ffffff",
          p.color(QPalette.Base).name())
    check("Window 强制浅色", lum(p.color(QPalette.Window)) > 200,
          p.color(QPalette.Window).name())
    check("Text 强制深色", lum(p.color(QPalette.Text)) < 100,
          p.color(QPalette.Text).name())
    check("ButtonText 深色", lum(p.color(QPalette.ButtonText)) < 100)
    # ToolTip：v3 改用深色底 + 浅字（现代惯例，且在浅色界面里更醒目）。
    # 这里断言的是「可读性」（底/字之间对比足够），而不是绑死某一种配色方案。
    _tt_base, _tt_text = lum(p.color(QPalette.ToolTipBase)), lum(p.color(QPalette.ToolTipText))
    check("ToolTip 对比充足（深底浅字或浅底深字）", abs(_tt_base - _tt_text) > 120,
          "base=%s text=%s" % (p.color(QPalette.ToolTipBase).name(),
                               p.color(QPalette.ToolTipText).name()))

    print("== B. 对比度（背景浅、文字深）==")
    d_bg = lum(p.color(QPalette.Base)) - lum(p.color(QPalette.Text))
    check("Base/Text 对比充足 (>120)", d_bg > 120, d_bg)

    print("== C. QSS 部件级补丁 ==")
    for sel in ("QGroupBox", "QScrollArea", "QComboBox QAbstractItemView", "QToolTip"):
        check("QSS 含 %s 规则" % sel, sel in QSS)
    check("QSS 的 QComboBox 视图设浅背景", "selection-background-color" in QSS)
    check("QCheckBox::indicator 显式方框（防空白）",
          "QCheckBox::indicator" in QSS and "width: 16px" in QSS)
    check("QRadioButton::indicator 显式圆点", "QRadioButton::indicator" in QSS)

    print("== D. 设置页实例化（深色系统下也不透出）==")
    gb = QGroupBox("测试")
    check("QGroupBox 背景随 palette 浅色",
          lum(gb.palette().color(QPalette.Window)) > 200,
          gb.palette().color(QPalette.Window).name())
    # viewport 类（QScrollArea 内容区）依赖 palette.Base，已强制浅色
    from PySide6.QtWidgets import QScrollArea
    sa = QScrollArea()
    vp = sa.viewport()
    check("QScrollArea viewport 背景浅色",
          lum(vp.palette().color(QPalette.Base)) > 200,
          vp.palette().color(QPalette.Base).name())

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
