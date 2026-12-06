"""答案净化：把 LLM 输出里夹带的思考过程/解析/格式噪声剥掉，只留可直接提交的答案。

实战中大模型常返回这类东西：
- "这道题考查质数概念。15=3×5，37 是质数。答案是 37"
- "空1：牛顿\n空2：莱布尼茨"、"**答案**：25"、"故选 B"、"选B。解析：……"
- "因为 3×5=15，所以填 15"（结论在句尾）
净化规则（按题型）：
- 单选/多选：优先取「答案是/故选/选」后的字母；退化为结论尾句的选项文本匹配；再退化为末行独立字母。
  选项字母集合按 q.options 的实际 label 生成（A-H 等），不再写死 A-F。
- 判断：在全文里找最后一个「对/错/正确/错误/√/×/true/false」语义。
- 填空：剥前缀（空1：/答案是/填）、markdown、引号、句末标点；解说在前则取结论尾句。
  逗号截断仅在后半段是"同位语注释"时生效（"牛顿，英国物理学家"→牛顿）；
  "sin(x), cos(x)"、"NaCl, KCl" 这类多值/化学式绝不砍半。
  LLM 数组优先信任（长度与空数一致按位保留）；仅长度不符才拆字符串，
  且按标签号/分隔符对齐空位，宁可缺位也不错位。
- 简答：剥「答：/解：」前缀与「解析：/思路：」之后的整段。
"""
from __future__ import annotations
import re
from typing import Any

# ---- 类型归一 ----
_T_ALIAS = {
    "single": "single", "multi": "multi", "fill": "fill", "judge": "judge",
    "short": "short", "0": "single", "1": "multi", "2": "fill", "3": "judge",
    "4": "short", "questionsingle": "single", "questionsmulti": "multi",
    "questionfill": "fill", "questionjudge": "judge", "questionshort": "short",
}


def _norm_type(qtype: Any) -> str:
    if qtype is None:
        return "other"
    s = str(qtype).strip().lower()
    s = s.split(".")[-1]      # QuestionType.SINGLE → single
    return _T_ALIAS.get(s, "other")


# ---- 文本噪声剥离 ----
_MD = re.compile(r"[*`#>~_^]+")
_PREFIX = re.compile(
    r"^\s*(?:最终答案|正确答案|参考答案|标准答案|答案|答|填写|填入|应填|应选|填|选择|选项|判断|故选|故答案为|所以答案为|所以答案|所以|因此|于是|也就是|即|可知)\s*"
    r"(?:是|为|=|＝|:|：)?\s*", re.I)
_LINE_TAG = re.compile(
    r"^\s*(?:空\s*\d+|第\s*[一二三四五六七八九十\d]+\s*空|【?\s*空\s*\d+\s*】?|[①②③④⑤⑥⑦⑧⑨⑩])\s*[:：、.\)]?\s*")
_EXPLAIN_HEAD = re.compile(
    r"(?:因为|由于|所以|因此|于是|故|也就是说|这也是?因为|理由是|原因[:：]|解析[:：]|思路[:：]|分析[:：]|考点[:：]|注意[:：]|即[:：])")
_CONCLUDE = re.compile(r"(?:答案是|答案为|答案[:：]|所以答案|故选|故|所以|因此|于是|也就是说|也就是|则)")
_JUDGE_TRUE = ("正确", "对", "√", "✓", "true", "t", "yes", "y", "是")
_JUDGE_FALSE = ("错误", "错", "×", "✗", "false", "f", "no", "n", "否")
_EDGE = " \t\n\"'“”‘’`*【】[]()（）:：，,。;；、！!？?"

# 逗号后半段像"同位语注释/解说"才砍（P0-11）；多值/化学式绝不砍半
_ANNOT_HEAD = re.compile(
    r"^(?:即|也就是|也就是说|是指|指的是|而不是|而非|例如|比如|等等|又称|又名|别名|俗称|全称|简称"
    r"|英文名?|符号|化学式|分子式|单位|注意|注[:：]|备注|说明|详见|参考|这里|这是|这位|其|该)")
_ANNOT_END = re.compile(
    r"(?:学家|学者|专家|作家|教授|老师|院士|家|者|人|时期|年代|王朝|朝代|单位|符号|元素"
    r"|国家|省份|城市|地区|化合物|物质|定理|定律|理论|学说|公式|常量|常数|系数"
    r"|等|等等|之类的?|什么的)$")

# 空位标签："空1："、"第一空 "、"①"（P0-11：按标签号落位，缺位不错位）
_LABEL_ANY = re.compile(r"(?:空\s*[1-9\d]|第\s*[一二三四五六七八九十\d]+\s*空|[①②③④⑤⑥⑦⑧⑨⑩])")
_LABEL_IDX = re.compile(
    r"^\s*(?:空\s*(\d+)|第\s*([一二三四五六七八九十\d]+)\s*空|([①②③④⑤⑥⑦⑧⑨⑩]))\s*[:：、.\)）、]?\s*")
_CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_CIRC = "①②③④⑤⑥⑦⑧⑨⑩"


def _is_annot_tail(seg: str) -> bool:
    """逗号后的一段是否像注释（同位语/解说），像才允许砍掉。"""
    seg = (seg or "").strip()
    if not seg:
        return False
    if _ANNOT_HEAD.search(seg) or _ANNOT_END.search(seg):
        return True
    return bool(_EXPLAIN_HEAD.search(seg))


def _strip_noise(s: str) -> str:
    s = (s or "").replace("\r", "").replace("\u3000", " ")
    s = _MD.sub("", s)
    for _ in range(4):   # 叠前缀："答案是：故选 B"
        s2 = _PREFIX.sub("", s)
        if s2 == s:
            break
        s = s2
    return s.strip()


def _trim_edge(s: str) -> str:
    s = str(s or "")
    s = s.lstrip(_EDGE)
    # 尾部剥噪声字符，但不撕破成对括号："sin(x), cos(x)" 保持完整
    while s and s[-1] in _EDGE:
        if s[-1] in ")）" and (s.count("(") + s.count("（") >= s.count(")") + s.count("）")):
            break
        s = s[:-1]
    return s.strip()


def _conclusion_tail(s: str) -> str:
    """解说在前、结论在句尾时，取最后一个结论连接词之后的片段。"""
    best = ""
    for m in _CONCLUDE.finditer(s):
        tail = s[m.end():].strip()
        if tail:
            best = tail
    return best


def _clean_blank_item(s: str, max_len: int = 60) -> str:
    s = _strip_noise(str(s or ""))
    s = _LINE_TAG.sub("", s)
    s = _trim_edge(s)
    m = _EXPLAIN_HEAD.search(s)
    if m and m.start() > 0:
        head = _trim_edge(s[:m.start()])          # "15，因为它是质数" → 15
        if head:
            s = head
    elif m and m.start() == 0:
        tail = _conclusion_tail(s)                # "因为3×5=15，所以填 15" → 15
        tail = _trim_edge(_strip_noise(_LINE_TAG.sub("", tail)))
        if tail:
            s = re.sub(r"^(?:是|为|等于|＝|=)\s*", "", tail).strip()
    # P0-11：逗号截断仅在后半段是注释时生效（"牛顿，英国物理学家"→牛顿；
    # "sin(x), cos(x)"、"NaCl, KCl" 是合法多值，绝不能砍半）
    m = re.search(r"[，,]", s)
    if m:
        head = s[:m.start()].strip()
        tail = s[m.end():]
        tail_seg = re.split(r"[，,]", tail)[0]
        if 0 < len(head) <= 15 and _is_annot_tail(tail_seg):
            s = head
    if len(s) > max_len:
        first = re.split(r"[。；;\n]", s)[0]
        if first.strip():
            s = _trim_edge(first)
    return s


def _last_line(s: str) -> str:
    lines = [l for l in str(s or "").split("\n") if l.strip()]
    return lines[-1].strip() if lines else ""


def _allowed_letters(options: list | None) -> set:
    """选项字母集合按 q.options 的实际 label 生成（A-H 等），不再写死 A-F。"""
    out = set()
    for o in options or []:
        lab = str((o or {}).get("label", "") or "").strip().upper()[:1]
        if lab.isalpha():
            out.add(lab)
    return out


def _cls(al: set | None) -> str:
    """字母集合 → 正则字符类。无选项信息时退回 A-F（保守旧行为）。"""
    if al:
        up = "".join(sorted(al))
        return up + up.lower()
    return "A-Fa-f"


def _letter_of(token: str, allowed: set | None = None) -> str:
    t = _trim_edge(_strip_noise(token)).upper()
    t = re.sub(r"[\.、,，:：)）]", "", t).strip()
    if len(t) == 1 and t.isalpha():
        if not allowed or t in allowed:
            return t
    return ""


def _norm(s: Any) -> str:
    return re.sub(r"[\s\.,。、,;;:：!！?？()（）\[\]【】\"'“”‘’\-—]", "", str(s or "")).lower()


def _match_option_label(text: str, options: list) -> str:
    """选项文本匹配 → 显示字母（精确优先）。"""
    if not options:
        return ""
    norm = _norm(text)
    if not norm:
        return ""
    for o in options:
        if _norm((o or {}).get("text", "")) == norm and norm:
            return str((o or {}).get("label", "")).strip().upper()[:1]
    if len(norm) >= 3:
        for o in options:
            ot = _norm((o or {}).get("text", ""))
            if ot and (norm in ot or ot in norm):
                return str((o or {}).get("label", "")).strip().upper()[:1]
    return ""


def _clean_single(value: Any, options: list | None = None) -> Any:
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ""
    s = str(value or "")
    if not s.strip():
        return value
    al = _allowed_letters(options)
    cc = _cls(al or None)
    # 1) 显式标记："答案是 B / 故选B / 选 B"（字母集合按 options 实际 label）
    m = re.search(r"(?:答案是|答案为|答案[:：]|故选|应选|应填|选择|选)\s*([%s])\b" % cc, s)
    if m:
        return m.group(1).upper()
    # 2) 末行是独立字母
    last = _last_line(s)
    tok = _letter_of(_LINE_TAG.sub("", last), al or None)
    if tok:
        return tok
    # 3) 结论尾句的选项文本匹配（"…答案是 37" → B）
    tail = _conclusion_tail(s)
    lab = _match_option_label(tail, options or [])
    if lab:
        return lab
    # 4) 末行/全文 选项文本匹配
    lab = _match_option_label(last, options or []) or _match_option_label(_clean_blank_item(s), options or [])
    if lab:
        return lab
    # 5) 末行很短且含独立字母
    m = re.search(r"(?<![A-Za-z])([%s])(?![A-Za-z])" % cc, last)
    if m and len(_strip_noise(last)) <= 12:
        return m.group(1).upper()
    cleaned = _clean_blank_item(s)
    if cleaned and len(cleaned) <= 2:
        return cleaned.upper() if cleaned.isalpha() else cleaned
    return cleaned or value


def _clean_multi(value: Any, options: list | None = None) -> Any:
    if isinstance(value, (list, tuple)):
        items = list(value)
    else:
        s = str(value or "")
        # "选 A、C。解析：……" → 先取「选」后的片段
        m = re.search(r"(?:答案是|答案为|答案[:：]|故选|应选|选择|选)\s*([^。；;\n]*)", s)
        seg = _trim_edge(m.group(1)) if m else ""
        seg = re.split(r"(?:解析|思路|分析|因为|由于)[：:]", seg)[0].strip() if seg else ""
        tail = seg or _conclusion_tail(s) or _last_line(s) or s
        al = _allowed_letters(options)
        cc = _cls(al or None)
        m2 = re.fullmatch(r"[\s\.\[【（(]*([%s](?:[\s、,，和与及]*[%s])*)[\s\]\]）)]*" % (cc, cc),
                          _strip_noise(tail))
        if m2:
            items = re.findall(r"[%s]" % cc, m2.group(1))
        else:
            lab = _match_option_label(tail, options or [])
            items = [lab] if lab else [tail]
    al = _allowed_letters(options)
    seen = []
    for it in items:
        tok = _letter_of(str(it), al or None) or _match_option_label(str(it), options or [])
        tok = tok or _letter_of(_clean_blank_item(str(it)), al or None)
        if tok and tok not in seen:
            seen.append(tok)
    return seen if seen else value


def _clean_judge(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    s = str(value or "")
    if not s.strip():
        return value
    # 共享实现：否定词优先 + 整词匹配 + 取结论（"不正确"不会被判"对"）
    from plugins.judge.service import parse_judge
    v = parse_judge(value)
    return v if v is not None else value


def _label_index(line: str) -> int:
    """行首空位标签 → 1 起的空位号；不是标签行返回 0。"""
    m = _LABEL_IDX.match(line)
    if not m:
        return 0
    if m.group(1):
        return int(m.group(1))
    if m.group(2):
        t = m.group(2)
        return int(t) if t.isdigit() else int(_CN_NUM.get(t, 0))
    return _CIRC.find(m.group(3)) + 1


def _split_segs(s: str) -> list:
    """强分隔（换行/分号）拆段：保留中间空位（不错位），只去尾部空位。"""
    out = [_clean_blank_item(p) for p in re.split(r"[\n;；]", str(s or ""))]
    while out and not out[-1]:
        out.pop()
    return out


def _label_place(s: str, blanks: int = 0) -> list:
    """带空位标签的文本 → 按标签号落位（缺位补空，不错位）。"""
    lines = [l for l in re.split(r"[\n;；]", str(s or "")) if l.strip()]
    out: list = []
    ok = True
    for l in lines:
        i = _label_index(l)
        if not i or i > 50:
            ok = False
            break
        while len(out) < i:
            out.append("")
        out[i - 1] = _clean_blank_item(l)
    if ok and out:
        while out and not out[-1]:
            out.pop()
        if blanks > len(out):
            out.extend([""] * (blanks - len(out)))
        return out
    # 退化：顺序净化（旧口径）
    out = [_clean_blank_item(l) for l in lines]
    while out and not out[-1]:
        out.pop()
    return out or [_clean_blank_item(s)]


def _fill_from_string(s: str, blanks: int) -> list:
    """字符串 → 各空答案。按标签/强分隔/弱分隔对齐，宁可缺位也不错位。"""
    if _LABEL_ANY.search(s):
        return _label_place(s, blanks)
    if blanks > 1:
        parts = _split_segs(s)
        if len(parts) == blanks:
            return parts
        # 弱分隔（逗号）仅当正好凑齐空数才拆："牛顿, 莱布尼茨" 2空 → 两空
        weak = [_clean_blank_item(p) for p in re.split(r"[，,]", s)]
        while weak and not weak[-1]:
            weak.pop()
        if len(weak) == blanks:
            return weak
        return parts if len(parts) > 1 else [_clean_blank_item(s)]
    if blanks <= 0 and re.search(r"[\n;；]", s):
        parts = _split_segs(s)
        if len(parts) > 1:
            return parts
    # 单空：整段一个值，绝不按逗号拆（"sin(x), cos(x)" 是一个空的答案）
    return [_clean_blank_item(s)]


def _clean_fill(value: Any, blanks: int = 0) -> Any:
    # 1) LLM 数组：优先信任（长度与空数一致 → 逐项净化、按位保留，绝不重拆不错位）
    if isinstance(value, (list, tuple)):
        items = [_clean_blank_item(x) for x in value]
        if blanks <= 0 or len(items) == blanks:
            return items
        # 长度不符 → 仅此时拆字符串对齐（见 _fill_from_string）
        joined = "\n".join("" if x is None else str(x) for x in value)
        cand = _fill_from_string(joined, blanks)
        if isinstance(cand, list) and len(cand) == blanks:
            return cand
        return items   # 仍不符：按位保留（缺位留空），宁缺勿错
    s = str(value or "")
    if not s.strip():
        return value
    return _fill_from_string(s, blanks)


def _clean_short(value: Any) -> Any:
    s = str(value or "")
    if not s.strip():
        return value
    s = s.replace("\r", "")
    # 去掉 "解析：/思路：/分析：/考点：" 之后的整段（常见于答案后附解析）
    s = re.split(r"\n\s*(?:解析|思路|分析|思考过程|过程|考点|评分点)\s*[:：]", s)[0]
    lines = s.split("\n")
    while lines and re.match(r"^\s*(?:答|解|答案)\s*[:：]", lines[0]):
        lines[0] = re.sub(r"^\s*(?:答|解|答案)\s*[:：]\s*", "", lines[0])
        if not lines[0].strip():
            lines.pop(0)
        else:
            break
    s = "\n".join(lines).strip()
    return s or value


def clean_value(qtype: Any, value: Any, options: list | None = None,
                blanks: int = 0) -> tuple:
    """返回 (净化后的值, 是否改动)。未知题型原样返回。"""
    t = _norm_type(qtype)
    if t == "single":
        out = _clean_single(value, options)
    elif t == "multi":
        out = _clean_multi(value, options)
    elif t == "judge":
        out = _clean_judge(value)
    elif t == "fill":
        out = _clean_fill(value, blanks)
    elif t == "short":
        out = _clean_short(value)
    else:
        return value, False
    changed = (out != value)
    return out, changed
