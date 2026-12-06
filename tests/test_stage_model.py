# -*- coding: utf-8 -*-
"""P1-1 离线测试：任务阶段模型 + 进度列（不碰网络/真实 LLM）。

A. models：stage 字段/标签/顺序 + to_dict 往返；
B. db：stage 落库往返 + 旧库自动补列不丢数据；
C. controller：set_stage/task_progress/重启还原/扫描合并不冲本地阶段；
D. GUI（offscreen）：进度/阶段列、默认截止升序（未知沉底）、<24h 标急、语义排序键。
"""
from __future__ import annotations
import os
import sys
import time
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

from kernel.models import (Task, TaskType, TaskStatus, STAGE_LABELS,
                             STAGE_ORDER, Question, QuestionType)
from kernel.db import Database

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


def case_models():
    print("== A. 阶段模型 ==")
    t = Task(task_id="x", title="")
    check("stage 默认空（未作答）", t.stage == "", repr(t.stage))
    check("stage_label 默认未作答", t.stage_label == "未作答", t.stage_label)
    t.stage = "checked"
    check("stage_label 已核对", t.stage_label == "已核对", t.stage_label)
    check("to_dict 带 stage", t.to_dict().get("stage") == "checked", repr(t.to_dict()))
    check("六阶段语义顺序递增",
          STAGE_ORDER[""] < STAGE_ORDER["answered"] < STAGE_ORDER["checked"]
          < STAGE_ORDER["filled"] < STAGE_ORDER["submitted_pending"]
          < STAGE_ORDER["platform_done"])
    check("每阶段都有文案", all(STAGE_LABELS.get(k) for k in STAGE_ORDER))


def case_db():
    print("== B. stage 落库/旧库迁移 ==")
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="stage1_")) / "app.db"
    db = Database(str(tmp))
    db.upsert_task({"task_id": "t1", "title": "作业A", "stage": "checked"})
    db.upsert_task({"task_id": "t1", "stage": "filled"}, only=("stage",))
    row = db.get_task("t1")
    check("stage 往返", row.get("stage") == "filled", repr(row.get("stage")))
    check("only=stage 不冲其它列", row.get("title") == "作业A", repr(row.get("title")))
    db.close()

    # 旧库（tasks 无 stage 列）→ 打开自动补列，旧数据不丢
    import sqlite3
    conn = sqlite3.connect(str(tmp))
    conn.execute("CREATE TABLE tasks_old AS SELECT * FROM tasks")
    conn.execute("DROP TABLE tasks")
    conn.execute("""CREATE TABLE tasks (
        task_id TEXT PRIMARY KEY, title TEXT, course_id TEXT, course_name TEXT,
        class_id TEXT, cpi TEXT, enc TEXT, url TEXT, task_type TEXT, status TEXT,
        deadline TEXT, deadline_ts REAL, is_exam INTEGER, extra TEXT, updated_at REAL)""")
    conn.execute("INSERT INTO tasks SELECT task_id, title, course_id, course_name, "
                 "class_id, cpi, enc, url, task_type, status, deadline, deadline_ts, "
                 "is_exam, extra, updated_at FROM tasks_old")
    conn.commit()
    conn.close()
    db2 = Database(str(tmp))
    names = [r["name"] for r in db2.conn.execute("PRAGMA table_info(tasks)").fetchall()]
    check("旧库自动补 stage 列", "stage" in names, repr(names))
    row = db2.get_task("t1")
    check("旧数据不丢", (row or {}).get("title") == "作业A", repr(row))
    db2.upsert_task({"task_id": "t1", "stage": "answered"}, only=("stage",))
    check("补列后可写 stage", db2.get_task("t1").get("stage") == "answered")
    db2.close()


def make_ctrl(db):
    from plugins.controller.service import Controller
    c = Controller.__new__(Controller)   # 不启动完整控制器
    c.db = db
    c.cfg = FakeCfg()
    c.tasks = []
    c._lock = threading.Lock()
    c.on_status_change = None
    c.on_watch_log = None
    return c


def case_controller():
    print("== C. 阶段流转/进度/还原 ==")
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="stage2_")) / "app.db"
    db = Database(str(tmp))
    c = make_ctrl(db)
    t = Task(task_id="t1", title="作业A", stage="")
    c.tasks = [t]

    c.set_stage("t1", "answered")
    check("set_stage 更新内存", t.stage == "answered", repr(t.stage))
    check("set_stage 落库", db.get_task("t1").get("stage") == "answered")
    c.set_stage("t1", "不存在的阶段")
    check("非法阶段不生效", t.stage == "answered", repr(t.stage))

    # 进度计数：missing/omitted/空值不计
    db.replace_questions("t1", [
        {"qid": "1", "content": "a", "qtype": 1, "options": [], "blanks": 0},
        {"qid": "2", "content": "b", "qtype": 1, "options": [], "blanks": 0},
        {"qid": "3", "content": "c", "qtype": 1, "options": [], "blanks": 0},
    ])
    db.save_answer("t1", {"qid": "1", "value": "A", "source": "llm"})
    db.save_answer("t1", {"qid": "2", "value": "", "source": "llm"})       # 空值不计
    db.save_answer("t1", {"qid": "3", "value": None, "source": "missing"})  # missing 不计
    got = c.task_progress("t1")
    check("task_progress 计数 (1, 3)", got == (1, 3), repr(got))

    # 重启还原：stage/extra 都回来
    c2 = make_ctrl(db)
    ts = c2.load_cached_tasks()
    check("重启还原 stage", ts and ts[0].stage == "answered", repr(ts and ts[0].stage))
    t2 = ts[0]
    t2.stage = "filled"
    t2.extra = {"has_doc": True, "materials": "xxx"}
    db.upsert_task({"task_id": "t1", "stage": "filled", "extra": t2.extra})

    # 扫描合并：本地阶段/标记不被冲掉；平台已交升 platform_done
    fresh = Task(task_id="t1", title="作业A(新)", status=TaskStatus.NOT_STARTED,
                 extra={"deadline_parse_error": "x"})
    fresh2 = Task(task_id="t2", title="", status=TaskStatus.SUBMITTED)
    c2.tasks = [t2]
    c2._merge_tasks([fresh, fresh2])
    check("扫描合并保留本地 stage", fresh.stage == "filled", repr(fresh.stage))
    check("扫描合并保留本地标记(has_doc/materials)",
          fresh.extra.get("has_doc") is True and fresh.extra.get("materials") == "xxx",
          repr(fresh.extra))
    check("扫描合并保留新扫描信息", fresh.extra.get("deadline_parse_error") == "x",
          repr(fresh.extra))
    check("平台已交 → platform_done", fresh2.stage == "platform_done", repr(fresh2.stage))

    # 平台确认（watcher）→ platform_done 且落库
    c3 = make_ctrl(db)
    t3 = Task(task_id="t1", title="", stage="submitted_pending")
    c3.tasks = [t3]
    c3._on_watch_changes({"t1": (TaskStatus.NOT_STARTED, TaskStatus.SUBMITTED)})
    check("平台确认已交 → platform_done", t3.stage == "platform_done", repr(t3.stage))
    check("platform_done 落库", db.get_task("t1").get("stage") == "platform_done")
    db.close()


def case_gui():
    print("== D. GUI 进度/阶段列（offscreen） ==")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from PySide6.QtGui import QColor
    from ui.main_window import MainWindow
    from backend import HomeworkAPI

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
            self.calls.append("start_status_watch")

        def task_progress(self, task_id):
            return {"t1": (8, 10)}.get(task_id, (0, 0))

        def set_stage(self, task_id, stage, log=None):
            self.calls.append(("set_stage", task_id, stage))

    app = QApplication.instance() or QApplication([])
    ctrl = StubCtrl()
    win = MainWindow(HomeworkAPI(ctrl))
    app.processEvents()

    check("表格 7 列", win.table.columnCount() == 7, str(win.table.columnCount()))
    check("第 5 列是进度/阶段", win.table.horizontalHeaderItem(4).text() == "进度/阶段",
          win.table.horizontalHeaderItem(4).text())
    check("第 6 列是剩余时间", win.table.horizontalHeaderItem(5).text() == "剩余时间",
          win.table.horizontalHeaderItem(5).text())
    check("第 7 列是截止时间（绝对时间）",
          win.table.horizontalHeaderItem(6).text() == "截止时间",
          win.table.horizontalHeaderItem(6).text())

    now = time.time()
    t1 = Task(task_id="t1", course_name="高数", title="作业A", stage="checked",
              extra={"has_doc": True}, deadline_ts=now + 2 * 3600)          # <24h 急
    t2 = Task(task_id="t2", course_name="英语", title="作业B", stage="",
              deadline_ts=now + 72 * 3600)                                  # 普通
    t3 = Task(task_id="t3", course_name="物理", title="作业C", stage="filled",
              deadline_ts=0)                                                # 未知截止
    win._tasks = [t3, t2, t1]
    win._reload_table()
    app.processEvents()

    # 默认按截止升序：t1 → t2 → t3（未知沉底）
    order = [win.table.item(r, 0).data(0x0100) for r in range(win.table.rowCount())]
    check("默认截止升序、未知沉底", order == ["t1", "t2", "t3"], repr(order))

    # 阶段列文案
    r1 = order.index("t1")
    r3 = order.index("t3")
    txt1 = win.table.item(r1, 4).text()
    txt3 = win.table.item(r3, 4).text()
    check("进度/阶段文案（8/10 · 已核对 · 生成文档）",
          txt1 == "8/10 · 已核对 · 生成文档", repr(txt1))
    check("无题目数据时只显示阶段", txt3 == "已回填·草稿已存", repr(txt3))

    # 截止：剩余时间（相对）+ 截止时间（绝对，新增第 7 列）同屏都给
    from datetime import datetime
    import re as _re
    cd1 = win.table.item(r1, 5).text()
    dl1 = win.table.item(r1, 6).text()
    check("剩余时间列是相对文案（N小时N分钟）", bool(_re.fullmatch(r"\d+小时\d+分钟", cd1)),
          repr(cd1))
    check("截止时间列是绝对时间（YYYY-MM-DD HH:MM）",
          dl1 == datetime.fromtimestamp(t1.deadline_ts).strftime("%Y-%m-%d %H:%M"),
          repr(dl1))
    check("截止时间列排序键=真实时间戳（不按文本排）",
          win.table.item(r1, 6).data(0x0101) == (0, t1.deadline_ts),
          repr(win.table.item(r1, 6).data(0x0101)))
    check("未知截止两列都显示未知",
          win.table.item(r3, 5).text() == "未知" and win.table.item(r3, 6).text() == "未知",
          repr((win.table.item(r3, 5).text(), win.table.item(r3, 6).text())))

    # <24h 标急
    bg1 = win.table.item(r1, 0).background().color()
    bg2 = win.table.item(order.index("t2"), 0).background().color()
    check("<24h 行底色标急", bg1 == QColor("#FFF1E0"), bg1.name())
    check("远期行不标急", bg2 != QColor("#FFF1E0"), bg2.name())

    # 语义排序键
    it_status = win.table.item(r1, 3)
    it_stage = win.table.item(r1, 4)
    check("状态列按语义序", it_status.data(0x0101) == 0, repr(it_status.data(0x0101)))
    check("阶段列按阶段序", it_stage.data(0x0101) == STAGE_ORDER["checked"],
          repr(it_stage.data(0x0101)))


def main():
    case_models()
    case_db()
    case_controller()
    case_gui()
    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
