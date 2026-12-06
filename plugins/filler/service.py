"""答案回填与提交（补全「自动作答 → 回填网页 → 保存/提交」链路）。

超星答题页真实机制（逆自 data/live_dowork.html 页面自带脚本）：
- 每题一个 div.questionLi[data=题id]，隐藏域 #answer{题id} 存最终答案，
  #answertype{题id} 存题型码：0单选 1多选 2/9/10填空 3判断 4~8/18简答
  17编程 21评估 22上传 24复合 26作文。
- 选择/判断：点选项 div.answerBg（onclick=addChoice/addMultipleChoice），
  页面脚本把选中项 .num_option 的 data 键拼进 #answer{题id}。
  注意：显示字母(A/B/C/D)与 data 键可能不一致（选项乱序展示），
  因此按「用户看到的显示字母」匹配选项，再由页面把真实键写入隐藏域。
- 填空：每空一个 UEditor，id=answerEditor{题id}{空号}，空数在 input[name=tiankongsize{题id}]。
- 简答/主观：UEditor id=answer{题id}。
- 保存草稿：saveWork()（AJAX 暂存，不提交，"保存成功！完成后请及时提交作业！"）。
- 提交：a.completeBtn(submitValidate) → 确认弹层 #workpop / #popok → AJAX 提交；
  超过提交次数限制时弹 .verify-mask 图形验证码（需人工过）。

本模块策略【双保险】：能点就点（走页面原生逻辑 + 拟人化停顿），
随后校验 #answer{题id}，页面脚本没生效时兜底直写，保证结果确定。
"""
from __future__ import annotations
import json
import os
import re
import time
from html import unescape as _html_unescape
from typing import Any, Callable, Optional

from kernel.config import DEFAULT_SELECTORS


# ---------- 超星题型码 ----------
_CHOICE_LIKE = {0, 1, 3, 13, 21}      # 点选项作答
_FILL_LIKE = {2, 9, 10}               # 每空一个编辑器
_EDITOR_LIKE = {4, 5, 6, 7, 8, 18, 26}  # 一个富文本编辑器（简答/论述/作文）
_SKIP_LABEL = {17: "编程题（代码编辑器）", 22: "上传题（需传附件）", 24: "复合题（结构化作答）"}

_TRUE_WORDS = ("正确", "对", "√", "✓", "是", "t", "true", "y", "yes")
_FALSE_WORDS = ("错误", "错", "×", "✗", "x", "否", "f", "false", "n", "no")

_TYPE_HINTS = (
    ("多选", 1), ("单选", 0), ("判断", 3), ("填空", 2),
    ("简答", 4), ("论述", 4), ("计算", 4), ("作文", 26),
)


# ---------- 页面内 JS ----------
_JS_GET_ANSWER = """
(qid) => {
  const el = document.getElementById('answer' + qid) || document.querySelector('[name="answer' + qid + '"]');
  return el ? (el.value || '') : null;
}
"""

_JS_SET_ANSWER = """
([qid, val]) => {
  const el = document.getElementById('answer' + qid) || document.querySelector('[name="answer' + qid + '"]');
  if (!el) return 'none';
  el.value = val;
  try {
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.dispatchEvent(new Event('change', {bubbles: true}));
  } catch (e) {}
  return 'ok';
}
"""

_JS_GET_TYPE = """
(qid) => {
  const el = document.getElementById('answertype' + qid) || document.querySelector('[name="answertype' + qid + '"]');
  return el ? (el.value || '') : '';
}
"""

_JS_BLANK_COUNT = """
(qid) => {
  const el = document.querySelector('input[name="tiankongsize' + qid + '"]');
  return el ? parseInt(el.value || '0') : 0;
}
"""

_JS_SET_EDITOR = """
([id, htmlVal, plain]) => {
  const fire = (el) => {
    try {
      el.dispatchEvent(new Event('input', {bubbles: true}));
      el.dispatchEvent(new Event('change', {bubbles: true}));
    } catch (e) {}
  };
  const el = document.getElementById(id) || document.querySelector('[name="' + id + '"]');
  let how = 'none';
  try {
    if (typeof UE !== 'undefined' && UE.getEditor) {
      let ed = null;
      try { ed = UE.getEditor(id); } catch (e) {}
      if (ed) {
        if (ed.isReady === false && typeof ed.addListener === 'function') {
          // 编辑器还没初始化完：登记 ready 回调再写；同时先把元素填上（表单序列化立刻可用）
          ed.addListener('ready', function () {
            try { ed.setContent(htmlVal); } catch (e) {}
            try { ed.sync(); } catch (e) {}
            if (el && plain && (!el.value || el.value.indexOf(plain) === -1)) { el.value = plain; fire(el); }
          });
          how = 'pending';
        } else {
          try { ed.setContent(htmlVal); } catch (e) {}
          try { ed.sync(); } catch (e) {}
          how = 'ue';
        }
      }
    }
  } catch (e) {}
  if (el) {
    // 双保险：元素里必须有纯文本答案（编辑器 sync 失败/内容丢失时提交照样拿得到）
    if (plain && (!el.value || el.value.indexOf(plain) === -1)) { el.value = plain; fire(el); }
    return how === 'none' ? 'dom' : how;
  }
  return how;
}
"""

_JS_GET_VALUE = """
(id) => {
  const el = document.getElementById(id) || document.querySelector('[name="' + id + '"]');
  return el ? (el.value || '') : null;
}
"""

_JS_READ_ACTUAL = """
([qid, mode]) => {
  // 回填后读回页面真实状态，供人工核对（期望 vs 实际）
  const out = {field: null, checked: [], blanks: []};
  const ans = document.getElementById('answer' + qid) || document.querySelector('[name="answer' + qid + '"]');
  if (ans) out.field = (ans.value || '');
  if (mode === 'choice') {
    try {
      // 只在【本题自己的题目块】里找高亮选项。
      // 历史缺陷：这里用 document.querySelectorAll 全局找，任何一题的读回都会
      // 把整页所有勾选都列进去（越靠后的题攒得越多）→ 人工核对被误导。
      const block = (ans && (ans.closest('div.questionLi') || ans.closest('div.singleQuesId'))) || null;
      const root = block || document;
      const sel = '.check_answer, .check_answer_dx, .checked';
      const seen = {};
      Array.from(root.querySelectorAll(sel)).forEach(el => {
        const box = el.closest('div.answerBg') || el;
        const t = (box.textContent || '').replace(/\\s+/g, ' ').trim();
        if (t && !seen[t]) { seen[t] = 1; out.checked.push(t); }
      });
    } catch (e) {}
  } else if (mode === 'blanks') {
    for (let j = 1; j <= 30; j++) {
      const el = document.getElementById('answerEditor' + qid + j);
      if (!el) break;
      out.blanks.push(el.value || '');
    }
  }
  return out;
}
"""

_JS_SAVE_DRAFT = """
() => {
  try {
    if (typeof saveWork !== 'function') return 'no-saveWork';
    // 挂钩 XHR/fetch，抓 saveWork 背后的真实保存结果（假成功防护）
    if (!window.__dshSaveHooked) {
      window.__dshSaveHooked = true;
      window.__dshSaveLog = [];
      const push = (ok, detail) => {
        try { window.__dshSaveLog.push({ok: !!ok, detail: String(detail || '').slice(0, 120)}); } catch (e) {}
      };
      const interesting = (u) => /save|work|answer|dowork|commit/i.test(String(u || ''));
      const XO = XMLHttpRequest.prototype.open, XS = XMLHttpRequest.prototype.send;
      XMLHttpRequest.prototype.open = function (m, u) { this.__dshUrl = u; return XO.apply(this, arguments); };
      XMLHttpRequest.prototype.send = function () {
        this.addEventListener('loadend', function () {
          if (interesting(this.__dshUrl)) push(this.status >= 200 && this.status < 300,
            this.status + ' ' + String(this.__dshUrl).slice(0, 80));
        });
        return XS.apply(this, arguments);
      };
      if (window.fetch) {
        const _fetch = window.fetch;
        window.fetch = function (input, init) {
          const p = _fetch.apply(this, arguments);
          try {
            const u = String((input && input.url) || input || '');
            if (interesting(u)) p.then(r => push(r.ok, r.status + ' ' + u.slice(0, 80)),
                                       e => push(false, 'fetch:' + e));
          } catch (e) {}
          return p;
        };
      }
    }
    window.__dshSaveLog = [];
    saveWork({silentSuccess: true});
    return 'triggered';
  } catch (e) { return 'err:' + e; }
}
"""

_JS_SAVE_RESULT = "() => { try { return JSON.stringify(window.__dshSaveLog || []); } catch (e) { return '[]'; } }"

_JS_VISIBLE = """
(sel) => {
  const el = document.querySelector(sel);
  if (!el) return false;
  const st = window.getComputedStyle(el);
  return st.display !== 'none' && st.visibility !== 'hidden' && el.offsetParent !== null;
}
"""

_JS_TEXT = """
(sel) => {
  const el = document.querySelector(sel);
  return el ? (el.innerText || el.textContent || '').trim() : '';
}
"""


def _norm_text(s: Any) -> str:
    """归一化文本用于宽松匹配：去空白/标点，转小写。"""
    if s is None:
        return ""
    s = str(s).strip().lower()
    return re.sub(r"[\s\.,。、,;;:：!！?？()（）\[\]【】\"'“”‘’\-—_~`]", "", s)


_TAG_RE = re.compile(r"<[^>]*>")


def _plain_text(v: Any) -> str:
    """页面读回值 → 纯文本：剥 HTML 标签 + 解实体。

    真实页面里 UEditor 的 sync() 会把 **HTML** 同步进 `#answer{qid}`/编辑器元素
    （实测 `data/qfill/*/page_before.json` 里存的就是 `<p>…</p>`），
    直接拿它和纯文本期望答案整串比对必然「不一致」。
    """
    if v is None:
        return ""
    s = str(v)
    if "<" in s and ">" in s:
        s = _TAG_RE.sub(" ", s)
    return _html_unescape(s)


def _tight(s: Any) -> str:
    """比对用归一化：纯文本 + 去掉所有空白。"""
    return re.sub(r"\s+", "", _plain_text(s))


def _landed(expected: Any, actual: Any) -> bool:
    """期望内容是否真的落在页面读回值里（HTML 标签/空白差异不算不一致）。"""
    e, a = _tight(expected), _tight(actual)
    return bool(e) and e in a


def _letters(v: Any) -> list:
    """从答案值提取选项字母：'A' / 'A.' / 'A、B' / ['A','B'] / 'AB' → ['A','B']。"""
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        out = []
        for x in v:
            out.extend(_letters(x))
        return out
    s = str(v).strip()
    if not s:
        return []
    # 纯字母串（可带分隔/标点）才当字母处理，避免把选项文本误判成字母
    if re.fullmatch(r"(?:[A-Za-z][\.、,，:：)）]?\s*)+", s):
        return [c.upper() for c in re.findall(r"[A-Za-z]", s)]
    return []


def _tokens(v: Any) -> list:
    """答案值 → 待匹配 token 列表（字母或选项文本）。"""
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        out = []
        for x in v:
            out.extend(_tokens(x))
        return out
    if isinstance(v, bool):
        return [v]
    s = str(v).strip()
    if not s:
        return []
    lts = _letters(s)
    if lts:
        return lts
    # 多空可能用分号/换行分隔
    if re.search(r"[;；\n]", s):
        return [p.strip() for p in re.split(r"[;；\n]", s) if p.strip()]
    return [s]


def _is_true(v: Any) -> Optional[bool]:
    """判断题值 → True/False；无法判定返回 None。（与 answer_clean 共用同一实现）"""
    from plugins.judge.service import parse_judge
    return parse_judge(v)


def _is_judge_qtype(qt: Any) -> bool:
    """题型是否判断题（兼容 QuestionType 枚举 / int / 字符串，DB 还原后不误判）。"""
    if qt is None:
        return False
    try:
        return int(qt) == 3
    except Exception:
        return str(qt).split(".")[-1].strip().upper() in ("JUDGE", "3")


def _repr_val(val: Any) -> str:
    """把答案值格式化成便于人工核对的短文本。"""
    if val is None:
        return "（空）"
    if isinstance(val, bool):
        return "对" if val else "错"
    if isinstance(val, (list, tuple)):
        s = "、".join(str(x) for x in val if str(x).strip())
        return s or "（空）"
    s = str(val).strip()
    return s if s else "（空）"


class Filler:
    """把答案写回超星答题页，并保存草稿/提交。全部在浏览器线程调用。"""

    def __init__(self, browser, humanizer=None, selectors: dict | None = None):
        self.browser = browser
        self.hz = humanizer
        self.sel = {**DEFAULT_SELECTORS, **(selectors or {})}

    # ---------- 基础：帧定位 ----------
    def _frames(self) -> list:
        page = getattr(self.browser, "page", None)
        if page is None:
            return []
        try:
            return list(page.frames)
        except Exception:
            return [page]

    def _work_frame(self):
        """找到真正装着答题表单的 frame（超星常用多层 iframe）。"""
        for fr in self._frames():
            try:
                if fr.query_selector("#submitForm") or fr.query_selector("div.questionLi"):
                    return fr
            except Exception:
                continue
        return None

    def snapshot_existing(self) -> dict:
        """读回页面上已有的作答（P1-4：覆盖警告 + 原答案快照）。

        返回 {"count": N, "values": ["选项:x", "文本:y", ...]}（values 最多 30 条）。
        """
        out = {"count": 0, "values": []}
        try:
            fr = self._work_frame()
        except Exception:
            fr = None
        if fr is None:
            return out
        vals: list = []
        try:
            for el in fr.query_selector_all(
                    "input[type=radio]:checked, input[type=checkbox]:checked"):
                try:
                    v = (el.get_attribute("value") or "").strip()
                except Exception:
                    v = ""
                vals.append("选项:" + (v[:16] if v else "(已勾选)"))
        except Exception:
            pass
        try:
            for el in fr.query_selector_all(
                    "textarea, input[type=text], input:not([type])"):
                try:
                    v = (el.input_value() or "").strip()
                except Exception:
                    v = ""
                if v:
                    vals.append("文本:" + v[:40])
        except Exception:
            pass
        out["values"] = vals[:30]
        out["count"] = len(vals)
        return out

    def question_blocks(self, fr=None) -> list:
        fr = fr or self._work_frame()
        if fr is None:
            return []
        for selr in ("div.questionLi", self.sel["question_block"], "div.singleQuesId"):
            try:
                els = fr.query_selector_all(selr)
            except Exception:
                els = []
            if els:
                return els
        return []

    def _log(self, log, msg):
        if log:
            try:
                log(msg)
            except Exception:
                pass

    def _think(self):
        if self.hz:
            try:
                self.hz.think("action")
            except Exception:
                pass

    # ---------- 题目元信息 ----------
    def _block_meta(self, fr, block) -> dict:
        dom_qid = (block.get_attribute("data") or "").strip()
        if not dom_qid:
            bid = (block.get_attribute("id") or "").strip()
            if bid.startswith("question"):
                dom_qid = bid[len("question"):]
            else:
                dom_qid = bid
        cx_type = -1
        if dom_qid:
            try:
                t = fr.evaluate(_JS_GET_TYPE, dom_qid)
                cx_type = int(t) if str(t).strip().isdigit() else -1
            except Exception:
                cx_type = -1
        if cx_type < 0:
            tn = (block.get_attribute("typename") or "") + " " + (block.inner_text() or "")[:40]
            for kw, code in _TYPE_HINTS:
                if kw in tn:
                    cx_type = code
                    break
        return {"dom_qid": dom_qid, "cx_type": cx_type}

    @staticmethod
    def _qid_sort_key(qid) -> tuple:
        """qid 排序键：含数字段的按数值排（避免 "10" 排在 "2" 前导致整片错位），其余按文本。

        兼容 "10"、"m10"、"q3-1" 等形式（材料题 qid 为 "m"+下标）。
        """
        s = str(qid or "")
        m = re.search(r"(\d+)", s)
        if m:
            return (0, int(m.group(1)), s)
        return (1, 0, s)

    def _find_answer(self, amap: dict, qmap: dict, meta: dict, idx: int):
        """把题目块对应到 (Question, Answer)：优先 dom_qid 精确匹配，退化为顺序匹配。

        顺序匹配只在「答案数量与题目块数量一致」时进行，且按数值序取第 idx 个；
        任何不确定情况一律返回 (None, None) 让该块记 failed，宁可不填也不错填。
        """
        dom = meta.get("dom_qid") or ""
        q = None
        for cand in qmap.values():
            craw = getattr(cand, "raw", None)
            craw = craw if isinstance(craw, dict) else {}
            if dom and str(craw.get("dom_qid", "")) == dom:
                q = cand
                break
        if q is not None:
            return q, amap.get(str(q.qid))
        # 顺序匹配：第 idx 个块 ↔ qid=str(idx)
        a = amap.get(str(idx))
        if a is None:
            total = meta.get("_total", -1)
            ordered = sorted(amap.values(), key=lambda x: self._qid_sort_key(getattr(x, "qid", "")))
            if total > 0 and len(ordered) == total and 0 <= idx < len(ordered):
                a = ordered[idx]
        return None, a

    # ---------- 回填核对（读回 + 截图） ----------
    def _read_back_data(self, fr, dom_qid: str, mode: str) -> dict:
        """读回页面真实状态（结构化），供「一致判定」与展示共用。"""
        if not dom_qid:
            return {}
        try:
            return fr.evaluate(_JS_READ_ACTUAL, [dom_qid, mode]) or {}
        except Exception:
            return {}

    @staticmethod
    def _format_actual(data: dict, mode: str) -> str:
        """把读回数据格式化成「页面实际」人读文本。"""
        data = data or {}
        parts = []
        if mode == "choice":
            checked = data.get("checked") or []
            parts.append("勾选: " + ("；".join(x[:20] for x in checked) if checked else "（无高亮）"))
            if data.get("field"):
                parts.append("答案域=%s" % data["field"])
        elif mode == "blanks":
            bl = data.get("blanks") or []
            if bl:
                parts.append("；".join("空%d=%s" % (i + 1, ((v or "")[:30] or "（空）"))
                                      for i, v in enumerate(bl)))
            else:
                parts.append("（未找到空位元素）")
                if data.get("field"):
                    parts.append("答案域=%s" % str(data["field"])[:60])
        else:
            v = (data.get("field") or "")
            parts.append("文本: " + (v[:150].replace("\n", " / ") if v else "（空）"))
        return " | ".join(parts)

    def _read_back_actual(self, fr, dom_qid: str, mode: str) -> str:
        """读回页面真实状态，格式化成「期望 vs 实际」核对文本（兼容旧调用）。"""
        if not dom_qid:
            return "（无题id，无法读回）"
        return self._format_actual(self._read_back_data(fr, dom_qid, mode), mode)

    def _judge_consistent(self, mode: str, value: Any, written: Any, data: dict):
        """页面实际 vs 我们真正写下去的东西 → True/False；判不了返回 None。

        为什么必须在这里判、不能在前端比字符串：
        - 选项乱序时「期望答案」是**显示字母**（B），页面存的是 **data 键**（Y），
          两者永远不相等；只有回填侧同时知道这层映射；
        - UEditor 把 **HTML** 同步进隐藏域（`<p>牛</p>`），期望是纯文本；
        - 前端拿到的「页面实际」是带 `勾选: / 答案域= / 文本: ` 前缀的描述串。
        返回 None 时前端退回宽松串比对（兼容旧报告）。
        """
        if not isinstance(data, dict) or not data:
            return None
        if mode == "choice":
            want = str(written or "").strip().lower()
            got = str(data.get("field") or "").strip().lower()
            if not want:
                return None
            return set(want) == set(got)      # 多选顺序可能被页面重排 → 按字符集
        if mode == "blanks":
            vals = value if isinstance(value, (list, tuple)) else (
                [value] if value not in (None, "") else [])
            need = [("" if v is None else str(v)) for v in vals]
            need = [v for v in need if v.strip()]
            if not need:
                return None
            got = [str(x or "") for x in (data.get("blanks") or [])]
            return all(any(_landed(v, g) for g in got) for v in need)
        if mode == "editor":
            want = "" if value is None else str(value)
            if not want.strip():
                return None
            return _landed(want, data.get("field") or "")
        return None

    def _shot_block(self, block, path: str) -> str:
        """截题目区域图，失败返回空串（不阻塞回填）。"""
        try:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            block.screenshot(path=path)
            return path
        except Exception:
            return ""

    # ---------- 选项处理 ----------
    def _option_infos(self, block) -> list:
        els = []
        for selr in (".answerBg", "[onclick*='addChoice']", self.sel["question_option"]):
            try:
                els = block.query_selector_all(selr)
            except Exception:
                els = []
            if els:
                break
        out = []
        for el in els:
            try:
                num = el.query_selector(".num_option") or el.query_selector(".num_option_dx")
                label = ((num.inner_text() if num else "") or "").strip()
                key = ((num.get_attribute("data") if num else "") or "").strip()
                text = (el.inner_text() or "").strip()
                if label:   # 去掉 "A." 之类的字母前缀，留下纯选项文本
                    m = re.match(r"^" + re.escape(label) + r"[\s\.、,，:：)）]*", text)
                    if m:
                        text = text[m.end():].strip()
                out.append({"el": el, "label": label, "key": key, "text": text})
            except Exception:
                continue
        return out

    @staticmethod
    def _pick(infos: list, token: Any) -> Optional[dict]:
        """按 显示字母 > data键 > 选项文本 匹配一个选项。"""
        if isinstance(token, bool) or token is None:
            return None
        t = str(token).strip().upper()
        t = re.sub(r"[\.、,，:：)）]", "", t).strip()
        if len(t) == 1 and t.isalpha():
            for o in infos:
                if (o["label"] or "").strip().upper().startswith(t):
                    return o
            for o in infos:
                if (o["key"] or "").strip().upper().startswith(t):
                    return o
        norm = _norm_text(token)
        if not norm:
            return None
        for o in infos:
            if norm == _norm_text(o["text"]):
                return o
        for o in infos:
            ot = _norm_text(o["text"])
            if ot and len(norm) >= 2 and (norm in ot or ot in norm):
                return o
        return None

    @staticmethod
    def _pick_judge(infos: list, want: bool) -> Optional[dict]:
        words = _TRUE_WORDS if want else _FALSE_WORDS
        # 先找最短文本（"对"/"√"这类），再宽松包含
        for o in sorted(infos, key=lambda x: len(x["text"] or "")):
            low = _norm_text(o["text"])
            for w in words:
                if low == _norm_text(w):
                    return o
        for o in infos:
            txt = o["text"] or ""
            for w in words:
                if len(w) > 1 and w in txt:
                    return o
        return None

    # ---------- 逐题回填 ----------
    def fill(self, questions: list, answers: list, log=None,
             on_progress: Callable[[int, int], None] | None = None,
             shot_dir: str | None = None) -> dict:
        """把 answers 回填进答题页。返回报告 dict（含 期望/页面实际/截图 供核对）。"""
        fr = self._work_frame()
        if fr is None:
            return {"ok": False, "msg": "未找到答题页（#submitForm/题目块），请先打开作业页",
                    "filled": 0, "items": []}
        blocks = self.question_blocks(fr)
        if not blocks:
            return {"ok": False, "msg": "页面上没有题目块", "filled": 0, "items": []}

        qmap = {str(getattr(q, "qid", i)): q for i, q in enumerate(questions or [])}
        amap = {}
        for i, a in enumerate(answers or []):
            a_obj = a if hasattr(a, "qid") else _dict_to_answer(a, i)
            amap[str(getattr(a_obj, "qid", i))] = a_obj

        report = {"ok": True, "filled": 0, "failed": [], "skipped": [], "items": []}
        total = len(blocks)
        used_qids = set()
        for idx, b in enumerate(blocks):
            if on_progress:
                try:
                    on_progress(idx + 1, total)
                except Exception:
                    pass
            # 每题独立容错：元信息/匹配阶段出错只影响本题，不中断整卷
            try:
                meta = self._block_meta(fr, b)
                meta["_total"] = total
                q, a = self._find_answer(amap, qmap, meta, idx)
            except Exception as e:
                report["failed"].append({"idx": idx, "dom_qid": "", "qid": str(idx),
                                         "status": "failed", "msg": "定位题目出错: " + str(e)[:80],
                                         "expected": "", "actual": "", "shot": ""})
                self._log(log, "第%d题 [failed] 定位题目出错: %s" % (idx + 1, str(e)[:80]))
                continue
            if a is None:
                if amap:
                    report["failed"].append({"idx": idx, "dom_qid": meta["dom_qid"], "qid": str(idx),
                                             "status": "failed",
                                             "msg": "答案与题目块无法可靠对应（%d答案/%d题），为防错填本题未回填" % (len(amap), total),
                                             "expected": "", "actual": "", "shot": ""})
                    self._log(log, "第%d题 [failed] 答案无法可靠对应，跳过以防错填" % (idx + 1))
                else:
                    report["skipped"].append({"idx": idx, "dom_qid": meta["dom_qid"], "msg": "无对应答案（留空/跳过）"})
                continue
            used_qids.add(str(getattr(a, "qid", idx)))
            val = getattr(a, "value", None)
            cx = meta["cx_type"]
            dom = meta["dom_qid"]
            label = "第%d题" % (idx + 1)
            mode = ""
            written = None
            try:
                if cx in _SKIP_LABEL:
                    status, msg = "skipped", _SKIP_LABEL[cx]
                elif cx in _CHOICE_LIKE or (cx < 0 and self._option_infos(b)):
                    mode = "choice"
                    want_judge = (cx == 3) or (q is not None and _is_judge_qtype(getattr(q, "qtype", None)))
                    status, msg, written = self._fill_choice(fr, b, dom, val, judge=want_judge)
                elif cx in _FILL_LIKE or (cx < 0 and (q is not None and getattr(q, "blanks", 0) > 0)):
                    mode = "blanks"
                    status, msg = self._fill_blanks(fr, dom, val)
                elif cx in _EDITOR_LIKE or cx < 0:
                    mode = "editor"
                    status, msg = self._fill_editor(fr, dom, val)
                else:
                    status, msg = "skipped", "未知题型码 %s" % cx
            except Exception as e:
                status, msg = "failed", "回填出错: " + str(e)
            self._think()
            # 读回页面真实状态 + 题目区截图，供人工核对「期望 vs 实际」
            try:
                data = self._read_back_data(fr, dom, mode) if mode else {}
                if not mode:
                    actual = "（未回填，无从读回）"
                elif not dom:
                    actual = "（无题id，无法读回）"
                else:
                    actual = self._format_actual(data, mode)   # 复用同一次读回，不再重复求值
            except Exception as e:
                data, actual = {}, "读回失败: " + str(e)[:30]
            # 一致判定（Filler 侧机器判定）：报告不再拿「描述串」跟「期望值」比字符串
            try:
                consistent = self._judge_consistent(mode, val, written, data) if mode else None
            except Exception:
                consistent = None
            shot = self._shot_block(b, os.path.join(
                shot_dir, "q%02d_%s.png" % (idx + 1, dom or "x"))) if shot_dir else ""
            item = {"idx": idx, "dom_qid": dom, "cx_type": cx,
                    "qid": getattr(a, "qid", str(idx)), "status": status, "msg": msg,
                    "expected": _repr_val(val), "actual": actual, "shot": shot,
                    "consistent": consistent}
            report["items"].append(item)
            if status == "filled":
                report["filled"] += 1
            elif status == "failed":
                report["failed"].append(item)
            elif status == "skipped":
                report["skipped"].append(item)
            self._log(log, "%s [%s] %s" % (label, status, msg))
        return report

    def _fill_choice(self, fr, block, dom_qid: str, value: Any,
                     judge: bool = False) -> tuple:
        """返回 (status, msg, written)；written = 真正写进 #answer{题id} 的键串。

        written 是「一致判定」的另一半：期望答案是显示字母（B），页面存的是
        data 键（Y），只有这里同时知道两边，前端字符串比对做不到。
        """
        infos = self._option_infos(block)
        if not infos:
            return "failed", "未找到选项", None
        picks = []
        if judge:
            want = _is_true(value)
            tokens = [want] if want is not None else _tokens(value)
        else:
            tokens = _tokens(value)
        if not tokens:
            return "skipped", "答案为空", None
        for tok in tokens:
            o = None
            if isinstance(tok, bool):
                o = self._pick_judge(infos, tok)
                if o is None:   # 判断题也可能用字母/文字选项
                    o = self._pick(infos, "对" if tok else "错")
            else:
                o = self._pick(infos, tok)
                if o is None and judge:
                    want = _is_true(tok)
                    if want is not None:
                        o = self._pick_judge(infos, want)
            if o is not None and o not in picks:
                picks.append(o)
        if not picks:
            return "failed", "无法把答案 %r 匹配到选项" % (value,), None

        # 1) 点击（走页面原生 addChoice/addMultipleChoice 逻辑）
        clicked = 0
        for o in picks:
            try:
                o["el"].click(timeout=4000)
                clicked += 1
            except Exception:
                try:
                    o["el"].evaluate("e => e.click()")
                    clicked += 1
                except Exception:
                    pass
            self._think()
        # 2) 校验/兜底：把真实键写进 #answer{题id}
        expected = "".join((o["key"] or o["label"] or "").strip() for o in picks)
        if len(picks) > 1 and dom_qid:
            try:
                rnd = fr.evaluate("(qid) => { const el = document.getElementById('randomOptions');"
                                  " return el ? (el.value || '') : ''; }", dom_qid)
                if rnd:
                    expected = "".join(sorted(expected))
            except Exception:
                pass
        if dom_qid:
            try:
                cur = fr.evaluate(_JS_GET_ANSWER, dom_qid)
            except Exception:
                cur = None
            if cur is None or set(str(cur)) != set(expected) or str(cur) != expected:
                if str(cur) != expected:
                    fr.evaluate(_JS_SET_ANSWER, [dom_qid, expected])
        verb = "选中" if len(picks) > 1 else "选中"
        desc = "/".join(((o["label"] or "") + " " + (o["text"] or ""))[:12] for o in picks)
        return "filled", "%s %s（点击%d/%d）" % (verb, desc.strip(), clicked, len(picks)), expected

    def _fill_blanks(self, fr, dom_qid: str, value: Any) -> tuple:
        vals = value if isinstance(value, (list, tuple)) else (
            [value] if value not in (None, "") else [])
        vals = [("" if v is None else str(v)) for v in vals]
        if not any(v.strip() for v in vals):
            return "skipped", "答案为空（按留空策略）"
        n = 0
        if dom_qid:
            try:
                n = int(fr.evaluate(_JS_BLANK_COUNT, dom_qid) or 0)
            except Exception:
                n = 0
        n = max(n, len(vals))
        notes = []
        ok_n = 0
        for j in range(1, n + 1):
            if j <= len(vals) and vals[j - 1].strip():
                plain = vals[j - 1].strip()
                html_val = "<p>" + plain.replace("&", "&amp;").replace("<", "&lt;") + "</p>"
                eid = "answerEditor%s%d" % (dom_qid, j)
                try:
                    how = fr.evaluate(_JS_SET_EDITOR, [eid, html_val, plain])
                except Exception as e:
                    how = "err:" + str(e)[:16]
                landed = self._verify_value(fr, eid, plain)
                if landed or how == "pending":
                    ok_n += 1
                notes.append("空%d:%s%s" % (j, how, "已写入" if landed else
                                          ("(待就绪)" if how == "pending" else "未写入")))
        status = "filled" if ok_n > 0 else "failed"
        return status, "填入 %d/%d 空（%s）" % (ok_n, n, ",".join(notes))

    def _verify_value(self, fr, eid: str, plain: str) -> bool:
        """读回校验：元素里确实有要填的内容。"""
        try:
            cur = fr.evaluate(_JS_GET_VALUE, eid)
        except Exception:
            return False
        if cur is None:
            return False
        cur = str(cur)
        return plain in cur or cur.strip() == plain

    def _fill_editor(self, fr, dom_qid: str, value: Any) -> tuple:
        if value in (None, ""):
            return "skipped", "答案为空"
        text = value if isinstance(value, str) else str(value)
        paras = [p for p in re.split(r"\n+", text) if p.strip()] or [text]
        html_val = "".join(
            "<p>" + p.replace("&", "&amp;").replace("<", "&lt;") + "</p>" for p in paras)
        eid = "answer%s" % dom_qid
        try:
            how = fr.evaluate(_JS_SET_EDITOR, [eid, html_val, text])
        except Exception as e:
            return "failed", "写入编辑器出错: " + str(e)[:40]
        if how == "none":
            return "failed", "未找到作答编辑器"
        landed = self._verify_value(fr, eid, text.split("\n")[0][:40])
        if not landed and how != "pending":
            try:   # 再兜底一次：直写答案元素
                fr.evaluate(_JS_SET_ANSWER, [dom_qid, text])
            except Exception:
                pass
            landed = self._verify_value(fr, eid, text.split("\n")[0][:40])
        ok = landed or how == "pending"
        return ("filled" if ok else "failed"), "已写入文本 %d 字（%s%s）" % (
            len(text), how, "" if landed else ("，待编辑器就绪" if how == "pending" else "，写入未生效"))

    # ---------- 保存草稿 / 提交 ----------
    def save_draft(self, log=None, wait: float = 3.0) -> dict:
        """触发 saveWork 并核对真实保存结果（挂钩 XHR/fetch）。

        返回 verified 表示结论是否被平台响应证实；无 AJAX 的页面退化为
        "已触发保存，未能确认"，不再谎报"草稿已保存"。
        """
        fr = self._work_frame()
        if fr is None:
            return {"ok": False, "verified": False, "msg": "未找到答题页"}
        try:
            r = fr.evaluate(_JS_SAVE_DRAFT)
        except Exception as e:
            return {"ok": False, "verified": False, "msg": "保存失败: " + str(e)}
        if r != "triggered":
            return {"ok": False, "verified": False, "msg": "页面未提供 saveWork：" + str(r)}
        events = []
        deadline = time.time() + wait
        while time.time() < deadline:
            time.sleep(0.4)
            try:
                events = json.loads(fr.evaluate(_JS_SAVE_RESULT) or "[]")
            except Exception:
                events = []
            if events:
                break
        if events:
            bad = [e for e in events if not e.get("ok")]
            if not bad:
                self._log(log, "草稿已保存（平台已确认保存请求成功）")
                return {"ok": True, "verified": True,
                        "msg": "草稿已保存（平台确认 %d 个保存请求成功）" % len(events)}
            detail = "；".join(str(e.get("detail", "")) for e in bad[:3])
            self._log(log, "保存请求失败：" + detail)
            return {"ok": False, "verified": True,
                    "msg": "保存请求被平台拒绝（%s）——答案未保存，请勿关闭页面" % detail}
        self._log(log, "已触发保存，但平台未返回结果——请刷新页面核实草稿")
        return {"ok": True, "verified": False,
                "msg": "已触发保存，但未能确认结果——请刷新页面核实草稿是否已存"}

    def _visible(self, fr, selr: str) -> bool:
        try:
            return bool(fr.evaluate(_JS_VISIBLE, selr))
        except Exception:
            return False

    def _submit_succeeded(self, page, fr) -> bool:
        """提交成功信号：跳转提交结果页 / 页面出现成功文案。"""
        try:
            if "/work/prompt" in (page.url or ""):
                return True
        except Exception:
            pass
        try:
            return "提交成功" in (fr.evaluate(_JS_TEXT, "body") or "")
        except Exception:
            return False

    def submit(self, log=None, timeout: int = 30, resume: bool = False) -> dict:
        """点「提交」→ 确认弹层 → 等结果。验证码弹窗会停下要求人工。

        resume=True：人工过完验证码后的续跑入口，不再重复点「提交」，
        只检查验证码是否消失、补点确认弹层、等待提交结果。
        结论三态：submitted=True（平台已确认）/ unconfirmed=True（已点提交未获确认，
        切勿重复提交）/ need_captcha=True（等人工）。
        """
        page = getattr(self.browser, "page", None)
        fr = self._work_frame()
        if page is None or fr is None:
            return {"ok": False, "submitted": False, "msg": "未找到答题页"}

        if not resume:
            btn = None
            for selr in (self.sel["work_submit"], "a.completeBtn", "#submitFocus a", "text=提交"):
                try:
                    for cand in fr.query_selector_all(selr):
                        try:
                            if cand.is_visible():
                                btn = cand
                                break
                        except Exception:
                            continue
                except Exception:
                    btn = None
                if btn:
                    break
            if not btn:
                return {"ok": False, "submitted": False, "msg": "未找到「提交」按钮"}
            self._log(log, "点击「提交」…")
            try:
                btn.click(timeout=5000)
            except Exception:
                try:
                    btn.evaluate("e => e.click()")
                except Exception as e:
                    return {"ok": False, "submitted": False, "msg": "点提交失败: " + str(e)}
            self._think()

        # 确认弹层 or 验证码（续跑时也要复查：验证码可能仍未过）
        pop_text = ""
        deadline = time.time() + 10
        while time.time() < deadline:
            if self._visible(fr, self.sel["work_verify_mask"]):
                return {"ok": False, "submitted": False, "need_captcha": True,
                        "msg": "超星要求图形验证码：请在浏览器里人工完成，然后点「继续提交」"}
            if self._submit_succeeded(page, fr):
                return self._submit_confirmed(log)
            if self._visible(fr, "#workpop"):
                pop_text = fr.evaluate(_JS_TEXT, "#popcontent") or ""
                break
            time.sleep(0.4)

        if pop_text:
            self._log(log, "确认弹层：" + pop_text)
        ok_btn = None
        try:
            ok_btn = fr.query_selector(self.sel["work_pop_ok"])
        except Exception:
            ok_btn = None
        if ok_btn:
            try:
                ok_btn.click(timeout=4000)
            except Exception:
                try:
                    ok_btn.evaluate("e => e.click()")
                except Exception as e:
                    return {"ok": False, "submitted": False, "msg": "点确认失败: " + str(e)}
        self._log(log, "已确认，等待提交结果…")

        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._visible(fr, self.sel["work_verify_mask"]):
                return {"ok": False, "submitted": False, "need_captcha": True,
                        "msg": "提交触发图形验证码：请在浏览器里人工完成，然后点「继续提交」"}
            if self._submit_succeeded(page, fr):
                return self._submit_confirmed(log)
            time.sleep(1)
        # 超时 ≠ 失败：可能已提交只是没看到成功信号，结论必须如实且防重复提交
        return {"ok": False, "submitted": None, "unconfirmed": True,
                "msg": "已点提交，但平台未给出确认（%s）。请人工打开作业页核对是否已交——"
                       "核对前切勿重复点提交，以免超次数" % (pop_text or "无弹层信息")}

    def _submit_confirmed(self, log=None) -> dict:
        self._log(log, "平台已确认提交成功")
        try:
            self.browser.save_session()
        except Exception:
            pass
        return {"ok": True, "submitted": True, "confirmed": True, "msg": "已提交（平台确认）"}


def _dict_to_answer(d: dict, idx: int):
    from kernel.models import Answer
    return Answer(
        qid=str(d.get("qid", idx)),
        value=d.get("value"),
        confidence=float(d.get("confidence", 0) or 0),
        source=d.get("source", "llm"),
        rationale=d.get("rationale", ""),
    )
