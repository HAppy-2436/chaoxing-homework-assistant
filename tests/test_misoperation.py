# -*- coding: utf-8 -*-
"""P1-4 离线测试：防误操作（offscreen）。

A. 表格刷新后按 task_id 恢复选中；
B. 提交确认框复述 课程 · 标题 · 截止；
C. 回填覆盖警告：页面已有作答 → need_confirm + 快照；确认后才真正回填；
D. 上传文档按 task_id 绑定（绝不带出别的任务的文件）+ 上传前复述来源/目标。
"""
from __future__ import annotations
import os
import sys
import json
import time
import queue
import threading
import tempfile
import pathlib
from types import SimpleNamespace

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


def make_stub_ctrl():
    class StubCtrl:
        def __init__(self):
            self.cfg = FakeCfg()
            self.llm = SimpleNamespace(ready=False)
            self.reminder = SimpleNamespace(test_notify=lambda: True)
            self.on_status_change = None
            self.on_watch_log = None
            self.on_browser_visible = None
            self.calls = []

        def start_status_watch(self):
            pass

        def is_busy(self):
            return False

        def job_status(self):
            return {"busy": False, "label": "", "progress": "", "queued": 0}

        def task_progress(self, task_id):
            return (0, 0)

        def load_answers(self, task_id):
            from kernel.models import Answer
            return [Answer(qid="1", value="A", confidence=0.9)]

        def fill_task(self, task_id, answers=None, submit=False, log=None,
                      on_done=None, confirm_overwrite=False, skip_refill=False):
            # 不回调 on_done：避免同步触发回填报告模态框
            self.calls.append(("fill_task", task_id, submit, confirm_overwrite))

        def submit_file(self, task_id, path, on_done=None):
            self.calls.append(("submit_file", task_id, path))
            if on_done:
                on_done(True, "已提交: " + path)

    return StubCtrl()


class FakeFiller:
    def __init__(self, snap_count=0):
        self.snap_count = snap_count
        self.fills = 0
        self.saves = 0

    def snapshot_existing(self):
        vals = ["选项:A", "文本:牛顿"][:self.snap_count]
        return {"count": self.snap_count, "values": vals}

    def fill(self, questions, answers, log=None, shot_dir=None):
        self.fills += 1
        return {"ok": True, "filled": len(answers), "failed": [], "skipped": []}

    def save_draft(self, log=None):
        self.saves += 1
        return {"ok": True, "msg": "草稿已保存"}


def case_controller_guard():
    print("== C1. fill_task 覆盖检测（worker） ==")
    from plugins.controller.service import Controller
    from kernel.models import Task
    from kernel.db import Database

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="misop_")) / "app.db"
    db = Database(str(tmp))
    c = Controller.__new__(Controller)
    c.cfg = FakeCfg()
    c.db = db
    c._lock = threading.Lock()
    c.on_status_change = None
    c.on_watch_log = None
    from kernel.jobs import JobQueue
    c._jobs = JobQueue(name="browser",
                       reset_hooks=(c._reset_run_flags,),
                       cancel_hooks=(c._on_cancel_hooks,))

    t = Task(task_id="t1", title="作业A")
    c.tasks = [t]
    ff = FakeFiller(snap_count=2)
    c.ensure_browser = lambda *a, **k: None
    c._ensure_logged_in = lambda *a, **k: None
    c._open_work_page = lambda task, log=None: ff
    c.load_answers = lambda tid: [SimpleNamespace(qid="1", value="A", to_dict=lambda: {"qid": "1", "value": "A"})]
    c.load_questions = lambda tid: []

    res = {}
    c.fill_task("t1", answers=c.load_answers("t1"),
                on_done=lambda ok, r: res.update(ok=ok, r=r))
    time.sleep(0.5)
    r = res.get("r") or {}
    check("页面已有作答 → need_confirm", isinstance(r, dict) and r.get("need_confirm") is True,
          repr(r))
    check("警告前不执行回填", ff.fills == 0, str(ff.fills))
    check("快照含原答案", (r.get("page_before") or {}).get("count") == 2,
          repr(r.get("page_before")))

    res2 = {}
    c.fill_task("t1", answers=c.load_answers("t1"), confirm_overwrite=True,
                on_done=lambda ok, r: res2.update(ok=ok, r=r))
    time.sleep(0.5)
    r2 = res2.get("r") or {}
    check("确认覆盖后才真正回填", ff.fills == 1, str(ff.fills))
    check("回填报告含覆盖快照", (r2.get("page_before") or {}).get("count") == 2,
          repr(r2.get("page_before")))
    check("快照落盘可查", bool(r2.get("page_before_file"))
          and os.path.exists(r2.get("page_before_file", "")), repr(r2.get("page_before_file")))
    if r2.get("page_before_file"):
        snap = json.load(open(r2["page_before_file"], encoding="utf-8"))
        check("快照内容可还原", snap.get("values") == ["选项:A", "文本:牛顿"], repr(snap))

    # 干净页面（无已有作答）→ 不打扰直接回填
    ff2 = FakeFiller(snap_count=0)
    c._open_work_page = lambda task, log=None: ff2
    res3 = {}
    c.fill_task("t1", answers=c.load_answers("t1"),
                on_done=lambda ok, r: res3.update(ok=ok, r=r))
    time.sleep(0.5)
    r3 = res3.get("r") or {}
    check("干净页面不弹覆盖警告", not r3.get("need_confirm") and ff2.fills == 1, repr(r3))
    check("干净页面无快照噪音", not r3.get("page_before"), repr(r3.get("page_before")))
    db.close()


def case_gui():
    print("== A/B/C2/D. GUI（offscreen） ==")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox, QFileDialog
    from ui.main_window import MainWindow
    from backend import HomeworkAPI
    from kernel.models import Task, TaskType, TaskStatus

    app = QApplication.instance() or QApplication([])
    ctrl = make_stub_ctrl()
    win = MainWindow(HomeworkAPI(ctrl))
    app.processEvents()

    now = time.time()
    tA = Task(task_id="A", course_name="高数", title="作业A", stage="filled",
              deadline_ts=now + 24 * 3600, deadline="1天",
              extra={"has_doc": True, "doc_path": ""})
    tB = Task(task_id="B", course_name="英语", title="作业B", stage="filled",
              deadline_ts=now + 72 * 3600)
    docA = pathlib.Path(tempfile.mkdtemp(prefix="misopdoc_")) / "reportA.docx"
    docA.write_bytes(b"x")
    tA.extra["doc_path"] = str(docA)
    win._tasks = [tA, tB]
    win._reload_table()
    app.processEvents()

    # A. 刷新后恢复选中
    for r in range(win.table.rowCount()):
        if win.table.item(r, 0).data(0x0100) == "A":
            win.table.setCurrentCell(r, 0)
            break
    app.processEvents()
    win._reload_table()
    app.processEvents()
    cur = win._current_task()
    check("刷新后选中不丢（按 task_id 恢复）", cur is not None and cur.task_id == "A",
          repr(cur and cur.task_id))

    # B. 提交确认框复述 课程·标题·截止
    asks = []
    orig_q = QMessageBox.question
    orig_i = QMessageBox.information
    # P1-5 起确认框为 _ask_submit_confirm（自定义框），patch 之避免模态阻塞
    win._ask_submit_confirm = lambda text: (asks.append(text), "cancel")[1]
    QMessageBox.information = staticmethod(lambda *a, **k: asks.append(a) or 0)
    try:
        win._fill_flow(submit=True)
    finally:
        QMessageBox.question = orig_q
        QMessageBox.information = orig_i
    check("提交确认有复述", len(asks) == 1, repr(asks))
    txt = asks[0] if len(asks) == 1 else ""
    check("复述含课程", "高数" in txt, txt)
    check("复述含标题", "作业A" in txt, txt)
    check("复述含截止", "截止" in txt, txt)
    check("选『否』不提交", not any(c[0] == "fill_task" for c in ctrl.calls), repr(ctrl.calls))

    # C2. 覆盖警告（GUI 侧）
    ctrl.calls.clear()
    asks.clear()
    snap = {"count": 2, "values": ["选项:A", "文本:牛顿"]}
    QMessageBox.question = staticmethod(
        lambda *a, **k: (asks.append(a), QMessageBox.No)[1])
    try:
        win._show_fill_report(tA, {"need_confirm": True, "page_before": snap, "submit": False})
    finally:
        QMessageBox.question = orig_q
    txt = asks[0][2] if asks else ""
    check("覆盖警告弹出", len(asks) == 1, repr(asks))
    check("覆盖警告含数量", "2" in txt and "覆盖" in txt, txt)
    check("拒绝覆盖 → 不回填", not any(c[0] == "fill_task" for c in ctrl.calls), repr(ctrl.calls))

    ctrl.calls.clear()
    asks.clear()
    QMessageBox.question = staticmethod(
        lambda *a, **k: (asks.append(a), QMessageBox.Yes)[1])
    try:
        win._show_fill_report(tA, {"need_confirm": True, "page_before": snap, "submit": False})
    finally:
        QMessageBox.question = orig_q
    hit = [c for c in ctrl.calls if c[0] == "fill_task"]
    check("确认覆盖 → 带 confirm_overwrite 重跑",
          len(hit) == 1 and hit[0][3] is True, repr(ctrl.calls))

    # D. 上传文档按 task_id 绑定
    ctrl.calls.clear()
    asks.clear()
    file_dlg = []
    orig_fd = QFileDialog.getOpenFileName
    QFileDialog.getOpenFileName = staticmethod(
        lambda *a, **k: (file_dlg.append(a), ("", ""))[1])
    QMessageBox.question = staticmethod(
        lambda *a, **k: (asks.append(a), QMessageBox.No)[1])
    try:
        # 选中 A：A 有绑定文档 → 不弹文件框，复述来源/目标
        win._on_submit()
    finally:
        QFileDialog.getOpenFileName = orig_fd
        QMessageBox.question = orig_q
    txt = asks[0][2] if asks else ""
    check("A 的上传复述文件名", docA.name in txt, txt)
    check("A 的上传复述目标《作业A》", "作业A" in txt, txt)
    check("A 无需手选文件", not file_dlg, repr(file_dlg))
    check("选『否』不上传", not any(c[0] == "submit_file" for c in ctrl.calls), repr(ctrl.calls))

    # 选中 B：绝不带出 A 的文件
    for r in range(win.table.rowCount()):
        if win.table.item(r, 0).data(0x0100) == "B":
            win.table.setCurrentCell(r, 0)
            break
    win._last_doc_path = str(docA)      # A 的产物残留在全局
    win._last_doc_task_id = "A"
    app.processEvents()
    asks.clear()
    file_dlg.clear()
    QFileDialog.getOpenFileName = staticmethod(
        lambda *a, **k: (file_dlg.append(a), ("", ""))[1])
    try:
        win._on_submit()
    finally:
        QFileDialog.getOpenFileName = orig_fd
    check("B 不带出 A 的文件（弹文件框另选）", bool(file_dlg) and not asks,
          repr((file_dlg, asks)))
    check("B 未误上传 A 的文档",
          not any(c[0] == "submit_file" and "reportA" in str(c[2]) for c in ctrl.calls),
          repr(ctrl.calls))


def main():
    case_controller_guard()
    case_gui()
    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
