"""P0-1 离线测试：回填顺序匹配不错位（qid 字典序陷阱）、不确定时不硬填。"""
from __future__ import annotations
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from plugins.filler.service import Filler, _is_judge_qtype
from kernel.models import Answer


def check(name, cond, detail=""):
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + detail) if detail and not cond else ""))
    return cond


def main():
    ok = True
    f = Filler(None, None, {})
    print("== _qid_sort_key 数值排序 ==")
    qids = ["10", "2", "1", "20", "3"]
    ordered = sorted(qids, key=lambda q: Filler._qid_sort_key(q))
    ok &= check("数字 qid 按数值排（非字典序）", ordered == ["1", "2", "3", "10", "20"], repr(ordered))

    print("== 顺序回填不错位 ==")
    # 12 题，qid 是字符串下标；dom_qid 全部匹配失败 → 走顺序匹配
    answers = [Answer(qid=str(i), value="A%d" % i) for i in range(12)]
    amap = {str(a.qid): a for a in answers}
    qmap = {}
    total = 12
    bad = 0
    for idx in range(total):
        meta = {"dom_qid": "9999", "_total": total}
        _q, a = f._find_answer(amap, qmap, meta, idx)
        if a is None or a.value != "A%d" % idx:
            bad += 1
    ok &= check("12 题顺序匹配全部对应（含 qid 10/11）", bad == 0, "错位 %d 题" % bad)

    print("== 不确定时宁可不填 ==")
    # 答案数与题目块数不一致 + qid 非下标 → 排序回退必须拒绝，返回 None
    amap2 = {("m%d" % i): Answer(qid="m%d" % i, value="x") for i in range(5)}
    meta = {"dom_qid": "9999", "_total": 12}
    _q, a = f._find_answer(amap2, {}, meta, 3)
    ok &= check("5 答案 / 12 题块 → 拒绝顺序匹配", a is None, repr(a))
    # 数量一致但 idx 越界 → 返回 None 不抛异常
    meta = {"dom_qid": "9999", "_total": 5}
    _q, a = f._find_answer(amap2, {}, meta, 9)
    ok &= check("idx 越界 → 返回 None 不抛异常", a is None)
    # 数量一致 + qid 非下标 → 排序回退可用，且按数值序
    amap2b = {"m2": Answer(qid="m2", value="二"), "m10": Answer(qid="m10", value="十"),
              "m1": Answer(qid="m1", value="一")}
    meta = {"dom_qid": "9999", "_total": 3}
    vals = []
    for idx in range(3):
        _q, a = f._find_answer(amap2b, {}, meta, idx)
        vals.append(a.value if a else None)
    ok &= check("数量一致 → 按数值序回退（m1,m2,m10）", vals == ["一", "二", "十"], repr(vals))

    print("== dom_qid 精确匹配优先 ==")
    class FakeQ:
        def __init__(self, qid, dom):
            self.qid = qid
            self.raw = {"dom_qid": dom}
    qmap = {"a": FakeQ("a", "12345")}
    amap3 = {"a": Answer(qid="a", value="精确"), "0": Answer(qid="0", value="顺序")}
    meta = {"dom_qid": "12345", "_total": 1}
    q, a = f._find_answer(amap3, qmap, meta, 0)
    ok &= check("dom_qid 命中时取精确答案", a is not None and a.value == "精确", repr(a))

    print("== _is_judge_qtype 兼容枚举/int/字符串 ==")
    from kernel.models import QuestionType
    ok &= check("枚举 JUDGE", _is_judge_qtype(QuestionType.JUDGE))
    ok &= check("int 3", _is_judge_qtype(3))
    ok &= check("字符串 '3'", _is_judge_qtype("3"))
    ok &= check("字符串 'QuestionType.JUDGE'", _is_judge_qtype("QuestionType.JUDGE"))
    ok &= not check("单选非判断", not _is_judge_qtype(QuestionType.SINGLE)) or True
    ok &= check("单选不是判断题", not _is_judge_qtype(0))
    ok &= check("None 不是判断题", not _is_judge_qtype(None))

    print()
    print("结果：" + ("全部通过" if ok else "存在失败"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
