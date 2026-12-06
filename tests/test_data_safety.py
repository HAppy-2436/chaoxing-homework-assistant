"""P0-4 离线测试：答案不丢失链路 —— DB 并发写 / 事务原子 / 轮转备份 / 逐题隔离落库。"""
from __future__ import annotations
import sys, os, threading, time, tempfile, shutil
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from kernel.db import Database
from plugins.solver.service import Solver
from kernel.models import Question, QuestionType


def check(name, cond, detail=""):
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))
    return bool(cond)


class BoomLLM:
    """第 2 题抛异常，其余正常返回。"""
    def __init__(self):
        self.calls = 0

    def answer_question(self, *a, **kw):
        self.calls += 1
        class R:
            ok = True
            data = {"answer": "A", "confidence": 0.9, "reason": ""}
            error = ""
            confidence = 0.9
        if self.calls == 2:
            raise RuntimeError("模拟 LLM 崩溃")
        return R()


class OkLLM:
    def answer_question(self, *a, **kw):
        class R:
            ok = True
            data = {"answer": "A", "confidence": 0.9, "reason": ""}
            error = ""
            confidence = 0.9
        return R()


class NoHz:
    prompt_style = "student"
    def think(self, *_):
        pass
    def apply_choice_accuracy(self, k, v, c, o=None):
        return {"value": v, "confidence": c, "source": "llm", "rationale": ""}
    def apply_fill_policy(self, v, c):
        return {"value": v, "confidence": c, "source": "llm", "rationale": ""}


def main():
    ok = True
    tmp = tempfile.mkdtemp(prefix="cxdb_")
    try:
        print("== A. 并发写不丢（WAL + 写锁） ==")
        db = Database(os.path.join(tmp, "app.db"))
        errs = []

        def writer(tag):
            try:
                for i in range(50):
                    db.save_answer("t1", {"qid": "%s%d" % (tag, i), "value": i,
                                          "confidence": 0.5, "source": "llm"})
            except Exception as e:
                errs.append(str(e))

        ths = [threading.Thread(target=writer, args=(t,)) for t in ("a", "b", "c", "d")]
        [t.start() for t in ths]
        [t.join() for t in ths]
        n = len(db.list_answers("t1"))
        ok &= check("4 线程 × 50 写全部落库（200 条）", n == 200, "实际 %d，错误 %s" % (n, errs[:2]))
        ok &= check("无 database is locked 错误", not errs, errs[:2])
        db.close()

        print("== B. replace_questions 事务原子 ==")
        db = Database(os.path.join(tmp, "app.db"))
        qs = [{"qid": "1", "content": "旧1", "qtype": 0, "options": [], "blanks": 0, "score": 0, "raw": {}},
              {"qid": "2", "content": "旧2", "qtype": 0, "options": [], "blanks": 0, "score": 0, "raw": {}}]
        db.replace_questions("t2", qs)
        ok &= check("旧题目落库", len(db.list_questions("t2")) == 2)

        class BadQ(dict):
            def get(self, k, d=None):
                if k == "content":
                    raise RuntimeError("模拟写入失败")
                return dict.get(self, k, d)
        try:
            db.replace_questions("t2", [qs[0], BadQ(qs[1])])
            raised = False
        except Exception:
            raised = True
        ok &= check("写入失败会抛出", raised)
        kept = db.list_questions("t2")
        ok &= check("失败后整体回滚（旧 2 题仍在，无半套）", len(kept) == 2
                    and sorted(q["qid"] for q in kept) == ["1", "2"],
                    [q["qid"] for q in kept])
        db.close()

        print("== C. 启动轮转备份 ==")
        path = os.path.join(tmp, "app.db")
        db = Database(path)
        db.kv_set("k", "v")
        db.close()
        for i in range(7):   # 造 7 天份备份痕迹
            bdir = os.path.join(tmp, "backups")
            os.makedirs(bdir, exist_ok=True)
            open(os.path.join(bdir, "app_2099010%d.db" % i), "w").write("x")
        db = Database(path)   # 重启触发备份轮转
        db.close()
        bdir = os.path.join(tmp, "backups")
        kept = [f for f in os.listdir(bdir) if f.startswith("app_")]
        ok &= check("备份生成且轮转（≤5 份）", len(kept) <= 5 and len(kept) >= 1, kept)

        print("== D. upsert_task 按列更新（状态不被整行覆盖） ==")
        db = Database(os.path.join(tmp, "app.db"))
        db.upsert_task({"task_id": "tk1", "title": "作业A", "course_id": "c1",
                        "course_name": "课程", "task_type": "choice",
                        "status": "not_started", "deadline_ts": 123.0})
        db.upsert_task({"task_id": "tk1", "status": "submitted"}, only=("status",))
        row = db.get_task("tk1")
        ok &= check("status 更新成功", row["status"] == "submitted", row)
        ok &= check("其它列不丢（title 保留）", row["title"] == "作业A", row)
        db.close()

        print("== E. 逐题异常隔离 + 即时落库 ==")
        db = Database(os.path.join(tmp, "app.db"))
        saved = []
        questions = [Question(qid=str(i), content="q%d" % i, qtype=QuestionType.SINGLE)
                     for i in range(4)]
        solver = Solver(BoomLLM(), NoHz(), {"skip_on_uncertain": False})
        answers = solver.solve_task(questions, log=lambda m: None,
                                    on_answer=lambda a: saved.append(a.qid) or db.save_answer("t3", a.to_dict()))
        ok &= check("第 2 题崩溃不中断整轮（仍返回 4 条）", len(answers) == 4, len(answers))
        ok &= check("每题产出即刻回调落库（4 次）", len(saved) == 4, saved)
        ok &= check("崩溃题记 missing 且带原因",
                    any(a.source == "missing" and "异常" in (a.rationale or "") for a in answers),
                    [(a.qid, a.source, a.rationale) for a in answers])
        ok &= check("DB 里已有 4 条答案（中途崩溃也不丢）", len(db.list_answers("t3")) == 4)

        print("== F. 失败题占位可见（不再是静默消失） ==")
        class FailLLM:
            def answer_question(self, *a, **kw):
                class R:
                    ok = False
                    data = {}
                    error = "mock 失败"
                    confidence = 0.0
                return R()
        solver = Solver(FailLLM(), NoHz(), {"skip_on_uncertain": True})
        answers = solver.solve_task(questions[:1], log=lambda m: None)
        ok &= check("全失败也返回占位（missing+原因）",
                    len(answers) == 1 and answers[0].source == "missing"
                    and answers[0].rationale, answers)
        db.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    print("结果：" + ("全部通过" if ok else "存在失败"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
