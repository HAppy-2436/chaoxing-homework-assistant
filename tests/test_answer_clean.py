# -*- coding: utf-8 -*-
"""答案净化测试：LLM 夹带思考过程/格式噪声 → 可直接提交的答案。"""
from __future__ import annotations
import sys
import pathlib

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from plugins.answer_clean.service import clean_value

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + detail) if detail and not cond else ""))


OPTS = [{"label": "A", "text": "15"}, {"label": "B", "text": "37"},
        {"label": "C", "text": "51"}, {"label": "D", "text": "63"}]


def main():
    print("== 单选 ==")
    v, ch = clean_value("single", "这道题考查质数概念。15=3×5，37 是质数。答案是 37", OPTS)
    check("思考过程+结论文本 → 选项字母", v == "B", repr(v))
    v, _ = clean_value("single", "选B。解析：因为 37 只能被 1 和 37 整除。", OPTS)
    check("『选B。解析：…』 → B", v == "B", repr(v))
    v, _ = clean_value("single", "**答案**：C", OPTS)
    check("markdown + 前缀 → C", v == "C", repr(v))
    v, _ = clean_value("single", "故选 B", OPTS)
    check("『故选 B』 → B", v == "B", repr(v))
    v, _ = clean_value("single", "B", OPTS)
    check("干净答案原样", v == "B" and not clean_value("single", "B", OPTS)[1], repr(v))
    v, _ = clean_value("single", ["D"], OPTS)
    check("列表型答案 → D", v == "D", repr(v))

    print("== 多选 ==")
    v, _ = clean_value("multi", "答案是 ABD", OPTS)
    check("『答案是 ABD』 → [A,B,D]", v == ["A", "B", "D"], repr(v))
    v, _ = clean_value("multi", "选 A、C。解析：……", OPTS)
    check("『选 A、C。解析…』 → [A,C]", v == ["A", "C"], repr(v))
    v, _ = clean_value("multi", ["A", "B"], OPTS)
    check("列表型多选原样", v == ["A", "B"], repr(v))

    print("== 判断 ==")
    v, _ = clean_value("judge", "15 是合数，所以这个说法错误")
    check("结论在句尾 → False", v is False, repr(v))
    v, _ = clean_value("judge", "答案是 √")
    check("『答案是 √』 → True", v is True, repr(v))
    v, _ = clean_value("judge", True)
    check("布尔原样", v is True, repr(v))
    v, _ = clean_value("judge", "经过计算对", None)
    check("『经过计算对』 → True", v is True, repr(v))

    print("== 判断（否定词，P0-2） ==")
    from plugins.judge.service import parse_judge
    cases = [
        ("该说法不正确", False), ("这个说法不对", False), ("答案是不正确的", False),
        ("不正确", False), ("不对", False), ("错误", False), ("说法错误，故判错", False),
        ("该命题不成立", False), ("不是正确的", False), ("并非如此，错误", False),
        ("该说法正确", True), ("正确", True), ("对", True), ("完全正确", True),
        ("答案是正确的", True), ("√", True), ("t", True), ("F", False),
        ("对象是相对的，因此该说法不正确", False),
        ("这个对象是研究重点，说法正确", True),
        ("the answer is not right", False),
        ("true", True),
        (True, True), (False, False),
    ]
    for text, want in cases:
        got = parse_judge(text)
        check("判断 %r → %s" % (text, want), got is want, repr(got))
    check("空输入 → None", parse_judge("") is None)
    check("无关文本 → None", parse_judge("这道题考查质数概念") is None)

    print("== 填空 ==")
    v, _ = clean_value("fill", "空1：牛顿\n空2：莱布尼茨", blanks=2)
    check("『空1：xx\n空2：yy』 → 两空", v == ["牛顿", "莱布尼茨"], repr(v))
    v, _ = clean_value("fill", "答案是 25", blanks=1)
    check("『答案是 25』 → [25]", v == ["25"], repr(v))
    v, _ = clean_value("fill", "因为 3×5=15，所以填 15", blanks=1)
    check("解说在前结论在尾 → [15]", v == ["15"], repr(v))
    v, _ = clean_value("fill", "**牛顿**，英国物理学家", blanks=1)
    check("markdown/解说截断 → [牛顿]", v == ["牛顿"], repr(v))
    v, _ = clean_value("fill", "第一空 30\n第二空 45", blanks=2)
    check("『第一空 30…』 → [30,45]", v == ["30", "45"], repr(v))
    v, _ = clean_value("fill", ["TCP", "UDP"], blanks=2)
    check("列表型填空净化", v == ["TCP", "UDP"], repr(v))

    print("== 填空（P0-11：逗号不砍合法答案） ==")
    v, _ = clean_value("fill", "sin(x), cos(x)", blanks=1)
    check("多值填空不砍半（sin/cos）", v == ["sin(x), cos(x)"], repr(v))
    v, _ = clean_value("fill", "NaCl, KCl", blanks=1)
    check("化学式不砍半（NaCl, KCl）", v == ["NaCl, KCl"], repr(v))
    v, _ = clean_value("fill", "H2O, CO2, CH4", blanks=1)
    check("多化学式不砍半", v == ["H2O, CO2, CH4"], repr(v))
    v, _ = clean_value("fill", "牛顿，英国物理学家", blanks=1)
    check("同位语注释仍截断（→牛顿）", v == ["牛顿"], repr(v))
    v, _ = clean_value("fill", "G，即万有引力常量", blanks=1)
    check("『即…』注释截断（→G）", v == ["G"], repr(v))
    v, _ = clean_value("fill", "3.14，因为 π 是无理数取近似", blanks=1)
    check("解说型注释截断（→3.14）", v == ["3.14"], repr(v))

    print("== 填空（P0-11：数组信任/空位不错位） ==")
    v, _ = clean_value("fill", ["x, y", "z"], blanks=2)
    check("数组长度吻合 → 按位保留不重拆", v == ["x, y", "z"], repr(v))
    v, _ = clean_value("fill", "空1：\n空2：莱布尼茨", blanks=2)
    check("缺位不错位（空2 不前移）", v == ["", "莱布尼茨"], repr(v))
    v, _ = clean_value("fill", ["", "莱布尼茨"], blanks=2)
    check("数组空位不错位", v == ["", "莱布尼茨"], repr(v))
    v, _ = clean_value("fill", "牛顿, 莱布尼茨", blanks=2)
    check("长度不符才拆字符串（逗号凑齐 2 空）", v == ["牛顿", "莱布尼茨"], repr(v))
    v, _ = clean_value("fill", "sin(x), cos(x)", blanks=2)
    check("2 空时逗号正好拆两空", v == ["sin(x)", "cos(x)"], repr(v))
    v, _ = clean_value("fill", ["牛顿, 莱布尼茨"], blanks=2)
    check("数组 1 项对 2 空 → 拆字符串补齐", v == ["牛顿", "莱布尼茨"], repr(v))
    v, _ = clean_value("fill", "a, b, c", blanks=2)
    check("拆不出正好空数 → 不乱拆", v == ["a, b, c"], repr(v))

    print("== 选项字母按 options 实际 label（P0-11 A-H） ==")
    OPTS_H = [{"label": chr(65 + i), "text": "选项文本%d" % i} for i in range(8)]
    v, _ = clean_value("single", "答案是 H", OPTS_H)
    check("A-H 单选认出 H", v == "H", repr(v))
    v, _ = clean_value("multi", "答案是 ACFH", OPTS_H)
    check("A-H 多选认出到 H（旧 A-F 会丢）", v == ["A", "C", "F", "H"], repr(v))
    v, _ = clean_value("multi", "故选 H", OPTS_H)
    check("A-H 多选单字母 H", v == ["H"], repr(v))
    v, _ = clean_value("multi", "答案是 ACG", OPTS)
    check("A-D 选项下不乱提 G", v != ["A", "C", "G"], repr(v))

    print("== 简答 ==")
    v, _ = clean_value("short", "答：TCP 三次握手是 SYN、SYN-ACK、ACK。\n解析：本题考查 TCP。")
    check("剥『答：』与『解析：』段", v == "TCP 三次握手是 SYN、SYN-ACK、ACK。", repr(v))
    v, _ = clean_value("short", "要点一；要点二")
    check("干净简答原样", v == "要点一；要点二", repr(v))

    print("== 其他 ==")
    v, ch = clean_value("other", "随便什么", None)
    check("未知题型不改动", v == "随便什么" and not ch)
    v, ch = clean_value("fill", ["25"], blanks=1)
    check("干净值不改动", v == ["25"] and not ch, repr(v))

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
