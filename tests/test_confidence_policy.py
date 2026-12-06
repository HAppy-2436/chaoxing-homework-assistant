"""P0-5 离线测试：低置信策略统一 —— 阈值配置化、humanized 转人工确认、acc=1.0 零随机。

注：拟人化改错已改为**整卷目标正确率抽签**（见 plugins/humanize/service.py 与
tests/test_reliability.py 的 A 组）。这里只保留 solver 阈值与省略策略的回归。
"""
from __future__ import annotations
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from types import SimpleNamespace
from plugins.humanize.service import Humanizer
from plugins.solver.service import Solver
from kernel.models import Question, QuestionType


def check(name, cond, detail=""):
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))
    return bool(cond)


def hcfg(**kw):
    base = dict(target_accuracy=1.0, fill_allow_omit=True, fill_style="student",
                action_delay_ms=[0, 0], answer_delay_ms=[0, 0], unsure_threshold=0.4)
    base.update(kw)
    return SimpleNamespace(**base)


class FixedLLM:
    def __init__(self, answer, conf):
        self.answer, self.conf = answer, conf

    def answer_question(self, *a, **kw):
        return SimpleNamespace(ok=True, error="",
                               data={"answer": self.answer, "reason": ""},
                               confidence=self.conf)


def main():
    ok = True
    opts = [{"label": "A"}, {"label": "B"}, {"label": "C"}]

    print("== A. 目标正确率 100% → 绝不改答案 ==")
    hz = Humanizer(hcfg(target_accuracy=1.0))
    for _ in range(30):
        r = hz.apply_choice_accuracy("single", "B", 0.2, opts)
        if r["value"] != "B" or r["source"] != "llm":
            ok = False
            break
    ok &= check("30 次调用全部保持原答案", ok, r)
    ok &= check("目标 100% → 抽签结果为空", hz.plan_errors([{"key": "1", "difficulty": 1.0}]) == [])

    print("== B. LLM 空答案 → omitted（不伪装拟人化） ==")
    hz = Humanizer(hcfg(target_accuracy=0.5))
    for ans in (None, "", []):
        r = hz.apply_choice_accuracy("single", ans, 0.9, opts)
        if r["source"] != "omitted" or r["value"] is not None:
            ok = False
            break
    ok &= check("空答案一律 omitted", r["source"] == "omitted", r)

    print("== C. 整卷抽签：错题数由目标正确率决定 ==")
    items = [{"key": str(i), "difficulty": 1.0} for i in range(20)]
    hz = Humanizer(hcfg(target_accuracy=0.7))
    n = len(hz.plan_errors(items))
    ok &= check("20 题、目标 70% → 抽 6 道", n == 6, n)
    ok &= check("每次抽的数量一致（可预期）",
                len({len(hz.plan_errors(items)) for _ in range(30)}) == 1)

    print("== D. 故意答错的答案必带『正确答案』说明 ==")
    hz = Humanizer(hcfg(target_accuracy=0.0))
    r = hz.apply_planned_error("single", "B", opts)
    ok &= check("换了选项", r is not None and r["value"] != "B", r)
    ok &= check("说明里写明正确答案是 B", "正确答案是 B" in (r or {}).get("rationale", ""), r)

    print("== E. solver 阈值配置化（min_confidence） ==")
    q = Question(qid="1", content="q", qtype=QuestionType.SINGLE,
                 options=[{"label": "A"}, {"label": "B"}])
    s = Solver(FixedLLM("A", 0.30), Humanizer(hcfg()),
               {"skip_on_uncertain": True, "min_confidence": 0.5})
    a = s.solve_one(q, log=lambda m: None)
    ok &= check("conf 0.30 < 0.50 → 跳过留人工", a is None, a)
    s2 = Solver(FixedLLM("A", 0.30), Humanizer(hcfg()),
                {"skip_on_uncertain": True, "min_confidence": 0.2})
    a2 = s2.solve_one(q, log=lambda m: None)
    ok &= check("conf 0.30 ≥ 0.20 → 保留答案", a2 is not None and a2.value == "A", a2)

    print("== F. 单题作答不再掷骰子（改错只在整卷层） ==")
    hz = Humanizer(hcfg(target_accuracy=0.0))
    s3 = Solver(FixedLLM("A", 0.6), hz, {"skip_on_uncertain": True, "min_confidence": 0.35})
    vals = {s3.solve_one(q, log=lambda m: None).value for _ in range(20)}
    ok &= check("目标 0% 时单题仍按正确答案返回（由整卷抽签统一改）", vals == {"A"}, vals)

    print("== G. 二轮补答（accept_uncertain）不受跳过影响 ==")
    s4 = Solver(FixedLLM("B", 0.1), Humanizer(hcfg()),
                {"skip_on_uncertain": True, "min_confidence": 0.9})
    a4 = s4.solve_one(q, log=lambda m: None, accept_uncertain=True)
    ok &= check("低置信二轮仍给答案", a4 is not None and a4.value == "B", a4)

    print()
    print("结果：" + ("全部通过" if ok else "存在失败"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
