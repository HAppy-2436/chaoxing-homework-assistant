# -*- coding: utf-8 -*-
"""可靠度（置信度体系）：把「模型自报置信度」拆成「可验证信号 + 明确标注的模型自述」。

为什么要这个模块
----------------
模型自报的 `confidence` 只是它自己写的一个数字，未经任何标定，且 RLHF 后的模型
系统性过度自信——它衡量的是「我脑子里有没有相关内容」，不是「我能不能答对这道题」。
典型场景：题面缺信息（图片题 OCR 失败 / 选项没抓到 / 填空空数不符）时，模型仍会
按自己的记忆给出答案并报出很高的 confidence。

本模块的做法
------------
1. `inspect_question`  —— 题面完整度检查：**纯本地可验证**，不看模型自述。
2. `option_fit`        —— 答案与选项的一致性：答案是不是真落在这道题的选项里。
3. `assess`            —— 汇总成 trust（0~1）与 risk_flags，规则**只降不升**：
   自报高置信不加分（正是过度自信的来源），只有外部信号能压低可靠度。
4. `recheck_question`  —— 复答校验：把「题目 + 拟定答案」再问一次模型，只问它
   是否维持、以及题面是否缺信息，得到**跨轮次一致性**这个外部信号。
5. `audit_answers`     —— 用库里「最终答案 vs AI 答案」的差异算真实错误率，
   把自报置信度当预测、把人工修改当标签，输出校准表（回答"这个数字到底准不准"）。

模块内不调用任何网络：LLM 由调用方以 `ask` 可调用对象注入，便于离线测试。
"""
from __future__ import annotations
import re
from typing import Any, Callable, Optional

# trust 上限（有可疑信号时）
_TRUST_OK = 0.95          # 无任何可疑信号（不是 1.0：模型仍可能错，绝不宣称"确定"）
_TRUST_SELF_REPORT_CAP = 0.85   # 没有任何外部确认时，自报置信度最多可信到 0.85

# risk flag 语义（核对单/GUI 展示用）
FLAG_NO_QUESTION = "no_question"
FLAG_SHORT_STEM = "short_stem"
FLAG_IMG_MISSING = "img_missing"
FLAG_IMG_OCR_FAIL = "img_ocr_fail"
FLAG_CHOICE_NO_OPTION = "choice_no_option"
FLAG_CHOICE_FEW_OPTION = "choice_few_option"
FLAG_JUDGE_NO_OPTION = "judge_no_option"
FLAG_FILL_NO_BLANK = "fill_no_blank"
FLAG_FILL_COUNT_MISMATCH = "fill_count_mismatch"
FLAG_BLANK_ANCHOR_MISSING = "blank_anchor_missing"
FLAG_ANSWER_UNCLEAR = "answer_unclear"
FLAG_ANSWER_NOT_IN_OPTIONS = "answer_not_in_options"
FLAG_OPTION_MISSING_IN_TEXT = "option_missing_in_text"
FLAG_MULTI_SINGLE = "multi_single"
FLAG_SELF_REPORTED = "self_reported_gap"
FLAG_RECHECK_CHANGED = "recheck_changed"
FLAG_RECHECK_NEED_INFO = "recheck_need_info"
FLAG_RECHECK_FAILED = "recheck_failed"

_FLAG_LABEL = {
    FLAG_NO_QUESTION: "题目信息缺失（题干为空）",
    FLAG_SHORT_STEM: "题干过短，可能没抓全",
    FLAG_IMG_MISSING: "图片题：配图未取到",
    FLAG_IMG_OCR_FAIL: "图片题：图片未识别出文字（题面可能不完整）",
    FLAG_CHOICE_NO_OPTION: "选择题：一个选项都没抓到",
    FLAG_CHOICE_FEW_OPTION: "选择题：选项少于 2 个",
    FLAG_JUDGE_NO_OPTION: "判断题：未抓到对/错选项",
    FLAG_FILL_NO_BLANK: "填空题：一个空位都没抓到",
    FLAG_FILL_COUNT_MISMATCH: "填空题：空位数量与题干不符",
    FLAG_BLANK_ANCHOR_MISSING: "题干有下划线但没抓到空位元素",
    FLAG_ANSWER_UNCLEAR: "AI 未给出答案",
    FLAG_ANSWER_NOT_IN_OPTIONS: "答案字母不在本题选项里",
    FLAG_OPTION_MISSING_IN_TEXT: "选项正文不在题面文本里（题面拼接异常）",
    FLAG_MULTI_SINGLE: "多选题只给了一个选项",
    FLAG_SELF_REPORTED: "自报置信度偏低",
    FLAG_RECHECK_CHANGED: "复答校验：模型改口",
    FLAG_RECHECK_NEED_INFO: "复答校验：模型称题面缺信息",
    FLAG_RECHECK_FAILED: "复答校验未能完成",
}

# 题型码（与 kernel.models.QuestionType 对齐；这里用 int 避免循环 import）
_SINGLE, _MULTI, _FILL, _JUDGE, _SHORT = 0, 1, 2, 3, 4

_IMG_HINT = re.compile(r"图片题|如图|见图|下图|上图|图\d|图表|所示图|下图所示")
_BLANK_ANCHOR = re.compile(r"_{2,}|＿{2,}|\(\s*\)|（\s*）")

# 「软」信号：只是有点可疑，不足以判定题面不完整（真正危险的见下）
_SOFT_FLAGS = {FLAG_SHORT_STEM, FLAG_MULTI_SINGLE}
# 「硬」信号：题面确实缺东西，答案无从谈起 → 直接压到最低可信度
_HARD_FLAGS = {FLAG_NO_QUESTION, FLAG_IMG_OCR_FAIL, FLAG_IMG_MISSING,
               FLAG_CHOICE_NO_OPTION, FLAG_CHOICE_FEW_OPTION,
               FLAG_JUDGE_NO_OPTION, FLAG_FILL_NO_BLANK,
               FLAG_FILL_COUNT_MISMATCH, FLAG_BLANK_ANCHOR_MISSING}


def flag_label(flag: str) -> str:
    return _FLAG_LABEL.get(flag, flag)


def _qs(v: Any) -> str:
    return re.sub(r"[\s\u00a0\u3000]+", " ", str(v or "")).strip()


def _norm(v: Any) -> str:
    return re.sub(r"[\s\.,。、,;;:：!！?？()（）\[\]【】\"'“”‘’\-—_]", "",
                  str(v or "")).lower()


def _labels(options: list) -> list:
    out = []
    for i, o in enumerate(options or []):
        lab = str((o or {}).get("label") or "").strip().upper()[:1]
        out.append(lab if lab.isalpha() else chr(ord("A") + i))
    return out


def _raw_of(q) -> dict:
    """题目 raw → dict（老库里可能是未解析的 JSON 字符串）。"""
    raw = getattr(q, "raw", None)
    if isinstance(raw, dict):
        return raw
    from kernel.jsonutil import load_json_dict
    return load_json_dict(raw)


def _opts_of(q) -> list:
    """题目 options → list of dict（同样兜住字符串形态）。"""
    opts = getattr(q, "options", None)
    if isinstance(opts, list):
        return [o for o in opts if isinstance(o, dict)]
    from kernel.jsonutil import load_json_list
    return [o for o in load_json_list(opts) if isinstance(o, dict)]


def _qtype_num(q) -> int:
    qt = getattr(q, "qtype", None)
    return int(getattr(qt, "value", qt if isinstance(qt, int) else -1) or 0)


# ============================ 1. 题面完整度 ============================
def inspect_question(q) -> dict:
    """题面完整度检查（纯本地）：返回 {ok, missing, flags, notes}。"""
    raw = _raw_of(q)
    content = str(getattr(q, "content", "") or "")
    stem = str(raw.get("stem") or content.split("[图片题]")[0]).strip()
    ocr = str(raw.get("ocr_text") or "").strip()
    imgs = list(raw.get("img_files") or [])
    options = _opts_of(q)
    qt = _qtype_num(q)
    blanks = int(getattr(q, "blanks", 0) or 0)
    flags, notes = [], []

    # 题干
    if not _qs(stem) and not ocr:
        flags.append(FLAG_NO_QUESTION)
    elif len(_qs(stem)) < 5:
        flags.append(FLAG_SHORT_STEM)
        notes.append("题干仅 %d 字" % len(_qs(stem)))

    # 图片题：有配图却没识别出文字 → 题面大概率不完整（最危险的一类）
    has_img_hint = bool(_IMG_HINT.search(stem) or _IMG_HINT.search(content))
    if imgs and not ocr:
        flags.append(FLAG_IMG_OCR_FAIL)
    elif has_img_hint and not imgs and not ocr:
        flags.append(FLAG_IMG_MISSING)

    # 选项
    if qt in (_SINGLE, _MULTI):
        if not options:
            flags.append(FLAG_CHOICE_NO_OPTION)
        elif len(options) < 2:
            flags.append(FLAG_CHOICE_FEW_OPTION)
            notes.append("只抓到 %d 个选项" % len(options))
    elif qt == _JUDGE and not options:
        flags.append(FLAG_JUDGE_NO_OPTION)

    # 填空
    if qt == _FILL:
        if blanks <= 0:
            flags.append(FLAG_FILL_NO_BLANK)
        anchors = len(_BLANK_ANCHOR.findall(stem))
        if anchors and blanks and anchors != blanks:
            flags.append(FLAG_FILL_COUNT_MISMATCH)
            notes.append("题干 %d 个空位标记 vs 页面空位 %d 个" % (anchors, blanks))
        if anchors and not blanks:
            flags.append(FLAG_BLANK_ANCHOR_MISSING)

    missing = [flag_label(f) for f in flags]
    return {"ok": not flags, "missing": missing, "flags": flags, "notes": notes}


# ============================ 2. 答案 ↔ 选项一致性 ============================
def _letters_of(value: Any) -> list:
    if value is None or isinstance(value, bool):
        return []
    if isinstance(value, (list, tuple)):
        out = []
        for x in value:
            out.extend(_letters_of(x))
        return out
    s = _qs(value).upper()
    if not s:
        return []
    if len(s) <= 4 and re.fullmatch(r"[A-H]+(?:[^A-Z]*[A-H])*", s):   # "AB" / "A、B"
        return [c for c in s if "A" <= c <= "H"]
    return []


def option_fit(q, value: Any) -> dict:
    """答案与本题选项的一致性：{ok, flag, note}。判断题/简答题不适用（ok=None）。"""
    options = _opts_of(q)
    qt = _qtype_num(q)
    if value is None or (isinstance(value, str) and not value.strip()) \
            or (isinstance(value, (list, tuple)) and not value):
        return {"ok": False, "flag": FLAG_ANSWER_UNCLEAR, "note": "无答案"}
    if qt not in (_SINGLE, _MULTI, _JUDGE) or not options:
        return {"ok": None, "flag": "", "note": ""}
    labs = set(_labels(options))
    got = _letters_of(value)
    if not got:
        # 答案可能是选项正文（模型直接回了文本）→ 用正文反查
        texts = [_norm(o.get("text")) for o in options]
        v = _norm(value)
        if v and v in texts:
            return {"ok": True, "flag": "", "note": "答案按选项正文匹配"}
        return {"ok": False, "flag": FLAG_ANSWER_NOT_IN_OPTIONS,
                "note": "答案既不是选项字母也不等于任一选项正文"}
    unknown = [g for g in got if g not in labs]
    if unknown:
        return {"ok": False, "flag": FLAG_ANSWER_NOT_IN_OPTIONS,
                "note": "答案含本题没有的选项 %s（本题选项 %s）" % (
                    "".join(unknown), "".join(sorted(labs)))}
    if qt == _MULTI and len(got) == 1:
        return {"ok": True, "flag": FLAG_MULTI_SINGLE, "note": "多选题只给了 1 个选项（可能漏选）"}
    return {"ok": True, "flag": "", "note": ""}


def options_in_text(q) -> bool:
    """选项正文是否都在题面文本里（抓题拼接异常的兜底检查）。"""
    content = _qs(getattr(q, "content", ""))
    opts = [_qs(o.get("text")) for o in _opts_of(q)]
    opts = [o for o in opts if o]
    if not content or not opts:
        return True
    return all(o in content for o in opts)


# ============================ 3. 综合可靠度 ============================
def assess(q, value: Any, model_conf: Optional[float] = None) -> dict:
    """汇总可靠度：{trust, flags, flag_labels, missing, notes, model_conf}。

    规则只降不升：
      - 题面不完整 → trust 直接压到 0.2 以下（题都没看全，答案无从谈起）；
      - 答案与选项不匹配（字母不在选项里）→ 压到 0.3 以下；
      - 多选题只给一项 → 轻微下调；
      - 没有任何外部确认时，自报置信度最高只认到 0.85（它本来就不该被当成概率）。
    """
    ins = inspect_question(q)
    fit = option_fit(q, value)
    flags = list(ins["flags"])
    notes = list(ins["notes"])
    # 答案本身的问题排在前面（未作答/答案不匹配 比"题面疑点"更该先看到）
    if fit["flag"]:
        flags = [fit["flag"]] + flags
    if fit["note"]:
        notes.append(fit["note"])
    if not options_in_text(q):
        flags.append(FLAG_OPTION_MISSING_IN_TEXT)

    try:
        mc = None if model_conf is None else max(0.0, min(1.0, float(model_conf)))
    except Exception:
        mc = None

    hard = [f for f in flags if f in _HARD_FLAGS]
    if hard:
        trust = 0.15
        if FLAG_NO_QUESTION in hard:
            trust = 0.05
        if FLAG_IMG_OCR_FAIL in hard or FLAG_IMG_MISSING in hard:
            trust = 0.10
    elif fit["ok"] is False:
        trust = 0.25
    else:
        # 外部一致：自报置信度可被采信，但封顶（不许出现"系统确定"）
        base = _TRUST_OK if mc is None else min(_TRUST_SELF_REPORT_CAP, mc)
        trust = base
        if FLAG_MULTI_SINGLE in flags:
            trust = min(trust, 0.6)
        elif FLAG_SHORT_STEM in flags:
            trust = min(trust, 0.8)     # 软信号：略降，不足以判定不可信
        if mc is not None and mc < 0.4:
            trust = min(trust, 0.3)
    return {"trust": round(trust, 2), "flags": flags,
            "flag_labels": [flag_label(f) for f in flags],
            "missing": [flag_label(f) for f in hard],
            "notes": notes,
            "model_conf": mc, "complete": not hard}


def risk_of(ass: dict) -> str:
    """可靠度 → 风险档：high / mid / low（核对单与 GUI 排序用）。"""
    t = float((ass or {}).get("trust") or 0)
    if t < 0.45:
        return "high"
    if t < 0.75:
        return "mid"
    return "low"


def risk_label(risk: str) -> str:
    return {"high": "高风险·需人工确认", "mid": "中等·建议核对", "low": "较可靠"}.get(risk, risk)


# ============================ 4. 复答校验（跨轮次一致性） ============================
_RECHECK_INSTRUCTION = (
    "你是答案复核员。下面是【题目原文】和另一个模型给出的【拟定答案】。\n"
    "只做两件事，不要重新长篇推理：\n"
    "1) 判断题目原文是否**信息完整**（能不能仅凭题面确定答案）；\n"
    "2) 给出你复核后的答案（若与拟定答案相同就照抄）。\n"
    '只返回 JSON：{"complete": true/false, "answer": "你的答案", '
    '"keep": true/false, "reason": "不超过30字的理由"}\n'
    "complete=false 仅用于：题面缺关键信息（选项缺失、配图内容未给出、填空空数不明等）；"
    "题目只是『难』必须写 complete=true。"
)


def _parse_json_loose(text: str) -> dict:
    import json
    t = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", str(text or "").strip())
    try:
        d = json.loads(t)
        return d if isinstance(d, dict) else {}
    except Exception:
        m = re.search(r"\{.*\}", t, re.S)
        if m:
            try:
                d = json.loads(m.group(0))
                return d if isinstance(d, dict) else {}
            except Exception:
                return {}
    return {}


def recheck_question(q, value: Any, ask: Callable[[str], Any],
                     model_conf: Optional[float] = None) -> dict:
    """向模型复述题目 + 拟定答案，取回 {keep, complete, answer, reason}。

    `ask(prompt)` 由调用方注入（返回字符串或带 .raw/.data 的结果对象），
    失败一律记 FLAG_RECHECK_FAILED 而不抛异常——校验本身绝不能弄挂作答流程。
    """
    out = {"ok": False, "keep": None, "complete": None, "answer": None,
           "reason": "", "flags": [], "error": ""}
    prompt = ("【题目原文】\n%s\n\n【拟定答案】%s\n\n%s" % (
        str(getattr(q, "content", "") or "")[:2000],
        _qs(value) or "(空)", _RECHECK_INSTRUCTION))
    try:
        res = ask(prompt)
    except Exception as e:
        out["flags"].append(FLAG_RECHECK_FAILED)
        out["error"] = "%s: %s" % (type(e).__name__, str(e)[:80])
        return out
    raw = getattr(res, "raw", None)
    if raw is None:
        raw = res if isinstance(res, str) else str(res)
    if not getattr(res, "ok", True) and raw is None:
        out["flags"].append(FLAG_RECHECK_FAILED)
        out["error"] = str(getattr(res, "error", "") or "复答请求失败")[:120]
        return out
    data = _parse_json_loose(raw)
    if not data:
        out["flags"].append(FLAG_RECHECK_FAILED)
        out["error"] = "复答返回无法解析"
        return out
    out["ok"] = True
    keep = data.get("keep")
    if isinstance(keep, str):
        keep = keep.strip().lower() in ("true", "1", "yes", "y", "是", "保持")
    out["keep"] = bool(keep) if keep is not None else None
    comp = data.get("complete")
    if isinstance(comp, str):
        comp = comp.strip().lower() in ("true", "1", "yes", "y", "是", "完整")
    out["complete"] = bool(comp) if comp is not None else None
    out["answer"] = data.get("answer")
    out["reason"] = str(data.get("reason") or "")[:120]
    if out["complete"] is False:
        out["flags"].append(FLAG_RECHECK_NEED_INFO)
    if out["keep"] is False:
        out["flags"].append(FLAG_RECHECK_CHANGED)
    return out


def apply_recheck(ass: dict, recheck: dict, q=None, value: Any = None) -> dict:
    """把复答结果合并进可靠度：改口/称缺信息 → 降 trust 并加标记。"""
    if not recheck or not recheck.get("ok"):
        if recheck is not None and recheck.get("flags"):
            ass["flags"] = list(dict.fromkeys(list(ass.get("flags") or []) + recheck["flags"]))
            ass["flag_labels"] = [flag_label(f) for f in ass["flags"]]
            ass["trust"] = min(float(ass.get("trust") or 0), 0.5)
        return ass
    flags = list(ass.get("flags") or [])
    flags += list(recheck.get("flags") or [])
    ass["flags"] = list(dict.fromkeys(flags))
    ass["flag_labels"] = [flag_label(f) for f in ass["flags"]]
    t = float(ass.get("trust") or 0)
    if FLAG_RECHECK_NEED_INFO in flags:
        t = min(t, 0.25)
    elif FLAG_RECHECK_CHANGED in flags:
        t = min(t, 0.4)
    ass["trust"] = round(t, 2)
    ass["recheck"] = {"keep": recheck.get("keep"), "complete": recheck.get("complete"),
                      "answer": recheck.get("answer"), "reason": recheck.get("reason")}
    return ass


def needs_recheck(q, ass: dict, value: Any, min_conf: float = 0.35) -> bool:
    """哪些答案值得花一次额外调用复核：题面有疑点、或自报置信度偏低。"""
    if float((ass or {}).get("trust") or 0) >= 0.8:
        return False                      # 已经很干净，不再打扰
    flags = set((ass or {}).get("flags") or [])
    if flags & {FLAG_NO_QUESTION, FLAG_IMG_OCR_FAIL, FLAG_IMG_MISSING,
                FLAG_CHOICE_NO_OPTION, FLAG_JUDGE_NO_OPTION,
                FLAG_ANSWER_NOT_IN_OPTIONS, FLAG_ANSWER_UNCLEAR}:
        return True
    mc = (ass or {}).get("model_conf")
    return mc is not None and float(mc) < min(min_conf * 2, 0.6)


# ============================ 5. 真实错误率审计（校准） ============================
def audit_answers(rows: list) -> dict:
    """用「最终答案 vs AI 答案」的差异算真实错误率，并按来源/置信度分桶。

    `rows` 每项：{ai_value, final_value, confidence, source, trust?, flags?}
    人工/核对阶段改过的答案即为"AI 错了"的标签——这是唯一能验证置信度准不准的东西。
    """
    n = len(rows or [])
    buckets = {"<0.4": [0, 0], "0.4-0.6": [0, 0], "0.6-0.8": [0, 0],
               "0.8-0.95": [0, 0], ">=0.95": [0, 0]}
    by_source: dict = {}
    graded = 0
    wrong = 0
    for r in rows or []:
        src = str(r.get("source") or "llm")
        st = by_source.setdefault(src, {"n": 0, "wrong": 0})
        st["n"] += 1
        label = r.get("label")            # True=AI 错了 / False=对 / None=未核对
        if label is None:
            continue
        graded += 1
        st["wrong"] += 1 if label else 0
        if label:
            wrong += 1
        try:
            c = float(r.get("confidence") or 0)
        except Exception:
            c = 0.0
        key = ("<0.4" if c < 0.4 else "0.4-0.6" if c < 0.6 else
               "0.6-0.8" if c < 0.8 else "0.8-0.95" if c < 0.95 else ">=0.95")
        buckets[key][0] += 1
        buckets[key][1] += 1 if label else 0
    table = []
    for k, (tot, wr) in buckets.items():
        table.append({"bucket": k, "n": tot, "wrong": wr,
                      "err_rate": (round(wr / tot, 3) if tot else None)})
    return {"total": n, "graded": graded, "wrong": wrong,
            "err_rate": (round(wrong / graded, 3) if graded else None),
            "buckets": table, "by_source": by_source}


def answer_label(ai_value: Any, final_value: Any, source: str = "") -> Optional[bool]:
    """AI 答案是否被人工改错：True=错 / False=一致 / None=无法判定。"""
    if str(source or "") in ("missing", "omitted"):
        return None if not final_value else None
    if ai_value is None or (isinstance(ai_value, str) and not ai_value.strip()) \
            or (isinstance(ai_value, (list, tuple)) and not ai_value):
        return None
    if final_value is None or (isinstance(final_value, str) and not final_value.strip()):
        return None
    a, b = _norm(ai_value), _norm(final_value)
    if not a or not b:
        return None
    if a == b:
        return False
    # 多选题顺序不同不算错
    la, lb = sorted(_letters_of(ai_value)), sorted(_letters_of(final_value))
    if la and lb and la == lb:
        return False
    return True


def audit_db(db, task_id: str = "") -> dict:
    """从库里取答案做审计。`raw` 里存了 AI 原始答案（插件作答时写入）。"""
    return audit_answers(_rows_from_db(db, task_id))


def _rows_from_db(db, task_id: str = "") -> list:
    """从库取审计行：{ai_value, final_value, confidence, source, label, trust, flags}。

    可靠度记录优先读新字段 `reliability`；老记录塞在 `raw` 里的形态也认。
    """
    import json
    rows = []
    try:
        tasks = [task_id] if task_id else [str(d.get("task_id", ""))
                                           for d in (db.list_tasks() or [])]
    except Exception:
        tasks = [task_id] if task_id else []
    for tid in tasks:
        if not tid:
            continue
        try:
            answers = db.list_answers(tid)
        except Exception:
            continue
        for d in answers or []:
            payload = d.get("reliability")
            if isinstance(payload, str):
                try:
                    payload = json.loads(payload)
                except Exception:
                    payload = None
            if not isinstance(payload, dict) or not payload:
                raw = d.get("raw")
                if isinstance(raw, str):
                    try:
                        raw = json.loads(raw)
                    except Exception:
                        raw = None
                payload = raw if isinstance(raw, dict) and "reliability" in raw else {}
            rel = payload.get("reliability") if isinstance(payload.get("reliability"), dict) \
                else (payload if payload.get("trust") is not None else {})
            ai_v = payload.get("ai_value")
            if ai_v is None and d.get("raw") is not None:
                ai_v = d.get("raw")   # 老记录：raw 就是净化前的原始答案文本
            rows.append({
                "task_id": tid, "qid": d.get("qid"),
                "ai_value": ai_v, "final_value": d.get("value"),
                "confidence": d.get("confidence"), "source": d.get("source"),
                "label": answer_label(ai_v, d.get("value"), d.get("source", "")),
                "trust": rel.get("trust"), "flags": rel.get("flags") or [],
                "recheck": payload.get("recheck"),
            })
    return rows


def build_calibration_report(db, task_id: str = "") -> tuple:
    """生成人工可读的校准报告文本 + 结构化审计结果 → (text, report)。"""
    rows = _rows_from_db(db, task_id)
    rep = audit_answers(rows)
    lines = ["答案校准报告" + ("（任务 %s）" % task_id if task_id else "（全部任务）"),
             "口径：AI 答案 vs 你在核对阶段改过的最终答案，差异即判『AI 错』；"
             "再把模型自报置信度分桶，看它的自称和实测是否一致。",
             "注意：两者相同的题无法区分『你核对后认可』与『你没看这题』，"
             "所以这份错误率是**下限**（真实错误率只可能更高）。", ""]
    if not rows:
        lines.append("库里还没有答案记录（先「自动作答」再看）。")
        return "\n".join(lines), rep
    lines.append("答案总数 %d；可判定（人工核对过）%d；判为 AI 错 %d；真实错误率 %s" % (
        rep["total"], rep["graded"], rep["wrong"],
        ("%.1f%%" % (rep["err_rate"] * 100)) if rep["err_rate"] is not None
        else "（还没有核对过的答案，暂无法计算）"))
    lines.append("")
    lines.append("① 自报置信度分桶 → 实测错误率（置信度准不准，就看这里是否单调）")
    for b in rep["buckets"]:
        if not b["n"]:
            continue
        lines.append("   自报 %-8s 共 %3d 题，判错 %3d，实测错误率 %s" % (
            b["bucket"], b["n"], b["wrong"],
            ("%.1f%%" % (b["err_rate"] * 100)) if b["err_rate"] is not None else "未核对"))
    lines.append("")
    lines.append("② 按来源（humanized = 按你设定的概率随机改过的题，必然要和 AI 答案不同）")
    for src, st in sorted(rep["by_source"].items()):
        lines.append("   %-12s 共 %4d 题，判错 %d" % (src, st["n"], st["wrong"]))
    flagged = [r for r in rows if r.get("flags")]
    if flagged:
        lines.append("")
        lines.append("③ 带风险标记的答案 %d 题（题面缺失/答案不匹配/复答改口等）" % len(flagged))
        cnt: dict = {}
        for r in flagged:
            for f in (r["flags"] or []):
                cnt[f] = cnt.get(f, 0) + 1
        for f, n in sorted(cnt.items(), key=lambda x: -x[1]):
            lines.append("   %-28s %d 题" % (flag_label(f), n))
        lines.append("")
        lines.append("   明细（最多 20 条）：")
        for r in flagged[:20]:
            re_ = r.get("recheck") or {}
            extra = ""
            if re_:
                extra = "｜复答:%s" % ("维持" if re_.get("keep") else "改口")
            lines.append("     题 %s（来源 %s%s）：%s" % (
                r.get("qid"), r.get("source") or "-",
                "，可信度 %.2f" % float(r.get("trust") or 0) if r.get("trust") is not None else "",
                "；".join(flag_label(f) for f in (r["flags"] or [])) + extra))
    trust_rows = [r for r in rows if r.get("trust") is not None and r.get("label") is not None]
    if trust_rows:
        bad = [r for r in trust_rows if r["label"] and float(r["trust"] or 0) >= 0.7]
        miss = [r for r in trust_rows if not r["label"] and float(r["trust"] or 0) < 0.45]
        lines.append("")
        lines.append("④ 新体系（可验证信号）自检：可信度 ≥0.7 却判错的 %d 题；"
                     "可信度 <0.45 且没错的 %d 题（前者说明信号还不够，后者说明标记偏保守）"
                     % (len(bad), len(miss)))
    return "\n".join(lines), rep
