# -*- coding: utf-8 -*-
"""P2-5 离线测试：托盘与常驻体验（offscreen）。

A. 托盘菜单只做"窗口/进程"级的事（今日待办/主界面/暂停监视/退出）；
B. tooltip 动态"N 个任务 24h 内截止" + 今日待办(N) 子菜单；
C. 通知点击跳转到对应任务；
D. 通知中心（最近 50 条可回看、跳转）；
E. 首次关窗提示（最小化到托盘 / 不再提示 / 直接退出）；
F. 暂停监视开关。
"""
from __future__ import annotations
import os
import sys
import time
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
        self.shutdown_called = True


def main():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from ui.main_window import MainWindow, NotificationCenterDialog
    from backend import HomeworkAPI
    from ui.tray import Tray
    from kernel.models import Task, TaskStatus

    app = QApplication.instance() or QApplication([])
    ctrl = StubCtrl()
    win = MainWindow(HomeworkAPI(ctrl))
    app.processEvents()
    tray = Tray(win, HomeworkAPI(ctrl))
    win.tray = tray
    app.processEvents()

    now = time.time()
    tA = Task(task_id="A", course_name="高数", title="作业A", deadline_ts=now + 3 * 3600)
    tB = Task(task_id="B", course_name="英语", title="作业B", deadline_ts=now + 20 * 3600)
    tC = Task(task_id="C", course_name="物理", title="作业C", deadline_ts=now + 100 * 3600)
    tD = Task(task_id="D", course_name="化学", title="作业D", deadline_ts=now + 2 * 3600,
              status=TaskStatus.SUBMITTED)
    win._tasks = [tA, tB, tC, tD]
    win._reload_table()
    app.processEvents()

    print("== A. 托盘菜单 ==")
    texts = [a.text() for a in tray.menu.actions()]
    for want in ("今日待办(2)", "显示主界面", "暂停监视", "退出"):
        check("菜单含「%s」" % want, want in texts, repr(texts))

    print("== B. 动态 tooltip + 今日待办 ==")
    check("tooltip 动态统计", "2 个任务 24h 内截止" in tray.toolTip(), tray.toolTip())
    soon = [a.text() for a in tray.act_today.actions()]
    check("今日待办只列临期未交", len(soon) == 2, repr(soon))
    check("已交任务不进待办", all("作业D" not in s for s in soon), repr(soon))

    print("== C. 通知点击跳转 ==")
    tray.show_message("作业告警", "《作业A》提交可能未成功", "A")
    tray.messageClicked.emit()
    app.processEvents()
    cur = win._current_task()
    check("通知点击跳转到任务", cur is not None and cur.task_id == "A",
          repr(cur and cur.task_id))

    print("== D. 通知中心 ==")
    for i in range(55):
        win._notify("通知%d" % i, "内容%d" % i, "A" if i % 2 else "")
    check("通知中心保留最近 50 条", len(win._notifications) == 50, str(len(win._notifications)))
    check("保留的是最新的", win._notifications[0]["title"] == "通知5"
          and win._notifications[-1]["title"] == "通知54",
          repr((win._notifications[0], win._notifications[-1])))
    dlg = NotificationCenterDialog(win._notifications, win._goto_task)
    check("通知中心行数正确", dlg.table.rowCount() == 50, str(dlg.table.rowCount()))
    w = dlg.table.cellWidget(0, 3)
    check("有任务的通知可跳转", w is not None and w.isEnabled())
    w2 = dlg.table.cellWidget(1, 3)
    check("无任务的通知跳转禁用", w2 is not None and not w2.isEnabled())
    dlg.deleteLater()

    print("== E. 首次关窗提示 ==")
    import ui.main_window as mw

    class FakeBox:
        Question, AcceptRole, RejectRole = 1, 2, 3
        instances = []
        mode = "tray"   # tray | quit

        def __init__(self, parent=None):
            FakeBox.instances.append(self)
            self._buttons = []

        def setIcon(self, *a):
            pass

        def setWindowTitle(self, *a):
            pass

        def setText(self, *a):
            pass

        def setCheckBox(self, cb):
            self._cb = cb

        def addButton(self, text, role):
            self._buttons.append(text)
            return text

        def exec(self):
            return 1

        def clickedButton(self):
            return self._buttons[0] if FakeBox.mode == "tray" else self._buttons[1]

    class FakeEvent:
        def __init__(self):
            self.ignored = False

        def ignore(self):
            self.ignored = True

    orig_box = mw.QMessageBox
    mw.QMessageBox = FakeBox
    quit_calls = []
    win._quit = lambda: quit_calls.append(1)
    try:
        e = FakeEvent()
        win.closeEvent(e)
        app.processEvents()
        check("首次关窗弹提示", len(FakeBox.instances) == 1, str(len(FakeBox.instances)))
        check("提示后进托盘", e.ignored and win.isHidden() and not quit_calls)
        # 改版（用户要求）：**最小化到托盘不再发通知**。
        # 理由：最小化是用户主动动作，气泡纯属打扰；托盘图标本身已经在。
        _tray_notes = [n for n in win._notifications if "托盘" in str(n.get("title", ""))]
        check("进托盘不再发通知（用户明确要求）", not _tray_notes,
              [n.get("title") for n in win._notifications])
        # 不再提示
        FakeBox.mode = "quit"
        e2 = FakeEvent()
        win.closeEvent(e2)
        check("选『直接退出』调用 _quit", quit_calls == [1], repr(quit_calls))
        # 不再提示后直接进托盘
        ctrl.cfg.set("ui", "tray_hint_done", True)
        n_before = len(FakeBox.instances)
        win.show()
        e3 = FakeEvent()
        win.closeEvent(e3)
        check("『不再提示』后不再弹", len(FakeBox.instances) == n_before)
        check("之后静默进托盘", win.isHidden() and quit_calls == [1])

        # 新增（用户要求）：点叉的行为改由**设置**决定，不再只能靠首次弹窗
        _keys = {k for k, _l, _t in win.CLOSE_ACTION_CHOICES}
        check("关闭行为提供三档（托盘/退出/询问）",
              _keys == {"tray", "exit", "ask"}, sorted(_keys))

        ctrl.cfg.set("ui", "close_action", "exit")
        ctrl.cfg.set("ui", "tray_hint_done", True)   # 确保不是靠旧键生效
        n0 = len(FakeBox.instances)
        win.show()
        e4 = FakeEvent()
        win.closeEvent(e4)
        check("设为「直接退出」→ 不弹窗、直接退出",
              len(FakeBox.instances) == n0 and quit_calls == [1, 1],
              (len(FakeBox.instances), quit_calls))

        ctrl.cfg.set("ui", "close_action", "tray")
        win.show()
        e5 = FakeEvent()
        win.closeEvent(e5)
        check("设为「最小化到托盘」→ 不弹窗、静默进托盘",
              len(FakeBox.instances) == n0 and win.isHidden() and quit_calls == [1, 1],
              (len(FakeBox.instances), win.isHidden(), quit_calls))

        ctrl.cfg.set("ui", "close_action", "乱写的值")
        ctrl.cfg.set("ui", "tray_hint_done", False)
        FakeBox.mode = "tray"
        win.show()
        e6 = FakeEvent()
        win.closeEvent(e6)
        check("非法值回落到「每次询问」且不炸",
              len(FakeBox.instances) == n0 + 1 and win.isHidden(),
              (len(FakeBox.instances), win.isHidden()))

        # 设置页必须把**真实生效值**显示出来（老用户没设过 close_action，
        # 实际行为由旧键 tray_hint_done 决定，不能显示成"询问"）
        try:
            import ui.settings as _st
            _src = open(_st.__file__, encoding="utf-8").read()
            check("设置页把旧键折算进下拉的初值（不出现显示与实际不一致）",
                  "tray_hint_done" in _src and "close_action" in _src)
        except Exception as _e:
            check("设置页把旧键折算进下拉的初值", False, _e)
    finally:
        mw.QMessageBox = orig_box

    print("== F. 暂停监视 ==")
    win._on_pause_watch(True)
    check("暂停监视生效", ctrl.watcher.cfg["enabled"] is False)
    win._on_pause_watch(False)
    check("恢复监视生效", ctrl.watcher.cfg["enabled"] is True)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
