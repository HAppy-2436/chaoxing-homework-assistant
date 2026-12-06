# -*- coding: utf-8 -*-
"""抓题解析测试：题干与选项必须【都】进 Question.content（离线，不联网不登录）。

覆盖回归：曾经 _parse_question_block 把 .answerBg 从整块文本里剥掉，
解析出的题目只剩题干、没有选项（q.options 有值但 content 无选项），
把关卡：LLM 提示词除外的下游（核对单/答案清洗/题干摘要）就只看到题干。

A. 真实页面 data/live_dowork.html（超星答题页原样保存，35 道单选）
   —— 用 Controller._parse_question_block 真解析，校验 content 含选项、字母顺序、无重复。
B. 合成页面：多选/判断 + 选项无 .num_option（页面不给字母 → 按 A/B/C 顺序补）
   + 退化的「整块文本已含选项」不重复追加。

运行：python tests/test_question_parse.py
"""
from __future__ import annotations
import pathlib
import re
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from playwright.sync_api import sync_playwright

from kernel.config import AppConfig
from plugins.controller.service import Controller

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + detail) if detail and not cond else ""))


class _Parser(Controller):
    """只借 Controller 的解析方法（不建浏览器/不建库）。"""

    def __init__(self, page):
        self.cfg = AppConfig()
        self.browser = type("B", (), {"page": page})()


def _parse(page, block, idx="0"):
    return Controller._parse_question_block(_Parser(page), block, idx)


# ---------------------------------------------------------------- A: 真实页面
MOCK_HTML = """
<html><body><form id="submitForm">
<div class="questionLi" typename="单选题" id="question201" data="201">
  <h3 class="mark_name">1. 单选示例</h3>
  <div class="stem_answer qtDetail">
    <div class="answerBg" onclick="addChoice(this)" qid="201" qtype="0">
      <span class="choice201 num_option fl" data="X">A</span><div class="answer_p">甲选项</div></div>
    <div class="answerBg" onclick="addChoice(this)" qid="201" qtype="0">
      <span class="choice201 num_option fl" data="Y">B</span><div class="answer_p">乙选项</div></div>
  </div>
  <input type="hidden" id="answertype201" value="0"><input type="hidden" id="answer201" value="">
</div>
<div class="questionLi" typename="多选题" id="question202" data="202">
  <h3 class="mark_name">2. 多选：页面不给字母</h3>
  <div class="stem_answer qtDetail">
    <div class="answerBg" onclick="addMultipleChoice(this)" qid="202" qtype="1"><div class="answer_p">甲</div></div>
    <div class="answerBg" onclick="addMultipleChoice(this)" qid="202" qtype="1"><div class="answer_p">乙</div></div>
    <div class="answerBg" onclick="addMultipleChoice(this)" qid="202" qtype="1"><div class="answer_p">丙</div></div>
  </div>
  <input type="hidden" id="answertype202" value="1"><input type="hidden" id="answer202" value="">
</div>
<div class="questionLi" typename="判断题" id="question203" data="203">
  <h3 class="mark_name">3. 判断：字母与键不一致</h3>
  <div class="stem_answer qtDetail">
    <div class="answerBg" onclick="addChoice(this)" qid="203" qtype="3">
      <span class="choice203 num_option fl" data="false">A</span><div class="answer_p">错误</div></div>
    <div class="answerBg" onclick="addChoice(this)" qid="203" qtype="3">
      <span class="choice203 num_option fl" data="true">B</span><div class="answer_p">正确</div></div>
  </div>
  <input type="hidden" id="answertype203" value="3"><input type="hidden" id="answer203" value="">
</div>
<div class="questionLi" typename="单选题" id="question204" data="204">
  <h3 class="mark_name">4. 文字前缀已含字母</h3>
  <div class="answerBg" onclick="addChoice(this)" qid="204" qtype="0"><div class="answer_p">A. 甲</div></div>
  <div class="answerBg" onclick="addChoice(this)" qid="204" qtype="0"><div class="answer_p">B. 乙</div></div>
  <input type="hidden" id="answertype204" value="0"><input type="hidden" id="answer204" value="">
</div>
<div class="questionLi" typename="单选题" id="question205" data="205">
  <h3 class="mark_name">5. 选项未包在 stem_answer 里（退化页面）</h3>
  <div class="answerBg" onclick="addChoice(this)" qid="205" qtype="0"><div class="answer_p">Radio waves</div></div>
  <div class="answerBg" onclick="addChoice(this)" qid="205" qtype="0"><div class="answer_p">Infrared waves</div></div>
  <input type="hidden" id="answertype205" value="0"><input type="hidden" id="answer205" value="">
</div>
</form></body></html>
"""


def case_real_page(pw):
    print("== A. 真实答题页 data/live_dowork.html ==")
    browser = pw.chromium.launch(headless=True)
    page = browser.new_page()
    page.route("http://**/*", lambda route: route.abort())
    page.route("https://**/*", lambda route: route.abort())
    html = (ROOT / "data" / "live_dowork.html").read_text(encoding="utf-8", errors="replace")
    html = re.sub(r'(src|href)=["\'](?:https?:)?//[^"\']*["\']', r'\1=""', html)
    html = re.sub(r'url\((?:https?:)?//[^)]*\)', 'url()', html)
    local = ROOT / "data" / "_test_live_dowork.html"
    local.write_text(html, encoding="utf-8")
    page.goto(local.as_uri(), wait_until="domcontentloaded")

    p = _Parser(page)
    blocks = page.query_selector_all("div.questionLi")
    check("真实页题目块 = 35", len(blocks) == 35, "实际 %d" % len(blocks))
    qs = [Controller._parse_question_block(p, b, str(i)) for i, b in enumerate(blocks)]
    qs = [q for q in qs if q is not None]
    check("全部解析成功", len(qs) == 35, "实际 %d" % len(qs))

    q0 = qs[0]
    check("q0 有 4 个选项", len(q0.options) == 4, str(q0.options))
    check("q0 选项字母 = 显示字母 A-D",
          [o["label"] for o in q0.options] == ["A", "B", "C", "D"], str(q0.options))
    check("q0 选项键保留页面 data（乱序）",
          [o["key"] for o in q0.options] == ["B", "C", "A", "D"], str(q0.options))
    check("q0 content 含第一个选项文本", "Radio waves" in q0.content or "Microwaves" in q0.content,
          q0.content)
    check("q0 content 含全部 4 个选项文本",
          all(o["text"] in q0.content for o in q0.options), q0.content)
    check("q0 content 逐行形如 'A. 文本'",
          bool(re.search(r"(?m)^A\.\s+\S", q0.content)), q0.content)
    check("q0 raw.stem 仍是纯题干（不含选项）",
          "Microwaves" not in (q0.raw.get("stem") or "")
          and "are used for short-range" in (q0.raw.get("stem") or ""),
          repr(q0.raw.get("stem"))[:120])

    no_opt = [q.qid for q in qs if (q.options and any(o["text"] not in q.content for o in q.options))]
    check("35 题 content 全部含各自选项（无遗漏）", not no_opt, str(no_opt[:5]))

    # 「不重复追加」按整行判定：选项文本可能整串出现在别的选项里
    # （"B. upstream" 是 "C. upstream and downstream" 的子串），字符计数会误报。
    def _line_count(text: str, opt_line: str) -> int:
        return sum(1 for l in text.splitlines() if l.strip() == opt_line)

    dup = []
    for q in qs:
        for o in q.options:
            line = "%s. %s" % (o["label"], o["text"])
            if _line_count(q.content, line) != 1:
                dup.append((q.qid, line, _line_count(q.content, line)))
    check("选项行各出现且仅出现 1 次（不重复追加）", not dup, str(dup[:3]))
    bad_order = [q.qid for q in qs
                 if not q.content.rstrip().endswith(
                     "\n".join("%s. %s" % (o["label"], o["text"]) for o in q.options))]
    check("选项块紧跟在题干之后（题干 + 选项顺序正确）", not bad_order, str(bad_order[:3]))

    # 答案清洗：LLM 只回选项正文时也能靠 content/options 落到字母（回归题干无选项的老问题）
    from plugins.answer_clean.service import clean_value
    from kernel.models import QuestionType, Question
    got = clean_value(QuestionType.SINGLE, "Radio waves", options=q0.options, blanks=0)
    check("仅给选项正文的答案能清洗成字母",
          (got[0] if isinstance(got, tuple) else got) == "C",
          str(got))

    # 提示词：抓题已把选项拼进 content → 不再另列「选项：」段（不重复占篇幅）
    from plugins.llm.service import LLMClient, LLMResult
    from kernel.models import Question
    cap = {}
    _orig_chat = LLMClient._chat
    LLMClient._chat = lambda self, system, user, json_mode=False: (
        cap.update(user=user) or
        LLMResult(ok=True, raw='{"answer": "C", "confidence": 0.9}', data={"answer": "C"}))
    try:
        class _Cfg:
            prompt_style = "student"
            api_key = ""
            base_url = ""
            model = "m"
            temperature = 0.7
            timeout = 30
        cli = LLMClient(_Cfg())
        cli.answer_question("single", q0.content, options=q0.options, course="网络")
        hit = cap["user"].count("Radio waves")
        check("提示词里选项只出现一次（不重复列两次）", hit == 1,
              "出现 %d 次" % hit)
        check("提示词仍含题干与选项", "short-range communications" in cap["user"]
              and "Radio waves" in cap["user"], cap["user"][:200])
        # 旧库/其它来源的题目：content 只有题干 → 仍要补上「选项：」段
        q_old = Question(qid="x", content="谁发明了微积分？", qtype=QuestionType.SINGLE,
                         options=[{"label": "A", "text": "牛顿"}, {"label": "B", "text": "莱布尼茨"}])
        cli.answer_question("single", q_old.content, options=q_old.options, course="数学")
        check("题干不含选项时仍列出选项",
              "选项：" in cap["user"] and "牛顿" in cap["user"], cap["user"])
    finally:
        LLMClient._chat = _orig_chat
    browser.close()


# ---------------------------------------------------------------- B: 合成页
def case_mock_page(pw):
    print("== B. 合成页（多选/判断/无字母选项/前缀去重） ==")
    browser = pw.chromium.launch(headless=True)
    page = browser.new_page()
    page.set_content(MOCK_HTML)
    p = _Parser(page)
    blocks = page.query_selector_all("div.questionLi")
    qs = [Controller._parse_question_block(p, b, str(i)) for i, b in enumerate(blocks)]

    q1, q2, q3 = qs[0], qs[1], qs[2]
    check("单选：content 含 甲选项/乙选项",
          "甲选项" in q1.content and "乙选项" in q1.content, q1.content)
    check("单选：content 不含隐藏域/作答区噪声",
          "answertype" not in q1.content and "hidden" not in q1.content, q1.content)

    check("多选：题型 = MULTI", int(q2.qtype.value) == 1, str(q2.qtype))
    check("多选：无字母时按 A/B/C 补齐",
          [o["label"] for o in q2.options] == ["A", "B", "C"], str(q2.options))
    check("多选：content 含 A. 甲 / C. 丙",
          "A. 甲" in q2.content and "C. 丙" in q2.content, q2.content)

    check("判断：字母取显示字母而非 data 键",
          [o["label"] for o in q3.options] == ["A", "B"]
          and [o["key"] for o in q3.options] == ["false", "true"], str(q3.options))
    check("判断：content 含 错误/正确", "错误" in q3.content and "正确" in q3.content, q3.content)

    q4 = qs[3]
    check("选项正文自带字母前缀时剥离，不出现 'A. A. 甲'",
          "A. 甲" in q4.content and "A. A." not in q4.content, q4.content)
    check("前缀剥离后选项文本干净", [o["text"] for o in q4.options] == ["甲", "乙"], str(q4.options))

    # 退化页面：选项不在 .stem_answer 包裹里 → 整块文本自带选项，追加时必须不重复
    q5 = qs[4]
    check("退化页面（选项未包在 .stem_answer 内）选项不翻倍",
          q5.content.count("Radio waves") == 1 and q5.content.count("Infrared waves") == 1,
          q5.content)

    check("题干无选项时正常追加",
          Controller._with_options("1. 单选示例", q1.options)
          == "1. 单选示例\nA. 甲选项\nB. 乙选项")
    check("无选项的题不加空行", Controller._with_options("1. 简答示例", []) == "1. 简答示例")
    browser.close()


def main():
    with sync_playwright() as pw:
        if (ROOT / "data" / "live_dowork.html").exists():
            case_real_page(pw)
        else:
            print("== 跳过：公开仓库不含真实页面夹具 data/live_dowork.html ==")
        case_mock_page(pw)
    print("\n通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + "；".join(FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
