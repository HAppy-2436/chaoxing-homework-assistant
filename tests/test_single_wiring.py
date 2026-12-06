# -*- coding: utf-8 -*-
"""信号接线唯一性回归：**一次用户动作只能触发一次**。

## 为什么专门有这个测试

用户反馈：「查看作业内容的页面需要关闭两次」。

根因不是对话框本身，而是**同一个信号被连了两遍**：
`ui/shell.py` 搭表格时 connect 了一次 `itemDoubleClicked`，
`ui/main_window.py::_wire()` 又 connect 了一次。于是一次双击
`_on_row_double_clicked` 跑两遍 → 弹两个一模一样的「作业内容」对话框
（关掉一个还有一个）；右键菜单同理弹两遍。

这类 bug 没有任何异常、没有日志，只是"什么都做两遍"，极容易被忽略。
所以这里同时锁两层：

- **行为层**：发一次信号，数实际发生了几次（对话框数 / 菜单构造次数）；
- **结构层**：静态扫描 `ui/`，这两个列表信号全项目只允许出现一处 connect
  —— 防止将来有人在别的模块（含 mixin）又连一次。
"""
from __future__ import annotations
import os
import pathlib
import re
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)[:200]) if detail and not cond else ""))


class StubCtrl:
    """MainWindow 需要的最小后端门面桩（不连网、不落真实文件）。"""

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


def _build_window(app, double_click="detail"):
    from backend import HomeworkAPI
    from kernel.models import Task, TaskStatus, TaskType
    from ui.main_window import MainWindow

    ctrl = StubCtrl()
    ctrl.cfg.set("ui", "double_click", double_click)
    win = MainWindow(HomeworkAPI(ctrl))
    # 用答题类：报告类双击固定开详情（非模态），本测试验证的是"只接一次线"
    t = Task(task_id="W1", course_name="计算机网络", title="第三次作业",
             task_type=TaskType.CHOICE, status=TaskStatus.NOT_STARTED)
    win._set_tasks([t])
    for _ in range(6):
        app.processEvents()
    win.table.setCurrentCell(0, 0)
    for _ in range(3):
        app.processEvents()
    return win, t


def test_double_click_once(app):
    print("\nA. 一次双击 = 一个「作业内容」对话框（曾经是两个）")
    win, t = _build_window(app)
    from PySide6.QtWidgets import QDialog
    from PySide6.QtCore import QTimer

    seen, closes = [], {"n": 0}
    real_exec = QDialog.exec
    QDialog.exec = lambda self: (seen.append(self.windowTitle()), real_exec(self))[1]

    def auto_close():
        w = app.activeModalWidget()
        if w is not None and closes["n"] < 8:
            closes["n"] += 1
            w.accept()
        else:
            timer.stop()

    timer = QTimer()
    timer.timeout.connect(auto_close)
    timer.start(30)
    QTimer.singleShot(2000, app.quit)
    try:
        win.table.itemDoubleClicked.emit(win.table.item(0, 0))
        check("双击一次只弹一个对话框", len(seen) == 1, seen)
        check("因此只需关闭一次", closes["n"] == 1, closes["n"])
        check("弹的是「作业内容」那个框",
              bool(seen) and seen[0].startswith("作业内容"), seen)
    finally:
        QDialog.exec = real_exec


def test_context_menu_once(app):
    print("\nB. 一次右键 = 构造一次右键菜单（曾经是两次）")
    from ui.main_window import MainWindow

    calls = {"n": 0}
    orig = MainWindow._table_menu

    def counted(self, pos):
        calls["n"] += 1
        return None      # 不真的弹菜单（offscreen 下 exec 会阻塞）

    MainWindow._table_menu = counted
    try:
        win, t = _build_window(app)
        pos = win.table.visualItemRect(win.table.item(0, 0)).center()
        win.table.customContextMenuRequested.emit(pos)
        check("右键信号只触发一次菜单构造", calls["n"] == 1, calls["n"])
        win.table.customContextMenuRequested.emit(pos)
        check("再次右键仍是一次（连接数不累积）", calls["n"] == 2, calls["n"])
    finally:
        MainWindow._table_menu = orig


def test_single_owner_in_source():
    print("\nC. 结构守卫：这两个信号全项目只允许一处 connect")
    pats = ("itemDoubleClicked", "customContextMenuRequested")
    for pat in pats:
        hits = []
        for p in (ROOT / "ui").rglob("*.py"):
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            for m in re.finditer(r"%s\s*\.\s*connect\s*\(" % pat, text):
                line = text[:m.start()].count("\n") + 1
                hits.append("%s:%d" % (p.relative_to(ROOT), line))
        check("%s 只连一次（实际 %d 处）" % (pat, len(hits)), len(hits) == 1, hits)
        check("%s 的连接在 _wire() 里（不在 shell.py）"
              % pat, all("main_window.py" in h for h in hits), hits)


def test_menu_action_not_dead(app):
    print("\nD. 齿轮里的「查看作业内容…」不是死键")
    win, t = _build_window(app)
    check("_m_detail 方法存在（动作表 cmd:_m_detail 能落地）",
          callable(getattr(win, "_m_detail", None)))
    from PySide6.QtWidgets import QDialog
    from PySide6.QtCore import QTimer
    seen = []
    real_exec = QDialog.exec
    QDialog.exec = lambda self: (seen.append(self.windowTitle()), real_exec(self))[1]

    def auto_close():
        w = app.activeModalWidget()
        if w is not None:
            w.accept()
        else:
            timer.stop()

    timer = QTimer()
    timer.timeout.connect(auto_close)
    timer.start(30)
    QTimer.singleShot(1500, app.quit)
    try:
        win._m_detail()
        check("从动作表入口也能打开作业内容", len(seen) == 1, seen)
    finally:
        QDialog.exec = real_exec


def test_next_step_once(app):
    """双击默认行为是「执行下一步」——连两次就会把整条作答流程跑两遍。"""
    print("\nE. 双击=「下一步」时也只执行一次（不只是对话框）")
    from ui.main_window import MainWindow
    calls = {"n": 0}
    orig = MainWindow._on_next_step

    def counted(self):
        calls["n"] += 1

    MainWindow._on_next_step = counted
    try:
        win, t = _build_window(app, double_click="next")
        check("双击设置读到 next",
              win._double_click_action() == "next", win._double_click_action())
        win.table.itemDoubleClicked.emit(win.table.item(0, 0))
        check("一次双击只执行一次『下一步』", calls["n"] == 1, calls["n"])
    finally:
        MainWindow._on_next_step = orig


def main():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    test_double_click_once(app)
    test_context_menu_once(app)
    test_single_owner_in_source()
    test_menu_action_not_dead(app)
    test_next_step_once(app)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + "、".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
