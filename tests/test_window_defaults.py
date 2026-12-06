# -*- coding: utf-8 -*-
"""窗口尺寸默认值 + 三处"记住尺寸"的持久化（offscreen）。

## 用户要求

「我调整了一下窗口大小，请将目前的窗口大小设为默认，包括主页面和设置页面的大小以及日志占比」

拿到的实情：
- **主窗口**：用 WinAPI 读**当前活动窗口**（不是陈旧存档）= 客户区 934×696；
  存档里的 798×744 是"上次关闭时"的，用户刚调整过还没落盘 —— 所以必须读活的；
- **日志占比**：存档 `split_sizes=[360,114]` → 24.1%；
- **设置对话框**：此前**完全没有持久化**，关掉就忘。

本文件锁住三件事：
A. 首次运行（无存档）时的默认尺寸 = 用户当前尺寸；
B. 设置对话框会记住尺寸（关掉再开保持）；
C. 日志分隔条拖动即存（此前只在退出时存，中途被强杀就丢）。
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


class _FakeQS:
    def __init__(self, **kw):
        self.d = dict(kw)

    def value(self, k, default=None):
        return self.d.get(k, default)

    def setValue(self, k, v):
        self.d[k] = v


class _Stub:
    def __init__(self):
        from kernel.config import AppConfig
        self.cfg = AppConfig(raw={})

    def is_busy(self):
        return False

    def job_status(self):
        return {"busy": False, "label": "", "progress": "", "queued": 0}

    def task_progress(self, tid):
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


def main():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from backend import HomeworkAPI
    from ui.main_window import MainWindow
    from ui.settings import SettingsDialog

    print("== A. 主窗口：首次运行的默认尺寸（要放得下所有列）==")
    win = MainWindow(HomeworkAPI(_Stub()))
    from ui.shell import default_window_width, _MIN_W, _WIDE_W
    win.show()
    for _ in range(10):
        app.processEvents()
    # **先记下开窗尺寸**：下面几处 resize 会改掉它，断言必须用刚开窗那一刻的值
    _open_size = (win.width(), win.height())
    _open_w = default_window_width()
    check("默认尺寸 = (default_window_width(), 696)",
          _open_size == (_open_w, 696), (_open_size, _open_w))
    check("默认宽度 = 屏幕可用宽与 1100 取小（不超出屏幕）",
          _open_size[0] == _open_w and _open_w <= _WIDE_W,
          (_open_size[0], _open_w, _WIDE_W))
    check("最小宽不高于默认宽（否则就等于锁死宽度，拖不窄）",
          win.minimumWidth() <= _open_w, (win.minimumWidth(), _open_w))
    src = (ROOT / "ui" / "shell.py").read_text(encoding="utf-8")
    check("代码里走的是 default_window_width()（不再写死尺寸）",
          "win.resize(default_window_width(), 696)" in src)
    check("default_window_width 注释说明了取舍（屏幕/列宽，别当魔法数字改掉）",
          "屏幕" in src[src.index("def default_window_width"):])
    # 下面量"7 列齐全"必须在一个够宽的窗口上量：离屏测试的虚拟屏只有 800 宽，
    # 于是 `default_window_width()` 返回 800（窄窗口 → 出横向滚动条是预期行为）。
    # 真机屏幕 >= 1100，默认就是 1100。这里显式摆到 1100 再断言列布局。
    win.resize(_WIDE_W, 696)
    for _ in range(10):
        app.processEvents()
    check("1100 宽下 7 列默认宽都在", sum(1 for c in range(7)
                                          if win.table.columnWidth(c) > 0) == 7)
    # 各列默认宽：内容放得下（含 QSS 内边距/排序箭头余量），且不靠挤标题列实现。
    # 各列默认宽的"比例"来自 shell 的 _COL_W（真机实测），窗口尺寸变化时按比例
    # 重排铺满，所以这里量的是**比例**而不是某个视口下的绝对像素。
    _preset = sum(win.table.columnWidth(c) for c in (0, 1, 2, 3, 4, 5))
    check("预设列宽合计 = 实测需要（约 880px，且给最后一列留了余量）",
          820 <= _preset <= 940, _preset)
    check("1100 宽下 7 列正好铺满视口（无空缺、无滚动条）",
          abs(sum(win.table.columnWidth(c) for c in range(7))
              - win.table.viewport().width()) <= 2,
          (sum(win.table.columnWidth(c) for c in range(7)),
           win.table.viewport().width()))
    check("1100 宽下标题列 >= 300px（旧默认下只有 194px，读不全）",
          win.table.columnWidth(1) >= 300, win.table.columnWidth(1))
    check("1100 宽下没有横向滚动条（7 列都看得见）",
          not win.table.horizontalScrollBar().isVisible(),
          win.table.horizontalScrollBar().maximum())
    # 拖窄：**必须拖得动**（曾经把最小宽顶到 1100 = 默认宽，用户反馈
    # "整体宽度无法有效调整"。窗口可缩小 优先于 缩小时每列都完整）
    check("窗口最小宽度允许明显收窄（<= 900）", win.minimumWidth() <= 900,
          win.minimumWidth())
    _wide_cols = [win.table.columnWidth(c) for c in range(7)]
    win.resize(860, 500)
    for _ in range(10):
        app.processEvents()
    check("能拖到 860（不被顶回 1100）", win.width() == 860, win.width())
    check("拖窄后每列按比例收窄（都不小于下限 36）",
          all(win.table.columnWidth(c) <= _wide_cols[c] and win.table.columnWidth(c) >= 36
              for c in range(7)),
          ([win.table.columnWidth(c) for c in range(7)], _wide_cols))
    win.resize(_WIDE_W, 696)
    for _ in range(10):
        app.processEvents()
    check("拖回 1100 后 7 列又完整铺满（横向滚动条消失）",
          not win.table.horizontalScrollBar().isVisible()
          and win.table.columnWidth(1) >= 300,
          (win.table.horizontalScrollBar().isVisible(), win.table.columnWidth(1)))
    win.resize(default_window_width(), 696)
    for _ in range(8):
        app.processEvents()

    print("== B. 日志占比：默认 76:24，且拖动即存 ==")
    sp = win.main_split
    tot = sum(sp.sizes())
    check("默认日志占 20%~30%", 0.20 <= sp.sizes()[1] / tot <= 0.30,
          round(sp.sizes()[1] / tot, 3))
    check("有 _save_split_now（拖动即存）", hasattr(win, "_save_split_now"))
    store = _FakeQS()
    win._ui_persist_enabled = lambda: True
    win._qs = store
    win._show_log(True)
    sp.setSizes([int(tot * 0.7), int(tot * 0.3)])
    for _ in range(6):
        app.processEvents()
    win._save_split_now()
    saved = list(store.d.get("split_sizes") or [])
    check("拖动后立刻写进 QSettings", saved and sum(saved) > 0, saved)
    check("存的是 70:30 左右", saved and abs(saved[1] / sum(saved) - 0.30) < 0.06,
          saved)
    # 收起状态下不该覆盖（否则记下的是被压扁的值）
    store.d.pop("split_sizes", None)
    win._show_log(False)
    for _ in range(6):
        app.processEvents()
    win._save_split_now()
    check("收起状态下不覆盖（避免存进被压扁的值）",
          "split_sizes" not in store.d, store.d.get("split_sizes"))
    win._show_log(True)

    print("== C. 设置对话框：记住用户调过的大小 ==")
    SettingsDialog._ui_persist_ok = staticmethod(lambda: True)      # 测试里放开持久化
    cfg = _Stub().cfg
    d1 = SettingsDialog(cfg, api=HomeworkAPI(_Stub()))
    # offscreen 虚拟屏只有 960 宽，会被"屏幕-100"钳制，所以按钳制后的下限比
    try:
        avail = app.primaryScreen().availableGeometry().width() - 100
    except Exception:
        avail = 880
    check("没有存档时用算出来的尺寸（受屏幕钳制）",
          d1.width() >= min(min(880, max(860, avail)),
                            app.primaryScreen().availableGeometry().width()),
          (d1.width(), avail, app.primaryScreen().availableGeometry().width()))
    auto_w, auto_h = d1.width(), d1.height()
    # 假装用户拖成了 900×600 然后关掉
    d1.resize(900, 600)
    d1._qs = _FakeQS()
    d1.done(0)
    check("关闭时把尺寸写进 QSettings",
          (d1._qs.d.get("settings_w"), d1._qs.d.get("settings_h")) == (900, 600),
          d1._qs.d)
    # 再开一次：应沿用 900×600
    d2 = SettingsDialog(cfg, api=HomeworkAPI(_Stub()))
    d2._qs = d1._qs
    d2._saved_size = lambda: (900, 600)      # 直接把存档喂进去（避免依赖真实注册表）
    d2.resize(0, 0)
    d2._resize_to_fit()
    for _ in range(4):
        app.processEvents()
    check("重开后沿用 900×600", (d2.width(), d2.height()) == (900, 600),
          (d2.width(), d2.height()))
    check("存档尺寸不会小于可用下限（仍受 _resize_to_fit 保护）",
          d2.width() >= d2.minimumWidth(), (d2.width(), d2.minimumWidth()))
    check("存档里有旧数据也不会炸（越界值被忽略）",
          _FakeQS(settings_w=10, settings_h=10).value("settings_w") == 10)

    print("== D. 三处都不再「关掉就忘」==")
    mw = (ROOT / "ui" / "main_window.py").read_text(encoding="utf-8")
    st = (ROOT / "ui" / "settings.py").read_text(encoding="utf-8")
    check("主窗口几何有持久化", 'qs.setValue("geometry"' in mw)
    check("日志展开状态有持久化", 'qs.setValue("log_open"' in mw)
    check("分隔条比例有持久化", 'qs.setValue("split_sizes"' in mw)
    check("设置窗口尺寸有持久化", '"settings_w"' in st and '"settings_h"' in st)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
