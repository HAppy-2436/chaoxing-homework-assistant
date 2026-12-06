"""判断题答案解析（answer_clean 与 filler 共用同一实现）。

核心规则：
1. 否定结构优先："不正确/不对/不成立/不是…" 判 False，而不是被子串"正确/对"带偏；
2. 整词/边界匹配：单字词（对/是/错/否…）只在独立出现时生效，"对象/相对/应对"不误命中；
3. 单字符别名（t/f/y/n）只做全串全等比较，不在英文句子里乱撞；
4. 模型常在结尾下结论 → 取全文最后一个语义词（否定感知后）。
"""
from __future__ import annotations
import re
from typing import Any, Optional

# (token, polarity) —— 长词在前，保证"不正确"先于"正确"匹配
_TOKENS = (
    ("不正确", False), ("不成立", False), ("不对", False), ("不为过", False),
    ("错误", False), ("incorrect", False), ("wrong", False), ("false", False),
    ("假的", False), ("错的", False), ("是错", False), ("是假", False),
    ("正确", True), ("对的", True), ("成立", True), ("是的", True),
    ("right", True), ("correct", True), ("true", True), ("yes", True),
    ("真的", True), ("√", True), ("✓", True), ("×", False), ("✗", False),
    # 单字词：需要边界（见 _find_tokens）
    ("错", False), ("假", False), ("否", False), ("no", False),
    ("对", True), ("是", True), ("真", True),
)
# 单字符 token 需要两侧不紧邻中英文字符才算独立出现
_SINGLE = {"错", "假", "否", "对", "是", "真"}
_WORDCHAR = re.compile(r"[0-9A-Za-z\u4e00-\u9fff]")
# 句尾语气词/标点：内嵌单字词在这些尾巴前仍算结论（"经过计算对"、"算对了"）
_TAIL_OK = re.compile(r"^(?:了|呢|吧|啊|吗|嘛)?[\s，,。.；;、！!？?…]*$")

# 单字符别名：只做全串全等
_EXACT_TRUE = {"t", "y", "√", "✓", "1", "对", "是", "正确", "true", "yes", "right"}
_EXACT_FALSE = {"f", "n", "×", "✗", "0", "错", "否", "错误", "不正确", "不对",
                "false", "no", "wrong", "incorrect"}

_NEG_CHARS = "不非没无未别"
_NEG_EN = re.compile(r"(?:\bnot\b|n't\b|\bnever\b)\s*$", re.I)
_PAT = re.compile("|".join(re.escape(t) for t, _ in _TOKENS), re.I)


def _polarity(token: str):
    for t, pol in _TOKENS:
        if t.lower() == token.lower():
            return pol
    return None


def _negated(s: str, pos: int) -> bool:
    """匹配位置前是否有否定词（中文 3 字窗口 + 英文 not/never，只看一层否定）。"""
    pre = s[max(0, pos - 3):pos]
    if any(c in _NEG_CHARS for c in pre):
        return True
    return bool(_NEG_EN.search(s[max(0, pos - 8):pos]))


def _single_ok(s: str, a: int, b: int) -> bool:
    """单字词是否独立成立：不嵌在词中间（对象/相对/是否），句尾结论除外。"""
    before = s[a - 1] if a > 0 else ""
    after = s[b] if b < len(s) else ""
    embedded = bool(before and _WORDCHAR.match(before)) and bool(after and _WORDCHAR.match(after))
    if not embedded:
        return True
    return bool(_TAIL_OK.match(s[b:]))   # "…计算对"、"…算对了"


def _find_tokens(s: str):
    """yield (pos, polarity) —— 已做边界过滤与否定感知。"""
    for m in _PAT.finditer(s):
        tok = m.group(0)
        if tok.lower() in _SINGLE or tok in _SINGLE:
            if not _single_ok(s, m.start(), m.end()):
                continue   # 对象/相对/应对/是否 等，不独立
        elif tok.lower() in ("no", "yes"):
            a, b = m.start(), m.end()   # 英文词要完整成词（no 不撞进 not）
            if (a > 0 and _WORDCHAR.match(s[a - 1])) or (b < len(s) and _WORDCHAR.match(s[b])):
                continue
        pol = _polarity(tok)
        if pol is None:
            continue
        if _negated(s, m.start()):
            pol = not pol
        yield m.start(), pol


def parse_judge(value: Any) -> Optional[bool]:
    """判断题值 → True/False；无法判定返回 None。"""
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    # 1) 全串全等（含单字符别名 t/f/y/n）
    low = s.lower().strip(" \t\n\"'“”‘’`*【】[]()（）:：，,。;；、！!？?.．")
    if low in _EXACT_TRUE:
        return True
    if low in _EXACT_FALSE:
        return False
    # 2) 全文扫描，取最后一个语义词（否定感知）
    best_pos, best_val = -1, None
    for pos, pol in _find_tokens(s.lower()):
        if pos > best_pos:
            best_pos, best_val = pos, pol
    return best_val
