"""Playwright 浏览器管理：持久化会话、拟人化、截图调试。"""
from __future__ import annotations
import asyncio
from pathlib import Path
from typing import Optional

from kernel.paths import DATA_DIR
USER_DATA = DATA_DIR / "browser_profile"   # 持久化登录态


class Browser:
    """封装 Playwright 同步 API，管理一个持久化上下文。"""

    def __init__(self, cfg: dict):
        self.cfg = cfg or {}
        self._pw = None
        self._ctx = None
        self.page = None
        self._init_added = False      # P2-9：init-script 幂等
        self._route_fn = None         # P2-9：截图前临时放行图片
        self._media_blocked = False

    def launch(self):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        USER_DATA.mkdir(parents=True, exist_ok=True)
        self._ctx = self._pw.chromium.launch_persistent_context(
            user_data_dir=str(USER_DATA),
            # 缺省 True（隐藏）：与插件默认值、controller 的 default=True 一致。
            # 原先这里缺省 False（可见），是"多处默认值互相矛盾"的来源之一。
            headless=bool(self.cfg.get("headless", True)),
            slow_mo=int(self.cfg.get("slow_mo", 0)),
            viewport={"width": 1280, "height": 860},
            locale="zh-CN",
            accept_downloads=True,
        )
        # 兜底超时：页面卡死时操作尽快失败（而不是永远卡住），交给上层重启重试
        try:
            self._ctx.set_default_timeout(20000)
            self._ctx.set_default_navigation_timeout(30000)
        except Exception:
            pass
        self._block_heavy(self._ctx, block_media=bool(self.cfg.get("headless", True)))
        self.page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        return self.page

    def _block_heavy(self, ctx, block_media=True):
        """拦统计脚本提速；block_media 时再拦图片/字体/媒体（仅无头扫描用，可见时不拦以便看图）。"""
        _RT = ("image", "font", "media")
        _U = ("analytics", "hm.baidu", "google-analytics", "cnzz", "umeng",
              "doubleclick", "/collect", "log.chaoxing", "dataanalysis",
              "apm.", "sentry", "beacon", ".gif?", "/log/")
        def _route(route):
            try:
                u = route.request.url
                if any(k in u for k in ("captcha", "verify", "passport", "validate", "/login")):
                    route.continue_(); return
                if block_media and route.request.resource_type in _RT:
                    route.abort(); return
                if any(k in route.request.url for k in _U):
                    route.abort(); return
                route.continue_()
            except Exception:
                try: route.continue_()
                except Exception: pass
        try:
            ctx.route("**/*", _route)
            self._route_fn = _route
            self._media_blocked = bool(block_media)
        except Exception:
            pass

    @staticmethod
    def _route_pass(route):
        """P2-9：截图期间的临时放行 handler（route/unroute 需同一引用）。"""
        try:
            route.continue_()
        except Exception:
            pass

    def new_page(self):
        return self._ctx.new_page()

    def save_session(self) -> tuple:
        """保存登录 token：cookie + localStorage + sessionStorage 到 session.json。

        P2-9：返回 (ok, error)，失败时上层提示"登录态未能保存"。"""
        try:
            import json
            data = {"cookies": [], "storage": {}}
            try: data["cookies"] = self._ctx.cookies()
            except Exception: pass
            for pg in list(self._ctx.pages):
                try:
                    origin = pg.evaluate("() => location.origin")
                    if not origin or origin == "null": continue
                    data["storage"][origin] = {
                        "local": pg.evaluate("() => Object.assign({}, localStorage)"),
                        "session": pg.evaluate("() => Object.assign({}, sessionStorage)"),
                    }
                except Exception: pass
            out = DATA_DIR / "cache" / "session.json"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            return (True, "")
        except Exception as e:
            return (False, str(e))   # P2-9：失败要能提示

    def load_session(self) -> bool:
        """恢复上次保存的登录 token（cookie/localStorage/sessionStorage）。"""
        try:
            import json
            f = DATA_DIR / "cache" / "session.json"
            if not f.exists(): return False
            data = json.loads(f.read_text(encoding="utf-8"))
            if data.get("cookies"):
                try: self._ctx.add_cookies(data["cookies"])
                except Exception: pass
            # 恢复 local/sessionStorage：用 init-script（不跳转、不干扰页面异步加载）
            storage = data.get("storage") or {}
            if storage and not self._init_added:   # P2-9：幂等，不重复叠加脚本
                try:
                    _js = ("(() => { const S = " + json.dumps(storage) +
                           "; const st = S[location.origin]; if (st) { try { for (const k in (st.local||{})) localStorage.setItem(k, st.local[k]); } catch(e){} try { for (const k in (st.session||{})) sessionStorage.setItem(k, st.session[k]); } catch(e){} } })();")
                    self._ctx.add_init_script(_js)
                    self._init_added = True
                except Exception: pass
            return True
        except Exception:
            return False

    def screenshot(self, name: str):
        try:
            p = DATA_DIR / f"{name}.png"
            # P2-9：无头模式拦截了图片 → 截图前临时放行（核对截图缺图问题）
            released = False
            if self._media_blocked and self._ctx is not None and self._route_fn is not None:
                try:
                    self._ctx.unroute("**/*", self._route_fn)
                    self._ctx.route("**/*", self._route_pass)
                    released = True
                except Exception:
                    released = False
            try:
                if released:
                    try:
                        self.page.wait_for_load_state("networkidle", timeout=3000)
                    except Exception:
                        pass
                self.page.screenshot(path=str(p), full_page=False)
            finally:
                if released:
                    try:
                        self._ctx.unroute("**/*", self._route_pass)
                    except Exception:
                        pass
                    try:
                        self._ctx.route("**/*", self._route_fn)
                    except Exception:
                        pass
            return p
        except Exception:
            return None

    def close(self):
        """P2-9：统一走 quit（防进程残留）；keep_browser 时仅保存会话。"""
        try:
            if self.cfg.get("keep_browser", True):
                self.save_session()
                return
        except Exception:
            pass
        self.quit()

    def quit(self):
        """统一退出：保存会话 + 关闭上下文 + 停止 playwright（各自独立兜底）。"""
        try:
            self.save_session()
        except Exception:
            pass
        try:
            if self._ctx:
                self._ctx.close()
        except Exception:
            pass
        try:
            if self._pw:   # 即使 ctx.close 失败也要 stop，防进程残留
                self._pw.stop()
        except Exception:
            pass
