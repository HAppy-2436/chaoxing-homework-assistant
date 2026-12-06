# -*- coding: utf-8 -*-
"""答案推导：把「事实」映射成手册问题的答案。

为什么要单独一层：
- 手册每个实验都有 "Turn-in: Hand in your answers to the above questions"；
- 答案分三类：
  1. `fact`      —— 直接取事实的值（如广播地址 = 抓到的 ff:ff:ff:ff:ff:ff）
  2. `static`    —— 协议规范里的确定答案（如 UDP 头 8 字节）
  3. `computed`  —— 需要组合多个事实（如"本机与远端的 IP 分别是什么"）

**原则：不编造**。事实提取失败时，答案如实标记为"未能自动得出"并给出原因，
而不是塞一个看起来对的假值——错答案比没有答案更危险。
"""
from __future__ import annotations

import re

from plugins.experiment.spec import ExperimentSpec, Question

__all__ = ["derive_answers", "render_answers_text"]


def derive_answers(spec: ExperimentSpec, facts: dict, ctx: dict = None) -> list:
    """按定义推导全部答案 → [{id, text, answer, ok, source, note}]。"""
    out = []
    for q in spec.questions:
        try:
            out.append(_one(q, facts, ctx or {}))
        except Exception as e:
            out.append({"id": q.id, "text": q.text, "answer": "",
                        "ok": False, "source": "", "note": "推导异常: %s" % e})
    return out


def _one(q: Question, facts: dict, ctx: dict) -> dict:
    ans = q.answer or {}
    kind = str(ans.get("kind") or "manual")

    if kind == "static":
        v = str(ans.get("value") or "")
        return {"id": q.id, "text": q.text, "answer": v, "ok": bool(v),
                "source": "协议规范/教材", "note": ""}

    if kind == "manual":
        v = str(ans.get("value") or "")
        return {"id": q.id, "text": q.text, "answer": v, "ok": bool(v),
                "source": "需人工确认", "note": "此题不会自动作答"}

    if kind == "fact":
        key = str(ans.get("fact") or "")
        fr = facts.get(key)
        if fr is None:
            return {"id": q.id, "text": q.text, "answer": "", "ok": False,
                    "source": key, "note": "事实 %r 未提取" % key}
        if fr.get("error"):
            return {"id": q.id, "text": q.text, "answer": "", "ok": False,
                    "source": key, "note": "事实提取失败: %s" % fr.get("error")}
        body = str(fr.get("display") or fr.get("value") or "")
        txt = (str(ans.get("prefix") or "") + body + str(ans.get("suffix") or ""))
        return {"id": q.id, "text": q.text, "answer": txt, "ok": bool(body),
                "source": key, "note": ""}

    if kind == "computed":
        return _computed(q, ans, facts, ctx)

    return {"id": q.id, "text": q.text, "answer": "", "ok": False,
            "source": "", "note": "未知答案类型 %r" % kind}


def _computed(q: Question, ans: dict, facts: dict, ctx: dict) -> dict:
    op = str(ans.get("op") or "")
    fn = _OPS.get(op)
    if fn is None:
        return {"id": q.id, "text": q.text, "answer": "", "ok": False,
                "source": op, "note": "未知计算操作 %r" % op}
    try:
        text, src = fn(ans, facts)
    except Exception as e:
        return {"id": q.id, "text": q.text, "answer": "", "ok": False,
                "source": op, "note": "计算失败: %s" % e}
    if not text and not src:
        # 兜底：计算器返回空又没说原因 → 也要给出说明，避免"未得出但没解释"
        src = "缺少必要事实: %s" % "、".join(ans.get("facts") or [op])
    return {"id": q.id, "text": q.text, "answer": text, "ok": bool(text),
            "source": src, "note": "" if text else ("未能自动得出（%s）" % src)}


def _val(facts: dict, key: str):
    fr = facts.get(key)
    if fr is None or fr.get("error"):
        return None
    return fr.get("value")


def _disp(facts: dict, key: str) -> str:
    fr = facts.get(key)
    if fr is None or fr.get("error"):
        return ""
    return str(fr.get("display") or fr.get("value") or "")


# ---------------------------------------------------------------------------
# computed 操作
# ---------------------------------------------------------------------------
def _op_pair_addrs(ans, facts):
    keys = ans.get("facts") or []
    vals = [_disp(facts, k) for k in keys]
    if not all(vals):
        return "", "缺事实: %s" % "、".join(k for k, v in zip(keys, vals) if not v)
    labels = ["本机", "远端服务器"]
    parts = ["%s = %s" % (labels[i] if i < len(labels) else keys[i], v)
             for i, v in enumerate(vals)]
    return "；".join(parts), "、".join(keys)


def _op_pair_opcodes(ans, facts):
    keys = ans.get("facts") or []
    a, b = (_val(facts, k) for k in (keys + ["", ""])[:2])
    if a is None or b is None:
        missing = [k for k, v in zip(keys, (a, b)) if v is None]
        return "", "缺事实: %s" % ("、".join(missing) or "opcode")
    names = {1: "请求（request）", 2: "应答（reply）", 3: "RARP 请求", 4: "RARP 应答"}
    return ("请求 opcode = %s（%s）；应答 opcode = %s（%s）"
            % (a, names.get(int(a) if str(a).isdigit() else 0, "?"),
               b, names.get(int(b) if str(b).isdigit() else 0, "?")),
            "、".join(keys))


_OPS = {
    "pair_addrs": _op_pair_addrs,
    "pair_opcodes": _op_pair_opcodes,
}


# ---------------------------------------------------------------------------
# 渲染
# ---------------------------------------------------------------------------
def render_answers_text(spec: ExperimentSpec, answers: list) -> str:
    """把答案渲染成给报告/用户看的文本块。"""
    if not answers:
        return ""
    ok_n = sum(1 for a in answers if a.get("ok"))
    lines = ["【%s】Turn-in 问题作答（自动推导 %d/%d）"
             % (spec.name, ok_n, len(answers))]
    for i, a in enumerate(answers, 1):
        mark = "" if a.get("ok") else "[失败] "
        lines.append("")
        lines.append("%s Q%d. %s" % (mark, i, a.get("text") or ""))
        body = str(a.get("answer") or "").strip()
        if body:
            for ln in body.splitlines():
                lines.append("     " + ln)
        else:
            lines.append("     （未能自动得出：%s）" % (a.get("note") or "原因未知"))
        if a.get("source"):
            lines.append("     依据：%s" % a["source"])
    return "\n".join(lines)
