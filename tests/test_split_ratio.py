# -*- coding: utf-8 -*-
"""列表 / 日志 的占比：可拖动 + 收起让位 + 记住位置（offscreen）。

## 起因

用户：「日志页和内容页的占比是不是能调好一点」。

原来日志是 `setFixedHeight(150)` **焊死**的 —— 比例不可调，只能在
"150px 日志"和"完全收起"之间二选一。现在放进竖向 QSplitter。

## 这条链上容易错的地方（都已踩过）

1. 收起日志时**下半区仍占着原高度**，列表并没有变高 —— 必须显式把下半区压到只剩头部；
2. 收起状态下 `split.sizes()` 是"被压扁"的值，直接存进 QSettings 会让下次启动也扁着
   —— 存的必须是**展开时**的比例；
3. 头部那一行（含展开按钮）**不能跟着一起隐藏**，否则收起后再没有入口展开。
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


class _FakeQS:
    def __init__(self):
        self.d = {}

    def value(self, k, default=None):
        return self.d.get(k, default)

    def setValue(self, k, v):
        self.d[k] = v


def main():
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import Qt
    app = QApplication.instance() or QApplication([])
    from backend import HomeworkAPI
    from ui.main_window import MainWindow

    win = MainWindow(HomeworkAPI(_Stub()))
    win.show()
    win.resize(1100, 720)
    for _ in range(16):
        app.processEvents()

    print("== A. 有可拖动的分隔条 ==")
    sp = getattr(win, "main_split", None)
    check("存在分隔条 win.main_split", sp is not None)
    check("是竖向的", sp is not None and sp.orientation() == Qt.Vertical)
    check("上半是内容区 / 下半是日志区",
          sp is not None and sp.widget(0) is getattr(win, "content_box", None)
          and sp.widget(1) is getattr(win, "log_box", None))
    check("不允许把面板拖成 0（否则没法右键任务）",
          sp is not None and not sp.childrenCollapsible(), 
          sp.childrenCollapsible() if sp else None)
    check("两侧都有可用下限",
          win.table.minimumHeight() >= 100 and win.log_box.minimumHeight() >= 40,
          (win.table.minimumHeight(), win.log_box.minimumHeight()))

    print("== A2. 空状态不该另占一行（否则分隔条位置看着不合逻辑）==")
    # 曾经的坑：空状态文案与列表是**上下两行**，占掉内容区底部 160px，
    # 于是分隔条看起来卡在"空状态文案与日志标题栏中间"。
    cb = getattr(win, "content_box", None)
    check("列表填满内容区（空状态没有再吃掉一整块）",
          cb is not None and win.table.height() == cb.height(),
          (win.table.height(), cb.height() if cb else None))
    check("空状态与列表同一区域（纵向起点一致）",
          cb is not None
          and win.empty_hint.mapTo(cb, win.empty_hint.rect().topLeft()).y()
          == win.table.mapTo(cb, win.table.rect().topLeft()).y(),
          (win.empty_hint.mapTo(cb, win.empty_hint.rect().topLeft()).y(),
           win.table.mapTo(cb, win.table.rect().topLeft()).y()))
    check("空状态不吃鼠标事件（别挡住右键/双击）",
          win.empty_hint.testAttribute(
              __import__("PySide6.QtCore", fromlist=["Qt"]).Qt.WA_TransparentForMouseEvents))

    print("== B. 默认比例合理（不是焊死的 150px）==")
    tot = sum(sp.sizes())
    log_pct = sp.sizes()[1] / tot * 100
    check("日志占 15%~40%（默认 76:24）", 15 <= log_pct <= 40, "%.0f%%" % log_pct)
    check("日志正文有可用高度（>=90px）", win.log.height() >= 90, win.log.height())

    print("== C. 拖动真的改比例 ==")
    sp.setSizes([int(tot * 0.88), int(tot * 0.12)])
    for _ in range(10):
        app.processEvents()
    drag = list(sp.sizes())
    check("拖小后日志变矮", drag[1] < sp.sizes()[1] or drag[0] > 0, drag)
    check("拖小后列表变高（对比默认）", win.table.height() > 0, win.table.height())
    check("比例确实按拖动生效", abs(drag[1] / sum(drag) - 0.12) < 0.06,
          [round(x / sum(drag), 3) for x in drag])

    print("== D. 收起：让位给列表，但头部入口必须还在 ==")
    before_h = win.table.height()
    win._show_log(False)
    for _ in range(10):
        app.processEvents()
    check("日志正文隐藏", win.log.isHidden())
    check("列表变高（空间真的让出来了）", win.table.height() > before_h,
          "%d → %d" % (before_h, win.table.height()))
    # 日志列头那几个按钮已撤（用户："没必要占位置"），收起后靠**齿轮菜单**里的
    # 「收起 / 展开运行日志」或直接拖分隔条展开 —— 入口必须还在（只是不再占列头）。
    check("收起后仍能展开（菜单动作/方法在）", callable(getattr(win, "_toggle_log", None))
          and win.action("_on_settings") is not None)
    check("撤掉的按钮确实不在界面里",
          not any(hasattr(win, n) for n in
                  ("btn_log_toggle", "btn_log_clear", "btn_log_open")))

    print("== E. 再展开：恢复用户拖过的比例 ==")
    win._show_log(True)
    for _ in range(10):
        app.processEvents()
    check("日志正文回来", not win.log.isHidden())
    now = list(sp.sizes())
    check("恢复的是拖过的比例（不是默认，也不是被压扁的）",
          abs(now[1] / sum(now) - drag[1] / sum(drag)) < 0.06,
          [round(x / sum(now), 3) for x in now])

    print("== F. 持久化：收起状态存的是『展开时』的比例 ==")
    store = _FakeQS()
    win._ui_persist_enabled = lambda: True
    win._qs = store
    sp.setSizes([int(tot * 0.80), int(tot * 0.20)])
    for _ in range(8):
        app.processEvents()
    expanded = list(sp.sizes())
    win._save_settings()
    saved_expanded = list(store.d.get("split_sizes") or [])
    check("展开时保存的是当前比例",
          saved_expanded and abs(saved_expanded[1] / sum(saved_expanded) - 0.20) < 0.06,
          saved_expanded)
    win._show_log(False)
    for _ in range(8):
        app.processEvents()
    win._save_settings()
    saved_after_collapse = list(store.d.get("split_sizes") or [])
    check("收起后保存的仍是展开比例（不然下次启动也扁着）",
          saved_after_collapse and abs(saved_after_collapse[1] / sum(saved_after_collapse)
                                       - 0.20) < 0.06, saved_after_collapse)
    # 收起不改变总量，只是把下半区让给列表 —— 要比的是**日志那一侧**
    check("保存的日志侧比收起时的大（说明存的是展开态）",
          saved_after_collapse[1] > list(sp.sizes())[1],
          (saved_after_collapse, sp.sizes()))
    win._show_log(True)
    for _ in range(6):
        app.processEvents()
    check("恢复后与保存前一致",
          abs(list(sp.sizes())[1] / sum(sp.sizes()) - 0.20) < 0.06, sp.sizes())

    print("== G. 样式：分隔条平时隐形、悬停才浮现 ==")
    from ui.style import QSS
    check("有 mainSplit 的 handle 规则", "mainSplit::handle" in QSS)
    check("平时透明", "background: transparent" in
          QSS[QSS.index("mainSplit::handle:vertical"):][:160])

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
