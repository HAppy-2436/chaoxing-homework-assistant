"""登录模块（需求1/9）：自动登录 + 手动辅助（验证码/扫码/人机验证）。

- 用持久化浏览器上下文保存登录态，成功一次长期复用。
- login_mode: auto / semi / manual。
- 登录表单选择器可在 GUI「扫描器」调整；内置多组候选 + 诊断，便于排查。
- 任何自动环节遇到验证码/验证都转人工，直到登录成功或超时。
"""
from __future__ import annotations
import time
from typing import Callable, Optional
from kernel.config import DEFAULT_SELECTORS

LOGIN_URL = "https://i.mooc.chaoxing.com/"

# 登录成功的标记：只用个性化强信号（"课程"这类通用词会把登录页/宣传页误判成已登录）
_LOGGED_IN_MARKERS = ["我的课程", "退出", "个人中心", "学银", "我的空间", "我的学习"]
# 登录失败的页面提示：出现即立即回报，不再干等超时
_LOGIN_ERROR_TEXTS = ["账号或密码错误", "用户名或密码", "密码错误", "账号不存在",
                      "密码不正确", "验证码错误", "请先输入验证码"]

# 账号/密码框的多组候选选择器（逐个尝试）
_USER_SELS = [
    "input[placeholder*='手机']", "input[placeholder*='学号']",
    "input[name*='phone']", "input[name*='account']", "input[name*='uname']",
    "#phone", "#username", "input[type=text]",
]
_PWD_SELS = [
    "input[type=password]", "input[placeholder*='密码']",
    "input[name*='pwd']", "input[name*='password']", "#pwd", "#password",
]


class Auth:
    def __init__(self, browser, cfg: dict, selectors: dict | None = None):
        self.browser = browser
        self.cfg = cfg or {}
        self.page = browser.page
        self.sel = {**DEFAULT_SELECTORS, **(selectors or {})}

    def _try_fill(self, selectors: list, value: str) -> str:
        """依次尝试选择器，找到即填，返回命中的选择器（或空）。"""
        for s in selectors:
            try:
                el = self.page.query_selector(s)
                if el and el.is_visible():
                    el.fill(value)
                    return s
            except Exception:
                continue
        return ""

    def _fill_account(self, say=None) -> bool:
        """尽力自动填写账号密码，返回是否填成功。"""
        u = (self.cfg.get("username") or "").strip()
        p = self.cfg.get("password") or ""
        if not u or not p:
            if say:
                say("未配置账号/密码，请手动登录")
            return False
        # GUI 配置的选择器优先，再退回内置候选
        user_sels = [self.sel.get("login_user", "")] + _USER_SELS
        pwd_sels = [self.sel.get("login_pwd", "")] + _PWD_SELS
        uh = self._try_fill([s for s in user_sels if s], u)
        ph = self._try_fill([s for s in pwd_sels if s], p)
        if say:
            say("账号框: " + (uh or "未找到") + " | 密码框: " + (ph or "未找到"))
        return bool(uh and ph)

    def _click_login(self, say=None) -> bool:
        """自动点登录按钮（跨iframe+JS点击，绕过遮挡/可见性判断）；多重兜底。"""
        sels = [s for s in [
            "button:has-text('登录')", "a:has-text('登录')", "input[value*='登录']",
            "input[type=submit]", "button[type=submit]",
            "a[onclick*='ogin']", ".loginBtn", "#loginBtn", "#login-btn", ".btn-login",
            self.sel.get("login_btn", ""),
        ] if s]
        frames = list(self.page.frames)
        # 1) 逐选择器、逐 iframe，用 JS 直接点（不看可见性）
        for s in sels:
            for fr in frames:
                try:
                    el = fr.query_selector(s)
                    if el:
                        el.evaluate("e => e.click()")
                        if say: say("已点登录按钮(" + s + ")")
                        return True
                except Exception:
                    continue
        # 2) 兜底：JS 表单提交
        try:
            for fr in frames:
                if fr.evaluate("() => { var f=document.querySelector('form'); if(f){f.submit(); return true;} return false; }"):
                    if say: say("已用表单提交登录")
                    return True
        except Exception:
            pass
        # 3) 兜底：密码框回车
        try:
            for fr in frames:
                el = fr.query_selector("input[type=password]")
                if el:
                    el.press("Enter")
                    if say: say("已回车提交登录")
                    return True
        except Exception:
            pass
        # 4) 还不行：存调试图，便于精调选择器
        try:
            self.browser.screenshot("login_no_btn")
            open("data/debug_login_no_btn.html", "w", encoding="utf-8").write(self.page.content())
            if say: say("未找到登录按钮，已存 data/debug_login_no_btn.html；请先手动点一下登录")
        except Exception:
            if say: say("未找到登录按钮，请手动点击登录")
        return False

    def is_logged_in(self) -> bool:
        try:
            # 只把【可见】密码框当作登录表单；隐藏的(如修改密码)不算，避免误判要重登
            for el in self.page.query_selector_all("input[type=password]"):
                try:
                    if el.is_visible():
                        return False
                except Exception:
                    pass
            # 强信号 1：登录态 cookie（uid/fid 等），不依赖页面文案
            try:
                for c in (self.page.context.cookies() or []):
                    if c.get("name") in ("uid", "fid", "UID") and c.get("value"):
                        return True
            except Exception:
                pass
            # 强信号 2：个性化标记（多信号命中 ≥1）
            content = self.page.content()
            return any(m in content for m in _LOGGED_IN_MARKERS)
        except Exception:
            return False

    def detect_login_error(self) -> str:
        """页面上的登录失败提示（账号/密码错误等），没有返回空串。"""
        try:
            content = self.page.content()
        except Exception:
            return ""
        for t in _LOGIN_ERROR_TEXTS:
            if t in content:
                return t
        return ""

    def login(self, status_cb: Callable[[str], None] | None = None,
              wait_seconds: int = 300) -> bool:
        def say(msg):
            if status_cb:
                try:
                    status_cb(msg)
                except Exception:
                    pass

        mode = self.cfg.get("login_mode", "semi")
        say("打开登录页…")
        try:
            self.browser.load_session()   # 先恢复已保存的登录 token
        except Exception:
            pass
        try:
            self.page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=30000)
        except Exception as e:
            say("登录页卡住/超时: " + str(e))
            raise   # 抛给上层：关闭浏览器重启后重试
        time.sleep(2)

        if self.is_logged_in():
            say("检测到已登录，复用会话")
            return True

        if mode in ("auto", "semi"):
            say("自动填写账号密码并点击登录…")
            self._fill_account(say)
            self._click_login(say)
        else:
            say("请在浏览器中手动登录（可扫码）…")

        say("等待登录完成…（可人工操作浏览器）")
        deadline = time.time() + wait_seconds
        err_shown = ""
        while time.time() < deadline:
            if self.is_logged_in():
                say("登录成功")
                ok_save, save_err = self.browser.save_session()   # P2-9：返回结果
                if not ok_save:
                    say("登录态未能保存（下次可能需重新登录）: " + str(save_err)[:80])
                return True
            # 凭据错误/验证码错误：立即回报，不再干等到超时（P0-6）
            err = self.detect_login_error()
            if err and err != err_shown:
                err_shown = err
                say("登录失败：%s —— 请检查设置里的账号密码，或在浏览器里手动登录" % err)
            time.sleep(2)

        if err_shown:
            say("登录失败（%s）" % err_shown)
        else:
            say("登录超时（%d 秒）" % wait_seconds)
        return False