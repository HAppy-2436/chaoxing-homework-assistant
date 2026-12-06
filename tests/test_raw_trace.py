# -*- coding: utf-8 -*-
"""P0-11 raw 落库可追溯测试（不碰网络/真实 LLM）：

A. solver 产出的 Answer 带净化前原文（raw）；
B. db 保存/读取 answers 时 raw 往返不丢（旧库无 raw 列自动补列）；
C. controller.load_answers 还原 Answer.raw；
D. raw 与 cleaned 并存可对照（净化改动可追溯）。
"""
from __future__ import annotations
import os
import sys
import json
import time
import pathlib
import tempfile
from types import SimpleNamespace

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from kernel.models import Answer, Question, QuestionType
from plugins.humanize.service import Humanizer
from plugins.solver.service import Solver
from kernel.db import Database

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


class FixedLLM:
    def __init__(self, answer, conf=0.9):
        self.answer, self.conf = answer, conf

    def answer_question(self, *a, **kw):
        return SimpleNamespace(ok=True, error="",
                               data={"answer": self.answer, "reason": "因为…"},
                               confidence=self.conf)


def make_solver(answer, conf=0.9):
    hcfg = SimpleNamespace(choice_accuracy=1.0, choice_random_when_unsure=False,
                           fill_allow_omit=True, fill_style="student",
                           action_delay_ms=[0, 0], answer_delay_ms=[0, 0],
                           unsure_threshold=0.4)
    hz = Humanizer(hcfg)
    scfg = SimpleNamespace(get=lambda k, d=None: {"min_confidence": 0.35,
                                                  "skip_on_uncertain": False}.get(k, d))
    return Solver(FixedLLM(answer, conf), hz, scfg)


def case_solver_raw():
    print("== A. solver 带净化前原文 ==")
    q = Question(qid="1", content="谁发明了微积分", qtype=QuestionType.FILL, blanks=1)
    s = make_solver("**答案**：牛顿，英国物理学家")
    a = s.solve_one(q)
    check("净化后 value=牛顿", a.value == ["牛顿"], repr(a.value))
    check("raw 保留原文（可追溯）", a.raw == "**答案**：牛顿，英国物理学家", repr(a.raw))

    q2 = Question(qid="2", content="质数", qtype=QuestionType.SINGLE,
                  options=[{"label": "A", "text": "15"}, {"label": "B", "text": "37"}])
    s2 = make_solver("这道题考查质数。答案是 37")
    a2 = s2.solve_one(q2)
    check("单选净化后 value=B", a2.value == "B", repr(a2.value))
    check("单选 raw 保留原文", a2.raw == "这道题考查质数。答案是 37", repr(a2.raw))


def case_db_roundtrip():
    print("== B. db raw 往返 + 旧库补列 ==")
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="rawtrace_")) / "app.db"
    db = Database(str(tmp))
    # 模拟旧库：删掉 raw 列后重开 → 自动补列
    db.save_answer("t1", {"qid": "1", "value": ["牛顿"], "confidence": 0.9,
                          "source": "llm", "rationale": "",
                          "raw": "**答案**：牛顿，英国物理学家"})
    got = db.list_answers("t1")
    check("raw 往返不丢", got and got[0].get("raw") == "**答案**：牛顿，英国物理学家",
          repr(got and got[0].get("raw")))
    check("value 同时保留净化结果", got and got[0].get("value") == ["牛顿"], repr(got and got[0].get("value")))
    # raw 为列表也可往返
    db.save_answer("t1", {"qid": "2", "value": ["A", "B"], "confidence": 1.0,
                          "source": "llm", "rationale": "", "raw": ["A", "B", "C"]})
    got2 = db.list_answers("t1")
    r2 = next((x for x in got2 if x.get("qid") == "2"), {})
    check("raw 列表结构往返", r2.get("raw") == ["A", "B", "C"], repr(r2.get("raw")))
    db.close()

    # 旧库（无 raw 列）→ 打开自动补列，旧数据不丢
    import sqlite3
    conn = sqlite3.connect(str(tmp))
    conn.execute("CREATE TABLE answers_old AS SELECT * FROM answers")
    conn.execute("DROP TABLE answers")
    cols = "task_id TEXT, qid TEXT, value TEXT, confidence REAL, source TEXT, rationale TEXT, created_at REAL"
    conn.execute("CREATE TABLE answers (%s, PRIMARY KEY (task_id, qid))" % cols)
    conn.execute("INSERT INTO answers SELECT task_id, qid, value, confidence, source, rationale, created_at FROM answers_old")
    conn.commit()
    conn.close()
    db2 = Database(str(tmp))
    names = [r["name"] for r in db2.conn.execute("PRAGMA table_info(answers)").fetchall()]
    check("旧库自动补 raw 列", "raw" in names, repr(names))
    old = db2.list_answers("t1")
    check("旧数据迁移后不丢", len(old) == 2, str(len(old)))
    db2.save_answer("t1", {"qid": "3", "value": "B", "raw": "答案是 B"})
    check("补列后可写 raw", any(x.get("raw") == "答案是 B" for x in db2.list_answers("t1")))
    db2.close()


def case_controller_load():
    print("== C. controller.load_answers 还原 raw ==")
    from plugins.controller.service import Controller
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="rawtrace2_")) / "app.db"
    db = Database(str(tmp))
    db.save_answer("t9", {"qid": "1", "value": ["牛顿"], "confidence": 0.9,
                          "source": "llm", "rationale": "r", "raw": "答案是牛顿"})
    c = Controller.__new__(Controller)   # 不启动完整控制器，只验证还原逻辑
    c.db = db
    out = c.load_answers("t9")
    check("load_answers 带回 raw", out and out[0].raw == "答案是牛顿",
          repr(out and out[0].raw))
    d = out[0].to_dict()
    check("to_dict 含 raw（save_answers 全量落库）", d.get("raw") == "答案是牛顿", repr(d))
    db.close()


def case_trace_pair():
    print("== D. raw/cleaned 并存可对照 ==")
    q = Question(qid="3", content="填空", qtype=QuestionType.FILL, blanks=2)
    s = make_solver("空1：sin(x), cos(x)\n空2：pi")
    a = s.solve_one(q)
    check("净化结果按位", a.value == ["sin(x), cos(x)", "pi"], repr(a.value))
    check("raw 保留完整原文（对照净化改动）",
          a.raw == "空1：sin(x), cos(x)\n空2：pi", repr(a.raw))
    check("raw 与 value 并存", a.raw != a.value)


def main():
    case_solver_raw()
    case_db_roundtrip()
    case_controller_load()
    case_trace_pair()
    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
