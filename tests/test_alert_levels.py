# -*- coding: utf-8 -*-
"""P1-6 离线测试：告警分级（info/warn/critical）。

A. status_watcher 消息带 level + task_id（旧 1 参回调兼容）；
B. 「提交可能未成功」为 warn 且带 task_id；确认成功为 info；
C. GUI：warn+ → 日志 + 表格行标红 + 跳到任务 + 弹窗；info 只进日志；
D. 日志配色：失败/告警红、成功绿。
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

from kernel.models import Task, TaskStatus
from plugins.status_watch.service import StatusWatcher

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


def case_watcher_levels():
    print("== A/B. status_watcher 级别 ==")
    # 1 参旧回调兼容
    one = []
    w = StatusWatcher(lambda ts: {}, on_log=lambda m: one.append(m))
    w._log("hello", "warn", "T1")
    check("1 参回调兼容", one == ["hello"], repr(one))
    # 3 参带级别
    three = []
    w2 = StatusWatcher(lambda ts: {}, on_log=lambda *a: three.append(a))
    w2._log("msg", "critical", "T9")
    check("3 参回调带 level/task_id",
          three == [("msg", "critical", "T9")], repr(three))

    # 提交确认失败 → warn + task_id（now 取本地正午，避开免打扰时段 0-7 点）
    import datetime as _dt
    base = _dt.datetime.now().replace(hour=12, minute=0, second=0, microsecond=0).timestamp()
    logs = []
    w3 = StatusWatcher(lambda ts: {str(t.task_id): "not_started" for t in ts},
                       on_log=lambda *a: logs.append(a))
    task = Task(task_id="T1", title="作业X")
    now = base
    w3.watch_confirm(task, now=now)
    for _ in range(6):
        now += 3600.0
        w3.poll(now=now)
    warn = [a for a in logs if len(a) >= 2 and a[1] == "warn"]
    check("『提交可能未成功』是 warn 级", any("提交可能未成功" in a[0] for a in warn), repr(logs))
    check("告警带 task_id", any(len(a) >= 3 and a[2] == "T1" for a in warn), repr(logs))

    # 确认成功 → info
    logs2 = []
    w4 = StatusWatcher(lambda ts: {str(t.task_id): "submitted" for t in ts},
                       on_log=lambda *a: logs2.append(a))
    now = base
    w4.watch_confirm(Task(task_id="T2", title="Y"), now=now)
    now += 3600.0
    w4.poll(now=now)
    info = [a for a in logs2 if "确认完成" in a[0]]
    check("确认成功是 info 级", info and info[0][1] == "info", repr(logs2))
    check("确认成功带 task_id", info and info[0][2] == "T2", repr(logs2))


def case_gui():
    print("== C/D. GUI 告警呈现（offscreen） ==")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox
    from PySide6.QtGui import QColor
    from ui.main_window import MainWindow
    from backend import HomeworkAPI
    from types import SimpleNamespace

    class FakeCfg:
        def get(self, *keys, default=None):
            return default

        def set(self, *kv):
            pass

        def save(self):
            return True

    class StubCtrl:
        def __init__(self):
            self.cfg = FakeCfg()
            self.llm = SimpleNamespace(ready=False)
            self.reminder = SimpleNamespace(test_notify=lambda: True)
            self.on_status_change = None
            self.on_watch_log = None
            self.on_browser_visible = None

        def start_status_watch(self):
            pass

        def is_busy(self):
            return False

        def job_status(self):
            return {"busy": False, "label": "", "progress": "", "queued": 0}

        def task_progress(self, task_id):
            return (0, 0)

    app = QApplication.instance() or QApplication([])
    ctrl = StubCtrl()
    win = MainWindow(HomeworkAPI(ctrl))
    app.processEvents()

    now = __import__("time").time()
    tA = Task(task_id="A", course_name="高数", title="作业A", stage="filled",
              deadline_ts=now + 72 * 3600)
    tB = Task(task_id="B", course_name="英语", title="作业B", stage="",
              deadline_ts=now + 96 * 3600)
    win._tasks = [tA, tB]
    win._reload_table()
    app.processEvents()

    warns = []
    orig_w = QMessageBox.warning
    QMessageBox.warning = staticmethod(lambda *a, **k: (warns.append(a), 0)[1])
    try:
        # info → 只进日志
        win._on_watch_msg("确认完成", "info", "A")
        app.processEvents()
        check("info 不弹告警", not warns and not win._alerts, repr((warns, win._alerts)))

        # warn → 行标红 + 跳转 + 非模态横幅 + 托盘(有则)
        # 改版：告警不再弹模态框（会盖住已最小化到托盘的窗口），改走顶部横幅。
        win._on_watch_msg("《作业A》多次检查平台仍显示「未交」，提交可能未成功", "warn", "A")
        app.processEvents()
        check("warn 不弹模态框（改版：非模态）", len(warns) == 0, repr(warns))
        check("warn 出横幅", win.banner_host.count() == 1, win.banner_host.count())
        banner_txt = win.banner_host.itemAt(0).widget().text.text()
        check("横幅内容含告警", "提交可能未成功" in banner_txt, banner_txt)
        check("横幅是警示级样式", win.banner_host.itemAt(0).widget().icon.text() == "[注意]",
              win.banner_host.itemAt(0).widget().icon.text())
        check("行标红记录", win._alerts.get("A") == "warn", repr(win._alerts))
        cur = win._current_task()
        check("点击跳转到该任务", cur is not None and cur.task_id == "A",
              repr(cur and cur.task_id))
        bg = None
        for r in range(win.table.rowCount()):
            if win.table.item(r, 0).data(0x0100) == "A":
                bg = win.table.item(r, 0).background().color()
        check("告警行底色标红", bg == QColor("#FFCDD2"), bg and bg.name())

        # 修复：告警可清除（原先只写不删，行会红到程序重启）
        win._clear_alert("A")
        app.processEvents()
        check("告警可清除", "A" not in win._alerts, repr(win._alerts))
        bg2 = None
        for r in range(win.table.rowCount()):
            if win.table.item(r, 0).data(0x0100) == "A":
                bg2 = win.table.item(r, 0).background().color()
        check("清除后行不再标红", bg2 != QColor("#FFCDD2"), bg2 and bg2.name())

        # critical → 红色横幅
        win._on_watch_msg("严重问题", "critical", "B")
        app.processEvents()
        check("critical 不弹模态框", len(warns) == 0, repr(warns))
        check("critical 出横幅", win.banner_host.count() >= 1, win.banner_host.count())

        # 日志不带 emoji 前缀（v8：全线去 emoji，视觉统一）
        _logtxt = win.log.toPlainText()
        check("监视日志不带 emoji 前缀", "🔄" not in _logtxt and "✅" not in _logtxt,
              _logtxt[-80:])
    finally:
        QMessageBox.warning = orig_w

    print("== D. 日志配色 ==")
    check("失败/告警红", MainWindow._log_color("提交可能未成功") == "#C62828")
    check("失败字样红", MainWindow._log_color("作答失败: boom") == "#C62828")
    check("成功绿", MainWindow._log_color("提交成功") == "#2E7D32")
    check("普通文本默认", MainWindow._log_color("扫描 [高数]") == "")
    win._do_log("测试成功")
    win._do_log("测试失败")
    txt = win.log.toPlainText()
    check("日志文本保留", "测试成功" in txt and "测试失败" in txt, txt[-80:])


def main():
    case_watcher_levels()
    case_gui()
    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
