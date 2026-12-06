"""P0-3 离线测试：保存草稿真实校验（防假成功）+ 提交三态结论 + 验证码续跑。"""
from __future__ import annotations
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from plugins.filler.service import Filler


class FakeBrowser:
    def __init__(self, page):
        self.page = page

    def save_session(self):
        pass


class FakeHz:
    def think(self, *_):
        pass


def check(name, cond, detail=""):
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))
    return bool(cond)


BASE = """
<html><body>
<form id="submitForm"><div class="mark_table questionLi" data="101">
  <h3 class="mark_name">1. 单选</h3>
  <ul class="clear">
    <li class="answerBg" onclick="addChoice(this)"><span class="num_option" data="A">A</span><p class="answer_p">甲</p></li>
    <li class="answerBg" onclick="addChoice(this)"><span class="num_option" data="B">B</span><p class="answer_p">乙</p></li>
  </ul>
  <input type="hidden" id="answertype101" value="0"/>
  <input type="hidden" id="answer101" value=""/>
</div></form>
<a class="completeBtn" onclick="submitValidate();">提交</a>
<div id="workpop" style="display:none"><div id="popcontent">确认提交吗</div>
  <button id="popok">提交</button><button id="popno">取消</button></div>
<div class="verify-mask" style="display:none">验证码</div>
<script>
function addChoice(obj){ var k=obj.querySelector('.num_option').getAttribute('data');
  document.getElementById('answer101').value=k; }
function submitValidate(){ %SUBMIT_JS% }
document.getElementById('popok').addEventListener('click', function(){
  document.getElementById('workpop').style.display='none'; %POPOK_JS% });
</script>
</body></html>
"""


def run(pw):
    ok = True
    browser = pw.chromium.launch(headless=True)

    def fresh(submit_js, popok_js=""):
        page = browser.new_page()
        page.set_content(BASE.replace("%SUBMIT_JS%", submit_js).replace("%POPOK_JS%", popok_js))
        return page

    print("== A. 保存草稿：XHR 成功 → 真实确认 ==")
    page = fresh("document.getElementById('workpop').style.display='block';")
    page.evaluate("() => { window.__saved = 0; window.saveWork = function () { window.__saved++; "
                  "fetch('/work/saveWork').catch(function () {}); }; }")
    # 本地 file 页 fetch 会失败（网络错误）→ 挂钩应记录失败请求
    f = Filler(FakeBrowser(page), FakeHz())
    r = f.save_draft(wait=2)
    ok &= check("失败的保存请求被如实报告（不假成功）",
                (not r.get("ok")) or (r.get("verified") is False), r)
    ok &= check("saveWork 确实被调用", page.evaluate("()=>window.__saved") == 1)

    print("== B. 保存草稿：无 AJAX → 已触发但不谎报已保存 ==")
    page = fresh("document.getElementById('workpop').style.display='block';")
    page.evaluate("() => { window.saveWork = function () {}; }")
    f = Filler(FakeBrowser(page), FakeHz())
    r = f.save_draft(wait=1.5)
    ok &= check("ok=True 但 verified=False", r.get("ok") is True and r.get("verified") is False, r)
    ok &= check("文案如实（未能确认/请刷新核实）",
                ("未能确认" in r.get("msg", "")) or ("核实" in r.get("msg", "")), r.get("msg"))

    print("== C. 保存草稿：无 saveWork → 明确失败 ==")
    page = fresh("document.getElementById('workpop').style.display='block';")
    f = Filler(FakeBrowser(page), FakeHz())
    r = f.save_draft(wait=1)
    ok &= check("无 saveWork 报失败", r.get("ok") is False and "saveWork" in r.get("msg", ""), r)

    print("== D. 提交：平台不给确认 → unconfirmed（防重复提交话术） ==")
    page = fresh("/* 不弹任何东西 */")
    page.evaluate("() => { window.saveWork = function () {}; }")
    f = Filler(FakeBrowser(page), FakeHz())
    r = f.submit(log=lambda m: None, timeout=3)
    ok &= check("submitted 为 None（非 True 非 False）", r.get("submitted") is None, r)
    ok &= check("unconfirmed=True", r.get("unconfirmed") is True, r)
    ok &= check("话术含『切勿/勿重复』防重复提交", "勿重复" in r.get("msg", ""), r.get("msg"))

    print("== E. 提交：确认弹层 → 成功（平台确认） ==")
    page = fresh("document.getElementById('workpop').style.display='block';",
                 "var b=document.createElement('div'); b.textContent='提交成功'; document.body.appendChild(b);")
    f = Filler(FakeBrowser(page), FakeHz())
    r = f.submit(log=lambda m: None, timeout=6)
    ok &= check("submitted=True 且 confirmed=True",
                r.get("submitted") is True and r.get("confirmed") is True, r)

    print("== F. 提交遇验证码 → need_captcha，续跑不再点提交 ==")
    page = fresh("document.querySelector('.verify-mask').style.display='block';")
    f = Filler(FakeBrowser(page), FakeHz())
    r = f.submit(log=lambda m: None, timeout=3)
    ok &= check("need_captcha=True", r.get("need_captcha") is True, r)
    ok &= check("话术指引用『继续提交』", "继续提交" in r.get("msg", ""), r.get("msg"))
    # 人工过验证码后 → 消失 mask，出现成功
    page.evaluate("() => { document.querySelector('.verify-mask').style.display='none';"
                  "var b=document.createElement('div'); b.textContent='提交成功'; document.body.appendChild(b); }")
    r2 = f.submit(log=lambda m: None, timeout=6, resume=True)
    ok &= check("续跑（resume）拿到提交成功", r2.get("submitted") is True, r2)
    ok &= check("续跑不重复点提交（不弹确认框拦截）", r2.get("need_captcha") is not True, r2)

    print("== G. 仍挂着验证码时续跑 → 继续要求人工 ==")
    page = fresh("")   # resume 不点提交，验证码层直接由页面初始状态给出
    page.evaluate("() => { document.querySelector('.verify-mask').style.display = 'block'; }")
    f = Filler(FakeBrowser(page), FakeHz())
    r = f.submit(log=lambda m: None, timeout=3, resume=True)
    ok &= check("续跑时验证码未过 → need_captcha", r.get("need_captcha") is True, r)

    browser.close()
    print()
    print("结果：" + ("全部通过" if ok else "存在失败"))
    return 0 if ok else 1


if __name__ == "__main__":
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        sys.exit(run(pw))
