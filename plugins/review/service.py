"""核对单：把 任务 / 题目（含原图与 OCR 识别）/ 答案 整理成自包含 HTML，供人工核对。

- 图片以 base64 内嵌，单文件可离线查看、可打印；
- 每题分区呈现：原图（逐图配识别文本）→ 题干（页面原文）→ 图片 OCR 识别（合并）→ 答案；
- 审查对话框(AnswerReviewDialog) 与「导出核对单」共用 iter_review_rows()，两边口径一致。
"""
from __future__ import annotations
import base64
import html as _html
import os
import re
import time
from pathlib import Path

from kernel.paths import BASE_DIR, REVIEW_DIR, guard_data_path
from kernel.models import Answer

_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
         ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp"}

# 可靠度模块导入：模块级一次（函数内 import 只在该函数作用域生效，
# 其它函数再用 flag_label 就会 NameError —— 这个坑真踩过）
try:
    from plugins.reliability.service import (
        assess as _assess, flag_label as _flag_label,
        risk_of as _risk_of, risk_label as _risk_label)
except Exception:      # 极少数环境缺模块时降级，不让核对界面整体挂掉
    def _assess(q, value, conf=None):
        return {"trust": None, "flags": [], "flag_labels": [], "missing": [],
                "notes": [], "model_conf": None, "complete": True}

    def _flag_label(f):
        return str(f)

    def _risk_of(ass):
        return "low"

    def _risk_label(r):
        return str(r)

_SOURCE_LABEL = {
    "llm": "AI 作答", "llm_retry": "AI 二轮补答", "humanized": "拟人化随机·待人工确认",
    "omitted": "按策略留空", "manual": "人工", "missing": "未作答",
}


def _abs(p: str) -> Path:
    path = Path(p)
    return path if path.is_absolute() else (BASE_DIR / path)


def source_label(source: str) -> str:
    return _SOURCE_LABEL.get(source, source or "—")


def answer_text(v) -> str:
    """答案值 → 核对用文本（多空逐行）。"""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "对" if v else "错"
    if isinstance(v, (list, tuple)):
        return "\n".join(answer_text(x) for x in v)
    return str(v)


def _raw_of(q) -> dict:
    """题目的 raw 字段 → dict（老库里可能是 JSON 字符串；拿不到就 {}）。"""
    raw = getattr(q, "raw", None)
    if isinstance(raw, dict):
        return raw
    from kernel.jsonutil import load_json_dict
    return load_json_dict(raw)


def _opts_of(q) -> list:
    """题目的 options 字段 → list of dict（同样兜住字符串形态）。"""
    opts = getattr(q, "options", None)
    if isinstance(opts, list):
        return [o for o in opts if isinstance(o, dict)]
    from kernel.jsonutil import load_json_list
    return [o for o in load_json_list(opts) if isinstance(o, dict)]


def question_stem(q) -> str:
    """题干页面原文（不含 OCR 合并文本）。

    空白折叠成单行：页面 innerText 带 HTML 缩进制表符，直接进表格会把
    「题干摘要」列撑成一条空白的宽条（用户反馈"条目的宽度不太一样"）。
    """
    stem = _raw_of(q).get("stem") or ""
    if not stem:
        content = getattr(q, "content", "") or ""
        stem = content.split("[图片题]")[0].strip()
    from kernel.textnorm import clean_inline
    return clean_inline(stem)


def question_options_text(q) -> str:
    """选项逐行文本（"A. 文本"）；无选项返回空串。

    题干与选项在 q.content 里本就拼在一起，这里按 options 单独渲染，核对时选项更易读。
    """
    from kernel.textnorm import clean_inline
    options = _opts_of(q)
    lines = []
    for i, o in enumerate(options):
        o = o or {}
        text = clean_inline(o.get("text"))
        if not text:
            continue
        lab = str(o.get("label") or "").strip() or chr(ord("A") + i)
        lines.append(lab + ". " + text)
    return "\n".join(lines)


def question_full(q) -> str:
    """核对显示用完整题目：题干原文 + 选项。

    选项是核对时的关键对照信息（以前只显示题干、选项看不到），一律显式列出；
    题干 raw.stem 里只有页面原文（选项由抓题时另拼进 content），不会重复。
    """
    stem = question_stem(q)
    opts = question_options_text(q)
    if not opts:
        return stem
    return (stem + "\n" + opts).strip()


def _rel_payload(a) -> dict:
    """取该答案里存的可靠度记录（新字段 `reliability`；兼容旧记录里塞在 raw 的形态）。"""
    rel = getattr(a, "reliability", None)
    if isinstance(rel, dict) and rel:
        return rel
    raw = getattr(a, "raw", None)
    if isinstance(raw, str):
        try:
            import json
            raw = json.loads(raw)
        except Exception:
            raw = None
    if isinstance(raw, dict) and isinstance(raw.get("reliability"), dict):
        return dict(raw["reliability"], ai_value=raw.get("ai_value"),
                    recheck=raw.get("recheck"))
    return {}


def reliability_of(q, a) -> dict:
    """取该答案的可靠度记录。

    - 答案与作答时一致 → 用落库的可靠度（含复答校验结果）；
    - 人工改过答案 → 按当前答案重算（改了答案，旧结论就不作数了），
      但把落库记录里的 flags 合并进来（复答校验/作答当时发现的疑点仍然重要）。
    """
    payload = _rel_payload(a)
    stored = payload.get("reliability") if isinstance(payload.get("reliability"), dict) \
        else (payload if payload.get("trust") is not None else None)
    ai_value = payload.get("ai_value")
    cur = getattr(a, "value", None)
    if stored is not None and _same_answer(ai_value, cur):
        rel = dict(stored)
        rel["source_of"] = "stored"
        return rel
    try:
        rel = _assess(q, cur, getattr(a, "confidence", None))
        rel["source_of"] = "computed"
        if stored:
            flags = list(dict.fromkeys(list(rel.get("flags") or [])
                                       + list(stored.get("flags") or [])))
            rel["flags"] = flags
            rel["flag_labels"] = [_flag_label(f) for f in flags]
            if float(stored.get("trust") or 1) < float(rel.get("trust") or 1):
                rel["trust"] = stored.get("trust")
            rel["edited"] = True
        return rel
    except Exception as e:
        # 算不出可靠度也要保住外部信号（flags 丢了就等于"没有疑点"，会误导核对）
        stored_flags = list((stored or {}).get("flags") or [])
        return {"trust": (stored or {}).get("trust"), "flags": stored_flags,
                "flag_labels": list((stored or {}).get("flag_labels") or []),
                "error": "%s: %s" % (type(e).__name__, str(e)[:80]),
                "source_of": "error"}


def _is_blank_value(v) -> bool:
    """答案是否算"空"：None / 空串 / 空列表 / 占位字符串（'null'、'none'）。

    历史库里 value 存过字符串 'null'，不识别就会把"未作答"误报成"答案不匹配"。
    """
    if v is None or v == [] or v == "":
        return True
    if isinstance(v, str) and v.strip().lower() in ("null", "none", "nil", "undefined"):
        return True
    return False


def _same_answer(a, b) -> bool:
    def _f(v):
        if isinstance(v, (list, tuple)):
            return tuple(sorted(str(x).strip().upper() for x in v))
        return str(v if v is not None else "").strip().upper()
    return _f(a) == _f(b)


def risk_badge(q, a) -> str:
    """风险标签文本（核对单/GUI 通用）：如「⚠ 高风险 · 图片题：图片未识别出文字」。"""
    rel = reliability_of(q, a)
    t = rel.get("trust")
    if t is None:
        return ""
    risk = _risk_of(rel)
    if risk == "low" and not rel.get("flags"):
        return ""
    parts = [_risk_label(risk)]
    fl = [_flag_label(f) for f in (rel.get("flags") or [])]
    if fl:
        parts.append("；".join(fl[:3]))
    return "风险：" + " · ".join(parts)


def risk_badge_for_row(q, a) -> str:
    """核对行/核对单的风险徽标：未作答的题先报"未作答"。

    避免出现"一条答案都没答上"却显示成「答案字母不在本题选项里」这种误导性文案。
    """
    v = getattr(a, "value", None)
    if _is_blank_value(v):
        rel = reliability_of(q, a)
        skip = {"answer_unclear", "answer_not_in_options", "option_missing_in_text"}
        flags = [_flag_label(f) for f in (rel.get("flags") or []) if f not in skip]
        src = str(getattr(a, "source", "") or "")
        why = "未作答" if src in ("missing", "omitted", "") else "答案为空"
        tail = ("；" + "；".join(flags[:2])) if flags else ""
        src_txt = source_label(src) if src and src not in ("missing", "omitted") else (
            "请先「自动作答」或在此补填")
        return "风险 %s · %s%s" % (why, src_txt, tail)
    return risk_badge(q, a)


def question_images(q) -> list:
    return [p for p in (_raw_of(q).get("img_files") or []) if isinstance(p, (str, os.PathLike))]


def question_ocr(q) -> str:
    return str(_raw_of(q).get("ocr_text") or "").strip()


def image_ocr_map(q) -> dict:
    m = _raw_of(q).get("img_ocr")
    return {str(k): str(v) for k, v in m.items()} if isinstance(m, dict) else {}


def iter_review_rows(questions, answers) -> list:
    """统一核对行：覆盖全部题目（缺答案→空答案，可补填）+ 游离答案。"""
    amap = {}
    for i, a in enumerate(answers or []):
        if hasattr(a, "qid"):
            a_obj = a
        elif isinstance(a, dict):
            a_obj = Answer(qid=str(a.get("qid", i)), value=a.get("value"),
                           confidence=float(a.get("confidence", 0) or 0),
                           source=a.get("source", "llm"),
                           rationale=a.get("rationale", ""),
                           reliability=a.get("reliability") or {})
        else:
            continue      # 形态不明的行（如裸字符串）直接跳过，不让核对界面挂掉
        amap[str(getattr(a_obj, "qid", i))] = a_obj
    rows = []
    used = set()
    for i, q in enumerate(questions or []):
        qid = str(getattr(q, "qid", i))
        a = amap.get(qid)
        used.add(qid)
        if a is None:
            a = Answer(qid=qid, value="", confidence=0.0, source="missing", rationale="")
        rows.append({"idx": i, "qid": qid, "question": q, "answer": a})
    for qid, a in amap.items():
        if qid not in used:
            rows.append({"idx": len(rows), "qid": qid, "question": None, "answer": a})
    return rows


def image_data_uri(path) -> str:
    """图片 → data URI（内嵌核对单；P2-6：最长边 1200px / JPEG q80 压缩）；
    无效返回空串。"""
    try:
        p = _abs(str(path))
        if not p.exists():
            return ""
        mime = _MIME.get(p.suffix.lower())
        if not mime:
            return ""
        try:
            import io
            from PIL import Image
            im = Image.open(p)
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            w, h = im.size
            if max(w, h) > 1200:   # 最长边 1200px
                scale = 1200.0 / max(w, h)
                im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))),
                               Image.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=80)
            return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception:
            pass   # 无 PIL / 特殊格式 → 原样内嵌
        return "data:%s;base64,%s" % (
            mime, base64.b64encode(p.read_bytes()).decode("ascii"))
    except Exception:
        return ""


def _unique_path(dirpath, base: str, ext: str):
    """P2-6：文件名毫秒+序号唯一化（同秒两次导出不覆盖）。"""
    ts = time.strftime("%Y%m%d_%H%M%S")
    ms = int(time.time() * 1000) % 1000
    n = 0
    while True:
        name = "%s_%s_%03d%s.%s" % (base, ts, ms, ("_%d" % n) if n else "", ext)
        p = dirpath / name
        if not p.exists():
            return p
        n += 1


_WARN_BYTES = 5 * 1024 * 1024   # P2-6：核对单超 5MB 提示


_CSS = """
body{font-family:"Microsoft YaHei",sans-serif;margin:24px auto;max-width:960px;
     color:#222;background:#fafafa;line-height:1.6}
h1{font-size:20px;margin:0 0 4px}
.meta{color:#666;font-size:13px;margin-bottom:18px}
.q{background:#fff;border:1px solid #ddd;border-radius:8px;padding:16px 18px;margin:16px 0}
.qh{font-size:15px;font-weight:bold;border-bottom:1px solid #eee;padding-bottom:8px;margin-bottom:12px}
.tag{display:inline-block;font-size:12px;padding:1px 8px;border-radius:10px;margin-left:6px;
     background:#eef3ff;color:#3b62c4;font-weight:normal}
.tag.ocr{background:#fff3e0;color:#c46a1b}
.tag.warn{background:#fdecea;color:#c0392b}
.imgs{margin:10px 0}
.imgs figure{margin:0 0 14px;padding:10px;background:#f6f8fb;border:1px solid #e2e8f0;border-radius:6px}
.imgs img{max-width:100%;max-height:360px;display:block;border:1px solid #ddd;background:#fff}
.imgs figcaption{font-size:12px;color:#888;margin-top:6px}
.imgs .ocr-line{font-size:13px;color:#444;background:#fff8ec;border-left:3px solid #e0a04a;
        padding:6px 10px;margin-top:8px;white-space:pre-wrap}
h4{font-size:13px;color:#555;margin:12px 0 4px}
pre{margin:0;padding:10px 12px;background:#f4f6f8;border-radius:6px;white-space:pre-wrap;
    font-family:inherit;font-size:14px}
pre.answer{background:#eef7ee;border-left:3px solid #4a9c5d}
pre.ocr{background:#fff8ec;border-left:3px solid #e0a04a}
.risk{background:#fff1f0;border-left:4px solid #d4380d;color:#a8071a;padding:6px 10px;
      margin:4px 0 0;font-size:13px;font-weight:bold;border-radius:4px}
.rationale{font-size:12px;color:#999;margin-top:6px}
.hr{height:1px;background:#eee;margin:18px 0}
"""


def build_review_sheet(task, questions, answers) -> str:
    """生成自包含核对单 HTML（图片 base64 内嵌）。"""
    rows = iter_review_rows(questions, answers)
    t = task
    course = getattr(t, "course_name", "") or ""
    title = getattr(t, "title", "") or ""
    n_img = sum(len(question_images(r["question"])) for r in rows if r["question"] is not None)
    n_ocr = sum(1 for r in rows if r["question"] is not None and question_ocr(r["question"]))
    n_missing = sum(1 for r in rows if not answer_text(r["answer"].value).strip())
    n_risk = 0
    for r in rows:
        try:
            n_risk += 1 if risk_badge_for_row(r.get("question"), r["answer"]) else 0
        except Exception:
            pass

    parts = []
    parts.append("<!DOCTYPE html><html><head><meta charset='utf-8'>")
    parts.append("<title>答案核对单 - %s</title><style>%s</style></head><body>" % (
        _html.escape(title), _CSS))
    parts.append("<h1>答案核对单 · %s</h1>" % _html.escape(title))
    parts.append("<div class='meta'>课程：%s ｜ 生成时间：%s ｜ 共 %d 题 ｜ 图片 %d 张（OCR 题 %d） ｜ 未作答/留空 %d ｜ 带风险标记 %d（题面缺失/答案不匹配/随机改错等，逐题见红条）</div>" % (
        _html.escape(course), time.strftime("%Y-%m-%d %H:%M:%S"),
        len(rows), n_img, n_ocr, n_missing, n_risk))

    for r in rows:
        q, a = r["question"], r["answer"]
        atype = (getattr(q, "type_label", "") if q is not None else "") or "—"
        conf = float(getattr(a, "confidence", 0) or 0)
        ans = answer_text(a.value)
        imgs = question_images(q) if q is not None else []
        ocr_all = question_ocr(q) if q is not None else ""
        ocr_map = image_ocr_map(q) if q is not None else {}
        parts.append("<div class='q'>")
        tags = "<span class='tag'>%s</span>" % _html.escape(atype)
        if imgs:
            tags += "<span class='tag ocr'>图片题 %d 张</span>" % len(imgs)
        if not ans.strip():
            tags += "<span class='tag warn'>未作答</span>"
        parts.append("<div class='qh'>第 %d 题 · 置信 %.2f · 来源 %s%s</div>" % (
            r["idx"] + 1, conf, _html.escape(source_label(a.source)), tags))
        badge = risk_badge_for_row(q, a)
        if badge:
            parts.append("<div class='risk'>%s</div>" % _html.escape(badge))
        if imgs:
            parts.append("<div class='imgs'>")
            for k, p in enumerate(imgs):
                uri = image_data_uri(p)
                parts.append("<figure>")
                if uri:
                    parts.append("<img src='%s'>" % uri)
                else:
                    parts.append("<div>（图片缺失：%s）</div>" % _html.escape(str(p)))
                parts.append("<figcaption>原图 %d · %s</figcaption>" % (k + 1, _html.escape(str(p))))
                line = ocr_map.get(str(p), "")
                if line:
                    parts.append("<div class='ocr-line'>该图 OCR 识别：%s</div>" % _html.escape(line))
                else:
                    parts.append("<div class='ocr-line'>该图 OCR 识别：（无 / 未识别）</div>")
                parts.append("</figure>")
            parts.append("</div>")
        stem = question_stem(q) if q is not None else ""
        parts.append("<h4>题干（页面原文）</h4><pre>%s</pre>" % _html.escape(stem or "（无）"))
        opts = question_options_text(q) if q is not None else ""
        if opts:
            parts.append("<h4>选项</h4><pre>%s</pre>" % _html.escape(opts))
        if ocr_all:
            parts.append("<h4>图片 OCR 识别题目文本（合并）</h4><pre class='ocr'>%s</pre>" % _html.escape(ocr_all))
        parts.append("<h4>答案</h4><pre class='answer'>%s</pre>" % _html.escape(ans or "（未作答）"))
        if getattr(a, "rationale", ""):
            parts.append("<div class='rationale'>说明：%s</div>" % _html.escape(a.rationale))
        parts.append("</div>")

    parts.append("<div class='hr'></div><div class='meta'>由 超星作业自动化 生成，供人工核对；以超星页面实际题目为准。</div>")
    parts.append("</body></html>")
    return "".join(parts)


def save_review_sheet_ex(task, questions, answers) -> tuple:
    """P2-6：写盘统一返回 (ok, path, error, warnings)；超阈值提示在 warnings。"""
    try:
        out_dir = Path(guard_data_path(REVIEW_DIR))   # 测试进程自动改到临时目录
        out_dir.mkdir(parents=True, exist_ok=True)
        base = "%s_%s" % (
            re.sub(r"[\\/:*?\"<>|\s]+", "_", getattr(task, "course_name", "") or "task"),
            re.sub(r"[\\/:*?\"<>|\s]+", "_", (getattr(task, "title", "") or "作业"))[:30])
        p = _unique_path(out_dir, base, "html")
        p.write_text(build_review_sheet(task, questions, answers), encoding="utf-8")
        warnings = []
        try:
            size = p.stat().st_size
            if size > _WARN_BYTES:
                warnings.append("核对单 %.1fMB 超过 5MB，打印/分享可能不便（图片已压缩）"
                                % (size / 1024 / 1024))
        except Exception:
            pass
        return (True, str(p), "", warnings)
    except Exception as e:
        return (False, "", str(e), [])


def save_review_sheet(task, questions, answers) -> str:
    """保存核对单到 data/review/，返回文件路径（失败抛异常由 _ex 统一处理）。"""
    ok, path, err, _w = save_review_sheet_ex(task, questions, answers)
    if not ok:
        raise RuntimeError("保存核对单失败: " + str(err))
    return path


# ============================ 回填核对单 ============================
_STATUS_LABEL = {"filled": "已回填", "failed": "回填失败", "skipped": "跳过"}


def build_fill_report_html(task, report: dict) -> str:
    """回填核对单：逐题 = 题目区截图 + 期望答案 vs 页面实际读回 + 回填详情。"""
    items = report.get("items", []) or []
    n_ok = sum(1 for it in items if it.get("status") == "filled")
    n_fail = sum(1 for it in items if it.get("status") == "failed")
    n_skip = sum(1 for it in items if it.get("status") == "skipped")
    title = "回填核对单 - %s - %s" % (
        getattr(task, "course_name", "") or "课程", getattr(task, "title", "") or "作业")

    parts = [
        "<!DOCTYPE html><html><head><meta charset='utf-8'>",
        "<title>%s</title><style>%s</style>" % (_html.escape(title), _CSS), "</head><body>",
        "<h1>%s</h1>" % _html.escape(title),
        "<div class='meta'>回填时间：%s ｜ 共 %d 题 ｜ "
        "<b style='color:#2e7d32'>已回填 %d</b> ｜ "
        "<b style='color:#c62828'>失败 %d</b> ｜ 跳过 %d</div>"
        % (time.strftime("%Y-%m-%d %H:%M:%S"), len(items), n_ok, n_fail, n_skip),
    ]
    save = report.get("save") or {}
    submit = report.get("submit") or {}
    if save:
        parts.append("<div class='meta'>保存草稿：%s</div>" % _html.escape(str(save.get("msg", ""))))
    if submit:
        parts.append("<div class='meta'>提交：%s</div>" % _html.escape(str(submit.get("msg", ""))))
    parts.append("<div class='hr'></div>")

    for it in items:
        st = it.get("status", "")
        parts.append("<div class='q'>")
        parts.append("<h3>第 %s 题（页面题id %s） %s</h3>" % (
            it.get("idx", 0) + 1, _html.escape(str(it.get("dom_qid", "?"))),
            _STATUS_LABEL.get(st, st)))
        shot = image_data_uri(it.get("shot") or "")
        if shot:
            parts.append("<img src=\"%s\" alt='题目截图'>" % shot)
        else:
            parts.append("<div class='meta'>（本题截图缺失，可到浏览器里查看页面）</div>")
        parts.append("<h4>期望答案（AI/人工确认后的）</h4><pre class='answer'>%s</pre>"
                     % _html.escape(str(it.get("expected", "")) or "（空）"))
        parts.append("<h4>页面实际（回填后从页面读回）</h4><pre class='ocr'>%s</pre>"
                     % _html.escape(str(it.get("actual", "")) or "（未读回）"))
        if it.get("msg"):
            parts.append("<div class='rationale'>回填详情：%s</div>" % _html.escape(str(it["msg"])))
        parts.append("</div>")

    parts.append("<div class='hr'></div><div class='meta'>"
                 "由 超星作业自动化 生成：逐题比对「期望答案」与「页面实际」，确认无误后再提交。</div>")
    parts.append("</body></html>")
    return "".join(parts)


def save_fill_report_ex(task, report: dict) -> tuple:
    """P2-6：写盘统一返回 (ok, path, error, warnings)；超阈值提示在 warnings。"""
    try:
        out_dir = Path(guard_data_path(REVIEW_DIR))   # 测试进程自动改到临时目录
        out_dir.mkdir(parents=True, exist_ok=True)
        base = "%s_%s_回填" % (
            re.sub(r"[\\/:*?\"<>|\s]+", "_", getattr(task, "course_name", "") or "task"),
            re.sub(r"[\\/:*?\"<>|\s]+", "_", (getattr(task, "title", "") or "作业"))[:30])
        p = _unique_path(out_dir, base, "html")
        p.write_text(build_fill_report_html(task, report), encoding="utf-8")
        warnings = []
        try:
            size = p.stat().st_size
            if size > _WARN_BYTES:
                warnings.append("回填核对单 %.1fMB 超过 5MB，打印/分享可能不便（截图已压缩）"
                                % (size / 1024 / 1024))
        except Exception:
            pass
        return (True, str(p), "", warnings)
    except Exception as e:
        return (False, "", str(e), [])


def save_fill_report(task, report: dict) -> str:
    """保存回填核对单到 data/review/，返回文件路径。"""
    ok, path, err, _w = save_fill_report_ex(task, report)
    if not ok:
        raise RuntimeError("保存回填核对单失败: " + str(err))
    return path
