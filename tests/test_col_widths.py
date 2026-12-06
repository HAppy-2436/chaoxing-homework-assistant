# -*- coding: utf-8 -*-
"""列宽交互：**7 列都能拖** + 拖过的宽度会被记住（offscreen）。

## 用户反馈

「为啥你这个每一栏都宽度调节这么奇怪啊，不是每一栏都可以调节」

查出来的实情：为了"窗口变宽时让『作业』列自动吃掉剩余宽度"，那一列被设成了
`QHeaderView.Stretch`。Stretch 段的宽度只由程序算，**用户拖动会被直接忽略**——
于是 7 列里偏偏最宽、最想调的「作业」拖不动；而且窗口一缩放，用户刚拖好的
其它列也会在下次重算时被顶掉（看起来就是"调了没用"）。

本文件锁住：
A. 7 列全部 `Interactive`（都能拖），没有一列被锁；
B. 程序设置任意列宽都生效（含「作业」列）；
C. 用户拖过列宽后：关掉自动拉伸，且宽度落盘；
D. 重启后沿用用户拖过的列宽；
E. 存档列宽坏掉（列数不对/宽度离谱）→ 回退默认，不摆烂；
F. 列头点哪列按哪列排，且**表头不挂悬浮提示**（用户要求删掉）。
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
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")
os.environ.setdefault("DSH_TEST_MODE", "1")

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)[:200]) if detail and not cond else ""))


class _FakeQS:
    """假 QSettings：只记在内存里，不碰注册表。"""
    def __init__(self, d=None):
        self.d = dict(d or {})

    def value(self, k, default=None):
        return self.d.get(k, default)

    def setValue(self, k, v):
        self.d[k] = v


class _Stub:
    """最小控制器桩：本用例只关心列表列宽，不碰业务。"""
    def __init__(self):
        from kernel.config import AppConfig
        self.cfg = AppConfig(raw={})
        self.tasks = []
        self.on_log = self.on_status = self.on_task_changed = None
        self.on_watch = self.on_watch_log = self.on_browser_visible = None

    def is_busy(self):
        return False

    def job_status(self):
        return {"busy": False, "label": "", "progress": "", "queued": 0}

    def start_status_watch(self):
        pass

    def is_task_running(self, tid):
        return False

    def task_progress(self, task_id):
        return (0, 0)

    def load_cached_tasks(self):
        return []

    @property
    def classifier(self):
        from plugins.classifier.service import Classifier
        if not hasattr(self, "_clf"):
            self._clf = Classifier()
        return self._clf


def main():
    from PySide6.QtWidgets import QApplication, QHeaderView
    app = QApplication.instance() or QApplication([])
    from backend import HomeworkAPI
    from kernel.models import Task
    from ui.main_window import MainWindow

    win = MainWindow(HomeworkAPI(_Stub()))
    win.show()
    for _ in range(10):
        app.processEvents()
    t = win.table
    hh = t.horizontalHeader()
    _default0 = t.columnWidth(0)

    print("== A. 7 列全部可拖（没有 Stretch/Fixed 锁列）==")
    modes = {c: hh.sectionResizeMode(c) for c in range(t.columnCount())}
    locked = {c: m for c, m in modes.items() if m != QHeaderView.Interactive}
    check("7 列都是 Interactive（可拖）", not locked, locked)
    check("列数与表头一致", t.columnCount() == 7, t.columnCount())
    # 铺满方式已从"最后一列自动补满"改成"7 列按比例重排"（见 C 段），
    # 所以这里断言的是结果：开窗就铺满、不留空白。
    check("开窗就铺满视口（没有右侧空白）",
          abs(sum(t.columnWidth(c) for c in range(7))
              - t.viewport().width()) <= 3,
          (sum(t.columnWidth(c) for c in range(7)), t.viewport().width()))

    print("== B. 每一列都拖得动（含「作业」列）==")
    # 用**真实拖动**（按下→改宽→松开）逐列试：只调 setColumnWidth 不行——
    # 那是"程序设宽"，会被随后的比例重排按视口缩放回去（等于没测到用户能不能拖）。
    # 断言的是"这一列**变宽了**"而不是"恰好 +40"：窗口比 7 列自然总宽窄时，
    # 重排必须把合计压到视口内（否则出横向滚动条），此时不可能精确 +40。
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtCore import QPointF, QEvent, Qt as _Qt
    from PySide6.QtWidgets import QApplication as _A
    _hp = hh.viewport()

    def _drag(c, w):
        _A.sendEvent(_hp, QMouseEvent(QEvent.MouseButtonPress, QPointF(5, 5),
                                      _Qt.LeftButton, _Qt.LeftButton, _Qt.NoModifier))
        t.setColumnWidth(c, w)
        _A.sendEvent(_hp, QMouseEvent(QEvent.MouseButtonRelease, QPointF(5, 5),
                                      _Qt.LeftButton, _Qt.NoButton, _Qt.NoModifier))
        for _ in range(4):
            app.processEvents()

    bad = {}
    for c in range(t.columnCount()):
        w0 = t.columnWidth(c)
        _drag(c, w0 + 40)
        if t.columnWidth(c) <= w0:
            bad[c] = (w0, t.columnWidth(c))
    check("逐列都能拖宽（含「作业」列）", not bad, bad)
    _sum_drag = sum(t.columnWidth(c) for c in range(7))
    _vp_drag = t.viewport().width()
    # 把 7 列逐列拖宽后合计可能超过视口（用户自己的选择），这时由横向滚动条兜住；
    # 关键是"要么铺满、要么只多出滚动条这一档"，绝不能出现**右侧空白**。
    check("拖完不会出现右侧空白（铺满，或超出时交给横向滚动条）",
          _sum_drag >= _vp_drag - 3, (_sum_drag, _vp_drag))

    print("== C. 拖动整体窗口尺寸 → 列宽按比例跟着变（不是右侧留空）==")
    store = _FakeQS()
    win._ui_persist_enabled = lambda: True
    win._qs = store
    win.resize(1100, 696)
    for _ in range(10):
        app.processEvents()
    _vp0 = t.viewport().width()
    _sum0 = sum(t.columnWidth(c) for c in range(7))
    check("窗口 1100：7 列正好铺满视口（无右侧空白）",
          abs(_sum0 - _vp0) <= 3, (_sum0, _vp0))
    _cols0 = [t.columnWidth(c) for c in range(7)]
    win.resize(1500, 696)                    # 拉宽 400
    for _ in range(12):
        app.processEvents()
    _sum1 = sum(t.columnWidth(c) for c in range(7))
    check("拉宽到 1500：仍然铺满（不留空白）",
          abs(_sum1 - t.viewport().width()) <= 3, (_sum1, t.viewport().width()))
    check("拉宽后每一列都跟着变宽了",
          all(t.columnWidth(c) > _cols0[c] for c in range(7)),
          ([t.columnWidth(c) for c in range(7)], _cols0))
    win.resize(900, 696)                     # 收窄
    for _ in range(12):
        app.processEvents()
    _sum2 = sum(t.columnWidth(c) for c in range(7))
    _vp2 = t.viewport().width()
    check("收窄到 900：放得下就铺满",
          abs(_sum2 - _vp2) <= 3 or _sum2 > _vp2, (_sum2, _vp2))
    check("收窄后每列都变窄了（不低于下限）",
          all(t.columnWidth(c) <= _cols0[c] and t.columnWidth(c) >= 36
              for c in range(7)),
          [t.columnWidth(c) for c in range(7)])

    print("== C2. 用户拖过列宽后，窗口缩放仍按新比例重排 ==")
    win.resize(1100, 696)
    for _ in range(10):
        app.processEvents()
    # 模拟一次真实拖动：按下 → 改宽 → 松开。
    # 为什么不能只调 setColumnWidth：那正是"Qt 自己布局"的形态，
    # 不能拿它当用户操作（真机 bug 就是这么漏掉的）。
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtCore import QPointF, QEvent, Qt
    from PySide6.QtWidgets import QApplication as _A
    hp = hh.viewport()
    _A.sendEvent(hp, QMouseEvent(QEvent.MouseButtonPress, QPointF(5, 5),
                                 Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    t.setColumnWidth(0, 260)                 # 拖动过程中宽度真的变了
    _A.sendEvent(hp, QMouseEvent(QEvent.MouseButtonRelease, QPointF(5, 5),
                                 Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
    for _ in range(6):
        app.processEvents()
    check("拖动后列宽写进 QSettings",
          len(store.d.get("col_widths") or []) == 7, store.d.get("col_widths"))
    _ratio = t.columnWidth(0) / float(sum(t.columnWidth(c) for c in range(7)))
    win.resize(1500, 696)
    for _ in range(12):
        app.processEvents()
    _sum3 = sum(t.columnWidth(c) for c in range(7))
    check("拖过之后拉宽：仍然铺满（旧实现这里会空出一大片）",
          abs(_sum3 - t.viewport().width()) <= 3, (_sum3, t.viewport().width()))
    _ratio2 = t.columnWidth(0) / float(sum(t.columnWidth(c) for c in range(7)))
    check("拖过的列保持用户给的比例（±2%）", abs(_ratio2 - _ratio) <= 0.02,
          (_ratio, _ratio2))
    check("拖过的列绝对宽度随窗口变大而变大",
          t.columnWidth(0) > 260, t.columnWidth(0))

    print("== D. 重启沿用用户列宽（按比例） ==")
    win._save_settings()
    store2 = _FakeQS(store.d)
    win2 = MainWindow(HomeworkAPI(_Stub()))
    win2.show()
    for _ in range(10):
        app.processEvents()
    win2._ui_persist_enabled = lambda: True
    win2._qs = store2
    win2.resize(1100, 696)
    for _ in range(10):
        app.processEvents()
    _saved = [int(x) for x in store2.d["col_widths"]]
    win2._restore_settings()
    for _ in range(8):
        app.processEvents()
    _now = [win2.table.columnWidth(c) for c in range(7)]
    # 存档存的是"当时视口下的像素"，重开后视口可能不同 → 比**比例**而不是像素
    _sr = [x / float(sum(_saved)) for x in _saved]
    _nr = [x / float(sum(_now)) for x in _now]
    check("重启后各列比例与存档一致（±2%）",
          all(abs(a - b) <= 0.02 for a, b in zip(_sr, _nr)), (_sr, _nr))
    check("重启后仍然铺满视口（不留空白）",
          abs(sum(_now) - win2.table.viewport().width()) <= 3,
          (sum(_now), win2.table.viewport().width()))

    print("== E. 存档坏掉 → 回退默认（不摆烂）==")
    w3 = MainWindow(HomeworkAPI(_Stub()))
    w3.show()
    for _ in range(6):
        app.processEvents()
    w3._ui_persist_enabled = lambda: True
    w3._qs = _FakeQS({"col_widths": [1, 2, 3, 4]})          # 列数不对（旧版本存档）
    w3._restore_settings()
    check("列数对不上 → 忽略，保持默认宽",
          w3.table.columnWidth(0) == _default0, w3.table.columnWidth(0))
    w4 = MainWindow(HomeworkAPI(_Stub()))
    w4.show()
    for _ in range(6):
        app.processEvents()
    w4._ui_persist_enabled = lambda: True
    w4._qs = _FakeQS({"col_widths": [10, 10, 10, 10, 10, 10, 10]})   # 窄到离谱
    w4._restore_settings()
    check("宽度离谱 → 忽略，保持默认宽",
          w4.table.columnWidth(0) == _default0, w4.table.columnWidth(0))

    print("== F. 列头：点哪列按哪列排（表头不挂悬浮提示） ==")
    # 历史：曾在每列表头挂"点这里按「XX」排序"的 tooltip；用户反馈这种悬浮提示没用，
    # 已删除。这里**反向**锁住，防止又"好心"加回来。
    _with_tip = [c for c in range(w4.table.columnCount())
                 if (w4.table.horizontalHeaderItem(c).toolTip() or "").strip()]
    check("7 列表头都没有 tooltip（用户要求删掉悬浮提示）", not _with_tip, _with_tip)
    # 真的点一下「截止时间」表头 → 排序指示器移到那一列
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtCore import QEvent, QPointF
    hh4 = w4.table.horizontalHeader()
    hh4.setSortIndicator(5, Qt.AscendingOrder)
    for _ in range(4):
        app.processEvents()
    check("初始指示器在第 6 列（剩余时间）", hh4.sortIndicatorSection() == 5,
          hh4.sortIndicatorSection())
    _x = hh4.sectionViewportPosition(6) + w4.table.columnWidth(6) // 2
    for _kind, _btns in ((QEvent.MouseButtonPress, Qt.LeftButton),
                         (QEvent.MouseButtonRelease, Qt.NoButton)):
        _A.sendEvent(hh4.viewport(),
                     QMouseEvent(_kind, QPointF(_x, 8), Qt.LeftButton, _btns,
                                 Qt.NoModifier))
    for _ in range(6):
        app.processEvents()
    check("点「截止时间」列头 → 指示器移到第 7 列（该列排序生效）",
          hh4.sortIndicatorSection() == 6, hh4.sortIndicatorSection())

    print()
    print("结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
