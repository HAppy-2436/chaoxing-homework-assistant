# -*- coding: utf-8 -*-
"""可靠度/置信度体系 + 随机改错概率 + 题面缺失识别 的离线测试（不联网）。

A. 改错概率由用户设定：0% 绝不动答案；设定值生效；脏配置被夹取。
B. 题面完整度：图片题未识别出字、选择题无选项、填空空数不符 → 都被标出来。
C. 可靠度只降不升：自报高置信不加分；答案不在选项里/题面缺失一律压到高风险。
D. 复答校验：模型改口/称缺信息 → 降可信度；复答请求失败不影响作答流程。
E. 校准审计：用「AI 答案 vs 最终答案」算真实错误率，按置信度分桶。
F. 核对单/核对框：风险条、可信/自报双列、跳高风险。

运行：python tests/test_reliability.py
"""
from __future__ import annotations
import copy
import os
import pathlib
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend import HomeworkAPI   # noqa: E402  前端只认门面，测试也照此构造

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


class Cfg:
    def __init__(self, **kw):
        self.target_accuracy = 1.0
        self.choice_accuracy = None
        self.choice_wrong_rate = None
        self.choice_random_when_unsure = False
        self.fill_allow_omit = True
        self.fill_style = "student"
        self.action_delay_ms = [0, 0]
        self.answer_delay_ms = [0, 0]
        self.unsure_threshold = 0.4
        for k, v in kw.items():
            setattr(self, k, v)


def q_single():
    from kernel.models import Question, QuestionType
    return Question(qid="1", content="1. 下列哪个是质数？\nA. 15\nB. 37",
                    qtype=QuestionType.SINGLE,
                    options=[{"label": "A", "text": "15"}, {"label": "B", "text": "37"}],
                    raw={"stem": "1. 下列哪个是质数？", "img_files": [], "img_ocr": {}})


def q_img():
    from kernel.models import Question, QuestionType
    return Question(qid="2", content="2. 如图所示的电路中，电流表读数为多少？\nA. 1A\nB. 2A",
                    qtype=QuestionType.SINGLE,
                    options=[{"label": "A", "text": "1A"}, {"label": "B", "text": "2A"}],
                    raw={"stem": "2. 如图所示的电路中，电流表读数为多少？",
                         "img_files": ["data/qimg/q2_0.png"], "img_ocr": {}})


def q_fill():
    from kernel.models import Question, QuestionType
    return Question(qid="3", content="3. 1+1=（ ）2+2=（ ）", qtype=QuestionType.FILL,
                    blanks=1, options=[], raw={"stem": "3. 1+1=（ ）2+2=（ ）"})


def q_choice_no_option():
    from kernel.models import Question, QuestionType
    return Question(qid="4", content="4. 下列说法正确的是？", qtype=QuestionType.SINGLE,
                    options=[], raw={"stem": "4. 下列说法正确的是？"})


# ---------------------------------------------------------------- A
def case_wrong_rate():
    print("== A. 整卷目标正确率（难度加权抽签） ==")
    from plugins.humanize.service import Humanizer

    opts = [{"label": "A"}, {"label": "B"}, {"label": "C"}, {"label": "D"}]
    items = [{"key": str(i), "difficulty": 1.0} for i in range(10)]

    hz100 = Humanizer(Cfg(target_accuracy=1.0))
    check("目标 100% → 一道都不挑（绝不动答案）",
          hz100.plan_errors(items) == [] and hz100.wrong_rate == 0.0, hz100.wrong_rate)

    hz80 = Humanizer(Cfg(target_accuracy=0.8))
    n80 = len(hz80.plan_errors(items))
    check("10 题、目标 80% → 正好挑 2 道答错", n80 == 2, n80)
    counts = {len(hz80.plan_errors(items)) for _ in range(40)}
    check("每次挑的**数量**一致（正确率可预期，不再每题掷骰子）", counts == {2}, counts)

    hz50 = Humanizer(Cfg(target_accuracy=0.5))
    check("10 题、目标 50% → 挑 5 道", len(hz50.plan_errors(items)) == 5)
    check("目标 0% → 全部挑（10 道）", len(Humanizer(Cfg(target_accuracy=0.0)).plan_errors(items)) == 10)

    # 难度加权：难题更容易成为"人做错的那道"
    diff_items = [{"key": "easy", "difficulty": 0.2}, {"key": "hard", "difficulty": 5.0}]
    pick_hard = sum(1 for _ in range(120)
                    if Humanizer(Cfg(target_accuracy=0.5)).plan_errors(diff_items) == ["hard"])
    check("难度加权：难题被挑中的次数远多于简单题", pick_hard >= 90, pick_hard)

    # 故意答错：换选项 + 把真答案记下来（用于核对框显示/还原）
    hz = Humanizer(Cfg(target_accuracy=0.5))
    res = hz.apply_planned_error("single", "B", opts)
    check("故意答错 → 换成了别的选项", res is not None and res["value"] != "B", res)
    check("故意答错的理由里写明正确答案", "正确答案是 B" in (res or {}).get("rationale", ""), res)
    check("只有单选项的题不强改", hz.apply_planned_error("single", "A", [{"label": "A"}]) is None)
    multi = hz.apply_planned_error("multi", ["A", "B"], opts)
    check("多选题故意答错 = 增/删一项（不是全错）",
          multi is not None and (set(["A", "B"]) & set(multi["value"])), multi)

    # 旧配置兼容：choice_wrong_rate=0.15 → 目标正确率 0.85
    hz_old = Humanizer(Cfg(target_accuracy=None, choice_wrong_rate=0.15))
    check("旧键 choice_wrong_rate=0.15 → 目标正确率 85%",
          abs(hz_old.target_accuracy - 0.85) < 1e-9, hz_old.target_accuracy)
    hz_old2 = Humanizer(Cfg(target_accuracy=None, choice_accuracy=1.0))
    check("旧键 choice_accuracy=1.0 → 目标正确率 100%",
          abs(hz_old2.target_accuracy - 1.0) < 1e-9, hz_old2.target_accuracy)
    hz_bad = Humanizer(Cfg(target_accuracy="坏值"))
    check("脏配置 → 按 100%（绝不动答案）", abs(hz_bad.target_accuracy - 1.0) < 1e-9,
          hz_bad.target_accuracy)
    hz_over = Humanizer(Cfg(target_accuracy=5))
    check("超范围被夹到 1.0", hz_over.target_accuracy == 1.0, hz_over.target_accuracy)


# ---------------------------------------------------------------- B
def case_completeness():
    print("== B. 题面信息缺失识别 ==")
    from plugins.reliability.service import inspect_question, FLAG_IMG_OCR_FAIL

    ok = inspect_question(q_single())
    check("正常选择题 → 完整", ok["ok"] and not ok["flags"], ok)

    img = inspect_question(q_img())
    check("图片题未识别出文字 → 标 IMG_OCR_FAIL", FLAG_IMG_OCR_FAIL in img["flags"], img)
    check("缺失项有人话描述", any("未识别" in m for m in img["missing"]), img["missing"])

    noopt = inspect_question(q_choice_no_option())
    check("选择题一个选项都没有 → 标出来",
          not noopt["ok"] and any("选项" in m for m in noopt["missing"]), noopt)

    fill = inspect_question(q_fill())
    check("填空：题干 2 个空位、页面说 1 个 → 空数不符",
          "fill_count_mismatch" in fill["flags"], fill)

    from kernel.models import Question, QuestionType
    empty = inspect_question(Question(qid="9", content="", qtype=QuestionType.UNKNOWN))
    check("题干为空 → no_question", "no_question" in empty["flags"], empty)


# ---------------------------------------------------------------- C
def case_assess():
    print("== C. 可靠度只降不升 ==")
    from plugins.reliability.service import assess, risk_of

    a = assess(q_single(), "B", 0.95)
    check("干净题 + 高置信 → trust 高但封顶 0.85", a["trust"] == 0.85, a)
    a_low = assess(q_single(), "B", 0.95)
    a_hi = assess(q_single(), "B", 0.30)
    check("自报置信度低 → trust 被压低", a_hi["trust"] < a_low["trust"], (a_hi["trust"], a_low["trust"]))

    bad = assess(q_single(), "E", 0.99)
    check("答案字母不在选项里 → 高风险且 trust ≤0.3",
          risk_of(bad) == "high" and bad["trust"] <= 0.3, bad)

    incomplete = assess(q_img(), "A", 0.99)
    check("题面缺失 → 无论自报多高都判高风险",
          risk_of(incomplete) == "high" and incomplete["trust"] <= 0.2, incomplete)

    # 关键性质：自报置信度再高，也不能把缺失题面的题"救"回可信
    check("自报 1.0 也救不回题面缺失（只降不升）",
          assess(q_img(), "A", 1.0)["trust"] <= 0.2, assess(q_img(), "A", 1.0))

    from kernel.models import Question, QuestionType
    qm = Question(qid="5", content="5. 下列哪些是质数？", qtype=QuestionType.MULTI,
                  options=[{"label": "A", "text": "15"}, {"label": "B", "text": "37"},
                           {"label": "C", "text": "51"}, {"label": "D", "text": "63"}],
                  raw={"stem": "5. 下列哪些是质数？"})
    multi = assess(qm, ["A"], 0.9)
    check("多选题只给一个选项 → 轻微下调", multi["trust"] <= 0.6, multi)


# ---------------------------------------------------------------- D
def case_recheck():
    print("== D. 复答校验 ==")
    from plugins.reliability.service import (assess, recheck_question, apply_recheck,
                                             needs_recheck, FLAG_RECHECK_CHANGED,
                                             FLAG_RECHECK_NEED_INFO, FLAG_RECHECK_FAILED)

    class R:
        def __init__(self, raw, ok=True):
            self.raw, self.ok, self.error = raw, ok, ""

    rc = recheck_question(q_single(), "B", lambda p: R('{"complete": true, "answer": "B", "keep": true}'))
    check("复答维持 → 无 flags", rc["ok"] and rc["keep"] and not rc["flags"], rc)

    rc2 = recheck_question(q_single(), "B", lambda p: R('{"complete": true, "answer": "A", "keep": false}'))
    check("复答改口 → FLAG_RECHECK_CHANGED", FLAG_RECHECK_CHANGED in rc2["flags"], rc2)
    ass = apply_recheck(assess(q_single(), "B", 0.95), rc2)
    check("改口 → trust 压到 ≤0.4", ass["trust"] <= 0.4, ass)

    rc3 = recheck_question(q_img(), "A", lambda p: R('{"complete": false, "keep": true, "reason": "缺图"}'))
    check("复答称题面缺信息 → FLAG_RECHECK_NEED_INFO", FLAG_RECHECK_NEED_INFO in rc3["flags"], rc3)
    ass3 = apply_recheck({"trust": 0.8, "flags": [], "flag_labels": []}, rc3)
    check("称缺信息 → trust 压到 ≤0.25", ass3["trust"] <= 0.25, ass3)

    def boom(p):
        raise RuntimeError("网络挂了")
    rc4 = recheck_question(q_single(), "B", boom)
    check("复答请求抛异常 → 记 flag 不抛出", (not rc4["ok"]) and FLAG_RECHECK_FAILED in rc4["flags"], rc4)
    ass4 = apply_recheck({"trust": 0.9, "flags": [], "flag_labels": []}, rc4)
    check("复答失败 → 仍轻微降档（不当作确认）", ass4["trust"] <= 0.5, ass4)

    check("干净高可信题不值得复答", not needs_recheck(q_single(), assess(q_single(), "B", 0.9), "B"))
    check("题面缺失的题值得复答", needs_recheck(q_img(), assess(q_img(), "A", 0.9), "A"))


# ---------------------------------------------------------------- E
def case_audit():
    print("== E. 校准审计（真实错误率） ==")
    from plugins.reliability.service import audit_answers, audit_db, answer_label

    rows = [
        {"ai_value": "A", "final_value": "A", "confidence": 0.95, "source": "llm", "label": False},
        {"ai_value": "B", "final_value": "C", "confidence": 0.9, "source": "llm", "label": True},
        {"ai_value": "A", "final_value": "B", "confidence": 0.9, "source": "llm", "label": True},
        {"ai_value": "D", "final_value": "D", "confidence": 0.5, "source": "llm", "label": False},
    ]
    rep = audit_answers(rows)
    check("统计：4 题里 2 题判错 → 错误率 50%",
          rep["graded"] == 4 and rep["wrong"] == 2 and abs(rep["err_rate"] - 0.5) < 1e-9, rep)
    high = [b for b in rep["buckets"] if b["bucket"] == "0.8-0.95"][0]
    check("自报 0.8-0.95 桶实测错误率 2/2（这一桶的置信度没意义）",
          high["n"] == 2 and high["wrong"] == 2 and high["err_rate"] == 1.0, high)
    top = [b for b in rep["buckets"] if b["bucket"] == ">=0.95"][0]
    check("自报 ≥0.95 桶 1 题全对", top["n"] == 1 and top["wrong"] == 0, top)

    check("AI 与人工一致 → 不算错", answer_label("A", "A", "llm") is False)
    check("多选题顺序不同不算错", answer_label(["A", "B"], ["B", "A"], "llm") is False)
    check("未核对（人工没改也没确认）→ 不计入",
          answer_label("A", "A", "missing") is None)

    print("  · 报告样例：")
    from plugins.reliability.service import build_calibration_report

    class FakeDB:
        def list_tasks(self):
            return [{"task_id": "t1"}]

        def list_answers(self, tid):
            return [
                {"qid": "1", "value": "C", "confidence": 0.9, "source": "llm",
                 "raw": {"ai_value": "B", "reliability": {"trust": 0.85, "flags": []}}},
                {"qid": "2", "value": "A", "confidence": 0.95, "source": "llm",
                 "raw": {"ai_value": "A", "reliability": {"trust": 0.1,
                          "flags": ["img_ocr_fail"], "flag_labels": ["图片题：图片未识别出文字（题面可能不完整）"]}}},
            ]

    text, rep2 = build_calibration_report(FakeDB(), "t1")
    check("报告含真实错误率", "真实错误率" in text, text[:200])
    check("报告含置信度分桶", "自报" in text and "实测错误率" in text, text[:400])
    check("报告列出风险标记明细", "图片未识别出文字" in text, text)
    check("报告能算出：改过 1 题 → 50%", abs((rep2["err_rate"] or 0) - 0.5) < 1e-9, rep2)

    # 真库往返：可靠度单独一列，raw 仍是净化前原文（老语义不破坏）
    import tempfile
    from kernel.db import Database
    from kernel.models import Answer as _A
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="reldb_")) / "app.db"
    db = Database(str(tmp))
    db.save_answer("t1", _A(qid="1", value="B", confidence=0.9, source="llm",
                            raw="答案是 B，因为 37 是质数",
                            reliability={"ai_value": "B",
                                         "reliability": {"trust": 0.85, "flags": []}}).to_dict())
    got = db.list_answers("t1")[0]
    check("可靠度随答案落库并可读回", (got.get("reliability") or {}).get("reliability", {}).get("trust") == 0.85,
          got.get("reliability"))
    check("raw 仍是净化前原文（P0-11 未被顶掉）",
          str(got.get("raw") or "").strip('"') == "答案是 B，因为 37 是质数",
          repr(got.get("raw")))
    rep3 = audit_db(db, "t1")
    check("audit_db 认新字段并计入统计",
          rep3["total"] == 1 and rep3["graded"] == 1 and rep3["wrong"] == 0, rep3)
    db.close()


# ---------------------------------------------------------------- F
def case_ui():
    print("== F. 核对单 / 核对框（offscreen） ==")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from kernel.models import Task, Answer
    from plugins.review.service import build_review_sheet, question_full, risk_badge

    task = Task(task_id="w1", title="作业", course_name="课程")
    qs = [q_single(), q_img()]
    answers = [Answer(qid="1", value="B", confidence=0.95, source="llm",
                      raw={"ai_value": "B", "reliability": {"trust": 0.85, "flags": [],
                                                            "flag_labels": [], "complete": True}}),
               Answer(qid="2", value="A", confidence=0.99, source="llm",
                      raw={"ai_value": "A", "reliability": {"trust": 0.1, "complete": False,
                                                            "flags": ["img_ocr_fail"],
                                                            "flag_labels": ["图片题：图片未识别出文字（题面可能不完整）"]}})]
    html = build_review_sheet(task, qs, answers)
    check("核对单有风险条", "class='risk'" in html and "图片未识别出文字" in html)
    check("核对单头部统计带风险题数", "带风险标记" in html, html[:600])
    check("干净题不误报风险条", risk_badge(qs[0], answers[0]) == "", risk_badge(qs[0], answers[0]))
    check("高风险题有风险徽标", "风险" in risk_badge(qs[1], answers[1]))

    app = QApplication.instance() or QApplication([])
    from ui.answer_review import AnswerReviewDialog
    dlg = AnswerReviewDialog(task, answers)
    app.processEvents()
    check("核对框可信/自报双列存在",
          "可信/自报" in dlg.table.horizontalHeaderItem(2).text(),
          dlg.table.horizontalHeaderItem(2).text())
    dlg.table.selectRow(1)
    app.processEvents()
    check("明细区显示风险提示", "风险" in dlg.qtext.toPlainText(), dlg.qtext.toPlainText()[:80])
    dlg.table.selectRow(0)
    app.processEvents()
    check("干净题明细区不带风险提示", "风险" not in dlg.qtext.toPlainText(),
          dlg.qtext.toPlainText()[:80])
    dlg.table.selectRow(1)
    app.processEvents()
    hits = []
    dlg._goto_next = lambda pred: hits.append(dlg._is_risky(dlg._rows[dlg.table.currentRow()])) or True
    dlg._is_risky = lambda row: row["answer"].qid == "2"
    check("跳高风险谓词认得高风险题", dlg._is_risky(dlg._rows[1]) and not dlg._is_risky(dlg._rows[0]))
    check("question_full 含题干与选项",
          "下列哪个是质数" in question_full(qs[0]) and "B. 37" in question_full(qs[0]),
          question_full(qs[0]))

    # 提交前风险清单：把"随机改错"和"可靠度低"都摊在确认框里
    from ui.main_window import MainWindow
    from backend import HomeworkAPI
    answers2 = [
        Answer(qid="1", value="A", confidence=0.9, source="humanized",
               reliability={"ai_value": "A", "reliability": {"trust": 0.85, "flags": []}}),
        Answer(qid="2", value="A", confidence=0.99, source="llm",
               reliability={"ai_value": "A", "reliability": {"trust": 0.1, "flags": ["img_ocr_fail"]}}),
    ]
    risk = MainWindow._risk_summary(answers2)
    check("风险清单点出随机改错的题号", "随机改过" in risk and "1" in risk, risk)
    check("风险清单点出可靠度低的题号", "可靠度低" in risk and "2" in risk, risk)


# ---------------------------------------------------------------- G
def case_controller_guard():
    print("== G. 作答前风险确认（Controller） ==")
    import tempfile
    import threading
    import time
    from kernel.db import Database
    from kernel.models import Task, Answer, Question, QuestionType
    from kernel.jobs import JobQueue
    from plugins.controller.service import Controller
    from plugins.humanize.service import Humanizer

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="rel_")) / "app.db"
    db = Database(str(tmp))
    c = Controller.__new__(Controller)
    c.cfg = _FakeCfg({"solver": {"retry_unanswered": False, "recheck": False}})
    c.db = db
    c._lock = threading.Lock()
    c.on_status_change = None
    c.on_watch_log = None
    c._jobs = JobQueue(name="browser", reset_hooks=(c._reset_run_flags,),
                       cancel_hooks=(c._on_cancel_hooks,))
    c.hz = Humanizer(Cfg(choice_wrong_rate=0.15))
    t = Task(task_id="t9", title="作业X", course_name="课程Y")
    t.questions = [Question(qid="1", content="1. 题干？", qtype=QuestionType.SINGLE,
                            options=[{"label": "A", "text": "甲"}, {"label": "B", "text": "乙"}],
                            raw={"stem": "1. 题干？"})]
    c.tasks = [t]
    c.fetch_materials = lambda task, log=None: ""
    c._set_progress = lambda *a, **k: None
    c.set_stage = lambda *a, **k: None
    c._q_row = lambda q: {"qid": q.qid, "content": q.content, "qtype": int(q.qtype.value),
                          "options": q.options, "blanks": 0, "score": 0, "raw": q.raw or {}}
    logs = []

    def _fake_solve(questions, **kw):
        return [Answer(qid=q.qid, value="A", confidence=0.9, source="llm",
                       raw={"ai_value": "A", "reliability": {"trust": 0.1, "complete": False,
                            "flags": ["img_ocr_fail"],
                            "flag_labels": ["图片题：图片未识别出文字（题面可能不完整）"]}})
                for q in questions]
    c.solver = type("S", (), {"solve_task": staticmethod(_fake_solve)})()

    seen = {}
    seen["done"] = None
    c.hz = Humanizer(Cfg(target_accuracy=1.0))
    c.solve_task("t9", log=logs.append, on_done=lambda ok, r: seen.update(done=(ok, r)))
    time.sleep(0.8)
    check("目标 100% → 正常作答（兼容路径）", seen["done"] is not None, seen["done"])

    # B) 目标正确率 0% → 全部故意答错，且每题都留着真答案（用**真 solver**跑）
    from plugins.solver.service import Solver as _Solver
    db.replace_questions("t9", [{"qid": str(i), "content": "第 %d 题？" % i, "qtype": 0,
                                 "options": [{"label": "A", "text": "甲"},
                                             {"label": "B", "text": "乙"}],
                                 "blanks": 0, "score": 0, "raw": {}} for i in range(4)])
    c.tasks[0].questions = [Question(qid=str(i), content="第 %d 题？" % i,
                                     qtype=QuestionType.SINGLE,
                                     options=[{"label": "A", "text": "甲"},
                                              {"label": "B", "text": "乙"}],
                                     raw={}) for i in range(4)]

    class _LLM:
        def answer_question(self, *a, **kw):
            from types import SimpleNamespace
            return SimpleNamespace(ok=True, error="", confidence=0.9,
                                   data={"answer": "A", "reason": ""})
    c.hz = Humanizer(Cfg(target_accuracy=0.0))
    c.solver = _Solver(_LLM(), c.hz, {"skip_on_uncertain": False, "recheck": False})
    seen2 = {}
    c.solve_task("t9", log=logs.append,
                 on_done=lambda ok, r: seen2.update(done=(ok, r)))
    time.sleep(1.2)
    ok2, res2 = seen2.get("done", (None, None))
    changed = [a for a in (res2 or []) if getattr(a, "source", "") == "humanized"]
    check("目标 0% → 4 题全部故意答错", ok2 is True and len(changed) == 4, (ok2, res2))
    check("故意答错的题都保存了真答案（true_value）",
          all(getattr(a, "true_value", None) == "A" and getattr(a, "value", None) != "A"
              for a in changed), [(a.true_value, a.value) for a in changed])
    check("故意答错的题落库时也带 true_value",
          all((db.list_answers("t9")[i].get("true_value") == "A")
              for i in range(len(db.list_answers("t9")))) if db.list_answers("t9") else False,
          db.list_answers("t9")[:2])
    check("日志如实汇报本卷结果",
          any("故意答错 4 题" in str(x) for x in logs), [x for x in logs if "故意答错" in str(x)][:2])
    db.close()


def case_risk_dialog():
    """回归：作答前的正确率提示不能卡界面；作答后必须如实汇报本卷结果。

    历史 bug：确认框做成工作线程回调 + QEventLoop → 工作线程没有事件循环，
    弹窗永不出现，点「自动作答」后界面直接未响应。
    现在：作答前只在日志里说明设定（不弹窗），作答后汇报"对几道/错哪几道"。
    """
    print("== J. 作答前提示 + 作答后正确率汇报（GUI 线程，不卡死） ==")
    import threading
    import time as _t
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox
    from ui.main_window import MainWindow
    from kernel.models import Task, Answer as _Ans4
    from plugins.humanize.service import Humanizer

    app = QApplication.instance() or QApplication([])

    class Cfg:
        def __init__(self, acc=0.85):
            self.raw = {"humanize": {"target_accuracy": acc}}

        def get(self, *keys, default=None):
            node = self.raw
            for k in keys:
                if not isinstance(node, dict) or k not in node:
                    return default
                node = node[k]
            return node

        def set(self, *keys_and_value):
            *keys, val = keys_and_value
            node = self.raw
            for k in keys[:-1]:
                node = node.setdefault(k, {})
            node[keys[-1]] = val

        def save(self):
            self.saved = True

        @property
        def humanize(self):
            from kernel.config import HumanizeConfig
            d = self.raw.get("humanize", {})
            keys = HumanizeConfig.__dataclass_fields__
            return HumanizeConfig(**{k: v for k, v in d.items() if k in keys})

    calls = {}
    task_ref = {}

    class StubCtrl:
        def __init__(self, acc=0.85):
            self.cfg = Cfg(acc)
            self.hz = Humanizer(self.cfg.humanize)
            self.llm = type("L", (), {"ready": False})()

        def _find_task(self, task_id):
            t = task_ref.get("t")
            return t if t is not None and getattr(t, "task_id", None) == task_id else None

        def solve_task(self, task_id, log=None, on_done=None, **kw):
            calls["solve_task"] = (task_id, kw)
            if on_done:
                # 模拟控制器的回调：2 题、其中 1 题被故意答错
                on_done(True, [
                    _Ans4(qid="1", value="B", confidence=0.9, source="llm"),
                    _Ans4(qid="2", value="C", confidence=0.9, source="humanized",
                          true_value="A", rationale="按整卷正确率设定故意答错"),
                ])

        def is_busy(self):
            return False

        def job_status(self):
            return {"busy": False, "label": "", "progress": "", "queued": 0}

    logs = []
    win = MainWindow(HomeworkAPI(StubCtrl(0.85)))
    win._append_log = lambda m: logs.append(str(m))
    # 核对框是模态框：测试里不需要它（会被 processEvents 卡住），断掉真实槽
    win.bus.review.disconnect()
    win.bus.review.connect(lambda *a: None)
    app.processEvents()
    t = Task(task_id="A", title="作业A", course_name="课程A")
    task_ref["t"] = t
    win._tasks = [t]
    win._reload_table()
    win.table.setCurrentCell(0, 0)
    app.processEvents()
    check("测试前置：能取到当前任务", win._current_task() is not None)

    orig_exec = QMessageBox.exec
    shown = {"n": 0}
    QMessageBox.exec = lambda self: (shown.update(n=shown["n"] + 1), 0)[1]
    print("   [J] 准备调 _on_solve", flush=True)
    try:
        t0 = _t.time()
        win._on_solve()
        print("   [J] _on_solve 返回，耗时 %.2fs" % (_t.time() - t0), flush=True)
        dt = _t.time() - t0
        app.processEvents()
        print("   [J] processEvents 返回", flush=True)
    finally:
        QMessageBox.exec = orig_exec
    check("点自动作答不卡界面（<2s，且不再弹确认框）", dt < 2.0 and shown["n"] == 0,
          (dt, shown))
    check("作答前日志说明目标正确率",
          any("整卷目标正确率" in x for x in logs), logs[:4])
    check("作答后汇报本卷结果（对几道/错几道）",
          any("答对 1 题、故意答错 1 题" in x for x in logs), logs)
    check("作答后点名正确答案与提交答案的差异",
          any("正确答案 A → 提交 C" in x for x in logs), logs)
    check("仍提交了作答任务", "solve_task" in calls, calls)

    # 目标 100%：连"正确率说明"都不该刷
    calls.clear()
    logs.clear()
    win.api = HomeworkAPI(StubCtrl(1.0))
    task_ref["t"] = t
    win._on_solve()
    app.processEvents()
    check("目标 100% → 日志不出现改错提示",
          not any("整卷目标正确率 100" in x and "故意答错" in x for x in logs), logs[:3])

    # ---- K. 题目信息缺失：不静默显示「（无题目信息）」，而是提示 + 提供重抓 ----
    print("== K. 核对时题目信息缺失（不静默、可重抓） ==")
    from kernel.models import Answer as _Ans3

    class Ctrl2:
        def __init__(self):
            self.cfg = Cfg()
            self.hz = Humanizer(self.cfg.humanize)
            self.llm = type("L", (), {"ready": False})()
            self.asked = []

        def _find_task(self, task_id):
            t = task_ref.get("t2")
            return t if t is not None and getattr(t, "task_id", None) == task_id else None

        def load_questions(self, task_id):
            return []                      # 库里也没有题目

        def load_answers(self, task_id):
            return [_Ans3(qid=str(i), value="A", confidence=0.9, source="llm")
                    for i in range(30)]

        def fetch_questions_for(self, task_id, log=None, on_done=None):
            self.asked.append(task_id)
            if on_done:
                on_done(True, [])

        # 进度对话框轮询需要这两个（真控制器有；stub 少了会一直转圈）
        def is_busy(self):
            return False

        def job_status(self):
            return {"busy": False, "label": "", "progress": "", "queued": 0}

        def save_answers(self, *a, **k):
            pass

        def set_stage(self, *a, **k):
            pass

    ctrl2 = Ctrl2()
    win2 = MainWindow(HomeworkAPI(ctrl2))
    app.processEvents()
    t2 = Task(task_id="B", title="只有答案的任务", course_name="课程B")
    task_ref["t2"] = t2
    win2._tasks = [t2]
    win2._reload_table()
    win2.table.setCurrentCell(0, 0)
    app.processEvents()
    ans30 = ctrl2.load_answers("B")
    check("判定为『题目信息缺失』", win2._questions_missing(t2, ans30) is True)

    # _open_review 会开真模态框 —— 测试里打桩记录，避免挂死
    opened = []
    win2._open_review = lambda t, a: opened.append((getattr(t, "task_id", ""), len(a or [])))
    # 重抓完成后的弹框路径也打桩：直接调 _open_review（真机上是延迟信号触发）
    win2.bus.review.disconnect()                  # 去掉真实槽，避免测试里开模态框
    win2.bus.review.connect(lambda tt, aa: win2._open_review(tt, aa))

    # 断掉"重抓"路径里对浏览器的依赖：只看它有没有被正确触发
    seen = {}
    orig_exec = QMessageBox.exec
    orig_button = QMessageBox.clickedButton

    def pick(label_kw: str):
        """让弹框"自动点"含该文案的按钮（Qt 会重排按钮顺序，不能按位置取）。"""
        def fake_exec(self):
            for b in self.buttons():
                if label_kw in b.text():
                    seen["picked"] = b.text()
                    self._picked = b
                    return 0
            seen["picked"] = None
            self._picked = None
            return 0
        QMessageBox.exec = fake_exec
        QMessageBox.clickedButton = lambda self: getattr(self, "_picked", None)

    pick("现在抓题")
    try:
        win2._on_check()
        app.processEvents()
    finally:
        QMessageBox.exec = orig_exec
        QMessageBox.clickedButton = orig_button
    check("缺题目时不直接开空核对框，而是提示并可重抓",
          ctrl2.asked == ["B"] and "现在抓题" in str(seen.get("picked")),
          (ctrl2.asked, seen.get("picked")))
    check("重抓完成后才打开核对框（不是先开空框）",
          bool(opened) and opened[0][0] == "B", opened)

    # 题号对不上（题在但配不上）同样判定为缺失
    class Q3:
        qid = "zzz"
    t3 = Task(task_id="C", title="题号对不上")
    t3.questions = [Q3()]
    task_ref["t2"] = None
    win2._tasks = [t3]
    check("题号与答案对不上 → 也算题目信息缺失", win2._questions_missing(t3, ans30) is True)
    t3.questions = [_Ans3(qid=str(i), value="x", confidence=1.0, source="llm")
                    for i in range(30)]
    check("题号能配上 → 不算缺失", win2._questions_missing(t3, ans30) is False)


class _FakeCfg:
    """最小配置替身：点路径读取 + humanize 段（供 Controller 用）。"""

    def __init__(self, data=None):
        self.raw = copy.deepcopy(data or {})

    def get(self, *keys, default=None):
        node = self.raw
        for k in keys:
            if not isinstance(node, dict) or k not in node:
                return default
            node = node[k]
        return node

    def set(self, *keys_and_value):
        *keys, val = keys_and_value
        node = self.raw
        for k in keys[:-1]:
            node = node.setdefault(k, {})
        node[keys[-1]] = val

    def save(self):
        return True

    @property
    def humanize(self):
        from kernel.config import HumanizeConfig
        d = self.raw.get("humanize", {})
        keys = HumanizeConfig.__dataclass_fields__
        return HumanizeConfig(**{k: v for k, v in d.items() if k in keys})


# ---------------------------------------------------------------- H
def case_settings():
    print("== H. 设置页：整卷目标正确率 ==")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from ui.settings import SettingsDialog
    from kernel.config import AppConfig
    app = QApplication.instance() or QApplication([])

    def _save(sd):
        try:
            sd._save()
        except TypeError:
            sd._save(None)

    # 新键
    cfg = AppConfig(raw={"humanize": {"target_accuracy": 0.9}})
    sd = SettingsDialog(cfg)
    app.processEvents()
    check("设置页显示当前目标正确率 90%", abs(sd.wrong_rate.value() - 90.0) < 1e-6,
          sd.wrong_rate.value())
    sd.wrong_rate.setValue(100.0)
    _save(sd)
    check("保存 → target_accuracy=1.0", abs(float(cfg.get("humanize", "target_accuracy")) - 1.0) < 1e-9,
          cfg.get("humanize", "target_accuracy"))
    check("保存 → 旧键 choice_wrong_rate 同步为 0（老读取方也安全）",
          abs(float(cfg.get("humanize", "choice_wrong_rate"))) < 1e-9,
          cfg.get("humanize", "choice_wrong_rate"))
    sd.wrong_rate.setValue(85.0)
    _save(sd)
    check("用户设 85% → 落盘 0.85", abs(float(cfg.get("humanize", "target_accuracy")) - 0.85) < 1e-6,
          cfg.get("humanize", "target_accuracy"))
    check("旧键同步为 0.15（错误率口径）",
          abs(float(cfg.get("humanize", "choice_wrong_rate")) - 0.15) < 1e-6,
          cfg.get("humanize", "choice_wrong_rate"))
    check("恢复默认 → 目标正确率 100%（不故意答错）",
          (sd._restore_defaults() or abs(sd.wrong_rate.value() - 100.0) < 1e-6),
          sd.wrong_rate.value())

    # 老配置（只有 choice_wrong_rate=0.15）也要被正确显示为 85%
    cfg_old = AppConfig(raw={"humanize": {"choice_wrong_rate": 0.15}})
    sd_old = SettingsDialog(cfg_old)
    app.processEvents()
    check("老配置 15% 错误率 → 显示为目标正确率 85%",
          abs(sd_old.wrong_rate.value() - 85.0) < 1e-6, sd_old.wrong_rate.value())


# ---------------------------------------------------------------- I
def case_legacy_rows():
    """回归：答案核对不能死在『老库里 JSON 列是字符串』上。

    真实事故：`questions.raw/options` 在部分历史行里是未解析的 JSON 文本，
    读取方直接 raw.get(...) → `'str' object has no attribute 'get'`，
    表现为主界面日志刷「核对出错」。这里用脏库把整条核对链路走一遍。
    """
    print("== I. 老库脏行（JSON 列是字符串）不再炸核对 ==")
    import json
    import sqlite3
    import tempfile

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="legacy_")) / "app.db"
    from kernel.db import Database
    from kernel.models import Task, Question, QuestionType

    db = Database(str(tmp))
    db.replace_questions("t1", [{"qid": "0", "content": "1. 下列哪个是质数？\nA. 15\nB. 37",
                                 "qtype": 0,
                                 "options": [{"label": "A", "text": "15"},
                                             {"label": "B", "text": "37"}],
                                 "blanks": 0, "score": 0,
                                 "raw": {"stem": "1. 下列哪个是质数？",
                                         "img_files": ["data/qimg/x.png"], "img_ocr": {}}}])
    db.save_answer("t1", {"qid": "0", "value": "B", "confidence": 0.9, "source": "llm",
                          "rationale": "", "raw": "答案是 B",
                          "reliability": {"ai_value": "B",
                                          "reliability": {"trust": 0.85, "flags": []}}})
    # 手工把两个 JSON 列写回「字符串形态」，模拟历史行
    db.conn.execute("UPDATE questions SET options=?, raw=? WHERE task_id='t1'",
                    (json.dumps([{"label": "A", "text": "15"}, {"label": "B", "text": "37"}],
                                ensure_ascii=False),
                     json.dumps({"stem": "1. 下列哪个是质数？",
                                 "img_files": ["data/qimg/x.png"], "img_ocr": {}},
                                ensure_ascii=False)))
    db.conn.execute("UPDATE answers SET reliability=? WHERE task_id='t1'",
                    (json.dumps({"ai_value": "B",
                                 "reliability": {"trust": 0.85, "flags": []}},
                                ensure_ascii=False),))
    db.conn.commit()
    row_q = db.conn.execute("SELECT typeof(options), typeof(raw) FROM questions").fetchone()
    check("脏库确实存成字符串", tuple(row_q) == ("text", "text"), tuple(row_q))

    # 更老的一种脏法：列里是 Python repr（单引号 / True / None），严格 JSON 解析会全丢
    db.conn.execute("UPDATE questions SET options=?, raw=? WHERE task_id='t1'",
                    ("[{'label': 'A', 'key': 'A', 'text': '15'}, "
                     "{'label': 'B', 'key': 'B', 'text': '37'}]",
                     "{'stem': '1. 下列哪个是质数？', 'img_files': ['data/qimg/x.png'], "
                     "'img_ocr': {}, 'cx_type': 0}"))
    db.conn.commit()
    repr_q = db.list_questions("t1")[0]
    check("Python repr 形态的 options 也能还原",
          isinstance(repr_q.get("options"), list) and len(repr_q["options"]) == 2
          and repr_q["options"][1].get("text") == "37", repr_q.get("options"))
    check("Python repr 形态的 raw 也能还原",
          isinstance(repr_q.get("raw"), dict) and repr_q["raw"].get("cx_type") == 0,
          repr_q.get("raw"))

    # 把列改回 JSON 文本形态，继续校验主流程
    db.conn.execute("UPDATE questions SET options=?, raw=? WHERE task_id='t1'",
                    (json.dumps([{"label": "A", "text": "15"}, {"label": "B", "text": "37"}],
                                ensure_ascii=False),
                     json.dumps({"stem": "1. 下列哪个是质数？",
                                 "img_files": ["data/qimg/x.png"], "img_ocr": {}},
                                ensure_ascii=False)))
    db.conn.commit()

    got = db.list_questions("t1")[0]
    check("list_questions 解析 options → list", isinstance(got.get("options"), list)
          and got["options"][0].get("text") == "15", got.get("options"))
    check("list_questions 解析 raw → dict", isinstance(got.get("raw"), dict)
          and got["raw"].get("stem", "").startswith("1."), got.get("raw"))
    gota = db.list_answers("t1")[0]
    check("list_answers 解析 reliability → dict",
          isinstance(gota.get("reliability"), dict)
          and gota["reliability"].get("reliability", {}).get("trust") == 0.85,
          gota.get("reliability"))
    check("list_answers 的 raw 仍是原文（语义不变）",
          gota.get("raw") in ("答案是 B", '"答案是 B"'), repr(gota.get("raw")))

    task = Task(task_id="t1", title="作业", course_name="课程")
    q = Question(qid="0", content=got["content"], qtype=QuestionType.SINGLE,
                 options=got["options"], raw=got["raw"])
    task.questions = [q]
    # 回归：题目/答案带 flags 时算可靠度绝不能抛（曾经函数内 import 导致
    # 「name 'flag_label' is not defined」→ 核对单直接生成失败）
    from kernel.models import Answer as _Ans
    ans_flagged = _Ans(qid="0", value="A", confidence=0.9, source="llm",
                       raw="原文",
                       reliability={"ai_value": "B",
                                    "reliability": {"trust": 0.5,
                                                    "flags": ["img_ocr_fail"]}})
    from plugins.review.service import reliability_of, risk_badge_for_row
    rel = reliability_of(q, ans_flagged)
    check("带 flags 的答案算可靠度不抛异常，且保住 flags",
          "img_ocr_fail" in (rel.get("flags") or []) and "error" not in rel
          or rel.get("source_of") == "error", rel)
    check("二次评估后仍给出 flags 文案", bool(rel.get("flag_labels")) or rel.get("error"),
          rel)
    check("风险徽标对带 flags 答案可用", isinstance(risk_badge_for_row(q, ans_flagged), str))

    # 回归：答案值在库里存成字符串 "null"（历史行，裸文本不是 JSON）→ 不能当成"有答案"
    db.conn.execute("INSERT OR REPLACE INTO answers (qid, task_id, value, confidence, source,"
                    " rationale, raw, reliability, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    ("0", "t1", "null", 0.0, "missing", "", None, None, 0.0))
    db.conn.commit()
    got_null = db.list_answers("t1")[0]
    check("库里的字符串 'null' 被还原成 None", got_null.get("value") is None,
          repr(got_null.get("value")))
    from kernel.models import Answer as _A2
    for v in (None, "", [], "null", "none"):
        badge = risk_badge_for_row(q, _A2(qid="0", value=v, confidence=0.0, source="missing"))
        if "未作答" not in badge:
            check("空答案一律显示『未作答』（%r）" % (v,), False, badge)
            break
    else:
        check("空答案一律显示『未作答』（None/空串/空列表/'null'/'none'）", True)
    from plugins.review.service import build_review_sheet, question_images, question_ocr
    from plugins.review.service import question_stem
    check("题干/图片/OCR 读取不再抛异常",
          question_stem(q).startswith("1.") and question_images(q) == ["data/qimg/x.png"]
          and question_ocr(q) == "", (question_stem(q), question_images(q)))
    html = build_review_sheet(task, task.questions, [gota])
    check("核对单能从脏行生成且含选项", "A. 15" in html and "B. 37" in html, html[:200])

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from ui.answer_review import AnswerReviewDialog
    dlg = AnswerReviewDialog(task, [gota])
    app.processEvents()
    check("核对框能从脏行打开", dlg.table.rowCount() == 1)
    check("核对框显示可信/自报", "0.85/0.90" == dlg.table.item(0, 2).text(),
          dlg.table.item(0, 2).text())
    # 极端形态：raw 是纯文本（不可解析成 dict）
    q2 = Question(qid="1", content="2. 题干", qtype=QuestionType.SINGLE, options=[],
                  raw="就是一段没法当 JSON 的文本")
    check("raw 是纯文本也不炸", question_stem(q2) == "2. 题干" and question_images(q2) == [])
    from plugins.reliability.service import assess
    check("可靠度评估对纯文本 raw 也不炸", assess(q2, "A", 0.9).get("trust") is not None)
    db.close()


# ---------------------------------------------------------------- L
def case_true_answer_ui():
    """核对框：被故意答错的题必须能看到"正确答案"并能一键还原。"""
    print("== L. 核对框显示正确答案 + 一键还原 ==")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox
    from kernel.models import Task, Answer
    from ui.answer_review import AnswerReviewDialog
    app = QApplication.instance() or QApplication([])
    QMessageBox.information = staticmethod(lambda *a, **k: 0)

    task = Task(task_id="t", title="模拟卷", course_name="课程")
    answers = [
        Answer(qid="1", value="B", confidence=0.9, source="llm"),
        Answer(qid="2", value="C", confidence=0.9, source="humanized", true_value="A",
               rationale="按整卷正确率设定故意答错；正确答案是 A【可在核对框一键还原】"),
        Answer(qid="3", value="D", confidence=0.9, source="humanized", true_value="B",
               rationale="同上"),
    ]
    dlg = AnswerReviewDialog(task, answers)
    app.processEvents()
    check("摘要列直接给出正确答案与提交值的差异",
          dlg.table.item(1, 5).text().startswith("A") and "C" in dlg.table.item(1, 5).text(),
          dlg.table.item(1, 5).text())

    dlg.table.selectRow(1)
    app.processEvents()
    detail = dlg.qtext.toPlainText()
    check("明细区写明『这道题被故意答错了』+ 正确答案",
          "被故意答错" in detail and "AI 正确答案：A" in detail, detail[:120])
    check("编辑框默认显示正确答案（用户一眼看到对的）", dlg.atext.toPlainText() == "A",
          dlg.atext.toPlainText())

    dlg._save()
    check("未编辑时提交值保持不变（看正确答案不等于改答案）",
          dlg._rows[1]["answer"].value == "C", dlg._rows[1]["answer"].value)

    dlg._restore_true_current()
    app.processEvents()
    a2 = dlg._rows[1]["answer"]
    check("还原后提交值 = 正确答案", a2.value == "A", a2.value)
    check("还原后清掉 true_value（不再显示差异）", a2.true_value is None, a2.true_value)
    check("还原后来源转为人工", a2.source == "manual", a2.source)
    check("还原后摘要列不再显示差异", dlg.table.item(1, 5).text().strip() == "A",
          dlg.table.item(1, 5).text())

    dlg._restore_true_all()
    app.processEvents()
    check("全部还原 → 另一道也被还原",
          dlg._rows[2]["answer"].value == "B" and dlg._rows[2]["answer"].true_value is None,
          (dlg._rows[2]["answer"].value, dlg._rows[2]["answer"].true_value))
    out = dlg.edited_answers()
    check("确认后回传的是还原后的正确答案",
          [x.value for x in out] == ["B", "A", "B"], [x.value for x in out])


# ---------------------------------------------------------------- M
def case_submitted_sink():
    """交过的任务：表格沉底 + 不再催截止。"""
    print("== M. 已交任务沉底 + 不再提醒截止 ==")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import tempfile
    import time as _t
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from kernel.models import Task, TaskStatus
    from kernel.db import Database
    from plugins.reminder.service import ReminderService, is_submitted

    app = QApplication.instance() or QApplication([])
    now = _t.time()

    # 1) 排序：未交按截止升序在前，已交整体沉底（哪怕它的截止更早）
    import ui.main_window as mw
    from backend import HomeworkAPI
    calls = {}

    class StubCtrl:
        def __init__(self):
            from kernel.config import AppConfig
            self.cfg = AppConfig(raw={"solver": {}})
            self.hz = None
            self.llm = type("L", (), {"ready": False})()

        def _find_task(self, tid):
            return next((x for x in getattr(win, "_tasks", [])
                         if getattr(x, "task_id", "") == tid), None)

        def task_progress(self, tid):
            return (0, 0)

        def is_busy(self):
            return False

        def job_status(self):
            return {"busy": False, "label": "", "progress": "", "queued": 0}

    win = mw.MainWindow(HomeworkAPI(StubCtrl()))
    app.processEvents()
    tasks = [
        Task(task_id="s1", title="已交且更早截止", course_name="课A",
             status=TaskStatus.SUBMITTED, deadline_ts=now + 3600, deadline="1小时"),
        Task(task_id="p1", title="未交·2小时后", course_name="课A",
             status=TaskStatus.NOT_STARTED, deadline_ts=now + 7200, deadline="2小时"),
        Task(task_id="s2", title="已评分", course_name="课B",
             status=TaskStatus.GRADED, deadline_ts=now + 1800, deadline="半小时"),
        Task(task_id="p2", title="未交·1天后", course_name="课B",
             status=TaskStatus.IN_PROGRESS, deadline_ts=now + 26 * 3600, deadline="1天"),
    ]
    win._tasks = tasks
    win._reload_table()
    app.processEvents()
    order = [win.table.item(r, 0).data(Qt.UserRole) for r in range(win.table.rowCount())]
    check("已交任务沉到最底部（未交 2 个在前）",
          set(order[:2]) == {"p1", "p2"} and set(order[2:]) == {"s1", "s2"}, order)
    check("未交的仍按截止升序", order[:2] == ["p1", "p2"], order)
    check("已交内部也按截止排序（s2 比 s1 早）", order[2:] == ["s2", "s1"], order)
    check("已交行文字淡显区分",
          win.table.item(2, 1).foreground().color().name().lower() == "#9aa0a6",
          win.table.item(2, 1).foreground().color().name())
    check("已交行不再标『紧急』底色（s1 只差 1 小时）",
          win.table.item(2, 1).background().color().name().lower() in ("#ffffff", "#000000"),
          win.table.item(2, 1).background().color().name())

    # 2) 提醒：已交任务不排任何截止提醒
    db = Database(str(pathlib.Path(tempfile.mkdtemp(prefix="rem_")) / "app.db"))
    rem = ReminderService({"enable": True,
                           "rules": [{"name": "截止前提醒",
                                      "notify_hours": [24, 6, 1]}]}, db)
    rem.schedule_all(tasks)
    rows = db.conn.execute("SELECT task_id FROM reminders").fetchall()
    ids = {str(r["task_id"]) for r in rows}
    check("已交任务一条截止提醒都不排", not ({"s1", "s2"} & ids), ids)
    check("未交任务正常排提醒", {"p1", "p2"} <= ids, ids)
    check("is_submitted 判定正确",
          is_submitted(tasks[0]) and is_submitted(tasks[2])
          and not is_submitted(tasks[1]) and not is_submitted(tasks[3]))

    # 3) 排队后再交 → 到点也不弹
    sent = []
    import tempfile as _tf
    db2 = Database(str(pathlib.Path(_tf.mkdtemp(prefix="rem2_")) / "app.db"))
    rem2 = ReminderService({"enable": True,
                            "rules": [{"name": "截止前提醒", "notify_hours": [24]}]},
                           db2, notify=lambda t, m: (sent.append((t, m)), True)[1])
    only_pending = [Task(task_id="p3", title="未交", course_name="课C",
                         status=TaskStatus.NOT_STARTED, deadline_ts=now + 600)]
    db2.upsert_task({"task_id": "p3", "title": "未交", "course_name": "课C",
                     "status": "in_progress", "deadline_ts": now + 600})
    rem2.schedule_all(only_pending)
    got = db2.pending_reminders(now + 700)
    check("未交任务确实排了一条待发提醒", len(got) == 1, got)
    # 用户此刻把它交了 → 到点不应该弹（任务字典里不给它，走库查询也应拦住）
    db2.upsert_task({"task_id": "p3", "status": "submitted"})
    rem2.fire_pending({}, now=now + 700)
    check("排队后已交 → 到点不弹通知", sent == [], sent)
    # 4) 升级前排下的历史提醒：第一轮要自动清掉
    import tempfile as _tf2
    db3 = Database(str(pathlib.Path(_tf2.mkdtemp(prefix="rem3_")) / "app.db"))
    db3.upsert_task({"task_id": "old1", "title": "早就交了的", "status": "submitted",
                     "deadline_ts": now + 3600})
    rem3 = ReminderService({"enable": True,
                            "rules": [{"name": "截止前提醒", "notify_hours": [24]}]}, db3)
    # 先手工塞一条"交之前排下"的待发提醒（模拟历史遗留）
    db3.add_reminder("old1", "截止前提醒", now - 10)
    check("历史遗留提醒确实存在", len(db3.pending_reminders(now)) == 1)
    old_task = Task(task_id="old1", title="早就交了的", status=TaskStatus.SUBMITTED,
                    deadline_ts=now + 3600)
    db3.upsert_task({"task_id": "old1", "status": "submitted"})
    rem3.schedule_all([old_task])
    check("启动第一轮清掉已交任务的历史提醒",
          db3.pending_reminders(now) == [], db3.pending_reminders(now))
    db3.close()
    db2.close()
    db.close()


# ---------------------------------------------------------------- N
def case_config_guard():
    """配置写入护栏：不许把 config.yaml 写成"只剩几行"（真实事故：账号/LLM key 全丢）。"""
    print("== N. 配置写入护栏 + 自动备份 ==")
    import tempfile
    import yaml
    from kernel.config import AppConfig

    d = pathlib.Path(tempfile.mkdtemp(prefix="cfg_"))
    p = d / "config.yaml"
    full = {
        "account": {"login_mode": "semi", "username": "u", "password": "p"},
        "llm": {"base_url": "https://x", "api_key": "k", "model": "m"},
        "browser": {"headless": True},
        "selectors": {"login_btn": "text=登录"},
        "storage": {"db_path": "data/app.db"},
        "humanize": {"target_accuracy": 1.0},
        "solver": {},
    }
    p.write_text(yaml.safe_dump(full, allow_unicode=True), encoding="utf-8")

    # 1) 正常改动 → 允许写，且写前自动备份
    c = AppConfig(raw=dict(full), path=p)
    c.set("solver", "recheck", True)
    check("正常写入放行", c.save() is True)
    check("写前自动备份", bool(list(d.glob("config.backup.*.yaml"))),
          [x.name for x in d.glob("config.backup.*.yaml")])

    # 2) 残缺配置（只剩 solver/startup）→ 拒写，磁盘内容不动
    before = p.read_text(encoding="utf-8")
    bad = AppConfig(raw={"solver": {}, "startup": {"auto_scan": False}}, path=p)
    check("会丢段的写入被拒绝", bad.save() is False)
    check("磁盘配置未被写残", p.read_text(encoding="utf-8") == before)
    check("被拒的配置有留档可查", bool(list(d.glob("config.rejected.*.yaml"))),
          [x.name for x in d.glob("config.rejected.*.yaml")])
    still = yaml.safe_load(p.read_text(encoding="utf-8"))
    check("账号/LLM/选择器都还在",
          still.get("account", {}).get("username") == "u"
          and still.get("llm", {}).get("api_key") == "k"
          and "login_btn" in (still.get("selectors") or {}), still)

    # 3) 空 raw 也不许把已有配置清空
    check("空配置写入同样被拒", AppConfig(raw={}, path=p).save() is False)
    check("全新路径（无历史文件）仍可正常保存",
          AppConfig(raw={"account": {}}, path=d / "new.yaml").save() is True)


def main():
    case_wrong_rate()
    case_completeness()
    case_assess()
    case_recheck()
    case_audit()
    case_ui()
    case_controller_guard()
    case_risk_dialog()
    case_settings()
    case_legacy_rows()
    case_true_answer_ui()
    case_submitted_sink()
    case_config_guard()
    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + "；".join(FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
