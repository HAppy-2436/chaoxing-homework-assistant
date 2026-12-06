# -*- coding: utf-8 -*-
"""离线回填测试（不联网、不登录）：

A. 真实页面：data/live_dowork.html（超星答题页原样保存，35 道单选）
   —— 外部请求全部拦截，验证 Filler 的选择器命中真实 DOM、兜底写答案可靠。
B. 合成页面：覆盖 多选/判断/填空/简答 + 页面原生 addChoice 模拟 + UEditor mock，
   验证点击路径、编辑器路径、保存草稿与提交弹层序列。

运行：python tests/test_filler_offline.py
"""
from __future__ import annotations
import re
import sys
import pathlib
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from playwright.sync_api import sync_playwright

from plugins.filler.service import Filler


class FakeBrowser:
    def __init__(self, page):
        self.page = page

    def save_session(self):
        pass


class FakeHz:
    def think(self, *_a):
        pass


PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + detail) if detail and not cond else ""))


# ---------------------------------------------------------------- A: 真实页面
def case_real_page(pw):
    print("== A. 真实答题页 data/live_dowork.html ==")
    browser = pw.chromium.launch(headless=True)
    page = browser.new_page()
    page.route("http://**/*", lambda route: route.abort())
    page.route("https://**/*", lambda route: route.abort())
    # file:// 下协议相对外链会被 Windows 当网络路径卡死解析器 —— 剥掉外链资源（DOM/内联JS 原样保留）
    html = (ROOT / "data" / "live_dowork.html").read_text(encoding="utf-8", errors="replace")
    html = re.sub(r'(src|href)=["\'](?:https?:)?//[^"\']*["\']', r'\1=""', html)
    html = re.sub(r'url\((?:https?:)?//[^)]*\)', 'url()', html)
    local = ROOT / "data" / "_test_live_dowork.html"
    local.write_text(html, encoding="utf-8")
    page.goto(local.as_uri(), wait_until="domcontentloaded")

    filler = Filler(FakeBrowser(page), FakeHz())
    fr = filler._work_frame()
    check("找到答题 frame（#submitForm/题目块）", fr is not None)
    blocks = filler.question_blocks(fr)
    check("题目块数量 = 35", len(blocks) == 35, "实际 %d" % len(blocks))

    # 为每题构造答案：轮流选中第 (i % 选项数) 个选项的【显示字母】
    answers, expected = [], {}
    for i, b in enumerate(blocks):
        opts = b.query_selector_all(".answerBg")
        if not opts:
            continue
        o = opts[i % len(opts)]
        num = o.query_selector(".num_option")
        label = (num.inner_text() or "").strip()
        key = (num.get_attribute("data") or "").strip()
        answers.append({"qid": str(i), "value": label, "confidence": 0.9})
        dom = (b.get_attribute("data") or "").strip()
        expected[dom] = key
    check("构造答案 35 条", len(answers) == 35, "实际 %d" % len(answers))

    report = filler.fill([], answers, log=lambda m: None)
    check("报告 filled=35", report.get("filled") == 35,
          "filled=%s failed=%s" % (report.get("filled"), report.get("failed")[:2]))

    wrong = []
    for dom, key in expected.items():
        cur = fr.evaluate("(q) => { const el = document.getElementById('answer'+q);"
                          " return el ? el.value : null; }", dom)
        if cur != key:
            wrong.append((dom, key, cur))
    check("#answer{qid} 全部写入正确选项键", not wrong, str(wrong[:3]))
    browser.close()


# ---------------------------------------------------------------- B: 合成页面
MOCK_HTML = """
<html><body>
<form id="submitForm">
<div class="questionLi" typename="单选题" id="question101" data="101">
  <h3 class="mark_name">1. 单选示例</h3>
  <div class="answerBg" onclick="addChoice(this)" qid="101" qtype="0"><span class="choice101 num_option fl" data="X">A</span> <div class="answer_p">第一个选项</div></div>
  <div class="answerBg" onclick="addChoice(this)" qid="101" qtype="0"><span class="choice101 num_option fl" data="Y">B</span> <div class="answer_p">第二个选项</div></div>
  <input type="hidden" id="answertype101" value="0">
  <input type="hidden" id="answer101" value="">
</div>
<div class="questionLi" typename="多选题" id="question102" data="102">
  <h3 class="mark_name">2. 多选示例</h3>
  <div class="answerBg" onclick="addMultipleChoice(this)" qid="102" qtype="1"><span class="choice102 num_option_dx fl" data="P">A</span> <div class="answer_p">甲</div></div>
  <div class="answerBg" onclick="addMultipleChoice(this)" qid="102" qtype="1"><span class="choice102 num_option_dx fl" data="Q">B</span> <div class="answer_p">乙</div></div>
  <div class="answerBg" onclick="addMultipleChoice(this)" qid="102" qtype="1"><span class="choice102 num_option_dx fl" data="R">C</span> <div class="answer_p">丙</div></div>
  <input type="hidden" id="answertype102" value="1">
  <input type="hidden" id="answer102" value="">
</div>
<div class="questionLi" typename="判断题" id="question103" data="103">
  <h3 class="mark_name">3. 判断示例</h3>
  <div class="answerBg" onclick="addChoice(this)" qid="103" qtype="3"><span class="choice103 num_option fl" data="true">A</span> <div class="answer_p">正确</div></div>
  <div class="answerBg" onclick="addChoice(this)" qid="103" qtype="3"><span class="choice103 num_option fl" data="false">B</span> <div class="answer_p">错误</div></div>
  <input type="hidden" id="answertype103" value="3">
  <input type="hidden" id="answer103" value="">
</div>
<div class="questionLi" typename="填空题" id="question104" data="104">
  <h3 class="mark_name">4. 填空示例</h3>
  <input type="hidden" name="tiankongsize104" value="2">
  <textarea id="answerEditor1041"></textarea>
  <textarea id="answerEditor1042"></textarea>
  <input type="hidden" id="answertype104" value="2">
  <input type="hidden" id="answer104" value="">
</div>
<div class="questionLi" typename="简答题" id="question105" data="105">
  <h3 class="mark_name">5. 简答示例</h3>
  <textarea id="answer105"></textarea>
  <input type="hidden" id="answertype105" value="4">
</div>
</form>
<a class="completeBtn" onclick="submitValidate();">提交</a>
<div id="workpop" style="display:none">
  <div id="popcontent"></div>
  <button id="popok">提交</button><button id="popno">取消</button>
</div>
<div class="verify-mask" style="display:none"></div>
<script>
function addChoice(obj){
  var qid = obj.getAttribute('qid');
  document.querySelectorAll('.choice'+qid).forEach(function(n){ n.classList.remove('check_answer'); });
  var num = obj.querySelector('.num_option');
  num.classList.add('check_answer');
  var s = '';
  document.querySelectorAll('.choice'+qid).forEach(function(n){
    if (n.classList.contains('check_answer')) s += n.getAttribute('data');
  });
  document.getElementById('answer'+qid).value = s;
}
function addMultipleChoice(obj){
  var qid = obj.getAttribute('qid');
  var num = obj.querySelector('.num_option_dx');
  if (num.classList.contains('check_answer_dx')) num.classList.remove('check_answer_dx');
  else num.classList.add('check_answer_dx');
  var s = '';
  document.querySelectorAll('.choice'+qid).forEach(function(n){
    if (n.classList.contains('check_answer_dx')) s += n.getAttribute('data');
  });
  document.getElementById('answer'+qid).value = s;
}
window.__ue = {};
window.UE = { getEditor: function(id){
  return {
    setContent: function(h){ window.__ue[id] = h;
      var el = document.getElementById(id);
      if (el) { var d = document.createElement('div'); d.innerHTML = h; el.value = d.textContent; } },
    sync: function(){},
    getContent: function(){ return window.__ue[id] || ''; }
  };
}};
window.__saved = 0;
function saveWork(){ window.__saved++; }
function submitValidate(){
  document.getElementById('workpop').style.display = 'block';
}
document.getElementById('popok').addEventListener('click', function(){
  document.getElementById('workpop').style.display = 'none';
  var b = document.createElement('div'); b.textContent = '提交成功';
  document.body.appendChild(b);
});
</script>
</body></html>
"""


def case_mock_page(pw):
    print("== B. 合成页（多选/判断/填空/简答/草稿/提交） ==")
    browser = pw.chromium.launch(headless=True)
    page = browser.new_page()
    page.set_content(MOCK_HTML)
    filler = Filler(FakeBrowser(page), FakeHz())
    fr = filler._work_frame()
    check("合成页找到 frame", fr is not None)

    answers = [
        {"qid": "0", "value": "B", "confidence": 0.9},            # 单选 → Y
        {"qid": "1", "value": ["A", "C"], "confidence": 0.9},     # 多选 → PR
        {"qid": "2", "value": True, "confidence": 0.9},           # 判断 → true
        {"qid": "3", "value": ["牛顿", "莱布尼茨"], "confidence": 0.9},
        {"qid": "4", "value": "第一行要点\n第二行要点", "confidence": 0.9},
    ]
    report = filler.fill([], answers, log=lambda m: None)
    check("全部 5 题回填成功", report.get("filled") == 5,
          str([(i["idx"], i["status"], i["msg"]) for i in report.get("items", [])]))

    # 回填报告的一致判定：要求「页面真实写入」为准，而不是拿描述串跟期望值比字符串
    from ui.fill_report import FillReportDialog
    _items = report.get("items", [])
    kinds = [(it["idx"], FillReportDialog._classify(it)) for it in _items]
    check("报告判定与真实写入一致（5 题全「一致」）",
          all(k == "ok" for _i, k in kinds), str([(it["idx"], it.get("expected"), it.get("actual"),
                                                  it.get("consistent")) for it in _items]))
    # 读回必须限定在本题块内：第 3 题（判断，index 2）读回时只应有它自己的勾选
    a2 = str(_items[2].get("actual", ""))
    check("读回不串题（第3题不含第1/2题选项文本）",
          ("正确" in a2) and not any(x in a2 for x in ("第一个选项", "甲", "丙")), a2)

    v = lambda q: fr.evaluate("(q)=>document.getElementById('answer'+q).value", q)
    check("单选：点击后 #answer101=Y", v("101") == "Y", repr(v("101")))
    cls = fr.evaluate("()=>document.querySelectorAll('.choice101')[1].className")
    check("单选：页面原生 addChoice 生效（check_answer）", "check_answer" in cls, cls)
    check("多选：#answer102=PR", v("102") == "PR", repr(v("102")))
    check("判断：#answer103=true", v("103") == "true", repr(v("103")))
    ue = fr.evaluate("()=>window.__ue")
    check("填空：两个空都进了编辑器",
          "牛顿" in ue.get("answerEditor1041", "") and "莱布尼茨" in ue.get("answerEditor1042", ""), str(ue))
    check("简答：编辑器收到多段文本", "第一行要点" in ue.get("answer105", "") and "<p>" in ue.get("answer105", ""), str(ue.get("answer105")))

    # 草稿
    r = filler.save_draft()
    saved = fr.evaluate("()=>window.__saved")
    check("保存草稿调用 saveWork()", bool(r.get("ok")) and saved == 1, "%s %s" % (r, saved))

    # 提交序列：点提交 → 确认弹层 → #popok → 成功
    r = filler.submit(log=lambda m: None, timeout=8)
    check("提交序列走通", bool(r.get("submitted")), str(r))

    # 兜底路径：页面无 addChoice（JS 挂了）也要能写入答案
    page.set_content(MOCK_HTML.replace("function addChoice(obj){", "function addChoiceBroken(obj){")
                     .replace("function addMultipleChoice(obj){", "function addMultipleChoiceBroken(obj){"))
    filler2 = Filler(FakeBrowser(page), FakeHz())
    rep2 = filler2.fill([], [{"qid": "0", "value": "A", "confidence": 0.9},
                             {"qid": "1", "value": ["B", "C"], "confidence": 0.9}],
                        log=lambda m: None)
    fr2 = filler2._work_frame()
    v2 = lambda q: fr2.evaluate("(q)=>document.getElementById('answer'+q).value", q)
    check("兜底：页面脚本失效时仍直写 #answer",
          rep2.get("filled") == 2 and v2("101") == "X" and v2("102") == "QR",
          "%s %s %s" % (rep2, v2("101"), v2("102")))
    browser.close()


# -------------------------------------------- C: 编辑器未就绪/失效的兜底
EDGE_HTML = """
<html><body>
<form id="submitForm">
<div class="questionLi" id="question201" data="201">
  <input type="hidden" name="tiankongsize201" value="2">
  <textarea id="answerEditor2011"></textarea>
  <textarea id="answerEditor2012"></textarea>
  <input type="hidden" id="answertype201" value="2">
</div>
<div class="questionLi" id="question202" data="202">
  <textarea id="answer202"></textarea>
  <input type="hidden" id="answertype202" value="4">
</div>
</form>
<script>
window.__ready_cbs = [];
window.UE = { getEditor: function(id){
  if (id === 'answerEditor2011') {
    // 未就绪编辑器：现在 setContent 会炸，等 ready 才能写
    return { isReady: false,
             addListener: function(ev, cb){ if (ev === 'ready') window.__ready_cbs.push(cb); },
             setContent: function(){ throw new Error('not ready'); },
             sync: function(){ throw new Error('not ready'); } };
  }
  // 坏编辑器：setContent/sync 全炸
  return { isReady: true, setContent: function(){ throw new Error('broken'); },
           sync: function(){ throw new Error('broken'); } };
}};
</script>
</body></html>
"""


def case_editor_edge(pw):
    print("== C. 编辑器未就绪/失效时的答案落地 ==")
    browser = pw.chromium.launch(headless=True)
    page = browser.new_page()
    page.set_content(EDGE_HTML)
    filler = Filler(FakeBrowser(page), FakeHz())
    answers = [
        {"qid": "0", "value": ["甲", "乙"], "confidence": 0.9},
        {"qid": "1", "value": "简答内容第一行\n第二行", "confidence": 0.9},
    ]
    shot_dir = pathlib.Path(tempfile.mkdtemp(prefix="shot_test_"))
    report = filler.fill([], answers, log=lambda m: None, shot_dir=str(shot_dir))
    check("两题都回填成功（含校验）", report.get("filled") == 2,
          str([(i["idx"], i["status"], i["msg"]) for i in report.get("items", [])]))
    # 回填核对数据：期望/页面实际/截图
    items = report.get("items", [])
    check("报告含 期望答案 字段", all("expected" in it and it["expected"] for it in items),
          str(items))
    check("报告含 页面实际读回 字段", all("actual" in it for it in items), str(items))
    check("读回值含真实内容", "甲" in items[0]["actual"] and "简答内容" in items[1]["actual"],
          str([(it["actual"]) for it in items]))
    from ui.fill_report import FillReportDialog
    kinds = [(it["idx"], FillReportDialog._classify(it), it.get("consistent")) for it in items]
    check("编辑器兜底路径也判「一致」（不因 HTML/换行差异误报）",
          all(k == "ok" for _i, k, _c in kinds), str(kinds))
    shots = [it.get("shot") for it in items if it.get("shot")]
    check("逐题截图已保存", len(shots) == 2 and all(pathlib.Path(p).exists() for p in shots),
          str(shots))
    fr = filler._work_frame()
    get = lambda i: fr.evaluate("(id)=>{const el=document.getElementById(id); return el?el.value:null;}", i)
    check("未就绪编辑器：元素立即有答案", get("answerEditor2011") == "甲", repr(get("answerEditor2011")))
    check("坏编辑器填空：兜底直写元素", get("answerEditor2012") == "乙", repr(get("answerEditor2012")))
    check("坏编辑器简答：兜底直写元素", "简答内容第一行" in (get("answer202") or ""),
          repr(get("answer202")))
    n = fr.evaluate("()=>{ const cbs = window.__ready_cbs.slice(); cbs.forEach(f=>f()); return cbs.length; }")
    check("ready 回调已登记并可触发", n >= 1, str(n))
    check("ready 后答案保持正确", get("answerEditor2011") == "甲", repr(get("answerEditor2011")))
    browser.close()


def main():
    with sync_playwright() as pw:
        if (ROOT / "data" / "live_dowork.html").exists():
            case_real_page(pw)
        else:
            print("== 跳过：公开仓库不含真实页面夹具 data/live_dowork.html ==")
        case_mock_page(pw)
        case_editor_edge(pw)
    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
