"""应用控制器（插件版）：串联浏览器/登录/扫描/分类/答题/撰写/提醒。

与 app/controller.py 的区别（阶段2 插件化）：
- 不再 import app.core / app.services；模型取自 kernel.models，能力取自插件模块；
- 单线程执行器改用 kernel.jobs.JobQueue（同一专用线程语义，取消/进度/状态一致）；
- 通过 PluginApp 注入宿主（app.config / app.db / app.log / 服务注册表）；
  未传入宿主时按独立进程自建配置/库运行（便于单测）。

关键设计：所有 Playwright 操作在【同一个专用线程】里顺序执行。
Playwright 同步 API 不能跨线程调用，否则死锁（表现为卡住/未响应）。
所有 on_done 回调都在该线程触发，界面更新须走 Qt 信号（线程安全）。
"""
from __future__ import annotations
import os
import json
import threading
import time
from typing import Callable, Optional

from kernel.paths import BASE_DIR
from kernel.config import load_config, AppConfig
from kernel.jobs import JobQueue

# 插件服务的直接模块引用（同包内，不经过 app.*；模型统一取自 kernel.models）
from kernel.models import (Task, Question, Answer, TaskType, TaskStatus,
                           QuestionType, STAGE_LABELS, Course)
from plugins.classifier.service import Classifier
from plugins.llm.service import LLMClient
from plugins.humanize.service import Humanizer
from plugins.solver.service import Solver
from plugins.browser_session.service import Browser
from plugins.auth.service import Auth
from plugins.scanner.service import Scanner, COURSE_HOME
from plugins.filler.service import Filler
from plugins.reminder.service import ReminderService
from plugins.status_watch.service import StatusWatcher, DEFAULT_STATUS_WATCH
from plugins.ssh.service import SSHClient
from plugins.document.service import extract_many, extract_file_cached
from plugins.materials import attachments as _attachments_mod


class Controller:
    """插件宿主下的编排中枢：对外方法与 app/controller.Controller 保持同构。"""

    def __init__(self, app=None, writer=None, extract_many=None,
                 extract_file_cached=None, attachments=None,
                 report_writer_html=None):
        # app: PluginApp（可选）。为 None 时按独立进程自建配置/库运行（便于单测）。
        self.app = app
        self.cfg: AppConfig = getattr(app, "config", None) or load_config()
        # db_path 支持相对路径（相对项目根）；统一走 resolve_db_path ——
        # 环境变量覆盖 + "测试不得写生产库"的护栏都在 kernel.paths 收口。
        # （真实事故：一批测试用 Controller() 没指定库，把合成任务写进了用户真实库。）
        from kernel.paths import resolve_db_path
        _db_path = resolve_db_path(self.cfg.get("storage", "db_path", default="data/app.db"))
        if app is not None and getattr(app, "db", None) is not None:
            self.db = app.db                      # 宿主共享库（kernel.db.Database）
        else:
            from kernel.db import Database
            self.db = Database(_db_path)
        from kernel.event_log import EventLog
        from kernel.paths import LOGS_DIR
        self.classifier = Classifier(self.cfg.get("classification", "type_hints", default={}))
        self.llm = LLMClient(self.cfg.llm)
        self.hz = Humanizer(self.cfg.humanize)
        self.solver = Solver(self.llm, self.hz, self.cfg.solver)
        # 报告撰写：优先注入（lab_report report_writer 工厂），否则用 Writer 直写
        self.writer = writer or self._report_writer()
        # P2-2：watcher/reminder 全链路日志落盘（data/logs/app.log，大小轮转）
        self._event_log = getattr(app, "log", None) or EventLog(LOGS_DIR / "app.log")
        self.reminder = ReminderService(self.cfg.reminder, self.db, on_log=self._reminder_log,
                                        hours_for=self._reminder_hours)
        # 状态监视：提交后确认 + 临近截止跟随 + 周期自动刷新（轻量定向检查，不全量轮询）
        self.watcher = StatusWatcher(
            check_fn=self._check_task_statuses, scan_fn=self._auto_scan,
            on_update=self._on_watch_changes, on_log=self._watch_log,
            cfg=self.cfg.get("status_watch", default={}) or {})
        self.on_status_change = None   # GUI 设置：回调({task_id: (old, new)})，可能来自后台线程
        self.on_watch_log = None       # GUI 设置：监视器消息回调
        self.on_browser_visible = None  # GUI 设置：回调(bool) 浏览器可见性变化（可能来自后台线程）
        # GUI 设置：回调(tasks, new_tasks) —— 自动刷新整表推送。
        # 为什么单独一个回调：手动扫描走 on_done 把结果交给 GUI；而周期自动刷新
        # 没有 on_done 的接收方，旧实现里它**只改控制器和数据库、从不告诉界面**，
        # 于是"老师新布置的作业后台早扫到了，界面还是旧列表，只能手动 F5"。
        self.on_tasks_changed = None
        self.browser: Optional[Browser] = None
        self.auth: Optional[Auth] = None
        self.scanner: Optional[Scanner] = None
        self.ssh: Optional[SSHClient] = None
        self.tasks: list[Task] = []
        self.courses: list = []
        # 最近一次**全量扫描成功**的时间 + 成功扫到的课程 id（临期兜底用来
        # 拒绝陈旧缓存/扫描失败课程；0/空 = 本次进程还没扫过，别拿历史缓存自动提交）
        self.last_scan_at: float = 0.0
        self.last_scan_ok_ids: set = set()
        self._lock = threading.Lock()
        # 可注入的纯函数服务（extractor/attachments）；缺省取插件实现
        self._extract_many = extract_many or globals().get("extract_many")
        self._extract_file_cached = extract_file_cached or globals().get("extract_file_cached")
        self._attachments = attachments or _attachments_mod.download_attachments
        self._report_writer_html = report_writer_html
        # 单线程任务队列（kernel.jobs.JobQueue）：所有浏览器操作顺序执行
        self._jobs = JobQueue(
            name="browser",
            on_error=lambda where, e: self._append_event_log(where, e),
            reset_hooks=(self._reset_run_flags,),
            cancel_hooks=(self._on_cancel_hooks,))

    # ---------- 单线程执行器（kernel.jobs.JobQueue 驱动） ----------
    def _report_writer(self):
        """报告撰写器：优先宿主的 report_writer 服务（lab_report 工厂），否则自建 Writer。"""
        try:
            if self.app is not None:
                fac = self.app.service("report_writer")
                if callable(fac):
                    w = fac(self.llm)
                    if w is not None:
                        return w
        except Exception:
            pass
        from plugins.lab_report.writer import Writer
        return Writer(self.llm)

    # ---------- 设置作用域（全局 → 课程 → 单任务） ----------
    @property
    def scopes(self):
        """作用域服务：宿主装了就用宿主的；没装（独立进程/单测）本地兜底建一个。

        这里所有取值都走 getattr 兜底：测试与脚本常用 `object.__new__(Controller)`
        只塞几个属性（没有 app/db），不能让设置作用域把整条作答链路带崩。
        """
        svc = getattr(self, "_scopes_svc", None)
        cfg = getattr(self, "cfg", None)
        if svc is not None:
            # cfg 可能被 reload_config/测试整体替换 → 每次都同步，避免解析用旧配置
            if cfg is not None:
                svc.cfg = cfg
            return svc
        svc = getattr(getattr(self, "app", None), "scopes", None)
        if svc is None:
            try:
                from kernel.scopes import ScopeService
                if cfg is None:
                    from kernel.config import load_config
                    cfg = load_config()
                svc = ScopeService(cfg, db=getattr(self, "db", None))
            except Exception:
                svc = None
        self._scopes_svc = svc
        return svc

    def effective(self, *keys, task=None, default=None):
        """某设置项对某条作业的**生效值**（课程/本作业覆盖优先）。"""
        svc = self.scopes
        if svc is None:
            return self.cfg.get(*keys, default=default)
        try:
            return svc.value(keys, task=task, default=default)
        except Exception:
            return self.cfg.get(*keys, default=default)

    def effective_overrides(self, task, sections=None) -> dict:
        """给消费端（答案引擎/提醒/SSH）的生效覆盖包。"""
        svc = self.scopes
        if svc is None or task is None:
            return {}
        try:
            return svc.overrides_for(task, sections=sections)
        except Exception:
            return {}

    def effective_ssh(self, task=None) -> dict:
        """SSH 配置的生效值（不同实验室服务器很常见 → 允许按课/按作业覆盖）。"""
        base = dict(self.cfg.ssh)
        svc = self.scopes
        if svc is None or task is None:
            return base
        for k in list(base):
            try:
                r = svc.effective(("ssh", k), task=task)
                if r.overridden:
                    base[k] = r.value
            except Exception:
                continue
        return base

    def _append_event_log(self, where: str, e: Exception):
        try:
            import traceback
            self._event_log.append("后台任务出错(%s): %s | %s" % (
                where, e, traceback.format_exc(limit=8).replace("\n", " | ")), "error")
        except Exception:
            pass

    def _reset_run_flags(self):
        """每轮任务开始前的复位钩子（JobQueue 每轮自动调用）：恢复取消/等待状态。"""
        try:
            self.solver.reset_stop()
        except Exception:
            pass
        try:
            self.hz.reset()
        except Exception:
            pass

    def _on_cancel_hooks(self):
        """cancel 时回调（JobQueue 在丢队列后调用）：中断当前任务的可中断等待。"""
        try:
            self.solver.stop()
        except Exception:
            pass
        try:
            self.hz.interrupt()
        except Exception:
            pass

    def _run(self, fn, on_done=None, name="worker"):
        """把任务排入浏览器线程队列（非阻塞，立即返回）。"""
        try:
            fn._job_name = name
        except Exception:
            pass
        accepted = self._jobs.submit(fn, on_done, name=name)
        if not accepted:
            # 队列已停机（程序正在退出）：**必须出声**，否则用户点了按钮却什么都不发生。
            try:
                self._event_log.append(
                    "任务 %s 未执行：任务队列已停机（程序正在退出）" % name, level="warn")
            except Exception:
                pass
            if on_done is not None:
                try:
                    on_done(False, "程序正在退出，任务未执行")
                except Exception:
                    pass
        return accepted

    def _set_progress(self, label: str | None = None, progress: str | None = None):
        """更新任务进度快照（None = 该字段不变）。

        kernel.jobs.JobQueue.set_progress 是整体覆盖，而调用点常常只想改
        进度（如逐题 i/n）——这里做"只改一个字段"的薄封装，保持旧语义。
        """
        cur = self._jobs.job_status()
        self._jobs.set_progress(
            cur.get("label", "") if label is None else label,
            cur.get("progress", "") if progress is None else progress)

    def _cancelled(self) -> bool:
        """当前任务是否已被要求取消（长任务在检查点轮询）。"""
        return self._jobs.cancel_event().is_set()

    def is_busy(self) -> bool:
        """是否有执行中/排队中的任务（P1-2：运行期置灰触发类按钮）。"""
        return self._jobs.is_busy()

    def cancel(self) -> int:
        """取消（P1-3）：丢弃排队未开始的任务 + 打断当前任务的可中断等待。
        返回丢弃的排队任务数。当前任务在下一个检查点（逐题/等待）退出。"""
        return self._jobs.cancel()

    def job_status(self) -> dict:
        """当前任务进度快照（P1-3 状态栏可视化）。"""
        return self._jobs.job_status()

    # ---------- 生命周期 ----------
    def _restart_browser(self):
        """强制关闭浏览器（页面卡死后重启用）。"""
        try:
            if self.browser:
                self.browser.quit()
        except Exception:
            pass
        self.browser = None; self.auth = None; self.scanner = None

    def _robust(self, fn, log=None, label="操作", tries=2, headless=None):
        """鲁棒执行：遇卡死/超时/出错 → 关闭浏览器重启后重试（需求：页面卡住自动关闭重试）。"""
        for i in range(tries + 1):
            try:
                return fn()
            except Exception as e:
                if log: log("[" + label + "] 第" + str(i + 1) + "次出错(" + type(e).__name__ + "): " + str(e))
                if i >= tries:
                    raise
                if log: log("[" + label + "] 页面可能卡住，关闭浏览器重启后重试…")
                self._restart_browser()
                try:
                    self.ensure_browser(headless=headless)
                except Exception:
                    pass

    def browser_visible(self) -> bool:
        """当前浏览器是否可见（=配置里的 headless 取反）。**单一真相入口**。

        修复背景：原先可见性有 3 处互相矛盾的默认值——
          · 插件默认 headless=True（隐藏）
          · ensure_browser 缺省 default=True（隐藏）
          · Browser.launch 缺省 False（可见）
          · config.yaml 又写 false（可见）
        结果"勾选框 / 菜单 / 实际行为"可能三者不一致。现在全部走这里。
        """
        return not bool(self.cfg.get("browser", "headless", default=True))

    def ensure_browser(self, headless=None):
        """headless: None=用配置；True=隐藏；False=显示。切换可见性时自动重启浏览器。"""
        want = self.cfg.get("browser", "headless", default=True) if headless is None else bool(headless)
        if self.browser is not None and self.browser.page is not None:
            if bool(self.browser.cfg.get("headless", False)) == bool(want):
                return self.browser
            try: self.browser.quit()
            except Exception: pass
            self.browser = None; self.auth = None; self.scanner = None
        bcfg = dict(self.cfg.browser)
        bcfg["headless"] = bool(want)
        self.browser = Browser(bcfg)
        self.browser.launch()
        self.auth = Auth(self.browser, self.cfg.account, selectors=self.cfg.selectors)
        self.scanner = Scanner(self.browser, self.classifier, selectors=self.cfg.selectors)
        return self.browser

    def reload_config(self):
        # **必须沿用当前配置文件的路径**：以前这里写死 load_config()（默认
        # config.yaml），于是 save_config() = 先存到指定路径、再 reload 成默认路径，
        # 之后所有保存都悄悄写到真实配置里 —— `--config 别的文件` 变成假选项，
        # 而且会让"写到临时配置"的调用方污染真实配置（实测踩到）。
        _path = getattr(self.cfg, "path", None)
        self.cfg = load_config(_path) if _path else load_config()
        self.ssh = None
        self.classifier = Classifier(self.cfg.get("classification", "type_hints", default={}))
        self.llm = LLMClient(self.cfg.llm)
        self.hz = Humanizer(self.cfg.humanize)
        self.solver = Solver(self.llm, self.hz, self.cfg.solver)
        self.writer = Writer(self.llm)
        self.reminder.cfg = self.cfg.reminder
        self.watcher.cfg = {**DEFAULT_STATUS_WATCH, **(self.cfg.get("status_watch", default={}) or {})}
        # 让新配置里的「自动全量刷新间隔 / 总开关」立刻生效（否则要重启才生效）
        try:
            self.watcher.refresh_auto()
        except Exception:
            pass
        if self.scanner:
            self.scanner.sel = self.cfg.selectors
            self.scanner.classifier = self.classifier
        if self.auth:
            self.auth.sel = self.cfg.selectors
            self.auth.cfg = self.cfg.account    # 关键：同步最新账号密码

    def save_config(self):
        self.cfg.save()
        self.reload_config()

    # ---------- 登录（需求1/9） ----------
    def login(self, status_cb=None, on_done=None):
        def work():
            self.ensure_browser()   # 跟随"显示浏览器"配置（不强制弹窗）
            self.auth.cfg = self.cfg.account    # 每次登录都用最新账号
            self.auth.sel = self.cfg.selectors
            return self.auth.login(status_cb=status_cb)
        self._run(lambda: self._robust(work, status_cb, "登录"), on_done, "login")

    def _ensure_logged_in(self, log=None) -> bool:
        """确保已登录；会话失效则自动用已存账号密码重登（浏览器可见便于过验证码）。"""
        def _check():
            try: self.browser.load_session()
            except Exception: pass
            self.browser.page.goto(COURSE_HOME, wait_until="domcontentloaded", timeout=30000)
            u = self.browser.page.url.lower()
            return ("login" not in u and "passport" not in u)
        try:
            if _check():
                return True
        except Exception:
            pass
        if log: log("登录态失效，自动重新登录（可人工过验证码）…")
        self._restart_browser()
        self.ensure_browser()   # 跟随"显示浏览器"配置
        self.auth.cfg = self.cfg.account
        self.auth.sel = self.cfg.selectors
        try:
            self.auth.login(status_cb=log, wait_seconds=90)
        except Exception as e:
            if log: log("自动重登异常: " + str(e))
        try:
            return _check()
        except Exception:
            return False

    def is_logged_in(self) -> bool:
        try:
            return bool(self.auth and self.auth.is_logged_in())
        except Exception:
            return False

    def llm_ready(self) -> bool:
        """大模型是否已配置（临期兜底开工前先问一句，别浪费一次尝试）。"""
        try:
            return bool(self.llm.ready)
        except Exception:
            return False

    def fresh_task_status(self, task) -> str:
        """**单独复核**一条任务的平台状态（只在浏览器 worker 线程调用）。

        返回：
          "submitted" —— 平台明确已交/已评分；
          "open"      —— 平台明确仍未交（可以兜底）；
          "unknown"   —— 没查到 / 状态读不出（**不要冒险**，调用方应放弃）。
        这是临期兜底的防重复提交闸：本地缓存可能是几小时前的，用户可能在
        手机/网页上已经交过了。
        """
        try:
            self.ensure_browser()
            try:
                self._ensure_logged_in()
            except Exception:
                pass
            cid = str(getattr(task, "course_id", "") or "")
            if not cid:
                return "unknown"
            courses = list(self.courses or [])
            if not courses:
                courses = list(self.scanner.get_courses() or [])
                self.courses = courses
            course = next((c for c in courses
                           if str(getattr(c, "course_id", "")) == cid), None)
            if course is None or not getattr(course, "url", ""):
                return "unknown"
            scanned = list(self.scanner.get_tasks(course, include_exam=False) or [])
            hit = next((s for s in scanned
                        if str(getattr(s, "task_id", "")) == str(getattr(task, "task_id", ""))),
                       None)
            if hit is None:
                return "unknown"
            ev = getattr(hit, "extra", None)
            if isinstance(ev, dict) and ev.get("status_unknown"):
                return "unknown"
            st = str(getattr(getattr(hit, "status", ""), "value",
                             getattr(hit, "status", "")) or "").lower()
            # 顺手把复核结果写回内存/库：即使这次不兜底，界面也不该继续显示旧状态。
            try:
                if st in ("submitted", "graded", "not_started", "in_progress"):
                    task.status = _status_safe(st)
                    self.db.upsert_task({"task_id": str(getattr(task, "task_id", "")),
                                         "status": st}, only=("status",))
            except Exception:
                pass
            if st in ("submitted", "graded"):
                return "submitted"
            return "open"
        except Exception:
            return "unknown"

    def check_login(self, on_done=None):
        """在浏览器线程里检测真实登录态（P0-10：标签不许盲目宣称已登录）。

        返回三态：True=已登录 / False=未登录 / None=浏览器未启动、无法检测。
        """
        def work():
            if self.browser is None or self.auth is None:
                return None
            try:
                return bool(self.auth.is_logged_in())
            except Exception:
                return False
        self._run(work, on_done, "check_login")

    def view_task(self, url, on_done=None):
        """在系统默认浏览器打开任务页查看（不弹自动化浏览器）。"""
        def work():
            import webbrowser
            try:
                opened = webbrowser.open(url)
            except Exception as e:
                return "打开失败: " + str(e)
            if opened:
                return "已在系统默认浏览器打开作业页（该浏览器需已登录超星才能看到题目）"
            return "系统默认浏览器没有打开页面；可改用『人工辅助』在自动化浏览器里打开"
        self._run(work, on_done, "view")

    def open_task_in_browser(self, url, on_done=None, keep_visible=None):
        """临时切为可见浏览器并打开任务页（浏览器线程内执行，GUI 线程调用安全）。

        **不再改写用户的「显示浏览器」持久设置**——只是"我需要你亲眼看一眼"，
        不该顺手把偏好永久改掉（原实现的副作用：点一次「去浏览器查看」，
        设置里的隐藏偏好就被永久改成可见，且不会恢复）。

        参数 keep_visible：None=用完恢复原设置（默认）；
        True=保持可见（如用户正在处理验证码）；False=用完切回隐藏。
        会话保存在本地 user_data_dir，切换可见性重启浏览器不丢登录态。
        """
        def work():
            was_headless = bool(self.cfg.get("browser", "headless", default=True))
            self.ensure_browser(headless=False)   # 显式可见，不依赖配置读取时机
            self._notify_browser_visible(True)
            if url:
                self.browser.page.goto(url, wait_until="domcontentloaded")
            if keep_visible is None:
                # 用完恢复：只影响内存中的运行态，不动持久配置
                try:
                    self.browser.quit()
                except Exception:
                    pass
                self.browser = None
                self.auth = None
                self.scanner = None
                self._notify_browser_visible(not was_headless)
                return ("已打开作业页；看完点『确认提交』会自动继续"
                        "（浏览器已恢复为%s模式）" % ("隐藏" if was_headless else "显示"))
            return "已在可见浏览器中打开作业页"
        self._run(work, on_done, "open_in_browser")

    def _notify_browser_visible(self, visible: bool):
        """把浏览器可见性变化通知 GUI（回调可能来自后台线程，GUI 侧自行排队）。"""
        if self.on_browser_visible:
            try:
                self.on_browser_visible(bool(visible))
            except Exception:
                pass

    # ---------- 扫描（需求2） ----------
    def scan(self, status_cb=None, on_done=None, log=None):
        def work():
            def say(m):
                if status_cb:
                    status_cb(m)
                if log:
                    log(m)
            return self._scan_work(say, log)
        self._run(work, on_done, "scan")

    def _scan_work(self, say=None, log=None, source: str = "manual"):
        """全量扫描（worker 线程内执行；自动合并状态并通知变化）。

        source: "manual"（用户按 F5 / 启动自动扫描，结果经 on_done 回 GUI）
                "auto"  （status_watch 周期自动刷新，结果必须**主动推送整表**给
                         前端——它没有 on_done 接收方，否则新作业只在后台库里）
        """
        say = say or (lambda m: None)
        # 扫描前的任务 id / 展示字段快照：
        #  - known_ids 判断"这一轮到底多了哪些新作业"（必须在 _merge_tasks 之前取，
        #    它会把 self.tasks 整表换成新对象集合）；
        #  - fingerprint 判断"这一轮有没有任何会改变表格的变化"，没有就不重建表格
        #    （否则每 2 小时无谓重建一次，用户的排序/滚动位置会被打回默认）。
        before_fp = self._task_fingerprint()
        known_ids = set(before_fp)
        self.ensure_browser()
        self._ensure_logged_in(say)   # 会话失效则自动重登，避免扫到登录页
        say("获取课程列表…")
        self.courses = self._robust(lambda: self.scanner.get_courses(log=log),
                                    log, "获取课程")
        all_tasks: list[Task] = []
        failed_courses: list[str] = []
        ok_ids: set = set()          # 本次**成功扫到**的课程 id（其余课程的旧任务不许丢）
        for i, c in enumerate(self.courses):
            if self._cancelled():   # P1-3：取消 → 提前结束扫描
                say("已取消：提前结束扫描（已扫 %d/%d 门课）" % (i, len(self.courses)))
                break
            # P1-3 任务名 + P2-3 课程级进度
            self._set_progress("正在扫描", "%d/%d 门课" % (i + 1, len(self.courses)))
            say("扫描 [" + c.name + "] (" + str(i + 1) + "/" +
                str(len(self.courses)) + ")…")
            try:
                all_tasks.extend(self._robust(
                    lambda c=c: self.scanner.get_tasks(c, log=log),
                    log, "扫描[" + c.name + "]"))
                ok_ids.add(str(getattr(c, "course_id", "")))
            except Exception as e:
                failed_courses.append(c.name)
                if log: log("[" + c.name + "] 扫描失败，跳过该课程: " + str(e))
        # 一条都没扫到、但本地本来有任务 → 大概率登录失效/页面异常（实测：
        # 登录态过期后 get_courses 返回 [] 而不抛错）。此时**绝不能** merge：
        # 课程集合为空会 keep 空集，把内存任务整表清空，界面却还挂着旧表，
        # 后续操作全报"任务不存在"。按失败处理，让上层明确报错/退避重试。
        if not all_tasks and not ok_ids and known_ids:
            msg = ("扫描结果为空（%d 门课程全部失败/课程列表为空），可能登录失效或页面异常；"
                   "已保留本地 %d 条任务" % (len(self.courses), len(known_ids)))
            self._watch_log("扫描异常：" + msg, "warn")
            raise RuntimeError(msg)
        self._merge_tasks(all_tasks, scanned_course_ids=ok_ids)
        self.last_scan_at = time.time()
        self.last_scan_ok_ids = set(ok_ids)
        for c in self.courses:
            self.db.upsert_course(c.to_dict())
        for t in all_tasks:
            self.db.upsert_task(self._task_row(t))
        self.reminder.schedule_all(all_tasks)
        self._watch_deadlines(all_tasks)
        # 任何一轮全量扫描结束 → 周期自动刷新重新计时（别刚扫完又扫一遍）
        self._defer_auto_scan()
        if source == "auto":
            # 有课程扫描失败 → 那几门课的新作业本轮注定看不到，必须说出来
            # （原实现只在有 log 回调时记录，自动刷新路径传的是 None → 完全静默）
            if failed_courses:
                self._watch_log(
                    "自动刷新：%d 门课程扫描失败（%s），这些课程的新作业可能没发现"
                    % (len(failed_courses), "、".join(failed_courses[:5])), "warn")
            # 只有真的会改变表格时才推送（否则无谓重建列表，打乱用户排序/滚动）
            if self._task_fingerprint() != before_fp:
                self._publish_tasks(known_ids)
            else:
                self._watch_log("自动刷新完成：共 %d 条，没有变化" % len(self.tasks))
        # 如实汇报：区分"真没有"与"有失败"（P0-6）
        if failed_courses:
            say("扫描结束，共 %d 条；%d 门课程扫描失败（%s），这些课程的任务未知，可重试" % (
                len(all_tasks), len(failed_courses), "、".join(failed_courses[:5])))
        else:
            say("扫描完成，共 " + str(len(all_tasks)) + " 条")
        return all_tasks

    def _defer_auto_scan(self):
        """把下一轮周期自动刷新拨到完整间隔之后（幂等，失败不影响主流程）。"""
        try:
            self.watcher.defer_auto()
        except Exception:
            pass

    def _task_fingerprint(self) -> dict:
        """表格展示相关的任务字段快照：用来判断"这一轮扫描有没有改变任何显示"。

        只要这些字段不变，表格重建就是纯浪费（还会把用户手动排的列序/滚动位置
        打回默认）。整表比对放在锁内取一份 list，避免与 GUI 线程并发改 tasks。
        """
        with self._lock:
            tasks = list(self.tasks or [])
        out = {}
        for t in tasks:
            tid = str(getattr(t, "task_id", ""))
            if not tid:
                continue
            out[tid] = (
                str(getattr(t, "course_name", "") or ""),
                str(getattr(t, "title", "") or ""),
                str(getattr(getattr(t, "task_type", None), "value",
                            getattr(t, "task_type", "")) or ""),
                str(getattr(getattr(t, "status", None), "value",
                            getattr(t, "status", "")) or ""),
                str(getattr(t, "stage", "") or ""),
                float(getattr(t, "deadline_ts", 0) or 0),
            )
        return out

    def _publish_tasks(self, known_ids: set):
        """自动刷新结束 → 把整表 + 新任务推给前端，并落一条可见的日志。

        **这条链路是"作业列表自己刷新"的关键**：`_scan_work` 只改控制器内存和
        数据库，而前端表格是另一份快照。旧实现里只有手动扫描的 on_done 才会
        `bus.tasks_ready.emit(result)`，自动刷新没有任何接收方 —— 于是后台明明
        每两小时都扫到新作业，用户看到的列表却一直不变，只能自己按 F5
        （2026-10-20 实测：自动扫描 11:00/15:00 都跑过，15:21 手动 F5 才发现
        23 条里多了 2 条新作业）。

        known_ids: 本轮扫描**之前**控制器里的 task_id 集合（判断哪些是新增）。
        """
        with self._lock:
            tasks = list(self.tasks or [])
        # 首次加载（此前一条都没有）不算"新增"，否则首次启动会弹一串假新作业
        new_tasks = ([t for t in tasks if str(getattr(t, "task_id", "")) not in known_ids]
                     if known_ids else [])
        try:
            cb = self.on_tasks_changed
            if cb:
                cb(list(tasks), list(new_tasks))
        except Exception as e:
            # 推送失败不能让扫描白扫：至少落盘，能事后查（原实现直接 pass）
            self._append_event_log("自动刷新推送任务表", e)
        # P2-2：日志落盘 + 界面可见——用户曾反馈"它到底有没有自动刷过完全不知道"
        if new_tasks:
            names = "、".join("《%s》" % str(getattr(t, "title", "") or "")[:20]
                             for t in new_tasks[:3])
            more = ("等 %d 个" % len(new_tasks)) if len(new_tasks) > 3 else ""
            self._watch_log("自动刷新完成：共 %d 条，新增 %d 个作业 %s%s"
                            % (len(tasks), len(new_tasks), names, more))
        elif known_ids:
            self._watch_log("自动刷新完成：共 %d 条（状态/截止有更新）" % len(tasks))
        else:
            # 首次加载（扫描前一条任务都没有）：不是"新增"，别误报
            self._watch_log("自动刷新完成：首次加载 %d 条作业" % len(tasks))

    def _merge_tasks(self, all_tasks: list[Task], scanned_course_ids: set | None = None) -> dict:
        """合并新扫描结果，收集状态变化（自动状态更新的通知来源）。

        本地阶段/extra 标记（P1-1：has_doc、materials 等）保留，扫描不冲掉；
        平台显示已交/已评分时阶段升为 platform_done。

        scanned_course_ids：本次**成功扫到**的课程 id 集合。这些课之外的旧任务
        一律保留——扫描被取消/某门课扫描失败时，绝不能把那些任务从内存里弄丢
        （实测任务『消失』后，生成报告找不到任务上下文：标题变『实验报告』、
        素材/实验输出/截图全部丢失）。传 None = 旧行为（全量替换）。"""
        with self._lock:
            old = {str(t.task_id): t.status for t in self.tasks}
            old_local = {str(t.task_id): (t.stage, _safe_extra(t))
                         for t in self.tasks}
            keep = []
            if scanned_course_ids is not None:
                known = {str(getattr(c, "course_id", "")) for c in (self.courses or [])}
                keep = [t for t in self.tasks
                        if str(getattr(t, "course_id", "")) not in scanned_course_ids
                        and str(getattr(t, "course_id", "")) in known]
            self.tasks = list(all_tasks) + keep
        changes = {}
        for t in all_tasks:
            tid = str(t.task_id)
            prev = old_local.get(tid)
            own_extra = _safe_extra(t)
            if prev:
                t.stage = prev[0] or ""
                if prev[1]:
                    t.extra = {**prev[1], **own_extra}
            # P2-3：status_unknown 只描述本次解析——旧标记不让它复活
            if "status_unknown" not in own_extra:
                if isinstance(t.extra, dict):
                    t.extra.pop("status_unknown", None)
            # P2-9：手动改的类型优先于自动分类（跨扫描持久）
            mt = str(own_extra.get("manual_type") or "")
            if mt:
                try:
                    t.task_type = TaskType(mt)
                except Exception:
                    pass
            # P2-3：页面没给出状态关键词（status_unknown）→ 保留旧值，
            # 已交任务不再回退成"未交"
            if own_extra.get("status_unknown") and tid in old:
                t.status = old[tid]
            if t.status in (TaskStatus.SUBMITTED, TaskStatus.GRADED):
                t.stage = "platform_done"
            if tid in old and old[tid] != t.status:
                changes[tid] = (old[tid], t.status)
        if changes:
            self._notify_status(changes)
        return changes

    def _watch_deadlines(self, tasks: list[Task]):
        """临近截止且未完成的任务 → 进入轻量状态跟随。"""
        try:
            window = float(self.cfg.get("status_watch", "deadline_hours", default=24) or 24) * 3600
        except Exception:
            window = 24 * 3600
        now = time.time()
        for t in tasks:
            ts = float(getattr(t, "deadline_ts", 0) or 0)
            if ts and 0 < ts - now <= window and \
                    t.status not in (TaskStatus.SUBMITTED, TaskStatus.GRADED):
                try:
                    self.watcher.watch_deadline(t)
                except Exception:
                    pass

    # ---------- 状态监视（轻量，不全量轮询） ----------
    def start_status_watch(self):
        """启动状态监视线程：提交后确认 / 临近截止跟随 / 周期自动刷新。"""
        self.watcher.cfg = {**DEFAULT_STATUS_WATCH, **(self.cfg.get("status_watch", default={}) or {})}
        self.watcher.start()

    def _blocking(self, fn, timeout: float = 300):
        """从非 worker 线程安全执行浏览器操作：排队进 worker 并等待结果。"""
        return self._jobs.submit_blocking(fn, timeout=timeout)

    def _check_task_statuses(self, tasks: list) -> dict:
        """轻量定向检查：按课程聚合，只打开相关课程的作业列表页。"""
        def work():
            self.ensure_browser()
            self._ensure_logged_in()
            courses = {c.course_id: c for c in (self.courses or [])}
            if not courses:
                self.courses = self.scanner.get_courses()
                courses = {c.course_id: c for c in self.courses}
            by_course: dict = {}
            for t in tasks:
                by_course.setdefault(str(t.course_id), []).append(t)
            out = {}
            for cid, ts in by_course.items():
                c = courses.get(cid)
                if c is None or not getattr(c, "url", ""):
                    continue
                try:
                    scanned = self.scanner.get_tasks(c, include_exam=False)
                except Exception:
                    continue
                m = {str(s.task_id): s for s in scanned}
                for t in ts:
                    s = m.get(str(t.task_id))
                    if s is None:
                        continue
                    # 页面没给出状态词时，s.status 只是"默认未交"（status_unknown）——
                    # 上报它会把这门课**已交**的任务降级成未交。真实事故（2026-10-15）：
                    # 《第二章自测题》提交成功后，监视器正是这样把它翻回「未交」，
                    # 走完 4 个确认时刻还告警"提交可能未成功"。这里当作"本轮没查到"，
                    # 让监视器退避重试，绝不拿"没读到"当"未交"。
                    own_extra = getattr(s, "extra", None)
                    if isinstance(own_extra, dict) and own_extra.get("status_unknown"):
                        continue
                    out[str(t.task_id)] = s.status.value
            return out
        return self._blocking(work)

    def _auto_scan(self):
        """周期自动刷新任务状态（静默全量扫描，watcher 线程调用）。

        扫描结束后由 `_scan_work(source="auto")` → `_publish_tasks()` 把整表
        （含新作业）推给前端并落日志——这就是"作业列表自己刷新"的入口。
        """
        # 浏览器线程正忙（用户正在作答/回填/提交）→ 不要排队硬等 600 秒：
        # 那会在用户任务结束后"补跑"一次莫名其妙的扫描，超时告警还与实际不符。
        # 改为 10 分钟后再来（用户任务一般几分钟内结束）。
        try:
            if self._jobs.is_busy():
                self.watcher.defer_auto(seconds=600)
                self._watch_log("自动刷新：有任务正在运行，本轮跳过（约 10 分钟后再试）")
                return
        except Exception:
            pass
        self._watch_log("自动刷新：开始扫描作业列表…")
        # log 传 _watch_log：课程级扫描失败也会落盘/进日志（自动路径原来完全静默）
        self._blocking(lambda: self._scan_work(None, self._watch_log, source="auto"),
                       timeout=600)

    def _notify_status(self, changes: dict):
        if self.on_status_change:
            try:
                self.on_status_change(changes)
            except Exception:
                pass

    def _on_watch_changes(self, changes: dict):
        """监视器发现状态变化 → 更新本地任务/数据库 → 通知 GUI。

        只更新 status 列：避免与扫描落库互相整行覆盖（DB3）。
        """
        with self._lock:
            by = {str(t.task_id): t for t in self.tasks}
            for tid, (_old, new) in changes.items():
                t = by.get(str(tid))
                if t is not None:
                    t.status = new
                    if str(getattr(new, "value", new)) in ("submitted", "graded"):
                        t.stage = "platform_done"   # 平台确认已交（P1-1）
                    try:
                        self.db.upsert_task({"task_id": str(tid),
                                             "status": t.status.value,
                                             "stage": t.stage},
                                            only=("status", "stage"))
                    except Exception:
                        pass
        self._notify_status(changes)

    def _watch_log(self, msg: str, level: str = "info", task_id: str = ""):
        self._event_log.append(msg, level)   # P2-2：全链路日志落盘
        if self.on_watch_log:
            for call in (lambda: self.on_watch_log(msg, level, task_id),
                         lambda: self.on_watch_log(msg, level),
                         lambda: self.on_watch_log(msg)):
                try:
                    call()
                    return
                except TypeError:
                    continue
                except Exception:
                    return

    def watch_log(self, msg: str, level: str = "info", task_id: str = ""):
        """公开的监视日志入口（后台插件用）。

        走的就是 `_watch_log` 同一条通道：落盘 + 前端日志；warn/critical 会
        触发界面的告警横幅。插件不直接碰私有方法，语义只有一处。
        """
        self._watch_log(msg, level, task_id)

    def _reminder_log(self, msg: str):
        """提醒服务告警 → 落盘 + GUI 日志（P2-2）。"""
        self._event_log.append(msg, "warn")
        if self.on_watch_log:
            try:
                self.on_watch_log(msg, "warn")
            except TypeError:
                try:
                    self.on_watch_log(msg)
                except Exception:
                    pass
            except Exception:
                pass

    def _task_row(self, t: Task) -> dict:
        d = t.to_dict()
        d["extra"] = t.extra
        return d

    def _task_from_row(self, r) -> Task:
        # `extra` 必须是 **dict**：`Task.extra` 的契约就是字典（`{**t.extra}`、
        # `t.extra.get(...)`、`json.dumps` 到处都是）。
        # 但 `json.loads` 合法 JSON 什么都收：`"[1,2,3]"` → list、
        # `'"abc"'` → str、`"5"` → int。历史/异常写入（二次 json 编码、
        # 手工改库、旧版本落库）留下的这种值，一旦进内存就会在
        # `t.extra.get(...)` 上抛 AttributeError；而它在
        # `_set_task_type → _reload_table → _stage_text` 这条**必经之路**上，
        # 于是"改类型"整条链路直接断掉、改动完全不落地。
        # 口径：**非 dict 一律当空字典**（与脏 task_type 的 `_type_safe` 同思路：
        # 不采纳坏数据，但也绝不因此丢掉整条作业）。
        extra = {}
        try:
            got = json.loads(r["extra"]) if r.get("extra") else {}
            if isinstance(got, dict):
                extra = got
        except Exception:
            extra = {}
        return Task(
            task_id=r["task_id"], title=r["title"] or "",
            course_id=r["course_id"] or "", course_name=r["course_name"] or "",
            class_id=r["class_id"] or "", cpi=r["cpi"] or "", enc=r["enc"] or "",
            url=r["url"] or "",
            task_type=_type_safe(r["task_type"]),
            status=_status_safe(r["status"]),
            stage=r.get("stage") or "",
            deadline=r["deadline"] or "", deadline_ts=r["deadline_ts"] or 0,
            is_exam=bool(r["is_exam"]),
            extra=extra,
        )

    def _find_task(self, task_id) -> Optional[Task]:
        """按 id 找任务上下文（**生成报告/实验结果全靠它**）。

        ① 内存列表（str 归一比较——整型/字符串 id 混用曾对不上号）；
        ② 内存里没有（扫描被取消/某门课扫描失败时任务会从列表里消失）
           → 从数据库恢复并放回内存。标题/课程/素材/截图都在 extra 里，
           找回任务 = 报告的素材、实验结果、截图全部找回。"""
        tid = str(task_id)
        t = next((x for x in self.tasks if str(x.task_id) == tid), None)
        if t is not None:
            return t
        try:
            row = self.db.get_task(tid)
        except Exception:
            row = None
        if not row:
            return None
        try:
            t = self._task_from_row(row)
            with self._lock:
                self.tasks.append(t)
            return t
        except Exception:
            return None

    def load_cached_tasks(self) -> list[Task]:
        rows = self.db.list_tasks()
        out = []
        for r in rows:
            try:
                out.append(self._task_from_row(r))
            except Exception:
                continue
        self.tasks = out
        return out

    def merge_task_extra(self, task_id, updates: dict) -> dict:
        """合并写回任务 `extra`（内存 + 库），失败不抛。

        给后台插件（临期兜底）与「拖入报告提交」记录状态用：它们不在 GUI 线程，
        也不该自己去拼 `db.upsert_task` 的字段。`extra` 脏值（非 dict）同样接得住。
        """
        t = self._find_task(task_id)
        try:
            extra = dict(t.extra) if (t is not None and isinstance(t.extra, dict)) else {}
        except Exception:
            extra = {}
        extra.update(dict(updates or {}))
        if t is not None:
            try:
                t.extra = extra
            except Exception:
                pass
        try:
            self.db.upsert_task({"task_id": str(task_id), "extra": extra},
                                only=("extra",))
        except Exception:
            pass
        return extra

    # ---------- 本地阶段/进度（P1-1：做到哪一步） ----------
    _STAGES = ("answered", "checked", "filled", "submitted_pending", "platform_done")

    def set_stage(self, task_id: str, stage: str, log: Callable[[str], None] | None = None):
        """更新本地阶段并落库（任意线程可调；重启不丢）。"""
        if stage and stage not in self._STAGES:
            return
        t = self._find_task(task_id)
        if t is not None and t.stage != stage:
            t.stage = stage or ""
        try:
            self.db.upsert_task({"task_id": str(task_id), "stage": stage or ""},
                                only=("stage",))
        except Exception:
            pass
        if log:
            try:
                log("阶段更新 → " + (STAGE_LABELS.get(stage or "", stage or "未作答")))
            except Exception:
                pass

    def task_progress(self, task_id: str) -> tuple:
        """(已答, 总题数)——按 answers/questions 现算，无数据 (0, 0)。"""
        try:
            qs = self.db.list_questions(task_id)
            ans = self.db.list_answers(task_id)
        except Exception:
            return (0, 0)
        answered = 0
        for a in ans:
            v = a.get("value")
            if v is None or v == "" or v == []:
                continue
            if str(a.get("source") or "") in ("missing", "omitted"):
                continue
            answered += 1
        return (answered, len(qs))

    def _mark_has_doc(self, task_id: str, path: str = ""):
        """标记「已生成文档」并按 task_id 绑定文档路径（P1-1/P1-4）。存相对路径（可迁移）。"""
        try:
            from plugins.storage.service import to_rel
            t = self._find_task(task_id)
            extra = {**((t.extra if t is not None else {}) or {}), "has_doc": True}
            if path:
                extra["doc_path"] = to_rel(path)
            if t is not None:
                t.extra = extra
            self.db.upsert_task({"task_id": str(task_id), "extra": extra},
                                only=("extra",))
        except Exception:
            pass

    # ---------- 答题（需求5/6/9） ----------
    def solve_task(self, task_id: str, log: Callable[[str], None] | None = None,
                   on_done=None, force_full_accuracy: bool = False):
        """自动作答。

        正确率不再"每题掷骰子"，而是**整卷按目标正确率抽签**：
        先把所有题答对（这就是"正确答案"），再按难度加权挑出若干题故意答错，
        真答案存进 `Answer.true_value`（核对框可一键还原）。
        正确率旋钮：`humanize.target_accuracy`（1.0 = 全对，默认）。

        注意：**本函数跑在工作线程，禁止在这里弹任何 UI**
        （历史教训：曾用回调在工作线程里 QEventLoop 弹模态框 → 界面直接未响应）。
        """
        def work():
            task = self._find_task(task_id)
            if not task:
                raise ValueError("任务不存在: " + task_id)
            self._set_progress("正在作答《%s》" % str(task.title)[:16], "")   # P1-3
            materials = task.extra.get("materials") or self.fetch_materials(task, log=log)
            if not task.questions:
                if log:
                    log("抓取页面题目…")
                task.questions = self._fetch_questions(task, log=log)
            if not task.questions and materials:
                if log:
                    log("页面无题目，从附件材料(PPT等)解析题目…")
                task.questions = self._questions_from_materials(materials, log=log)
            if not task.questions:
                why = getattr(self, "_fetch_error", "") or "页面上没有题目"
                raise ValueError(
                    "未抓到题目：%s。可人工打开作业页，或用「生成报告」处理文档类作业。" % why)
            try:
                self.db.replace_questions(task_id, [self._q_row(q) for q in task.questions])
            except Exception:
                pass
            self._refine_type_by_questions(task)   # 题目构成比标题可靠：顺手纠正类型
            # 生效值按「全局 → 课程 → 本作业」解析（右键步骤配置写的就是本作业层）
            _ovr = self.effective_overrides(task, sections=("humanize", "solver", "llm"))
            # 临期兜底不接受"整卷正确率"的故意改错：都到最后十分钟了，
            # 再按 85% 故意答错几题毫无意义。只覆盖 target_accuracy，其它照常。
            if force_full_accuracy:
                _ovr = self._force_full_accuracy_override(_ovr)
            _do_recheck = bool(self.effective("solver", "recheck", task=task, default=True))
            if _ovr:
                if log:
                    log("本次按作用域生效：%s" % self._scope_note(task))
            answers = self.solver.solve_task(
                task.questions, course=task.course_name, log=log,
                context=materials or "",
                progress=lambda i, n: self._set_progress(progress="%d/%d" % (i, n)),
                recheck=_do_recheck, overrides=_ovr,
                on_answer=lambda a: self._save_answer_safe(task_id, a, log))
            # 二轮补答：首轮 missing（失败/留空）的题换 strict 模式再答一次（低置信也给答案，核对框标红）
            missing_qids = {str(a.qid) for a in answers if getattr(a, "source", "") == "missing"}
            missing = [q for q in task.questions if str(q.qid) in missing_qids]
            if missing and self.effective("solver", "retry_unanswered", task=task, default=True):
                if log:
                    log("首轮未答 %d 题，二轮补答（不再留空，低置信答案会在核对框标红）…" % len(missing))
                retry_answers = self.solver.solve_task(
                    missing, course=task.course_name, log=log,
                    context=materials or "", accept_uncertain=True,
                    progress=lambda i, n: self._set_progress(progress="%d/%d" % (i, n)),
                    overrides=_ovr,
                    on_answer=lambda a: self._save_answer_safe(task_id, a, log))
                # 用二轮结果覆盖首轮的 missing 占位
                by_qid = {str(a.qid): a for a in answers}
                for a in retry_answers:
                    by_qid[str(a.qid)] = a
                answers = list(by_qid.values())
            n_done = sum(1 for a in answers if getattr(a, "source", "") != "missing")
            if log:
                log("作答完成：成功 %d/%d 题，未答 %d 题（可在「核对答案」补填）" % (
                    n_done, len(task.questions), len(task.questions) - n_done))
                # 可靠度/题面完整度汇总：把"哪些题不能信"直接说清楚（别只看置信度数字）
                try:
                    # 复用核对界面的同一套取法（新字段 reliability，兼容塞在 raw 里的旧形态）
                    from plugins.review.service import _rel_payload

                    def _rel(x):
                        r = _rel_payload(x)
                        if isinstance(r.get("reliability"), dict):
                            r = r["reliability"]
                        return r if isinstance(r, dict) else {}
                    risky = [(a, _rel(a)) for a in answers]
                    high = [a.qid for a, rel in risky if float(rel.get("trust") or 1) < 0.45]
                    humanized = [a.qid for a in answers if getattr(a, "source", "") == "humanized"]
                    incomplete = [a.qid for a, rel in risky
                                  if (rel.get("flags") or []) and rel.get("complete") is False]
                    if high:
                        log("可靠度低（%d 题，题面疑点或答案不匹配）：%s%s"
                            % (len(high), "、".join(str(x) for x in high[:12]),
                               " …" if len(high) > 12 else ""))
                    if incomplete:
                        log("题面信息缺失（%d 题）：%s%s"
                            % (len(incomplete), "、".join(str(x) for x in incomplete[:12]),
                               " …" if len(incomplete) > 12 else ""))
                    if humanized:
                        correct = ["%s→%s" % (a.true_value, a.value) for a in answers
                                   if getattr(a, "source", "") == "humanized"]
                        log("按整卷正确率设定故意答错（%d 题，核对框可一键还原正确答案）：%s%s"
                            % (len(humanized), "、".join(correct[:8]),
                               " …" if len(correct) > 8 else ""))
                except Exception:
                    pass
            # 持久化排障日志：文件日志以前只记异常，作答失败原因不落盘，
            # 事后无法回答"为什么 30 题一条都没答出来"。这里按失败原因归类写盘。
            try:
                if n_done == 0 and answers:
                    import collections
                    why = collections.Counter(
                        str(getattr(a, "rationale", "") or "（未记录原因）")[:60] for a in answers)
                    self._event_log.append(
                        "solve 全部未答（%d 题）。按原因归类：" % len(answers)
                        + "；".join("%s ×%d" % (k, v) for k, v in why.most_common(5)),
                        level="warn")
                elif n_done < len(answers):
                    reasons = "；".join(sorted({str(getattr(a, "rationale", "") or "")[:40]
                                                for a in answers
                                                if getattr(a, "source", "") == "missing"}))
                    self._event_log.append(
                        "solve 部分未答 %d/%d 题。原因：%s" % (len(answers) - n_done, len(answers),
                                                            reasons[:300]), level="info")
            except Exception:
                pass
            if n_done > 0:
                self.set_stage(task_id, "answered")   # P1-1：已作答(未核对)
            return answers
        self._run(work, on_done, "solve")

    def _save_answer_safe(self, task_id: str, a, log=None):
        """逐题即时落库（作答中途崩溃也不丢已产出的答案）。"""
        try:
            self.db.save_answer(task_id, a.to_dict())
        except Exception as e:
            if log:
                try:
                    log("答案落库失败(已继续): " + str(e)[:80])
                except Exception:
                    pass

    @staticmethod
    def _q_row(q: Question) -> dict:
        return {"qid": q.qid, "content": q.content, "qtype": int(q.qtype.value),
                "options": q.options, "blanks": q.blanks, "score": q.score, "raw": q.raw}

    # ---------- 答题页打开/抓题 ----------
    def _open_work_page(self, task: Task, log=None) -> Filler:
        """打开作业答题页（多层 iframe 感知），必要时点「去做作业」入口。"""
        filler = Filler(self.browser, self.hz, self.cfg.selectors)
        page = self.browser.page
        if task.url:
            page.goto(task.url, wait_until="domcontentloaded", timeout=30000)
        time.sleep(2)
        fr = filler._work_frame()
        if fr is None:
            # 有的入口先进作业详情页，需要点按钮才进答题页
            for label in ("去做作业", "开始答题", "去答题", "开始作业", "立即去做", "去作答"):
                try:
                    el = page.query_selector("text=" + label)
                    if el and el.is_visible():
                        el.click(timeout=3000)
                        if log:
                            log("点击入口「" + label + "」进入答题页…")
                        time.sleep(3)
                        break
                except Exception:
                    continue
        for _ in range(6):
            fr = filler._work_frame()
            if fr is not None:
                return filler
            time.sleep(1)
        raise ValueError("未进入答题页（未找到题目/表单）。可勾选「显示浏览器」后人工打开作业页")

    def _parse_blocks(self, fr, log=None) -> list[Question]:
        """答题页 frame → 题目列表（**不导航、不落库**，供抓题与扫描补齐共用）。

        失败原因记在 `self._fetch_error`：解析全丢要能说出是哪一步，
        不能整卷静默变 0（用户看到的就是"爬不到"）。
        """
        filler = Filler(self.browser, self.hz, self.cfg.selectors)
        blocks = filler.question_blocks(fr)
        if log:
            log("题目块 " + str(len(blocks)) + " 个")
        questions: list[Question] = []
        self._fetch_failed = 0
        for i, b in enumerate(blocks):
            q = self._parse_question_block(b, str(i), fr=fr)
            if q:
                questions.append(q)
            else:
                # 单题解析被 `except: return None` 吞了——计数，别整卷静默变 0
                self._fetch_failed += 1
        if self._fetch_failed:
            self._fetch_error = ("%d/%d 个题目块解析失败（页面结构可能变了）"
                                 % (self._fetch_failed, len(blocks)))
            if log:
                log(self._fetch_error)
        elif not questions:
            self._fetch_error = "页面上没有找到题目块（找到 %d 个）" % len(blocks)
        return questions

    def _fetch_questions(self, task: Task, log=None) -> list[Question]:
        """打开作业页抓题（会导航）。

        失败**必须留下原因**：以前 catch 里只 `log()` 一句（GUI 内存日志，不落盘），
        上层再统一报"页面上没抓到题目"，用户看到的就是"点了没反应/爬不到"，
        真原因（未进入答题页 / 报告类本来就没有在线题目）被吞掉。
        现在把原因记在 `self._fetch_error`，由 `fetch_questions_for`/`auto_solve`
        透传到界面与 app.log。
        """
        questions: list[Question] = []
        self._fetch_error = ""
        self._fetch_failed = 0
        try:
            self.ensure_browser()
            filler = self._open_work_page(task, log=log)
            questions = self._parse_blocks(filler._work_frame(), log=log)
            if not questions and log:
                log("未匹配到题目，已保存调试图")
                self.browser.screenshot("debug_questions")
        except Exception as e:
            self._fetch_error = str(e)
            if log:
                log("抓题出错: " + str(e))
        return questions

    def _harvest_on_open_page(self, task: Task, log=None, wait_s: float = 8.0) -> list[Question]:
        """在**已经打开**的页面上等答题表单出现并抓题（不再 goto）。

        扫描后的"顺手抓内容"走这里：`auto_classify_tasks` 本来就已经把页面
        打开采样识别了，再导航一次纯属浪费（每条约多 2~4 秒）。
        """
        self._fetch_error = ""
        self._fetch_failed = 0
        try:
            filler = Filler(self.browser, self.hz, self.cfg.selectors)
            deadline = time.time() + max(0.0, float(wait_s))
            fr = filler._work_frame()
            while fr is None and time.time() < deadline:
                if self._cancelled():
                    return []
                time.sleep(0.4)
                fr = filler._work_frame()
            if fr is None:
                self._fetch_error = "未进入答题页（未找到题目/表单）"
                return []
            return self._parse_blocks(fr, log=log)
        except Exception as e:
            self._fetch_error = str(e)[:200]
            return []

    def fetch_questions_for(self, task_id: str, log: Callable[[str], None] | None = None,
                            on_done=None):
        """单独重抓某个任务的题目（核对界面「题目信息缺失」时的自愈入口）。

        走浏览器线程（_run），完成后回调 (ok, questions)；失败回 (False, 错误文本)。
        页面上的题目会覆盖落库（与作答前的抓题口径完全一致）。
        """
        def work():
            task = self._find_task(task_id)
            if task is None:
                raise ValueError("任务不存在: " + task_id)
            self._ensure_logged_in(log=log)
            qs = self._fetch_questions(task, log=log)
            if not qs:
                why = getattr(self, "_fetch_error", "") or "可能任务已过期/需要重新登录"
                raise ValueError("页面上没抓到题目：%s" % why)
            task.questions = qs
            try:
                self.db.replace_questions(task_id, [self._q_row(q) for q in qs])
            except Exception as e:
                if log:
                    log("题目落库失败(已继续): " + str(e)[:80])
            if log:
                log("已重新抓取 %d 道题（含选项），可继续核对" % len(qs))
            return qs
        self._run(work, on_done, "fetch_questions")

    def _save_qimg(self, data: bytes, idx: str, n: int) -> str:
        """保存题目原图到 data/qimg/，返回路径（供审查框对照）。"""
        try:
            import os, hashlib
            d = os.path.join("data", "qimg")
            os.makedirs(d, exist_ok=True)
            fn = os.path.join(d, "q" + str(idx) + "_" + str(n) + "_" + hashlib.md5(data).hexdigest()[:8] + ".png")
            with open(fn, "wb") as f:
                f.write(data)
            return fn
        except Exception:
            return ""

    # ---------- 选项解析（题干/选项分离的唯一出处） ----------
    @staticmethod
    def _norm_opt_text(s: str) -> str:
        """选项文本规范化：换行/连续空白折叠成单空格（多行选项拼题时不打乱结构）。"""
        import re
        return re.sub(r"[\s\u00a0\u3000]+", " ", str(s or "")).strip()

    def _parse_options(self, b) -> list:
        """题目块 → [{"label","key","text"}, ...]。

        超星页面：div.answerBg > span.num_option[data=真实键](显示字母) + div.answer_p(选项正文)。
        label 一律取页面【显示字母】（data 键因选项乱序可能与显示字母不一致，回填按显示字母匹配）；
        页面没给字母时按 A/B/C… 顺序补，保证题干里选项可读、answer_clean 的字母集合可用。
        """
        import re
        opts = []
        els = []
        try:
            els = b.query_selector_all(".answerBg") or []
        except Exception:
            els = []
        for el in els:
            try:
                key = lab = ""
                sp = el.query_selector(".num_option") or el.query_selector(".num_option_dx")
                if sp:
                    key = (sp.get_attribute("data") or "").strip()
                    lab = (sp.inner_text() or "").strip()
                ap = el.query_selector(".answer_p")
                ot = ((ap.inner_text() if ap else "") or (el.inner_text() if not ap else "") or "").strip()
                ot = self._norm_opt_text(ot)
                if ot:
                    opts.append({"label": lab, "key": key, "text": ot})
            except Exception:
                continue
        if not opts:
            try:
                for el in b.query_selector_all(self.cfg.selectors["question_option"]):
                    ot = self._norm_opt_text(el.inner_text())
                    if ot and len(ot) < 200:
                        opts.append({"label": "", "key": "", "text": ot})
            except Exception:
                opts = []
        out = []
        for i, o in enumerate(opts):
            lab = str(o.get("label") or "").strip() or chr(ord("A") + i)
            text = str(o.get("text") or "").strip()
            # 页面把字母写进选项正文里（"A. 甲"）→ 剥掉前缀，只留纯文本
            m = re.match(r"^([A-Za-z])\s*[\.、,，:：)）]\s*(\S.*)$", text)
            if m and m.group(1).upper() == lab.upper():
                text = m.group(2).strip()
            out.append({"label": lab, "key": o.get("key") or "", "text": text})
        return out

    @classmethod
    def _options_text(cls, options: list) -> str:
        return "\n".join(
            (str(o.get("label") or "").strip() + ". " if str(o.get("label") or "").strip() else "")
            + str(o.get("text") or "").strip()
            for o in (options or []) if str(o.get("text") or "").strip())

    @classmethod
    def _with_options(cls, stem: str, options: list) -> str:
        """题干 + 选项 → 完整题目文本（content = 题干 + 选项，只在此处拼一次）。

        题干取自「整块文本 - .stem_answer/.qtDetail/.answerBg/textarea」，
        正常页面选项区已整块剥掉，这里追加不会重复。
        少数页面选项不在 .stem_answer 里（整块文本已自带选项）→ 检测到就不再追加，
        保证任何页面下 content 里选项都恰好一次（否则提示词/核对单里选项会翻倍）。
        """
        stem = str(stem or "").rstrip()
        ot = cls._options_text(options)
        if not ot:
            return stem
        heads = [l.strip() for l in ot.splitlines() if l.strip()]
        tail = [l.strip() for l in stem.splitlines() if l.strip()][-len(heads):]
        if tail and tail == heads:      # 题干末尾已经是同一段选项 → 不重复追加
            return stem
        return (stem + "\n" + ot).strip()

    def _parse_question_block(self, b, idx: str, fr=None) -> Optional[Question]:
        try:
            # 题干 = 整块文本 - 选项/作答区（简答题题干不在 h3，在正文）
            text = ""
            try:
                text = (b.evaluate("""el => {
                    const c = el.cloneNode(true);
                    c.querySelectorAll('.stem_answer,.qtDetail,.answerBg,textarea,script,style,.ans-formula-moudle').forEach(n => n.remove());
                    return (c.innerText || '').trim();
                }""") or "").strip()
            except Exception:
                text = ""
            if not text:
                h3 = b.query_selector("h3.mark_name") or b.query_selector("h3")
                text = (((h3.inner_text() if h3 else "") or "").strip() or (b.inner_text() or "").strip())
            # 抓取题目图片：始终保存原图供人工核对；OCR 可用时逐图识别文字
            img_text = ""
            img_files = []
            img_ocr = {}
            try:
                from plugins.document.service import ocr_bytes, ocr_available
                _do_ocr = ocr_available()
                seen = set()
                for im in b.query_selector_all("img")[:8]:
                    try:
                        src = (im.get_attribute("src") or im.get_attribute("data-original") or "").strip()
                        if not src or src in seen:
                            continue
                        low = src.lower()
                        if any(k in low for k in ("popclose", "logo", "/head/", "close", "arrow", "spacer", ".gif")):
                            continue
                        seen.add(src)
                        data = b""
                        try:
                            resp = self.browser.page.request.get(src, timeout=15000)
                            if resp is not None and resp.ok:
                                data = resp.body()
                        except Exception:
                            data = b""
                        if not data:
                            try:
                                data = im.screenshot()
                            except Exception:
                                data = b""
                        t = ""
                        if data:
                            fn = self._save_qimg(data, idx, len(img_files))
                            if fn:
                                img_files.append(fn)
                            if _do_ocr:
                                try:
                                    t = ocr_bytes(data, suffix=".png")
                                except Exception:
                                    t = ""
                            if fn and t.strip():
                                img_ocr[fn] = t.strip()
                        if t.strip():
                            img_text += t.strip() + chr(10)
                    except Exception:
                        pass
            except Exception:
                pass
            if not text and not img_text:
                return None
            stem = text.strip()             # 题干页面原文（含 OCR 合并文本）
            if img_text:
                text = (stem + chr(10) + "[图片题]" + chr(10) + img_text.strip()).strip()
                stem = text
            qt = QuestionType.UNKNOWN
            _tn = (b.get_attribute("typename") or "") or text
            if "多选" in _tn:
                qt = QuestionType.MULTI
            elif "单选" in _tn:
                qt = QuestionType.SINGLE
            elif "判断" in _tn or "对错" in _tn:
                qt = QuestionType.JUDGE
            elif "填空" in _tn or ("___" in text):
                qt = QuestionType.FILL
            elif "简答" in _tn or "论述" in _tn:
                qt = QuestionType.SHORT
            # 页面上的选项：既进 q.options（回填/清洗按显示字母匹配），也拼进 content
            # （题干 + 选项才是一道完整题目；只此一处拼接，别处勿再拼）
            options = self._parse_options(b)
            if options:
                text = self._with_options(text, options)
            blanks = text.count("（") + text.count("(") if qt == QuestionType.FILL else 0
            # 记录超星页面上的题 id 与题型码，供回填(filler)精确定位
            dom_qid = (b.get_attribute("data") or "").strip()
            if not dom_qid:
                _bid = (b.get_attribute("id") or "").strip()
                dom_qid = _bid[len("question"):] if _bid.startswith("question") else _bid
            cx_type = -1
            blank_count = 0
            if dom_qid and fr is not None:
                try:
                    _t = fr.evaluate("(qid) => { const el = document.getElementById('answertype' + qid);"
                                     " return el ? (el.value || '') : ''; }", dom_qid)
                    cx_type = int(_t) if str(_t).strip().isdigit() else -1
                except Exception:
                    cx_type = -1
                try:
                    blank_count = int(fr.evaluate(
                        "(qid) => { const el = document.querySelector('input[name=\"tiankongsize' + qid + '\"]');"
                        " return el ? parseInt(el.value || '0') : 0; }", dom_qid) or 0)
                except Exception:
                    blank_count = 0
            # 填空数以页面 tiankongsize 为准（数题干括号不可靠，OCR 题尤甚）
            if qt == QuestionType.FILL and blank_count > 0:
                blanks = blank_count
            return Question(qid=idx, content=text, qtype=qt, options=options,
                            blanks=max(blanks, 1),
                            raw={"img_files": list(img_files), "img_ocr": dict(img_ocr),
                                 "stem": stem, "ocr_text": img_text.strip(),
                                 "dom_qid": dom_qid, "cx_type": cx_type,
                                 "blank_count": blank_count})
        except Exception:
            return None

    # ---------- 回填与提交（补全「作答→提交」链路） ----------
    def load_answers(self, task_id: str) -> list[Answer]:
        out = []
        for d in self.db.list_answers(task_id):
            try:
                out.append(Answer(qid=str(d.get("qid", "")), value=d.get("value"),
                                  confidence=float(d.get("confidence") or 0),
                                  source=d.get("source", "llm"),
                                  rationale=d.get("rationale", ""),
                                  raw=d.get("raw"),
                                  true_value=d.get("true_value"),
                                  reliability=d.get("reliability") or {}))
            except Exception:
                continue
        out.sort(key=lambda a: (len(a.qid), a.qid))
        return out

    def save_answers(self, task_id: str, answers: list):
        for a in answers:
            d = a.to_dict() if hasattr(a, "to_dict") else dict(a)
            try:
                self.db.save_answer(task_id, d)
            except Exception:
                pass

    def load_questions(self, task_id: str) -> list[Question]:
        """读题目：按题号【数值】排序返回（"10" 不能排在 "2" 前面，否则与答案错位）。"""
        from kernel.models import qid_sort_key
        out = []
        for d in self.db.list_questions(task_id):
            try:
                out.append(Question(
                    qid=str(d.get("qid", "")), content=d.get("content") or "",
                    qtype=QuestionType(int(d.get("qtype", -1))),
                    options=d.get("options") or [], blanks=int(d.get("blanks") or 0),
                    score=float(d.get("score") or 0), raw=d.get("raw") or {}))
            except Exception:
                continue
        out.sort(key=lambda q: qid_sort_key(q.qid))
        return out

    def fill_task(self, task_id: str, answers: list | None = None, submit: bool = False,
                  log: Callable[[str], None] | None = None, on_done=None,
                  confirm_overwrite: bool = False, skip_refill: bool = False):
        """把答案回填到答题页并保存草稿；submit=True 时继续点提交。

        注意：submit=True 只应由用户显式确认后调用（GUI「确认提交」按钮）。
        confirm_overwrite=False（默认）时若页面已有作答，返回 need_confirm 报告
        （含页面原答案快照），等用户确认覆盖后带 confirm_overwrite=True 重跑（P1-4）。
        skip_refill=True（P1-5：草稿新鲜）时跳过重复回填，直接走提交。
        """
        def work():
            task = self._find_task(task_id)
            if not task:
                raise ValueError("任务不存在: " + str(task_id))
            self._set_progress(("正在提交《%s》" if submit else "正在回填《%s》") % str(task.title)[:16], "")
            ans = list(answers) if answers else self.load_answers(task_id)
            if not ans and not skip_refill:
                raise ValueError("没有已生成的答案：先点「自动作答」")
            self.ensure_browser()
            self._ensure_logged_in(log)
            filler = self._open_work_page(task, log=log)
            questions = (task.questions or []) or self.load_questions(task_id)
            if skip_refill:
                # P1-5：草稿新鲜（刚回填过）→ 跳过重复回填，直接提交
                if log:
                    log("草稿新鲜：跳过重复回填，直接提交")
                report = {"ok": True, "refilled": False, "filled": 0,
                          "failed": [], "skipped": []}
                snap = {"count": 0, "values": []}
            else:
                # P1-4：覆盖前检测页面已有作答 → 快照 + 需用户确认
                snap = filler.snapshot_existing()
                if snap.get("count", 0) > 0 and not confirm_overwrite:
                    if log:
                        log("页面上已有 %d 题作答，回填将覆盖它们（等待确认）" % snap["count"])
                    return {"ok": False, "need_confirm": True, "page_before": snap,
                            "submit": submit, "task_id": task_id,
                            "filled": 0, "failed": [], "skipped": []}
                shot_dir = os.path.join(str(BASE_DIR), "data", "qfill",
                                        "%s_%s" % (task_id, time.strftime("%Y%m%d_%H%M%S")))
                report = filler.fill(questions, ans, log=log, shot_dir=shot_dir)
                report["shot_dir"] = shot_dir
            if snap.get("count", 0) > 0:
                # 页面原答案存入回填报告快照（覆盖也可追溯）
                report["page_before"] = snap
                try:
                    os.makedirs(shot_dir, exist_ok=True)
                    p = os.path.join(shot_dir, "page_before.json")
                    with open(p, "w", encoding="utf-8") as f:
                        json.dump(snap, f, ensure_ascii=False, indent=2)
                    report["page_before_file"] = p
                except Exception:
                    pass
            if not report.get("ok"):
                return report
            report["task_id"] = task_id
            if submit:
                sr = filler.submit(log=log)
                report["submit"] = sr
                if sr.get("submitted"):
                    old = task.status
                    try:
                        task.status = TaskStatus.SUBMITTED
                        self.db.upsert_task({"task_id": str(task_id), "status": "submitted"},
                                            only=("status",))
                    except Exception:
                        pass
                    self.set_stage(task_id, "submitted_pending")   # P1-1：已提交(待确认)
                    # 提交后自动确认平台完成状态（30s/2min/5min/15min 递进，确认即停）
                    try:
                        self.watcher.watch_confirm(task)
                    except Exception:
                        pass
                    self._notify_status({str(task_id): (old, TaskStatus.SUBMITTED)})
                elif sr.get("unconfirmed"):
                    # 已点提交但未获确认：如实反映"待确认"，并让监视器跟进平台状态
                    self.set_stage(task_id, "submitted_pending")   # P1-1
                    try:
                        self.watcher.watch_confirm(task)
                    except Exception:
                        pass
            else:
                report["save"] = filler.save_draft(log=log)
                if report.get("ok"):
                    self.set_stage(task_id, "filled")   # P1-1：已回填(草稿已存)
            try:
                self.browser.screenshot("fill_result")
            except Exception:
                pass
            return report
        self._run(work, on_done, "fill")

    def resume_submit(self, task_id: str, log: Callable[[str], None] | None = None, on_done=None):
        """人工过完验证码后继续提交：不重复点「提交」，只补确认弹层并等结果。"""
        def work():
            task = self._find_task(task_id)
            if not task:
                raise ValueError("任务不存在: " + task_id)
            self.ensure_browser()
            filler = Filler(self.browser, self.hz, self.cfg.selectors)
            sr = filler.submit(log=log, timeout=60, resume=True)
            if sr.get("submitted"):
                old = task.status
                try:
                    task.status = TaskStatus.SUBMITTED
                    self.db.upsert_task({"task_id": str(task_id), "status": "submitted"},
                                        only=("status",))
                except Exception:
                    pass
                self.set_stage(task_id, "submitted_pending")   # P1-1：已提交(待确认)
                try:
                    self.watcher.watch_confirm(task)
                except Exception:
                    pass
                self._notify_status({str(task_id): (old, TaskStatus.SUBMITTED)})
            elif sr.get("unconfirmed"):
                self.set_stage(task_id, "submitted_pending")   # P1-1
                try:
                    self.watcher.watch_confirm(task)
                except Exception:
                    pass
            return sr
        self._run(work, on_done, "resume_submit")

    # ---------- 实验报告（需求5） ----------
    def _experiment_report_context(self, task) -> tuple:
        """读 task.extra 里的结构化实验结果 → (给 prompt 的清单文本, 实验自带章节)。

        失败一律返回空值：报告不能因为实验数据读不出来就写不了。
        """
        try:
            extra = dict(getattr(task, "extra", None) or {})
            eid = str(extra.get("experiment_id") or "")
            if not eid:
                return "", []
            from plugins.experiment.catalog import catalog
            from plugins.reportfacts.runner import build_report_context
            spec = catalog.get(eid)
            return (build_report_context(extra, spec=spec),
                    list(getattr(spec, "report_sections", None) or []))
        except Exception:
            return "", []

    def gen_lab_report(self, task_id: str, requirements: str = "", on_done=None):
        def work():
            task = self._find_task(task_id)
            if task is None:
                raise ValueError("任务不存在: " + str(task_id)
                                 + "（无任务上下文绝不裸写——否则标题变『实验报告』、素材/截图全丢）")
            title = task.title or "实验报告"
            course = task.course_name or ""
            req = requirements or title
            try:   # 署名块：姓名/学号 + 课表里的任课教师
                from plugins.profile.service import Profile
                ident = Profile().identity_block(course)
                if ident:
                    req = ident + chr(10) * 2 + req
            except Exception:
                pass
            # 素材必须用上（关联材料/材料库自动绑定/在线附件）——只按标题写必然空泛
            auto_bound = ""
            if task:
                try:
                    # 材料库：通用材料（每次实验复用的 Word）+ 实验专属材料（一实验一份 PPT）
                    auto_bound = self._matlib_auto_bind(task)
                except Exception:
                    auto_bound = ""
            mats = (task.extra.get("materials") if task else "") or ""
            if not mats and task:
                mats = self.fetch_materials(task) or ""
            if mats:
                req = (req + chr(10) * 2
                       + "【素材材料（PPT/Word/实验要求等）】原理、实验步骤据此撰写；"
                         "素材中确有的实验数据可引用并注明来源；素材没有的实测结果"
                         "（抓包数据/地址/读数等）必须写「（此处需补充：…）」占位，"
                         "禁止虚构。" + chr(10) + mats)
            else:
                req = (req + chr(10) * 2
                       + "（注意：暂无素材材料。凡需实验数据/材料细节而素材未提供之处，"
                         "请写「（此处需补充：…）」占位，绝不编造具体数据或步骤。）")
            sres = (task.extra.get("server_output") if task else "") or ""
            if sres:
                req = req + chr(10) * 2 + "【服务器实验结果/数据】" + chr(10) + sres
            # 结构化实验结果（实测数据清单/自动作答/证据截图）注入 prompt——
            # 旧链路只喂了摊平的 server_output，experiment_run 里的结构化字段无人读取
            exp_ctx, exp_sections = self._experiment_report_context(task)
            if exp_ctx:
                sres = (sres + chr(10) * 2 + exp_ctx) if sres else exp_ctx
                req = req + chr(10) * 2 + exp_ctx
            req = self._append_user_prompt(req, task)   # 用户特别要求最优先
            # 模板（显式指定 > 范本 > 关联材料 > 课程规则 > 模板库关键词 > 通用）
            tpl = self._find_template(task)
            _tpl_note = self._template_note()
            _tpl_warn = self._template_rule_warn()
            try:   # 落盘，事后能回答"这份报告套的是哪个模板"
                self._event_log.append(
                    "报告模板：%s" % ((_tpl_note or os.path.basename(tpl)) if tpl
                                      else "未指定（按内置版式生成）；" + (_tpl_note or "")),
                    level="info")
                if _tpl_warn:
                    self._event_log.append("模板规则：%s" % _tpl_warn, level="warn")
            except Exception:
                pass
            # 章节骨架：模板/范本里的章节逐字照用；其次用实验定义自带的章节；
            # 认不出才退回默认六章（此前 spec.report_sections 是死属性，从没人读）
            sections = (self._template_sections(tpl) or exp_sections
                        or self.LAB_SECTIONS)
            # —— 流水线：①理解材料(req 已含) → ③分章撰写(并行≤3)+逐章校订 ——
            try:
                out = self.writer.sectioned_report(course, title, req,
                                                   sections=sections,
                                                   facts=sres)
            except Exception as e:
                out = {"ok": False, "error": str(e)[:60]}
            if not (isinstance(out, dict) and out.get("ok")):
                out = self.writer.lab_report(course, title, req, sections=sections)
                if isinstance(out, dict):
                    _e = str(out.get("error") or "")
                    out["warnings"] = (out.get("warnings") or []) + [
                        "分章流水线未跑通，已回退整篇生成"
                        + ("：" + _e[:40] if _e else "")]
            if isinstance(out, dict) and out.get("ok"):
                md_path = str(out.get("path") or "")
                warns = ([("已自动关联材料库材料：" + auto_bound)] if auto_bound else [])
                if not tpl:
                    # 以前"命不中就用通用模板"是静默的；现在必须说出来，并给出指定入口
                    warns.append("未套用报告模板（按内置版式生成）。%s"
                                 "可在「报告模板管理」里给课程挂一条规则，"
                                 "或右键「步骤配置」→「显式指定报告模板」。" % (_tpl_note or ""))
                if _tpl_warn:
                    warns.append("模板规则：%s" % _tpl_warn)
                warns = warns + self._append_shots(task, md_path)   # 图先进 md
                warns = warns + self._append_material_images(task, md_path)   # 材料原图
                if warns:
                    out["warnings"] = (out.get("warnings") or []) + warns
                # 排版交付：Word（模板布局）+ 尽力 PDF；信息栏由脚本填值（AI 不参与）
                fields = self._profile_fields(course, title)
                exp = self._export_doc(md_path, meta={"header": self._header_line(course, task),
                                                      "info_rows": self._info_rows(course, title),
                                                      "info_fill": fields},
                                       template=tpl)
                if exp.get("docx"):
                    out["path_md"] = md_path
                    out["path"] = exp["docx"]
                    out["pdf"] = exp.get("pdf") or ""
                    self._mark_has_doc(task_id, exp["docx"])
                else:
                    self._mark_has_doc(task_id, md_path)
                if exp.get("msg"):
                    out["warnings"] = (out.get("warnings") or []) + [exp["msg"]]
                if exp.get("docx"):
                    # —— 3.9 检查格式：脚本体检（零 AI），问题清单回显给用户 ——
                    try:
                        from plugins.lab_report.writer import audit_docx
                        aok, issues = audit_docx(exp["docx"], fill=fields)
                        if issues:
                            out["warnings"] = (out.get("warnings") or []) + [
                                "格式体检发现 %d 处待处理：%s"
                                % (len(issues), "；".join(issues[:6]))]
                    except Exception:
                        pass
                    # —— 3.10 对照实测数据：正文有没有引用本次实验的真实数值 ——
                    # 只报"该引用却没引用"（缺失方向），避免"查编数字"的大量误报；
                    # 非实验类报告没有 experiment_run，这里自动无操作。
                    try:
                        from plugins.lab_report.writer import audit_facts
                        _fmap = ((getattr(task, "extra", None) or {})
                                 .get("experiment_run") or {}).get("facts") or {}
                        fa = audit_facts(exp["docx"], _fmap)
                        if fa.get("total"):
                            if fa["missing"]:
                                out["warnings"] = (out.get("warnings") or []) + [
                                    "实测数据核对：%d/%d 项已写入报告；未引用：%s"
                                    % (len(fa["found"]), fa["total"],
                                       "、".join(fa["missing"][:4]))]
                            else:
                                out["warnings"] = (out.get("warnings") or []) + [
                                    "实测数据核对：%d 项实测值已全部写入报告"
                                    % fa["total"]]
                    except Exception:
                        pass
                _miss = [k for k in ("姓名", "学号") if not fields.get(k)]
                if _miss:
                    out["warnings"] = (out.get("warnings") or []) + [
                        "『设置 → 资料』缺%s：模板信息栏对应字段留空，"
                        "填好资料后重新生成即可自动补上" % "、".join(_miss)]
                out["warnings"] = (out.get("warnings") or []) + [
                    "请核对『结果与分析』：实测数据仅来自素材/服务器输出，"
                    "缺失处是「（此处需补充）」占位——提交前请替换为你的真实实验数据"]
                if not mats:
                    out["warnings"] = (out.get("warnings") or []) + [
                        "未关联任何素材材料，报告仅依据标题/要求生成（内容可能空泛）——"
                        "建议先「关联材料」再重新生成"]
            return out
        self._run(work, on_done, "lab")

    # ---------- 附件材料（作业内容在PPT等附件里） ----------
    def plan_experiment(self, task_id: str, on_done=None):
        """LLM 从老师材料整理实验步骤指导（向导用），存 extra["experiment_plan"]。"""
        def work():
            task = self._find_task(task_id)
            if task is None:
                raise ValueError("任务不存在")
            mats = ((getattr(task, "extra", None) or {}).get("materials") or "")
            if not mats:
                mats = self.fetch_materials(task)
            mats = self._append_user_prompt(str(mats or ""), task)   # 特别要求也进步骤整理
            res = self.llm.plan_experiment(
                getattr(task, "course_name", "") or "",
                getattr(task, "title", "") or "", mats or "")
            plan = getattr(res, "data", None) if getattr(res, "ok", False) else None
            if not isinstance(plan, dict):
                # 兜底：从原始文本里抠 JSON（兼容只返回文本的实现）
                raw = getattr(res, "raw", "") or getattr(res, "text", "")
                if not (getattr(res, "ok", False) and raw):
                    raise RuntimeError(getattr(res, "error", "") or "分析老师材料失败")
                import re as _re
                m = _re.search(r"\{.*\}", raw, _re.S)
                if not m:
                    raise RuntimeError("材料分析结果格式异常")
                plan = json.loads(m.group(0))
            steps = plan.get("steps") or []
            if not steps:
                raise RuntimeError("未能从材料整理出实验步骤")
            task.extra = {**(getattr(task, "extra", None) or {}),
                          "experiment_plan": plan}
            self.db.upsert_task({"task_id": str(task_id), "extra": task.extra},
                                only=("extra",))
            return plan
        self._run(work, on_done, "plan_exp")

    def fetch_materials(self, task, log=None) -> str:
        try:
            self.ensure_browser()
            if task.url:
                self.browser.page.goto(task.url, wait_until="domcontentloaded", timeout=30000)
            time.sleep(2)
            paths = self._attachments(self.browser.page, log=log)
            if not paths:
                if log: log("未发现附件")
                return ""
            text = self._extract_many(paths)
            task.extra["materials"] = text
            from plugins.storage.service import to_rel
            task.extra["material_files"] = [to_rel(x) for x in paths]
            if log: log("附件内容已提取，约 " + str(len(text)) + " 字")
            return text
        except Exception as e:
            if log: log("附件处理出错: " + str(e))
            return ""

    # ---------- 页面级类型识别（"点开就能看出来"） ----------
    def inspect_task_type(self, task_id: str, on_done=None):
        """打开任务页采样（题目构成/提交方式/要求文本）→ 无手动类型时纠正并持久化。"""
        def work():
            task = self._find_task(task_id)
            if task is None:
                raise ValueError("任务不存在: " + str(task_id))
            self.ensure_browser()
            if task.url:
                self.browser.page.goto(task.url, wait_until="domcontentloaded", timeout=30000)
                time.sleep(2)
            from plugins.inspector.service import inspect_page
            info = inspect_page(self.browser.page)
            if not info.get("ok"):
                return {"ok": False, "error": "页面采样失败: " + str(info.get("error", ""))}
            signals = self._signal_summary(info)
            manual = str((task.extra or {}).get("manual_type") or "")
            if manual:
                # 报**手动指定的那个**类型，不是 task.task_type（那一列在手动指定后
                # 仍是 unknown）——否则用户看到"已有手动类型（未知）"，自相矛盾。
                _mlabel = next((tt.label for tt in TaskType if tt.value == manual),
                               manual)
                return {"ok": True, "note": "已有手动类型（%s），不覆盖" % _mlabel,
                        "signals": signals, "changed": False}
            old = task.task_type
            new = self.classifier.classify_inspection(info)
            if new == TaskType.UNKNOWN:
                new = self.classifier.classify_title(task.title or "")
            if new == TaskType.UNKNOWN:
                return {"ok": True, "note": "页面信号不足以定类，类型维持 %s" % old.label,
                        "signals": signals, "changed": False}
            task.extra = {**(task.extra or {}), "auto_type": new.value}   # 跨扫描持久
            try:
                self.db.upsert_task({"task_id": str(task_id), "extra": task.extra},
                                    only=("extra",))
            except Exception:
                pass
            changed = (new != old)
            if changed:
                task.task_type = new
            return {"ok": True, "changed": changed,
                    "old": old.value, "new": new.value, "signals": signals,
                    "note": ("类型已纠正: %s → %s（依据页面内容）" % (old.label, new.label))
                           if changed else ("类型确认: %s（依据页面内容）" % new.label)}
        self._run(work, on_done, "inspect_type")

    def _has_questions(self, task_id) -> bool:
        """库里已经有题目了吗？

        有 = 作业内容已经抓过。作业一旦布置下来基本不再改，所以**抓到一次就够了**：
        之后每次扫描这些任务连页面都不再打开。
        """
        try:
            return bool(self.db.list_questions(task_id))
        except Exception:
            return False

    def _online_content_possible(self, task: Task) -> bool:
        """这条件业页面上**可能**有在线题目吗？

        报告/上传类（"第七次(Socket编程)实践报告" 这种）页面上根本没有答题表单，
        抓必然失败、还白开一次页面 → 直接不抓；它们的内容在附件材料里。
        """
        try:
            if getattr(task, "task_type", TaskType.UNKNOWN) in (TaskType.LAB_REPORT,
                                                                TaskType.UPLOAD):
                return False
            tt = self.classifier.classify_title(getattr(task, "title", "") or "")
            return tt not in (TaskType.LAB_REPORT, TaskType.UPLOAD)
        except Exception:
            return True

    def auto_classify_tasks(self, task_ids=None, only_unknown=True, on_done=None,
                            log=None, with_content=False):
        """批量打开任务页识别作业形式（选择/填空/实验报告/上传/考试…）。

        为什么批量放在 controller 而不是 UI：浏览器只能在这个专用线程里用，
        逐个 `inspect_task_type` 会反复排队，且每次都重新 goto。
        这里**复用同一个已登录会话**，顺序访问每个任务页采样一次。

        - `task_ids` 为空 → 全部任务；
        - `only_unknown=True` → 只处理"还没定类"的（避免每次扫描都重新开网页）；
        - **不动手动类型**：用户在界面上改过的类型不会被覆盖；
        - `with_content=True` → 还没抓到题目的任务，**复用这次已经打开的页面**
          把题目解析入库（不二次导航）。作业布置后基本不变，第一次扫描抓到就够，
          之后这些任务连页面都不开。
        """
        def work():
            def say(m):
                if log:
                    try:
                        log(m)
                    except Exception:
                        pass
            ids = list(task_ids or [])
            if not ids:
                ids = [str(getattr(t, "task_id", "")) for t in (self.tasks or [])]
            if not ids:
                # 内存里没有（刚启动 / headless 调用）→ 从库里取。
                # 否则"批量识别"会**静默什么都不做**返回 checked=0（真实事故：
                # `python -m backend classify` 1.9 秒结束、一条没查）。
                try:
                    ids = [str(r.get("task_id")) for r in self.db.list_tasks()]
                except Exception:
                    ids = []
            ids = [i for i in ids if i]
            if not ids:
                return {"ok": True, "checked": 0, "changed": 0, "blocked": 0,
                        "results": [], "content_fetched": 0,
                        "content_questions": 0, "content_missing": 0}

            self.ensure_browser()
            self._ensure_logged_in(say)
            try:
                from plugins.inspector.service import inspect_page
            except Exception as e:
                return {"ok": False, "error": "页面采样模块不可用: %s" % e,
                        "checked": 0, "changed": 0, "blocked": 0, "results": [],
                        "content_fetched": 0, "content_questions": 0,
                        "content_missing": 0}

            results, changed, checked, failed, blocked = [], 0, 0, 0, 0
            got_content = content_n = missing_content = 0
            for i, tid in enumerate(ids):
                if self._cancelled():
                    say("已取消：类型识别中断（%d/%d）" % (i, len(ids)))
                    break
                task = self._find_task(tid)
                if task is None:
                    continue
                extra = getattr(task, "extra", None) or {}
                # 手动类型优先，绝不覆盖
                manual = str(extra.get("manual_type") or "")
                need_type = (not manual) and not (only_unknown
                                                 and str(extra.get("auto_type") or ""))
                # 顺手抓内容：只看"还没抓到题目 + 页面上可能有题"，与是否识别过类型无关
                # （老数据很可能识别过类型、却从没抓过内容）。
                need_content = (bool(with_content) and not self._has_questions(tid)
                                and self._online_content_possible(task))
                if not need_type and not need_content:
                    continue
                self._set_progress("识别作业形式" if need_type else "抓取作业内容",
                                   "%d/%d" % (i + 1, len(ids)))
                old = task.task_type
                try:
                    if task.url:
                        self.browser.page.goto(task.url,
                                               wait_until="domcontentloaded",
                                               timeout=30000)
                        time.sleep(1.2)
                    info = inspect_page(self.browser.page)
                    if not info.get("ok"):
                        failed += 1
                        results.append({"task_id": tid, "old": old.value,
                                        "new": old.value,
                                        "error": str(info.get("error") or "采样失败")})
                        continue
                    if info.get("blocked"):
                        # 页面本身打不开（无权限/需重新登录）——这是**失败**，
                        # 不是"识别不出来"。混成"信号不足"会把真原因吞掉，
                        # 用户看到的就是"识别没反应"（真实事故）。
                        blocked += 1
                        say("[%s] 页面打不开：%s（可能需要重新登录）"
                            % (str(task.title)[:16], info.get("blocked")))
                        results.append({"task_id": tid, "old": old.value,
                                        "new": old.value, "blocked": info.get("blocked"),
                                        "error": "页面打不开：%s" % info.get("blocked")})
                        continue
                    # ---- 顺手抓「作业内容」：复用这张已经打开的页面，不二次导航 ----
                    c_n = 0
                    if need_content:
                        qs = self._harvest_on_open_page(task, say)
                        if qs:
                            task.questions = qs
                            try:
                                self.db.replace_questions(
                                    tid, [self._q_row(q) for q in qs])
                            except Exception as e:
                                say("[%s] 作业内容落库失败: %s"
                                    % (str(task.title)[:16], str(e)[:80]))
                            c_n = len(qs)
                            got_content += 1
                            content_n += c_n
                            say("[%s] 已抓取作业内容：%d 题"
                                % (str(task.title)[:16], c_n))
                        else:
                            # 报告/上传类页面上本来没有题目：不算失败，只记原因备查
                            missing_content += 1
                    if not need_type:
                        results.append({"task_id": tid, "old": old.value,
                                        "new": old.value, "content": c_n,
                                        "content_note": "" if c_n else
                                        getattr(self, "_fetch_error", "")})
                        continue
                    checked += 1
                    new = self.classifier.classify_inspection(info)
                    if new == TaskType.UNKNOWN:
                        new = self.classifier.classify_title(task.title or "")
                    if new == TaskType.UNKNOWN:
                        results.append({"task_id": tid, "old": old.value,
                                        "new": old.value, "note": "页面信号不足",
                                        "content": c_n})
                        continue
                    # 保护：标题已明确是"报告/上传/考试"的，别被页面采样降级
                    title_type = self.classifier.classify_title(task.title or "")
                    conflict = ""
                    if (new != title_type
                            and title_type in (TaskType.LAB_REPORT, TaskType.UPLOAD,
                                               TaskType.EXAM)):
                        conflict = ("页面像是「%s」，标题表明是「%s」→ 按标题定"
                                    "（右键菜单可手动改）" % (new.label, title_type.label))
                        say("[%s] %s" % (str(task.title)[:16], conflict))
                        new = title_type
                    task.extra = {**extra, "auto_type": new.value}
                    self.db.upsert_task({"task_id": str(tid), "extra": task.extra},
                                        only=("extra",))
                    if new != old:
                        changed += 1
                    results.append({"task_id": tid, "old": old.value,
                                    "new": new.value, "changed": new != old,
                                    "note": conflict, "content": c_n})
                except Exception as e:
                    failed += 1
                    results.append({"task_id": tid, "old": old.value,
                                    "new": old.value, "error": str(e)[:120]})
            say("作业形式识别完成：检查 %d 个，纠正 %d 个，失败 %d 个%s"
                % (checked, changed, failed,
                   ("，页面打不开 %d 个" % blocked) if blocked else ""))
            if with_content:
                say("作业内容：新抓取 %d 条（共 %d 题），%d 条页面上没有在线题目"
                    % (got_content, content_n, missing_content))
            return {"ok": True, "checked": checked, "changed": changed,
                    "failed": failed, "blocked": blocked, "results": results,
                    "content_fetched": got_content, "content_questions": content_n,
                    "content_missing": missing_content}
        self._run(work, on_done, "auto_classify")

    @staticmethod
    def _signal_summary(info: dict) -> list:
        out = []
        try:
            for k, label in (("radio", "单选按钮"), ("checkbox", "多选框"),
                             ("textarea", "文本答题区"), ("text_input", "文本输入框"),
                             ("file_input", "文件上传入口"), ("select", "下拉选择")):
                n = int(info.get(k) or 0)
                if n:
                    out.append("%s × %d" % (label, n))
            body = str(info.get("body") or "")
            if body:
                out.append("要求文本 %d 字（%s…）" % (len(body), body.strip()[:24]))
        except Exception:
            pass
        return out

    def _refine_type_by_questions(self, task):
        """作答解析出题目后按题型纠正类型（无手动类型时）。"""
        try:
            if (getattr(task, "extra", None) or {}).get("manual_type"):
                return
            nt = self.classifier.classify_by_questions(task.questions or [])
            if nt != TaskType.UNKNOWN and nt != task.task_type:
                task.task_type = nt
        except Exception:
            pass

    # ---------- P1：本地材料关联（PPT/Word 等不在超星附件里的材料） ----------
    @staticmethod
    def list_materials(task) -> list:
        """已关联材料清单 [{file, exists}]。"""
        import re as _re
        extra = getattr(task, "extra", None) or {}
        out = []
        for x in (extra.get("material_files") or []):
            try:
                from plugins.storage.service import to_abs
                p = to_abs(str(x))
            except Exception:
                p = str(x)
            out.append({"file": os.path.basename(str(x)), "exists": os.path.exists(p)})
        return out

    def remove_materials(self, task_id: str, names: list, on_done=None):
        """移除已关联材料（文本段 + 文件记录一起删；names 传空=全部清空）。"""
        def work():
            task = self._find_task(task_id)
            if task is None:
                raise ValueError("任务不存在: " + str(task_id))
            import re as _re
            extra = {**(task.extra or {})}
            files = [str(x) for x in (extra.get("material_files") or [])]
            want = {str(n) for n in (names or [])}
            if not want:
                want = {os.path.basename(x) for x in files}   # 空=全清
            # 1) 文本里剥掉【材料：xxx】段
            mats = str(extra.get("materials") or "")
            if mats:
                parts = _re.split(r"\n{2,}(?=\u3010\u6750\u6599\uff1a)", mats)

                def _bname(p):
                    m = _re.match(r"【材料：([^】]+)】", (p or "").strip())
                    return m.group(1) if m else ""
                kept = [p for p in parts if _bname(p) not in want]
                mats = "\n\n".join(kept).strip()
            # 2) 文件记录里删
            left = [x for x in files if os.path.basename(x) not in want]
            removed = [os.path.basename(x) for x in files if os.path.basename(x) in want]
            extra["materials"] = mats
            extra["material_files"] = left
            task.extra = extra
            try:
                self.db.upsert_task({"task_id": str(task_id), "extra": extra},
                                    only=("extra",))
            except Exception:
                pass
            return {"ok": True, "removed": removed,
                    "note": "已移除 %d 个材料，剩余 %d 个（重新生成报告后生效）"
                            % (len(removed), len(left))}
        self._run(work, on_done, "remove_materials")

    def _attach_materials_work(self, task_id: str, paths: list, keep_files: bool = True) -> dict:
        """解析材料并关联到任务（同步）：attach_local_materials 与材料库自动绑定共用。

        keep_files=False → 轻量关联：只留提取的文字，不把原文件记进 material_files
        （配合 bind_course_files 用完即删，磁盘零残留）。"""
        task = self._find_task(task_id)
        if task is None:
            raise ValueError("任务不存在: " + str(task_id))
        details, texts = [], []
        plist = [str(x) for x in (paths or [])]
        # 追加合并：只放成功解析过的文件；同名的已关联过就跳过（补关联不重复不覆盖）
        done_names = {os.path.basename(str(x)) for x in
                      ((task.extra or {}).get("material_files") or [])}
        for p in plist:
            name = os.path.basename(p)
            if name in done_names:
                details.append({"file": name, "ok": True, "chars": 0,
                                "warn": "已关联过，跳过重复"})
                continue
            if not os.path.exists(p):
                details.append({"file": name, "ok": False, "chars": 0, "error": "文件不存在"})
                continue
            try:
                r = self._extract_file_cached(p)
                txt = (r.text or "").strip()
                if r.ok and txt:
                    texts.append("【材料：%s】\n%s" % (name, txt))
                    details.append({"file": name, "ok": True, "chars": len(txt),
                                    "warn": "; ".join(r.warnings or [])})
                else:
                    details.append({"file": name, "ok": False, "chars": len(txt),
                                    "error": (r.error or "无文本内容")})
            except Exception as e:
                details.append({"file": name, "ok": False, "chars": 0,
                                "error": str(e)[:120]})
        merged_new = "\n\n".join(texts).strip()
        if merged_new:
            extra = {**(task.extra or {})}
            old_mats = str(extra.get("materials") or "")
            ok_files = [p for p in plist
                        if any(d.get("ok") and d.get("file") == os.path.basename(p)
                               and not d.get("warn", "").startswith("已关联过")
                               for d in details)]
            extra["materials"] = (old_mats + (chr(10) * 2 if old_mats else "")
                                  + merged_new).strip()
            from plugins.storage.service import to_rel
            extra["material_files"] = [str(x) for x in
                                       (extra.get("material_files") or [])] \
                + ([to_rel(x) for x in ok_files] if keep_files else [])
            task.extra = extra
            try:
                self.db.upsert_task({"task_id": str(task_id), "extra": task.extra},
                                    only=("extra",))
            except Exception:
                pass
        ok_n = sum(1 for d in details if d.get("ok"))
        total = len(str((task.extra or {}).get("materials") or ""))
        return {"ok": bool(merged_new), "details": details, "total_chars": len(merged_new),
                "note": (("本次解析 %d/%d 份，累计 %d 字（与已有材料合并，跨扫描持久）"
                          % (ok_n, len(plist), total)) if merged_new
                         else "没有解析到新的可用文本，未改动任务材料")}

    def attach_local_materials(self, task_id: str, paths: list, on_done=None):
        """解析本地 PPT/Word/PDF/图片等，关联到任务并持久化（跨扫描保留）。

        返回 {ok, details:[{file, ok, chars, warn|error}], total_chars, note}。
        """
        def work():
            return self._attach_materials_work(task_id, paths)
        self._run(work, on_done, "attach_materials")

    # ---------- 材料库（一个实验一份材料，提前存好自动绑定） ----------
    def _matlib(self):
        if getattr(self, "matlib", None) is None:
            from plugins.materials.service import MaterialLibrary
            self.matlib = MaterialLibrary(self.db)
        return self.matlib

    def matlib_files(self) -> list:
        return self._matlib().files()

    def matlib_shared(self) -> list:
        return self._matlib().shared()

    def matlib_course_files(self, course_id) -> list:
        """某门课的课程材料（这门课每次作业都自动带上）。"""
        return self._matlib().course_files(course_id)

    def matlib_course_ids(self) -> list:
        return self._matlib().course_ids()

    def matlib_shared_for(self, task) -> list:
        """某任务实际会带的公共材料 = 课程材料 + 通用材料。"""
        cid = str(getattr(task, "course_id", "") or "")
        if not cid:
            cid = self.scopes.find_course_id(getattr(task, "course_name", "") or "") \
                if self.scopes else ""
        return self._matlib().shared_for(cid)

    def matlib_add(self, paths, shared: bool = False, course_id: str = "") -> dict:
        return self._matlib().add(paths, shared=shared, course_id=course_id)

    def matlib_remove(self, names) -> dict:
        return self._matlib().remove(names)

    def matlib_set_shared(self, names, shared: bool = True, course_id: str = "") -> dict:
        return self._matlib().set_shared(names, shared=shared, course_id=course_id)

    def matlib_best_match(self, task) -> str:
        """给任务找材料库里的『那一份』实验材料（歧义/低分 → ""，不乱绑）。"""
        hit = self._matlib().best_match(getattr(task, "title", "") or "",
                                        getattr(task, "course_name", "") or "")
        return hit[1] if hit else ""

    def _matlib_auto_bind(self, task) -> str:
        """自动绑定材料库 → 返回本次绑定的材料名（没绑返回 ""）。

        - 通用材料（每次实验复用的 Word/手册）：实验任务缺谁补谁；
        - 实验材料（一个实验一份的 PPT）：没绑过才按序号+关键词匹配。
        幂等：已关联过的不重复不覆盖。"""
        lib = self._matlib()
        # 公共材料 = 课程材料（这门课都用）+ 通用材料（所有课都用）
        shared = [str(x) for x in self.matlib_shared_for(task)]
        ex = getattr(task, "extra", None) or {}
        have = {os.path.basename(str(x)).lower()
                for x in (ex.get("material_files") or [])}
        shared_names = {os.path.basename(f).lower() for f in shared}
        own_bound = [x for x in (ex.get("material_files") or [])
                     if os.path.basename(str(x)).lower() not in shared_names]
        hit = "" if own_bound else self.matlib_best_match(task)
        is_lab = str(getattr(getattr(task, "task_type", None), "value", "")) == "lab_report"
        if not hit and not is_lab:
            return ""   # 非实验任务且匹配不到实验材料：公共材料也不乱撒
        need_shared = [f for f in shared if os.path.basename(f).lower() not in have]
        paths = need_shared + ([hit] if hit else [])
        if not paths:
            return ""
        r = self._attach_materials_work(str(task.task_id), paths)
        return "、".join(os.path.basename(p) for p in paths) if r.get("ok") else ""

    def matlib_bind_all(self, on_done=None):
        """材料库一键绑定：每个实验任务=通用材料+自己的那一份实验材料。"""
        def work():
            bound, untouched, failed = [], [], []
            for t in list(self.tasks):
                ex = getattr(t, "extra", None) or {}
                had = bool(str(ex.get("materials") or "").strip()
                           or ex.get("material_files"))
                try:
                    note = self._matlib_auto_bind(t)
                except Exception as e:
                    failed.append("%s：%s" % (str(getattr(t, "title", "") or t.task_id)[:20],
                                              str(e)[:60]))
                    continue
                if note:
                    bound.append((str(getattr(t, "title", "") or t.task_id), note))
                elif not had:
                    untouched.append(str(getattr(t, "title", "") or t.task_id))
            return {"ok": True, "bound": bound,
                    "unmatched": untouched, "failed": failed}
        self._run(work, on_done, "matlib_bind")

    # ---------- 课程『资料』直接关联（材料就在课程资料栏里，不必先下载） ----------
    def _course_for(self, task):
        """任务所属的 Course（内存课程列表找；找不到就造一个（url 稍后补））。"""
        cid = str(getattr(task, "course_id", "") or "")
        c = next((x for x in (self.courses or [])
                  if str(getattr(x, "course_id", "")) == cid), None)
        if c is not None:
            return c
        return Course(course_id=cid,
                      class_id=str(getattr(task, "class_id", "") or ""),
                      cpi=str(getattr(task, "cpi", "") or ""),
                      name=str(getattr(task, "course_name", "") or "课程"),
                      enc=str(getattr(task, "enc", "") or ""), url="")

    def course_materials(self, task_id: str, on_done=None):
        """列出任务所属课程『资料』栏目的文件（超星平台）。"""
        def work():
            task = self._find_task(task_id)
            if task is None:
                raise ValueError("任务不存在: " + str(task_id))
            self.ensure_browser()
            self._ensure_logged_in()
            course = self._course_for(task)
            if not getattr(course, "url", ""):
                self.courses = self.scanner.get_courses()   # 刷新拿课程直链
                course = self._course_for(task)
            files = self.scanner.get_course_files(course, log=self._course_log)
            return {"ok": True, "files": files}
        self._run(work, on_done, "course_files")

    def _course_log(self, msg: str):
        """课程资料链路的日志出口（以前这里没接日志，失败时零线索，只能靠猜）。"""
        try:
            self._event_log.append("[课程资料] " + str(msg))
        except Exception:
            pass

    def bind_course_files(self, task_id: str, names: list, to_library: bool = False,
                          shared: bool = False, keep_files: bool = True, on_done=None,
                          hrefs: dict | None = None, download_only: bool = False):
        """下载课程『资料』里的文件 → 关联本任务 / 存入材料库 / **只下载**。

        hrefs：清单阶段拿到的 {文件名: 链接或行信息}，用于直连下载（不必再找元素点）。
        keep_files=False（轻量关联）：提取文字后删掉下载的原文件，只留文字内容。
        存材料库时必须留原文件（库就是文件收藏），忽略该参数。
        download_only=True：**只下载**到 data/course_files，不解析、不关联——
        "把材料交给 DSH 写报告"就是这条路（不需要提取文字，也避免 .doc 解析失败）。"""
        def work():
            task = self._find_task(task_id)
            if task is None:
                raise ValueError("任务不存在: " + str(task_id))
            self.ensure_browser()
            self._ensure_logged_in()
            course = self._course_for(task)
            if not getattr(course, "url", ""):
                self.courses = self.scanner.get_courses()
                course = self._course_for(task)
            save_dir = BASE_DIR / "data" / "course_files"
            self._course_log("开始下载 %d 个文件：《%s》"
                             % (len(names or []), str(getattr(course, "name", ""))[:24]))
            results = self.scanner.download_course_files(
                course, names, save_dir, log=self._course_log, hrefs=hrefs)
            paths = [str(r.get("path")) for r in results if r.get("ok")]
            self._course_log("下载完成：成功 %d / 共 %d"
                             % (len(paths), len(results)))
            out = {"ok": bool(paths), "results": results,
                   "dir": str(save_dir), "paths": paths}
            if paths and download_only:
                # 只下载：文件已在 data/course_files，路径原样带回给界面/DSH
                out["download_only"] = True
                for p in paths:
                    self._course_log("已就位: " + str(p))
            elif paths and to_library:
                out["library"] = self.matlib_add(paths, shared=shared)
            elif paths:
                out["attach"] = self._attach_materials_work(str(task.task_id), paths,
                                                            keep_files=keep_files)
                if not keep_files:
                    # 轻量关联：文字已进任务，原文件用完即删
                    deleted = 0
                    for p in paths:
                        try:
                            os.remove(p)
                            deleted += 1
                        except Exception:
                            pass
                    out["deleted_files"] = deleted
            return out
        self._run(work, on_done, "course_bind")

    # ---------- P3：结果页截图（归档进报告） ----------
    def shot_result_page(self, task_id: str, url: str = "", on_done=None):
        """打开任务页/指定 URL 全页截图，存 data/ 并记入 task.extra["result_shots"]。"""
        def work():
            task = self._find_task(task_id)
            target = (url or "").strip() or (task.url if task else "")
            if not target:
                raise ValueError("没有可截图的页面地址")
            self.ensure_browser()
            self.browser.page.goto(target, wait_until="domcontentloaded", timeout=30000)
            time.sleep(2)
            tag = "".join(c for c in str(task_id) if c.isalnum())[-12:] or "task"
            p = self.browser.screenshot("result_%s_%s" % (tag, time.strftime("%Y%m%d_%H%M%S")))
            if not p:
                raise ValueError("截图失败")
            path = str(p)
            if task is not None:
                from plugins.storage.service import to_rel
                shots = self._dedupe_shots(
                    list((task.extra or {}).get("result_shots") or []) + [to_rel(path)])
                task.extra = {**(task.extra or {}), "result_shots": shots}
                try:
                    self.db.upsert_task({"task_id": str(task_id), "extra": task.extra},
                                        only=("extra",))
                except Exception:
                    pass
            return {"ok": True, "path": path}
        self._run(work, on_done, "shot_result")

    @staticmethod
    def _dedupe_shots(paths) -> list:
        """按文件内容去重（同一张图只留一份），保序、丢弃缺失文件。"""
        import hashlib
        out, seen = [], set()
        for p in (paths or []):
            try:
                ap = str(p)
                if not os.path.exists(ap):
                    continue
                with open(ap, "rb") as f:
                    h = hashlib.md5(f.read()).hexdigest()
            except Exception:
                continue
            if h in seen:
                continue
            seen.add(h)
            out.append(ap)
        return out

    @staticmethod
    def _shot_hashes(paths) -> set:
        import hashlib
        s = set()
        for p in (paths or []):
            try:
                if os.path.exists(str(p)):
                    with open(str(p), "rb") as f:
                        s.add(hashlib.md5(f.read()).hexdigest())
            except Exception:
                pass
        return s

    def _append_shots(self, task, md_path: str) -> list:
        """P3：报告生成后把截图追加为图片块（转 docx 时内嵌）。→ warnings

        顺序：服务器实验终端截图（真实输出）→ 页面/结果页截图。
        路径 to_abs：迁移后相对路径自动贴合新位置。"""
        try:
            from plugins.storage.service import to_abs
            extra = (task.extra if task else None) or {}
            shots = self._dedupe_shots([to_abs(s) for s in (
                list(extra.get("server_shots") or [])
                + list(extra.get("result_shots") or [])) if s])   # 内容去重
            if not shots:
                return []
            from plugins.lab_report.writer import append_shots_to_md
            return append_shots_to_md(md_path, shots)
        except Exception:
            return []

    def _questions_from_materials(self, materials: str, log=None) -> list:
        res = self.llm.parse_questions(materials)
        if not res.ok or not res.data:
            if log: log("从材料解析题目失败: " + res.error)
            return []
        qt_map = {"single": QuestionType.SINGLE, "multi": QuestionType.MULTI,
                  "fill": QuestionType.FILL, "judge": QuestionType.JUDGE,
                  "short": QuestionType.SHORT}
        out = []
        for i, qd in enumerate((res.data or {}).get("questions", [])):
            qt = qt_map.get(qd.get("type", ""), QuestionType.SHORT)
            out.append(Question(qid="m" + str(i), content=qd.get("content", ""),
                                qtype=qt, options=qd.get("options", []),
                                blanks=int(qd.get("blanks", 0) or 0)))
        if log: log("从材料解析出 " + str(len(out)) + " 道题")
        return out

    def gen_report(self, task_id: str, requirements: str = "", on_done=None):
        def work():
            task = self._find_task(task_id)
            if task is None:
                raise ValueError("任务不存在: " + str(task_id))
            title = task.title or "作业文档"
            course = task.course_name or ""
            auto_bound = ""
            if task:
                try:
                    auto_bound = self._matlib_auto_bind(task)   # 材料库：通用+实验专属自动绑定
                except Exception:
                    auto_bound = ""
            mats = (task.extra.get("materials") if task else "") or ""
            if not mats and task:
                mats = self.fetch_materials(task)
            req = requirements or mats or title
            try:   # 署名块：姓名/学号 + 课表里的任课教师
                from plugins.profile.service import Profile
                ident = Profile().identity_block(course)
                if ident:
                    req = ident + chr(10) * 2 + req
            except Exception:
                pass
            sres = (task.extra.get("server_output") if task else "") or ""
            if sres:
                req = req + chr(10) + chr(10) + "【服务器实验结果/数据】" + chr(10) + sres
            req = self._append_user_prompt(req, task)   # 用户特别要求最优先
            out = self.writer.report(course, title, req)
            if isinstance(out, dict) and out.get("ok"):
                md_path = str(out.get("path") or "")
                warns = ([("已自动关联材料库材料：" + auto_bound)] if auto_bound else [])
                warns = warns + self._append_shots(task, md_path)   # 图先进 md
                warns = warns + self._append_material_images(task, md_path)   # 材料原图
                if warns:
                    out["warnings"] = (out.get("warnings") or []) + warns
                fields = self._profile_fields(course, title)   # 信息栏：脚本填值
                exp = self._export_doc(md_path, meta={"header": self._header_line(course, task),
                                                      "info_rows": self._info_rows(course, title),
                                                      "info_fill": fields},
                                       template=self._find_template(task))
                if exp.get("docx"):
                    out["path_md"] = md_path
                    out["path"] = exp["docx"]
                    out["pdf"] = exp.get("pdf") or ""
                    self._mark_has_doc(task_id, exp["docx"])
                else:
                    self._mark_has_doc(task_id, md_path)
                if exp.get("msg"):
                    out["warnings"] = (out.get("warnings") or []) + [exp["msg"]]
                if exp.get("docx"):
                    # —— 3.9 检查格式：脚本体检（零 AI），问题清单回显给用户 ——
                    try:
                        from plugins.lab_report.writer import audit_docx
                        aok, issues = audit_docx(exp["docx"], fill=fields)
                        if issues:
                            out["warnings"] = (out.get("warnings") or []) + [
                                "格式体检发现 %d 处待处理：%s"
                                % (len(issues), "；".join(issues[:6]))]
                    except Exception:
                        pass
                    # —— 3.10 对照实测数据：正文有没有引用本次实验的真实数值 ——
                    # 只报"该引用却没引用"（缺失方向），避免"查编数字"的大量误报；
                    # 非实验类报告没有 experiment_run，这里自动无操作。
                    try:
                        from plugins.lab_report.writer import audit_facts
                        _fmap = ((getattr(task, "extra", None) or {})
                                 .get("experiment_run") or {}).get("facts") or {}
                        fa = audit_facts(exp["docx"], _fmap)
                        if fa.get("total"):
                            if fa["missing"]:
                                out["warnings"] = (out.get("warnings") or []) + [
                                    "实测数据核对：%d/%d 项已写入报告；未引用：%s"
                                    % (len(fa["found"]), fa["total"],
                                       "、".join(fa["missing"][:4]))]
                            else:
                                out["warnings"] = (out.get("warnings") or []) + [
                                    "实测数据核对：%d 项实测值已全部写入报告"
                                    % fa["total"]]
                    except Exception:
                        pass
                _miss = [k for k in ("姓名", "学号") if not fields.get(k)]
                if _miss:
                    out["warnings"] = (out.get("warnings") or []) + [
                        "『设置 → 资料』缺%s：模板信息栏对应字段留空，"
                        "填好资料后重新生成即可自动补上" % "、".join(_miss)]
            return out
        self._run(work, on_done, "gen_report")

    _IMG_EXT = (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp")

    def _append_material_images(self, task, md_path: str) -> list:
        """关联材料里的图片原图插进报告（OCR 文字之外，原图也要在）。
        内容去重，且不重复插已作为结果截图插过的同一张图。"""
        warns = []
        extra = getattr(task, "extra", None) or {}
        try:
            from plugins.storage.service import to_abs
            files = [to_abs(str(x)) for x in (extra.get("material_files") or [])]
        except Exception:
            files = [str(x) for x in (extra.get("material_files") or [])]
        imgs = [f for f in files
                if os.path.splitext(str(f))[1].lower() in self._IMG_EXT
                and os.path.exists(str(f))]
        if not imgs:
            return warns
        # 不重复插结果截图已插过的同一张（按内容）
        shot_h = self._shot_hashes(
            list(extra.get("server_shots") or []) + list(extra.get("result_shots") or []))
        import hashlib
        keep, seen = [], set()
        for f in imgs:
            try:
                with open(str(f), "rb") as fp:
                    h = hashlib.md5(fp.read()).hexdigest()
            except Exception:
                continue
            if h in shot_h or h in seen:
                continue
            seen.add(h)
            keep.append(f)
        if not keep:
            return warns
        try:
            from pathlib import Path as _Path
            p = _Path(md_path)
            md = p.read_text(encoding="utf-8")
            md += "\n\n## 附：材料原图\n"
            for f in keep:
                md += "\n![材料原图](%s)\n" % str(f).replace("\\", "/")
            p.write_text(md, encoding="utf-8")
        except Exception as e:
            warns.append("材料图片插入失败: " + str(e)[:80])
        return warns

    # 《实验报告》模板六章（附录模板原文）
    LAB_SECTIONS = ["一、实验目的", "二、实验内容与实验步骤", "三、实验环境",
                    "四、实验过程与分析", "五、实验结果总结", "六、附录"]

    def _header_line(self, course: str, task=None) -> str:
        """页眉自动判断：①关联材料里模板文档的页眉（照抄）；②材料文本里的
        页眉式行；③配置显式指定；都判断不出 → 不写页眉（绝不瞎编/硬编码）。"""
        # ① 模板文档页眉
        try:
            from plugins.lab_report.writer import doc_header_text
            from plugins.storage.service import to_abs
            for x in ((getattr(task, "extra", None) or {}).get("material_files") or []):
                f = str(to_abs(str(x)))
                if f.lower().endswith((".doc", ".docx")) and os.path.exists(f):
                    h = doc_header_text(f)
                    if h:
                        return h
        except Exception:
            pass
        # ② 材料文本里的页眉式行（如「XX大学XX学院实验报告」这种独立行）
        try:
            import re as _re
            mats = str(((getattr(task, "extra", None) or {}).get("materials") or ""))
            for line in mats.splitlines():
                s = line.strip()
                if not s or len(s) > 30 or "：" in s or "。" in s:
                    continue
                if (_re.search(r"(大学|学院|学校)", s)
                        and _re.search(r"(实验|实践|课程|实习)(报告|总结)\s*$", s)):
                    return s
        except Exception:
            pass
        # ③ 配置显式指定（用户配置了才用）
        try:
            h = str(self.cfg.get("report", "header", default="") or "").strip()
            if h:
                return h
        except Exception:
            pass
        # ④ 判断不出 → 不写页眉
        return ""

    @staticmethod
    def _profile_fields(course: str, title: str) -> dict:
        """信息栏填值的唯一来源（**脚本确定性填写，AI 不参与**）：
        实验课程/实验名称←任务；姓名/学号/班级/学院/专业←『设置→资料』；
        指导教师←课表；实验日期←系统日期；年级←学号前四位推断。
        能知道的全填，真不知道的（实验编号/组号/实验成绩…）留空待手填。"""
        out = {"实验课程": course or "", "课程名称": course or "",
               "实验名称": title or ""}
        try:
            from plugins.profile.service import Profile
            from datetime import date, datetime
            p = Profile()
            sid = str(getattr(p, "student_id", "") or "").strip()
            grade = str(getattr(p, "grade", "") or "").strip()
            if not grade and len(sid) >= 4 and sid[:4].isdigit() \
                    and 1990 <= int(sid[:4]) <= 2100:
                grade = sid[:4] + "级"      # 兜底：学号 2024xxxx → 2024级
            out.update({
                "姓名": str(getattr(p, "name", "") or "").strip(),
                "学号": sid,
                "班级": str(getattr(p, "klass", "") or "").strip(),
                "专业": str(getattr(p, "major", "") or "").strip(),
                "学院": str(getattr(p, "college", "") or "").strip(),
                "年级": grade,
                "指导教师": (p.teacher_for(course) if course else "") or "",
                "实验日期": date.today().isoformat(),
                "实验时间": datetime.now().strftime("%Y-%m-%d %H:%M"),  # 实时时间
            })
        except Exception:
            pass
        return out

    @staticmethod
    def _info_rows(course: str, title: str) -> list:
        """模板信息表（仿模板头部网格；脚本能知道的填上，其余留空待手填）。"""
        f = Controller._profile_fields(course, title)
        return [
            ("实验课程", f.get("实验课程", ""), "年级", f.get("年级", "")),
            ("实验名称", f.get("实验名称", ""), "姓名", f.get("姓名", "")),
            ("实验编号", "", "学号", f.get("学号", "")),
            ("指导教师", f.get("指导教师", ""),
             "实验日期", f.get("实验日期", "")),
            ("组号", "", "实验时间", f.get("实验时间", "")),
        ]

    def _scope_note(self, task) -> str:
        """一行说明"这条作业哪些设置被课程/本作业覆盖了"（写日志，不弹 UI）。

        三级分层一旦生效，"值到底从哪来"必须能被回答；这句话就是日志里的答案。
        凭据类只报"已设置"，绝不回显值。
        """
        try:
            ov = self.effective_overrides(task)
            bits = []
            for sec, kv in (ov or {}).items():
                for k, v in (kv or {}).items():
                    spec = self.scopes.spec((sec, k)) if self.scopes else None
                    if spec is not None and spec.secret:
                        v = "（已设置）"
                    label = spec.display() if spec is not None else ("%s.%s" % (sec, k))
                    bits.append("%s=%s" % (label, v))
            return "；".join(bits) if bits else "无覆盖（全部继承全局）"
        except Exception:
            return "（作用域说明不可用）"

    @staticmethod
    def _user_prompt(task) -> str:
        """任务级自定义提示词（用户为这份作业追加的特别要求）。"""
        try:
            return str(((getattr(task, "extra", None) or {}).get("user_prompt")) or "").strip()
        except Exception:
            return ""

    @staticmethod
    def _append_user_prompt(req: str, task) -> str:
        up = Controller._user_prompt(task)
        if up:
            return req + chr(10) * 2 + "【我的特别要求（最高优先级，务必严格遵守）】" \
                + chr(10) + up
        return req

    def _find_template(self, task) -> str:
        """报告底稿来源，按优先级：
        ⓪ **显式指定**（本作业/课程层的 `lab_report.template`）——用户点过名的不再猜；
        ① **范本**（已完成的报告，见 _is_exemplar）——在范本上只换内容，
           格式零损失：关联材料里的范本优先，其次模板库的范本；
        ② 关联材料里的空白模板（.doc/.docx 带信息区），文件名带
           模板/模版/手册/报告 的优先；
        ③ 模板库的**课程规则**（config/templates/rules.yaml）与关键词匹配
           （见 _match_template_library）。

        ⓪ 与 ③ 的课程规则就是为解决"两门课各要一个模板、每门课还有多次作业"：
        以前只能靠文件名互相避开，现在可以直接挂规则；匹配都命不中时返回 ""，
        调用方据此提示用户指定（不再静默套用通用模板）。
        """
        # ⓪ 显式指定：本作业/课程层
        try:
            want = str(self.effective("lab_report", "template", task=task,
                                      default="") or "").strip()
        except Exception:
            want = ""
        if want:
            got = self._resolve_template_ref(want, task)
            if got:
                return got
        mats = []
        try:
            from plugins.storage.service import to_abs
            for x in ((getattr(task, "extra", None) or {}).get("material_files") or []):
                f = str(to_abs(str(x)))
                if f.lower().endswith((".doc", ".docx")) and os.path.exists(f):
                    mats.append(f)
            mats.sort(key=lambda p: 0 if any(k in os.path.basename(p)
                                             for k in ("模板", "模版", "手册", "报告"))
                      else 1)
        except Exception:
            mats = []
        lib_hit = ""
        try:
            lib_hit = self._rule_template(
                getattr(task, "course_name", "") or "",
                getattr(task, "title", "") or "", task) or ""
        except Exception:
            lib_hit = ""
        if not lib_hit:
            try:
                lib_hit = self._match_template_library(
                    getattr(task, "course_name", "") or "",
                    getattr(task, "title", "") or "") or ""
                if lib_hit:
                    self._tpl_note = "模板库关键词匹配：%s" % os.path.basename(lib_hit)
            except Exception:
                lib_hit = ""
        # ① 范本优先（成品报告=格式完美载体）
        for f in mats + ([lib_hit] if lib_hit else []):
            try:
                if self._is_exemplar(f):
                    self._tpl_note = "范本（在范本上只换内容）"
                    return f
            except Exception:
                continue
        # ② 材料里的空白模板
        for f in mats:
            try:
                r = self._extract_file_cached(f)
                if self._looks_like_report_template(r.text or ""):
                    self._tpl_note = "关联材料里的空白模板：%s" % os.path.basename(f)
                    return f
            except Exception:
                continue
        # ③ 模板库（规则 > 关键词 > 通用兜底）
        if not lib_hit:
            # 命不中就说清楚，并明确让用户去指定——静默套通用模板是错的
            self._tpl_note = ("未匹配到报告模板（这门课/这条作业没有可用模板）；"
                              "建议「报告模板管理」里为课程挂一条规则，"
                              "或在右键「步骤配置」里显式指定")
        return lib_hit

    def _rule_template(self, course: str, title: str, task=None) -> str:
        """按 config/templates/rules.yaml 的显式规则挑模板（具体 > 课程兜底 > 全局通用）。

        规则命中但文件找不到时**不降级到别的模板**，只在 note 里说明——
        "拿错模板但不出声"正是旧实现最坑的地方。
        """
        try:
            from plugins.lab_report.rules import load_rules, match_rule
            lib = self._template_lib_dir()
            rules, errs = load_rules(lib)
            if errs:
                self._tpl_rule_warn = "；".join(errs)
            if not rules:
                return ""
            hit = match_rule(rules, course, title,
                             resolve=lambda ref: self._resolve_template_ref(ref, task))
            if hit.get("warn"):
                self._tpl_rule_warn = hit["warn"]
            if hit.get("path"):
                self._tpl_note = "%s → %s" % (hit.get("why") or "规则命中",
                                              os.path.basename(hit["path"]))
            return hit.get("path") or ""
        except Exception:
            return ""

    def _template_note(self) -> str:
        """上一次 _find_template 的说明（写日志/横幅用）。"""
        return str(getattr(self, "_tpl_note", "") or "")

    def _template_rule_warn(self) -> str:
        return str(getattr(self, "_tpl_rule_warn", "") or "")

    @staticmethod
    def _resolve_template_ref(ref: str, task=None) -> str:
        """把"用户点名的模板"解析成真实文件：路径 > 任务材料 > 模板库同名。"""
        ref = str(ref or "").strip()
        if not ref:
            return ""
        # 1) 直接就是路径（绝对或相对项目根）
        try:
            if os.path.isabs(ref) and os.path.exists(ref):
                return ref
            from plugins.storage.service import to_abs
            p = str(to_abs(ref))
            if os.path.exists(p):
                return p
        except Exception:
            pass
        base = os.path.basename(ref).lower()
        stem = os.path.splitext(base)[0]
        # 2) 任务材料里的同名/同 stem 文件
        try:
            from plugins.storage.service import to_abs
            for x in ((getattr(task, "extra", None) or {}).get("material_files") or []):
                f = str(to_abs(str(x)))
                n = os.path.basename(f).lower()
                if (n == base or os.path.splitext(n)[0] == stem) and os.path.exists(f):
                    return f
        except Exception:
            pass
        # 3) 模板库同名
        lib = Controller._template_lib_dir()
        try:
            for name in sorted(os.listdir(lib)):
                if not name.lower().endswith((".doc", ".docx")):
                    continue
                n = name.lower()
                if n == base or os.path.splitext(n)[0] == stem:
                    return os.path.join(lib, name)
        except Exception:
            pass
        return ""

    @staticmethod
    def _looks_like_report_template(text: str) -> bool:
        """像实验报告模板：正文里有信息区（一行 ≥2 个『标签：』），
        或全文出现的信息标签足够多（表格分格的模板）。"""
        try:
            from plugins.lab_report.word_ops import _info_labels
        except Exception:
            return "实验课程" in (text or "")
        seen = set()
        for line in (text or "").splitlines():
            labs = _info_labels(line)
            if len(labs) >= 2:
                return True
            seen |= labs
        return len(seen) >= 5

    @staticmethod
    def _template_lib_dir():
        # 模板库在**项目根**：<项目>/config/templates
        # 这里以前用 dirname(dirname(__file__)) 退了两层 → 得到 <项目>/plugins/config/templates
        # （不存在！），于是模板库永远列不出东西、`api.template_list` 记一条
        # "[WinError 3] 找不到路径"，匹配也静默退回内置版式。
        # 路径口径统一走 kernel.paths（唯一出处），不再靠数 dirname 层数。
        from kernel.paths import BASE_DIR
        return str(BASE_DIR / "config" / "templates")

    @classmethod
    def _match_template_library(cls, course: str, title: str) -> str:
        """学科模板库匹配：文件名与课程名/任务标题的最长公共子串 ≥2 字即命中，
        多个命中取最长；都命中不了退回『通用/默认』模板；库为空返回 ""。"""
        import re as _re
        lib = cls._template_lib_dir()
        try:
            files = [p for p in sorted(os.listdir(lib))
                     if p.lower().endswith((".doc", ".docx"))
                     and os.path.isfile(os.path.join(lib, p))]
        except Exception:
            return ""
        src = ((course or "") + " " + (title or "")).strip()
        best, best_score, generic = "", 0, ""
        for name in files:
            stem = os.path.splitext(name)[0]
            if any(k in stem.lower() for k in ("通用", "默认", "default", "common")):
                generic = os.path.join(lib, name)
                continue
            score = 0
            for i in range(len(stem)):                       # 最长公共子串
                for j in range(i + 2, len(stem) + 1):
                    if stem[i:j] in src:
                        score = max(score, j - i)
            if score > best_score:
                best, best_score = os.path.join(lib, name), score
        return best or generic

    @staticmethod
    def _template_sections(template: str) -> list:
        """模板里的章节骨架（一、实验目的 / 二、…）——报告章节逐字照它写，
        不再硬编码某一学校的六章。识别不出（<3 章）返回 []。"""
        import re as _re
        text = ""
        try:
            if template:
                text = extract_file_cached(template).text or ""
        except Exception:
            text = ""
        out = []
        for line in (text or "").splitlines():
            s = _re.sub(r"\s+", "", line.strip())
            if (s and len(s) <= 24 and "：" not in s and ":" not in s
                    and _re.match(r"^([一二三四五六七八九十]{1,3}[、．.]|"
                                  r"第[一二三四五六七八九十0-9]{1,3}[章节部分篇][、．.:：]?)", s)):
                out.append(s)
        return out[:10] if len(out) >= 3 else []

    @staticmethod
    def _fill_from_rows(rows) -> dict:
        """信息表已知项 → {标签: 值}（模板留空字段填值用；未知项不填）。"""
        out = {}
        for r in rows or []:
            for i in (0, 2):
                label = str((r[i] if i < len(r) else "") or "").strip()
                value = str((r[i + 1] if i + 1 < len(r) else "") or "").strip()
                if label and value:
                    out[label] = value
        return out

    @staticmethod
    def _is_exemplar(path: str) -> bool:
        """范本 = **已完成**的报告：信息区至少 2 项已填（姓名/学号/成绩…）
        且章节下有成段正文——拿它当底稿**只换内容**，排版原样保留。
        『带正文但信息区空白』的材料（如实验手册）不会被误判成范本。"""
        try:
            from docx import Document
            from plugins.lab_report.word_ops import (_is_chapter, _info_labels,
                                               _blank_field)
            doc = Document(path)
            all_text = [p.text or "" for p in doc.paragraphs]
            for tb in doc.tables:
                for row in tb.rows:
                    for c in row.cells:
                        all_text.append(c.text or "")
            filled = set()
            for t in all_text:
                for lab in _info_labels(t):
                    if not _blank_field(t, lab):
                        filled.add(lab)     # 有值（范本是写完的）
            if len(filled) < 2:
                return False
            chars, seen = 0, False
            for p in doc.paragraphs:
                t = (p.text or "").strip()
                if _is_chapter(t):
                    seen = True
                    continue
                if seen and t and not _info_labels(t):
                    chars += len(t)
            if chars < 40:
                for tb in doc.tables:
                    for row in tb.rows:
                        for c in row.cells:
                            t = (c.text or "").strip()
                            if t and not _info_labels(t):
                                chars += len(t)
            return chars >= 40
        except Exception:
            return False

    def _export_doc(self, md_path: str, meta: dict | None = None,
                    template: str = "") -> dict:
        """md → 模板排版 docx → 尽力转 PDF。
        范本模式（模板带完整正文）：在范本上**只换内容**——标题/信息栏覆盖填值
        （无来源清空），章节正文整段替换，排版原样保留（格式问题的终极解）。
        空白模板：标题栏原格式复制 + 留空字段填值。
        复制失败落回通用信息块 + 正文大标题。"""
        meta_no_info = dict(meta or {})
        meta_no_info.pop("info_rows", None)
        if template:
            meta_no_info["skip_title"] = True   # 大标题由模板标题栏承担，不重复出
        fill = ((meta or {}).get("info_fill")
                or self._fill_from_rows((meta or {}).get("info_rows")))
        msg, docx_path, exemplar = "", "", False
        if template and self._is_exemplar(template):
            try:
                from plugins.lab_report.writer import render_exemplar
                out = os.path.splitext(md_path)[0] + ".docx"
                eok, emsg = render_exemplar(template, out, md_path, fill)
                msg = emsg
                if eok:
                    docx_path, exemplar = out, True
            except Exception as e:
                msg = "范本模式失败: " + str(e)[:60]
        if not exemplar:
            try:
                if template:
                    ok, docx_path, m2 = self.writer.to_docx_ex(
                        md_path, meta=meta_no_info)
                else:
                    ok, docx_path, m2 = self.writer.to_docx_ex(
                        md_path, meta=meta)
                msg = (msg + "；" if msg else "") + m2
            except Exception as e:
                return {"docx": "", "pdf": "",
                        "msg": "docx 转换失败: " + str(e)[:80]}
            if not ok:
                return {"docx": "", "pdf": "", "msg": msg}
        if template and not exemplar:
            try:
                from plugins.lab_report.writer import copy_template_info_block
                cok, cmsg = copy_template_info_block(template, docx_path,
                                                     fill=fill)
                msg = msg + "；" + cmsg
                if not cok:   # 复制失败 → 重出一版带大标题+通用信息块的
                    ok2, docx_path2, msg2 = self.writer.to_docx_ex(md_path, meta=meta)
                    if ok2:
                        docx_path, msg = docx_path2, msg + "；" + msg2
            except Exception as e:
                msg = msg + "；模板信息区复制失败: " + str(e)[:60]
        pdf_path, pdf_msg = "", ""
        try:
            from plugins.lab_report.writer import docx_to_pdf
            pok, pp, pm = docx_to_pdf(docx_path)
            pdf_path, pdf_msg = (pp if pok else ""), pm
        except Exception as e:
            pdf_msg = "PDF 转换失败: " + str(e)[:80]
        return {"docx": docx_path, "pdf": pdf_path,
                "msg": msg + ("；" + pdf_msg if pdf_msg else "")}

    # ------------------------------------------------------------------
    # 提交一份**已完成**的文件（拖入的报告 / 菜单选的文件 / 生成的报告）
    #
    # 这是「实验报告提交通道」的唯一实现：界面把 task_id + 文件路径交进来，
    # 这里负责 校验 → 打开作业页 → 选文件 → 等上传 → 提交 → 确认。
    # 结论必须如实（submitted / unconfirmed / need_captcha），绝不把"点了提交"
    # 谎报成"平台已收"——提交结果由 status_watch 继续确认。
    # ------------------------------------------------------------------
    def validate_submit_file(self, file_path) -> dict:
        """提交前校验（扩展名/大小/存在性）。规则在 kernel.submit_files。"""
        from kernel.submit_files import validate_submit_file
        try:
            mb = float(self.cfg.get("submit", "max_file_mb", default=50))
        except Exception:
            mb = 50.0
        return validate_submit_file(file_path, max_mb=mb)

    def submit_report_file(self, task_id: str, file_path: str, on_done=None,
                           log: Callable[[str], None] | None = None,
                           source: str = "user"):
        """把一份已完成的文件提交到指定作业（拖入 / 菜单 / 生成文档共用）。

        `source`: "user"（用户拖入/选择的成品） / "generated"（程序生成的报告）。
        完成后回调 `on_done(ok, result)`，result 是 dict（含 submitted/unconfirmed/
        need_captcha/msg/screenshot）。**失败也不会静默**：会把浏览器显示出来，
        让用户能接着手动完成。
        """
        def work():
            return self._submit_report_work(task_id, file_path, log=log, source=source)
        self._run(work, on_done, "submit_report")

    def submit_file(self, task_id: str, file_path: str, on_done=None,
                    log: Callable[[str], None] | None = None):
        """兼容旧调用：上传文档类作业的成品文件并提交（= submit_report_file）。"""
        return self.submit_report_file(task_id, file_path, on_done=on_done,
                                       log=log, source="generated")

    def _submit_report_work(self, task_id: str, file_path: str,
                            log: Callable[[str], None] | None = None,
                            source: str = "user") -> dict:
        """worker 线程里的真实提交流程（不排队列，便于离线测试）。"""
        task = self._find_task(task_id)
        if task is None:
            raise ValueError("任务不存在: " + str(task_id)
                             + "（请刷新任务列表后重试）")
        info = self.validate_submit_file(file_path)
        if not info.get("ok"):
            raise ValueError(info.get("error") or "文件不可提交")
        if log:
            log("提交文件：%s（%.2f MB）→《%s》"
                % (info["name"], info["mb"], str(task.title)[:24]))
        if not getattr(task, "url", ""):
            raise ValueError("这条任务没有作业页地址，无法定位上传入口")
        self.ensure_browser()
        try:
            logged = self._ensure_logged_in(log)
            if logged is False:
                raise RuntimeError("登录态无效：请先点「登录」再提交")
        except RuntimeError:
            raise
        except Exception:
            pass
        page = self.browser.page
        page.goto(task.url, wait_until="domcontentloaded", timeout=45000)
        time.sleep(1.2)
        before = self._shot_submit(page, task_id, "before")
        res = self._upload_and_submit(page, info, log=log)
        res["screenshot"] = self._shot_submit(page, task_id, "after") or before
        res["task_id"] = str(task_id)
        res["file"] = info["path"]
        res["name"] = info["name"]
        res["source"] = source
        res["at"] = time.time()

        # 落库：record + 阶段；提交确认由 status_watch 递进完成
        rec = {k: res.get(k) for k in
               ("at", "name", "size", "source", "submitted", "unconfirmed",
                "need_captcha", "msg")}
        rec["file"] = self._rel_submit_path(info["path"])
        rec["ok"] = bool(res.get("submitted") or res.get("unconfirmed"))
        self.merge_task_extra(task_id, {"report_submit": rec})

        if res.get("submitted") or res.get("unconfirmed"):
            old = task.status
            if res.get("submitted"):
                try:
                    task.status = TaskStatus.SUBMITTED
                    self.db.upsert_task({"task_id": str(task_id), "status": "submitted"},
                                        only=("status",))
                except Exception:
                    pass
            self.set_stage(task_id, "submitted_pending")
            self._mark_has_doc(task_id, info["path"])
            try:
                self.watcher.watch_confirm(task)   # 30s/2m/5m/15m 确认平台状态
            except Exception:
                pass
            if res.get("submitted") and str(getattr(old, "value", old)) != "submitted":
                try:
                    self._notify_status({str(task_id): (old, TaskStatus.SUBMITTED)})
                except Exception:
                    pass
        else:
            # 失败/需验证码：**不改用户的浏览器持久偏好**（set_browser_visible 会
            # 把 headless=false 永久写进配置，一次失败不该改设置）。
            # 前端会提供「在浏览器中打开」——open_task_in_browser(keep_visible=True)
            # 临时切可见并导航到作业页，用户处理完再继续。
            if log:
                log("需要人工接手：可用「在浏览器中打开」在可见浏览器里完成上传/验证码")
        if log:
            log("提交结果：" + str(res.get("msg") or res.get("error") or ""))
        return res

    # ---- 上传页解析（全部可离线用假 page 测） ----
    def _frames(self, page) -> list:
        try:
            return list(page.frames)
        except Exception:
            return [page]

    @staticmethod
    def _frame_text(fr) -> str:
        try:
            return str(fr.evaluate("() => (document.body ? document.body.innerText : '')") or "")
        except Exception:
            return ""

    def _find_upload_input(self, page):
        """找文件输入框 → (frame, element)。先主页面再 iframe；隐藏的也接受。"""
        sels = ("input[type=file]", "input[type='file']")
        for fr in self._frames(page):
            for sel in sels:
                try:
                    els = fr.query_selector_all(sel)
                except Exception:
                    els = []
                for el in els:
                    try:
                        if el.is_visible():
                            return fr, el
                    except Exception:
                        continue
                if els:
                    return fr, els[0]
        return None, None

    def _click_upload_entry(self, page, log=None) -> bool:
        """页面上没有现成 input 时，点一次「上传附件/添加附件/点击上传」再找。"""
        texts = ("上传附件", "添加附件", "上传文件", "点击上传", "上传")
        for fr in self._frames(page):
            for text in texts:
                try:
                    loc = fr.locator("text=%s" % text).first
                    if loc.count() and loc.is_visible():
                        loc.click(timeout=2000)
                        if log:
                            log("已点击页面上的「%s」入口" % text)
                        time.sleep(0.8)
                        return True
                except Exception:
                    continue
        return False

    def _wait_upload_done(self, page, el, file_name: str,
                          log: Callable[[str], None] | None = None,
                          timeout: float = 60.0) -> bool:
        """等上传真的开始/完成：文件已挂上 + 页面出现文件名或成功文案。

        返回 False 不代表一定失败（有的页面没有任何反馈）——调用方仍会尝试提交，
        但会把 `upload_seen` 记进结果，便于事后判断。
        """
        deadline = time.time() + float(timeout or 60)
        attached_at = 0.0
        name = str(file_name or "").lower()
        while time.time() < deadline:
            attached = False
            try:
                n = el.evaluate("e => (e.files && e.files.length) || 0")
                attached = int(n or 0) > 0
            except Exception:
                attached = False
            if attached and not attached_at:
                attached_at = time.time()
            text = "\n".join(self._frame_text(fr) for fr in self._frames(page))
            low = text.lower()
            if name and name in low:
                return True
            for kw in ("上传成功", "上传完成", "已上传", "上传完毕"):
                if kw in text:
                    return True
            # 页面没有任何反馈时，给 30 秒上传时间后放行（不无限等）
            if attached and attached_at and time.time() - attached_at > 30:
                if log:
                    log("文件已选择，但页面未显示上传进度；继续尝试提交")
                return True
            time.sleep(0.8)
        return False

    def _captcha_visible(self, page) -> bool:
        for fr in self._frames(page):
            for sel in (".verify-mask", "#verifyCode", "img[src*='verifyCode']"):
                try:
                    el = fr.query_selector(sel)
                    if el is not None and el.is_visible():
                        return True
                except Exception:
                    continue
        return False

    def _find_submit_button(self, page, preferred_frame=None):
        frames = ([preferred_frame] if preferred_frame is not None else []) + \
                 [f for f in self._frames(page) if f is not preferred_frame]
        try:
            sel0 = self.cfg.get("selectors", "work_submit", default="a.completeBtn")
        except Exception:
            sel0 = "a.completeBtn"
        sels = (sel0, "a.completeBtn", "#submitFocus a",
                "button:has-text('提交')", "a:has-text('提交')",
                "text=提交", "input[value*='提交']")
        for fr in frames:
            for sel in sels:
                try:
                    for el in fr.query_selector_all(sel):
                        if el.is_visible():
                            return fr, el
                except Exception:
                    continue
        return None, None

    def _submit_succeeded(self, page) -> bool:
        try:
            if "/work/prompt" in str(page.url or ""):
                return True
        except Exception:
            pass
        for fr in self._frames(page):
            t = self._frame_text(fr)
            if not t:
                continue
            for kw in ("提交成功", "作业已提交", "已提交成功"):
                if kw in t:
                    return True
            # "已完成"只在同时出现"提交"时才算（避免把未交页的说明文字当成功）
            if "已完成" in t and "提交" in t:
                return True
        return False

    def _upload_and_submit(self, page, info: dict,
                           log: Callable[[str], None] | None = None,
                           timeout: float = 60.0,
                           confirm_timeout: float = 12.0) -> dict:
        """选文件 → 等上传 → 点提交 → 过确认层 → 等成功信号（三态结论）。"""
        fr, el = self._find_upload_input(page)
        if el is None:
            if self._click_upload_entry(page, log=log):
                time.sleep(0.6)
                fr, el = self._find_upload_input(page)
        if el is None:
            return {"ok": False, "submitted": False, "unconfirmed": False,
                    "msg": "页面没找到文件上传入口（可能不是附件提交页）。"
                           "已把浏览器显示出来，请在页面上手动上传后提交。"}
        try:
            el.set_input_files(info["path"])
        except Exception as e:
            return {"ok": False, "submitted": False, "unconfirmed": False,
                    "msg": "选择文件失败：%s" % str(e)[:160]}
        if log:
            log("已选择文件，等待上传…")
        seen = self._wait_upload_done(page, el, info.get("name") or "", log=log,
                                      timeout=float(timeout or 60.0))
        if log:
            log("上传信号：" + ("已看到" if seen else "未看到（仍尝试提交）"))

        btn_fr, btn = self._find_submit_button(page, preferred_frame=fr)
        if btn is None:
            return {"ok": False, "submitted": False, "unconfirmed": False,
                    "upload_seen": seen,
                    "msg": "文件已选好，但没找到「提交」按钮。"
                           "已把浏览器显示出来，请手动点提交。"}
        try:
            btn.click(timeout=6000)
        except Exception:
            try:
                btn.evaluate("e => e.click()")
            except Exception as e:
                return {"ok": False, "submitted": False, "unconfirmed": False,
                        "upload_seen": seen,
                        "msg": "点「提交」失败：%s" % str(e)[:120]}
        if log:
            log("已点击「提交」，处理确认弹层…")

        # 确认弹层 / 图形验证码 / 已经成功，三种情况最多等 12 秒
        pop_text = ""
        deadline = time.time() + float(confirm_timeout or 12.0)
        while time.time() < deadline:
            if self._captcha_visible(page):
                return {"ok": False, "submitted": False, "unconfirmed": False,
                        "need_captcha": True, "upload_seen": seen,
                        "msg": "超星要求图形验证码：浏览器已显示，请人工完成后再点「继续提交」"}
            if self._submit_succeeded(page):
                return {"ok": True, "submitted": True, "unconfirmed": False,
                        "upload_seen": seen, "msg": "已提交（平台确认）"}
            for fr2 in self._frames(page):
                try:
                    pop = fr2.query_selector("#workpop")
                    if pop is not None and pop.is_visible():
                        pop_text = self._frame_text(fr2)[:200]
                        okbtn = fr2.query_selector("#popok") or \
                            fr2.query_selector("text=确定") or fr2.query_selector("text=确认")
                        if okbtn is not None:
                            try:
                                okbtn.click(timeout=4000)
                            except Exception:
                                try:
                                    okbtn.evaluate("e => e.click()")
                                except Exception:
                                    pass
                        break
                except Exception:
                    continue
            time.sleep(0.5)
        if pop_text and log:
            log("确认弹层：" + pop_text[:80])

        deadline = time.time() + float(timeout or 60.0)
        while time.time() < deadline:
            if self._captcha_visible(page):
                return {"ok": False, "submitted": False, "unconfirmed": False,
                        "need_captcha": True, "upload_seen": seen,
                        "msg": "提交触发图形验证码：浏览器已显示，请人工完成"}
            if self._submit_succeeded(page):
                return {"ok": True, "submitted": True, "unconfirmed": False,
                        "upload_seen": seen, "msg": "已提交（平台确认）"}
            time.sleep(1)
        # 超时 ≠ 失败：如实返回"待确认"，并交给 status_watch 继续确认
        return {"ok": True, "submitted": False, "unconfirmed": True,
                "upload_seen": seen,
                "msg": "已点提交，但平台未返回确认（等待状态监视自动确认；"
                       "请勿重复提交，可先点「浏览器中打开」核对）"}

    def _shot_submit(self, page, task_id: str, tag: str) -> str:
        try:
            d = os.path.join(str(BASE_DIR), "data", "submit")
            os.makedirs(d, exist_ok=True)
            p = os.path.join(d, "%s_%s_%s.png" % (
                str(task_id), time.strftime("%Y%m%d_%H%M%S"), tag))
            page.screenshot(path=p)
            return p
        except Exception:
            return ""

    @staticmethod
    def _rel_submit_path(p: str) -> str:
        try:
            from plugins.storage.service import to_rel
            return to_rel(p)
        except Exception:
            return str(p)

    # ---------- 提醒（需求3） ----------
    def start_reminders(self):
        self.reminder.start(lambda: self.tasks)

    def stop_reminders(self):
        self.reminder.stop()

    # ---------- 服务器 SSH（实验类作业在服务器完成） ----------
    def _reminder_hours(self, task) -> list:
        """该任务生效的提醒节点（课程/本作业覆盖）；空 = 沿用全局规则。"""
        try:
            v = self.effective("reminder", "notify_hours", task=task, default=[])
        except Exception:
            v = []
        if isinstance(v, str):
            v = [x.strip() for x in v.replace("，", ",").split(",") if x.strip()]
        out = []
        for x in (v or []):
            try:
                out.append(float(x))
            except Exception:
                continue
        return out

    def ensure_ssh(self, task=None):
        """SSH 客户端。传 task 时用该作业的**生效配置**（不同实验室服务器很常见）。

        任务级配置可能与全局不同 → 这种情况下单独建客户端且**不写回缓存**，
        避免"改了一次作业的服务器，全局客户端也被改掉"。
        """
        base = dict(self.cfg.ssh)
        cfg = self.effective_ssh(task) if task is not None else base
        if task is not None and cfg != base:
            return SSHClient.from_config(cfg)
        if getattr(self, "ssh", None) is None:
            self.ssh = SSHClient.from_config(cfg)
        return self.ssh

    def ssh_test(self, on_done=None):
        def work():
            ok, msg = self.ensure_ssh().test()
            return {"ok": ok, "msg": msg}
        self._run(work, on_done, "ssh_test")

    def run_on_server(self, cmd: str, log=None, on_done=None):
        def work():
            code, out, err = self.ensure_ssh().run(cmd)
            if log:
                log("$ " + cmd)
                if out: log(out.strip()[:2000])
                if err: log("[stderr] " + err.strip()[:500])
            return {"cmd": cmd, "code": code, "out": out, "err": err}
        self._run(work, on_done, "ssh_run")

    def run_lab_on_server(self, task_id: str, cmd: str = "", log=None, on_done=None):
        """在服务器真跑实验（内置模板如协议层抓包/自定义命令），输出存 task 供报告引用。"""
        def work():
            task = self._find_task(task_id)
            if task is None:
                raise ValueError("任务不存在: " + str(task_id)
                                 + "（实验结果无处归属；请刷新任务列表后重试）")
            from plugins.experiment.service import match_experiment as _match_experiment
            exp_name = ""
            command = cmd
            if not command and task is not None:
                hit = _match_experiment(
                    "%s %s" % (getattr(task, "title", "") or "",
                               getattr(task, "course_name", "") or ""))
                if hit:
                    exp_name, command = hit
            if not command:
                command = str(self.effective("ssh", "lab_command", task=task,
                                             default="") or "")
            if not command:
                raise ValueError("未设置服务器实验命令（设置→服务器→实验命令，或传入 cmd）")
            if log and exp_name:
                log("实验模板：%s（在你的服务器上真跑，输出为真实实验数据）" % exp_name)
            code, out, err = self.ensure_ssh(task).run(command, timeout=300)
            result = out + ((chr(10) + "[stderr]" + chr(10) + err) if err else "")
            if task is not None:
                task.extra["server_output"] = result
                task.extra["server_cmd"] = command
                if exp_name:
                    task.extra["server_experiment"] = exp_name
                # 真实输出 → 终端风格截图（实验报告贴图用）
                if (out or "").strip():
                    try:
                        from plugins.shots.service import render_terminal_shot
                        from plugins.storage.service import to_rel
                        rp = render_terminal_shot(
                            result,
                            str(BASE_DIR / "data" / ("server_output_%s.png" % str(task_id))),
                            title="服务器实验输出：%s" % (exp_name or "实验命令"))
                        if rp:
                            task.extra["server_shots"] = [to_rel(rp)]
                    except Exception:
                        pass
                self.db.upsert_task({"task_id": str(task_id), "extra": task.extra},
                                    only=("extra",))   # 持久化：刷新/重启不丢
            if log:
                log("$ " + (command[:200] + ("…" if len(command) > 200 else "")))
                log((out or err).strip()[:2000])
            return {"cmd": command, "code": code, "out": out, "err": err,
                    "experiment": exp_name}
        self._run(work, on_done, "ssh_lab")

    def run_local_experiment(self, task_id: str, log=None, on_done=None):
        """本机真做实验（兼容入口）。

        历史契约（tests/test_local_experiment.py C 段仍断言）：
          - server_output 以「本机真实验」开头，且含实验产出的真实文本；
          - result_shots 为**本次截图有序列表**（首元素即第一张，供自动插报告）；
          - local_pcap 以 .pcap 结尾；
          - server_experiment 含「本机」二字。
        新框架的结构化结果同时写进 extra["experiment_run"]。
        """
        from plugins.local_exp.service import run_protocol_experiment

        def work():
            task = self._find_task(task_id)
            if task is None:
                raise ValueError("任务不存在: " + str(task_id)
                                 + "（实验结果无处归属；请刷新任务列表后重试）")

            # 兼容点：优先调用 local_exp 的实现（测试会 monkeypatch 它），
            # 拿到旧的 {text, shots, pcap} 结构后按旧契约落库。
            fn = run_protocol_experiment
            try:
                res = fn(str(BASE_DIR / "data" / ("local_exp_" + str(task_id))))
            except TypeError:
                res = fn(task_id)
            if isinstance(res, dict) and res.get("ok") is False:
                raise RuntimeError(res.get("error") or "本机实验失败")

            from plugins.storage.service import to_rel
            extra = dict(getattr(task, "extra", None) or {})
            text = (res.get("text") or "") if isinstance(res, dict) else ""
            extra["server_output"] = (
                "（本机真实验输出：tshark 真抓包、字段为真实值）\n" + text)
            extra["server_experiment"] = "协议层分析（本机 Wireshark 真抓包）"
            shots = [to_rel(s) for s in ((res.get("shots") or []) if isinstance(res, dict) else [])]
            if shots:
                extra["result_shots"] = self._dedupe_shots(shots)
            if isinstance(res, dict) and res.get("pcap"):
                extra["local_pcap"] = to_rel(res["pcap"])
            # 新框架的结构化字段（有则带上，便于报告与 UI 使用）
            extra.setdefault("experiment_id", "protocol_layer")
            extra.setdefault("experiment_name", "协议分层分析")
            task.extra = extra
            self.db.upsert_task({"task_id": str(task_id), "extra": extra},
                                only=("extra",))   # 持久化：刷新/重启不丢
            if log:
                log("本机实验完成：pcap=%s，截图 %d 张"
                    % ((res.get("pcap") if isinstance(res, dict) else "") or "",
                       len(shots)))
                log(text[:2000])
            return {"pcap": (res.get("pcap") if isinstance(res, dict) else ""),
                    "shots": shots, "text_len": len(text)}
        self._run(work, on_done, "local_lab")

    def run_local_experiment_v2(self, task_id: str, log=None, on_done=None):
        """新版本机实验：走实验框架（自动匹配/多实验/事实+答案+出图）。"""
        return self.run_experiment(task_id, "", log=log, on_done=on_done)

    # ---------- 实验框架（数据驱动：experiments/*.yaml） ----------
    def experiment_catalog(self) -> list:
        """全部实验清单（供 UI 动态生成菜单/列表）。"""
        try:
            from plugins.experiment.catalog import catalog
            return catalog.summary()
        except Exception:
            return []

    def experiment_problems(self) -> list:
        """实验定义加载时发现的问题（坏 YAML 如实上报，不静默）。"""
        try:
            from plugins.experiment.catalog import catalog
            return catalog.problems()
        except Exception:
            return []

    def match_experiment_for(self, task_id: str, min_score: int = 0):
        """按任务匹配实验 → (spec, score, reason)。"""
        try:
            from plugins.experiment.catalog import catalog
            task = self._find_task(task_id)
            if task is None:
                return None, -1, "任务不存在"
            return catalog.match_task(task, min_score=min_score)
        except Exception as e:
            return None, -1, "匹配失败: %s" % e

    def run_experiment(self, task_id: str, experiment_id: str = "", *,
                       targets: dict | None = None, log=None, on_done=None):
        """跑一个实验（新框架统一入口）。

        - `experiment_id` 为空 → 按任务标题/课程/材料自动匹配；
        - 结果写入 task.extra（结构化 + 兼容旧字段），并持久化；
        - 兼容旧链路：`server_output` / `result_shots` 照旧被报告消费。
        """
        def work():
            task = self._find_task(task_id)
            if task is None:
                raise ValueError("任务不存在: " + str(task_id)
                                 + "（实验结果无处归属；请刷新任务列表后重试）")

            from plugins.experiment.catalog import catalog
            from plugins.reportfacts.runner import run_experiment as _run_exp

            eid = str(experiment_id or "").strip()
            match_reason = ""
            if not eid:
                spec, score, reason = catalog.match_task(task)
                if spec is None:
                    raise RuntimeError(
                        "没有匹配到实验定义（%s）。"
                        "可在菜单里手动选择实验，或在 experiments/custom/ 下新增定义。"
                        % reason)
                eid = spec.id
                match_reason = reason
                if log:
                    log("自动匹配实验：%s（%s）" % (spec.name, reason))

            spec = catalog.get(eid)
            if spec is None:
                raise RuntimeError("实验不存在: %s（可用: %s）"
                                   % (eid, "、".join(s.id for s in catalog.all())))

            # 用户自定义提示词可作为额外要求（保持既有行为）
            tv = dict(targets or {})
            res = _run_exp(spec.id, str(task_id), targets=tv, log=log)

            if not res.get("ok"):
                raise RuntimeError(res.get("error") or "实验未能完成")

            return self._persist_experiment_result(task, spec, res, match_reason,
                                                   log=log, task_id=str(task_id))
        self._run(work, on_done, "experiment")

    def _persist_experiment_result(self, task, spec, res, match_reason: str = "",
                                   log=None, task_id: str = "") -> dict:
        """把实验结果写进 task.extra（结构化 + 兼容旧字段）并持久化 → 摘要 dict。

        实验框架、AI 规划路径**共用这一份落库逻辑**：报告链路只认
        `server_output` + `result_shots`，任何一条路径漏写字段就会白跑一次实验。
        """
        from plugins.storage.service import to_rel
        run_info = {
            "started_at": int(time.time()),
            "ok": True,
            "match": match_reason,
            "stages": [{k: v for k, v in (s or {}).items()
                        if k in ("id", "caption", "pcap", "packets", "iface",
                                 "error", "skipped", "text")}
                       for s in (res.get("stages") or [])],
            "facts": {k: {"value": v.get("value"), "display": v.get("display"),
                          "error": v.get("error", ""), "source": v.get("source", "")}
                      for k, v in (res.get("facts") or {}).items()},
            "answers": res.get("answers") or [],
            "deliverables": [{"kind": o.get("kind"), "title": o.get("title"),
                              "path": to_rel(o.get("path") or "")}
                             for o in (res.get("outputs") or [])],
            "warnings": res.get("warnings") or [],
            "duration_s": res.get("duration_s"),
            "dir": to_rel(res.get("dir") or ""),
        }
        if res.get("auto_planned"):
            run_info["auto_planned"] = True
            run_info["plan_reason"] = str(res.get("plan_reason") or "")[:500]
            if res.get("repairs"):
                run_info["repairs"] = int(res["repairs"])
            if res.get("plan_dropped"):
                run_info["plan_dropped"] = list(res["plan_dropped"])[:10]
        extra = dict(getattr(task, "extra", None) or {})
        extra["experiment_id"] = spec.id
        extra["experiment_name"] = spec.name
        extra["experiment_run"] = run_info
        # 兼容：报告链路读这两个
        extra["server_output"] = res.get("text") or ""
        extra["server_experiment"] = spec.name
        shots = [to_rel(s) for s in (res.get("shots") or []) if s]
        if shots:
            extra["result_shots"] = self._dedupe_shots(shots)
        # 保留单张 pcap 便于"再打开看"
        for s in (res.get("stages") or []):
            if s.get("pcap"):
                extra["local_pcap"] = to_rel(s["pcap"])
                break
        task.extra = extra
        self.db.upsert_task({"task_id": str(task_id), "extra": extra},
                            only=("extra",))   # 持久化：刷新/重启不丢
        if log:
            log("实验完成：%s（事实 %d，答案 %d，交付物 %d）"
                % (spec.name, len(run_info["facts"]),
                   len(run_info["answers"]), len(run_info["deliverables"])))
        return {
            "experiment_id": spec.id,
            "experiment_name": spec.name,
            "facts": len(run_info["facts"]),
            "answers": len(run_info["answers"]),
            "deliverables": len(run_info["deliverables"]),
            "shots": shots,
            "warnings": res.get("warnings") or [],
            "dir": res.get("dir") or "",
        }

    def run_auto_experiment(self, task_id: str, *, targets: dict | None = None,
                            log=None, on_done=None):
        """**AI 规划并执行**实验：没有实验定义可用时的兜底路径。

        与 `run_experiment` 的唯一区别是"计划从哪来"——这里让 AI 读老师材料
        现场规划，把计划转成**临时 spec** 后，走完全相同的执行与落库链路。
        """
        def work():
            task = self._find_task(task_id)
            if task is None:
                raise ValueError("任务不存在: " + str(task_id))
            mats = ((getattr(task, "extra", None) or {}).get("materials") or "")
            if not mats:
                mats = self.fetch_materials(task) or ""
            # AI 猜不出本机环境参数（发行版/用户名/工作目录/ssh 别名）。
            # 若同一任务已有匹配的实验定义，就把它的 targets 默认值透给 AI——
            # 不给的话只能用发行版默认用户，身份与作业要求对不上（实测踩过）。
            tv = dict(targets or {})
            try:
                from plugins.experiment.catalog import catalog as _cat
                _sp, _score, _why = _cat.match_task(task)
                # 只从 **linux 类** 定义取环境参数：AI 规划产出的是 linux 风格计划，
                # 把网络实验的 target（如 remote_host=baidu.com）灌进来只会误导它
                if _sp is not None and getattr(_sp, "environment", "") == "linux":
                    for _t in (_sp.targets or []):
                        _k = str(_t.get("key") or "")
                        if _k and not tv.get(_k) and _t.get("default"):
                            tv[_k] = str(_t["default"])
                    if log and tv:
                        log("环境参数（取自已匹配定义 %s）：%s"
                            % (_sp.id, "、".join("%s=%s" % (k, v) for k, v in tv.items())))
            except Exception:
                pass
            from plugins.experiment.planner import run_planned
            res = run_planned(str(task_id),
                              getattr(task, "course_name", "") or "",
                              getattr(task, "title", "") or "",
                              str(mats or ""), self.llm,
                              targets=tv or None, log=log)
            if not res.get("ok"):
                raise RuntimeError(res.get("error") or "AI 规划实验未能完成")
            spec = res.get("_spec")
            if spec is None:
                raise RuntimeError("AI 规划未产出可执行的实验定义")
            return self._persist_experiment_result(task, spec, res, "AI 规划",
                                                   log=log, task_id=str(task_id))
        self._run(work, on_done, "auto_experiment")

    # ---------- 一键完成（做题 → 核对 → 回填 → 提交，或按类型走文档链路）----------
    def _one_click_type(self, task) -> TaskType:
        """一键完成的**类型判定唯一入口**——口径必须与 UI 的 `_task_type` 一致。

        UI 侧（`ui/main_window.py:2494` `_task_type`）的退回链：分类器给不出结论
        （返回 UNKNOWN）或直接抛异常时，用任务自带 `task_type` 兜底；且
        **"返回 UNKNOWN" 也必须兜底**——`classify_task` 内部把异常吞掉并返回
        UNKNOWN，只看异常是兜不住的（历史上正因如此把 lab_report 判成 solve）。

        这里以前直接信任 `classify_task`：一旦它给 UNKNOWN，就会掉进
        else（DOC）分支**去生成实验报告**——"说一套做一套"的又一例，
        所以两处必须同一口径（`task_type` 的 `.value` 非空且非 "unknown" 才采用）。
        回退后仍是 UNKNOWN 则保持既有行为（落 DOC 分支），但在日志里说明类型未知。
        """
        try:
            tt = self.classifier.classify_task(task)
        except Exception:
            tt = None
        if self._type_value(tt) in ("", "unknown"):
            fallback = getattr(task, "task_type", None)
            if self._type_value(fallback) not in ("", "unknown"):
                return fallback
        return tt if tt is not None else TaskType.UNKNOWN

    @staticmethod
    def _type_value(tt) -> str:
        """取类型的字符串值；None/鸭子类型对象（测试桩直接给字符串）都不炸。"""
        v = getattr(tt, "value", None)
        if v is None:
            v = tt
        return str(v or "")

    def resolve_task_type(self, task) -> str:
        """该任务**生效形式**的字符串值（后台插件/无 GUI 场景用）。

        与 UI 的 `_task_type()` / 一键完成分支同一口径：分类器给不出结论时退回
        `task.task_type`；再不行才是 "unknown"。临期兜底必须用这个判定，
        否则"手动改成实验报告"的任务会被当成在线题自动作答并提交。
        """
        try:
            return self._type_value(self._one_click_type(task))
        except Exception:
            return self._type_value(getattr(task, "task_type", ""))

    @staticmethod
    def _experiment_gate_direct(task) -> bool:
        """实验门禁的**纯 extra 判定**：True=直接生成报告 / False=得先做实验。

        与 `ui/mixins/experiments.py:36` 的 `_experiment_gate()` **同一组字段、
        同一优先级**（字段名照抄，不另造）：已有真实验数据 / 向导已走完 / 跳过过 /
        材料分析结论=不需要截图 → 直接生成；否则 → 先做实验。

        controller 没有 GUI，弹不出实验向导，所以这里只回答"要不要拦"；
        拦下后由 `one_click_task` 记一步失败并写明原因（返回结构里的 note/error）。
        UI 侧这里返回 "direct"/"guide"，两边判据一致才不会"说一套做一套"。

        返回 bool 而非字符串，是为了**让"两处口径不一致"能被机器发现**：
        外层是 `is False` 严格比较——若这里被改成返回 "guide"，条件不成立、
        拦截静默失效、空壳报告又回来了（tests/test_v5_interactions.py 的 A2 段锁死这点）。
        """
        extra = _safe_extra(task)          # 脏 extra（非 dict）不得让链路崩
        plan = extra.get("experiment_plan")
        if (extra.get("server_output") or extra.get("experiment_skipped")
                or extra.get("experiment_done")):
            return True
        if plan and not plan.get("needs_shots"):
            return True                    # 分析过：这份作业不需要实验截图
        return False                       # 需要截图或还没分析过 → 先做实验

    @staticmethod
    def _force_full_accuracy_override(ovr: dict | None) -> dict:
        """在作用域覆盖上强制 `target_accuracy=1.0`（临期兜底用）。

        只改正确率相关键，保留课程/本作业的其它覆盖（口吻、时延、recheck 等）。
        """
        out = {k: dict(v) for k, v in (ovr or {}).items()
               if isinstance(v, dict)}
        h = dict(out.get("humanize") or {})
        h["target_accuracy"] = 1.0
        h["choice_wrong_rate"] = 0.0
        h["choice_accuracy"] = 1.0
        out["humanize"] = h
        return out

    def one_click_task(self, task_id: str, *, stop_before_submit: bool = False,
                       auto_submit: bool = True, deadline_ts: float = 0.0,
                       verify_status: bool = False,
                       force_full_accuracy: bool = False,
                       log=None, on_done=None):
        """一键完成：按任务类型自动把整条链路走完。

        两条链路（按分类自动选）：
        - **在线题**（选择/填空/判断/简答/混合）：作答 → 核对 → 回填 → 提交；
        - **上传/实验报告**：生成报告（含实验数据）→ 上传文档。

        `stop_before_submit=True` 时走到"提交前"停住，把最后一步交给用户确认——
        用于不想让它自动交的场景。

        `deadline_ts`（临期兜底用）：剩余时间不足时**拒绝开工/拒绝提交**，
        避免"跑到一半已过截止"还硬提交一份迟到作业。
        """
        def work():
            task = self._find_task(task_id)
            if task is None:
                raise ValueError("任务不存在: " + str(task_id))

            def say(m):
                if log:
                    try:
                        log(m)
                    except Exception:
                        pass

            def _left():
                return (float(deadline_ts) - time.time()) if deadline_ts else None

            steps, errors = [], []

            def _step(name, fn, idx=None, total=None):
                """跑一步；失败记录但不中断（尽力把能做的做完）。

                **每一步都必须落日志 + 更新进度标签**：用户报障"点了全自动之后
                进度条走半天，不知道卡在哪" —— 之前整条链路只有一个 "oneclick"
                任务名，中途不更新 label，界面只能显示一个不动的条。
                """
                tag = ("步骤 %s/%s：" % (idx, total)) if (idx and total) else ""
                try:
                    say("▶ " + tag + name)
                    try:
                        self._set_progress(("正在一键完成 · " + tag + name)[:80], "")
                    except Exception:
                        pass
                    t0 = time.time()
                    r = fn()
                    dt = time.time() - t0
                    ok = True
                    if isinstance(r, dict) and r.get("ok") is False:
                        ok = False
                        errors.append("%s: %s" % (name, r.get("error") or r.get("note") or ""))
                    steps.append({"name": name, "ok": ok, "elapsed": round(dt, 1)})
                    say("%s %s（%.1fs）" % ("✔" if ok else "✘", tag + name, dt))
                    return r
                except Exception as e:
                    errors.append("%s: %s" % (name, str(e)[:160]))
                    steps.append({"name": name, "ok": False})
                    say("✘ " + tag + name + "（出错：" + str(e)[:120] + "）")
                    return None

            tt = self._one_click_type(task)
            say("一键完成：%s（类型：%s）" % (task.title, tt.label))

            # 临期兜底：留给"作答 + 回填 + 提交"的余量不足时直接放弃，
            # 绝不产出一份注定迟到的提交（平台也可能因此拒绝）。
            left0 = _left()
            if left0 is not None and left0 <= 30:
                msg = "距截止只剩 %.0f 秒，放弃执行（来不及安全提交）" % max(left0, 0)
                say("· " + msg)
                return {"ok": False, "steps": [], "errors": [msg],
                        "stopped_before_submit": bool(stop_before_submit),
                        "type": tt.value, "type_label": tt.label}

            # 临期兜底的防重复提交闸：本地缓存可能已过时（用户可能在手机/网页
            # 上先交了）。只有平台状态**明确仍是未交**才继续；读不出就不冒险。
            if verify_status:
                st = self.fresh_task_status(task)
                if st == "submitted":
                    msg = "平台状态复核：这条作业已提交，取消自动提交（避免重复提交）"
                    say("· " + msg)
                    return {"ok": False, "steps": [], "errors": [msg],
                            "stopped_before_submit": bool(stop_before_submit),
                            "type": tt.value, "type_label": tt.label}
                if st != "open":
                    msg = "平台状态复核失败：无法确认是否仍未提交，为避免重复提交已取消"
                    say("· " + msg)
                    return {"ok": False, "steps": [], "errors": [msg],
                            "stopped_before_submit": bool(stop_before_submit),
                            "type": tt.value, "type_label": tt.label}
                say("平台状态复核：仍未提交，继续兜底")

            is_online = tt in (TaskType.CHOICE, TaskType.FILL, TaskType.JUDGE,
                              TaskType.SUBJECTIVE, TaskType.MIXED, TaskType.EXAM)
            if is_online:
                # 在线题链路：作答 → 回填（回填自带提交开关）
                # 核对答案在 UI 里是"给人看的对话框"，自动流程里没法弹窗，
                # 所以链路里省略它（用户想核对就单独点「核对答案」）。
                _do_submit = bool(auto_submit and not stop_before_submit)
                total = 2
                _step("自动作答",
                      lambda: self._sync_solve(
                          task_id, force_full_accuracy=force_full_accuracy), 1, total)

                def _fill_now():
                    # 作答可能耗时很久；提交前再查一次剩余时间
                    left = _left()
                    if left is not None and left <= 15:
                        raise RuntimeError("距截止不足 15 秒，已取消提交（避免迟到作业）")
                    return self._sync_fill(task_id, submit=_do_submit)

                fill_res = _step("回填网页" + ("并提交" if _do_submit else ""),
                                 _fill_now, 2, total)
                # 回填成功 ≠ 提交成功：验证码/未确认必须如实记成失败，
                # 否则临期兜底会对外报"完成"，而平台上其实没交。
                if _do_submit and isinstance(fill_res, dict):
                    sub = fill_res.get("submit")
                    if isinstance(sub, dict) and sub:
                        if sub.get("need_captcha"):
                            errors.append("提交需要人工验证码（浏览器已显示，请人工完成后提交）")
                            steps.append({"name": "提交（需人工验证码）", "ok": False})
                        elif not sub.get("submitted") and not sub.get("unconfirmed"):
                            errors.append("提交未确认：%s" % (sub.get("msg") or "平台未返回结果"))
                            steps.append({"name": "提交（未确认）", "ok": False})

            else:
                # 2026-12-06：报告/上传类不再由本程序生成报告（用户流程改为
                # 下载资料 → DSH 写 → 上传报告）；未知类型也不猜。
                # 这条护栏同时挡住 headless `python -m backend oneclick`。
                msg = ("「%s」不支持一键完成：报告/上传类请用「下载资料 → 上传报告」，"
                       "未知类型请先识别形式" % tt.label)
                say("· " + msg)
                errors.append(msg)

            ok = not errors
            say("一键完成%s%s" % ("成功" if ok else "部分完成",
                                 ("" if ok else "：" + "；".join(errors[:3]))))
            return {"ok": ok, "steps": steps, "errors": errors,
                    "stopped_before_submit": bool(stop_before_submit),
                    "type": tt.value, "type_label": tt.label}
        self._run(work, on_done, "oneclick")

    # ------------------------------------------------------------------
    # 同步版子步骤（只给 one_click_task 的 work() 用）
    #
    # 它们都是"提交一个子 job 并等它结束"。**必须在 worker 线程内跑**
    # （one_click_task 本身就是队列里的 job）；`JobQueue.submit` 会识别
    # "当前就是 worker 线程"并就地执行，从而既保持所有浏览器操作同线程，
    # 又不会出现"worker 等一份排在自己后面的工作"的自锁死（曾导致
    # 进度卡住 1800s、界面无步骤信息、关程序时闪退）。
    #
    # 超时余量：真机上作答几十题可能很久，这里保留原量级；超时不再返回
    # 一个没有原因的 {"ok": False}（那会让上层报出空错误），而是写明"超时"。
    # ------------------------------------------------------------------
    def _sync_wait(self, submit, wait_s: float, what: str, default_ok: bool):
        """提交子步骤并等它结束；**队列停机/超时都如实返回原因**。

        为什么不用一句 `ev.wait(wait_s)`：若队列已停机（用户正在退出程序），
        没人会再回调，一句死等会把退出流程也一起拖住（最长等满 wait_s）。
        现在按 0.2s 轮询，队列一停就立刻退出。
        """
        res = {}
        ev = threading.Event()
        submit(lambda ok, r: (res.update(ok=ok, r=r), ev.set()))
        deadline = time.time() + float(wait_s)
        while not ev.is_set():
            if not self._jobs.is_running():
                return {"ok": False, "error": "程序正在退出，%s 已中止" % what}
            if time.time() >= deadline:
                return {"ok": False,
                        "error": "%s超时（%.0f 秒内未结束）" % (what, wait_s)}
            ev.wait(0.2)
        r = res.get("r")
        if isinstance(r, dict):
            return r
        if res.get("ok") is False:
            return {"ok": False, "error": str(r)[:200] or "%s失败" % what}
        return {"ok": default_ok}

    def _sync_solve(self, task_id, force_full_accuracy: bool = False):
        """同步版：自动作答（one_click 内部用，避免嵌套回调）。"""
        return self._sync_wait(
            lambda cb: self.solve_task(task_id, on_done=cb,
                                       force_full_accuracy=force_full_accuracy),
            1800, "自动作答", False)

    def _sync_fill(self, task_id, submit: bool = False):
        """同步版：回填网页（submit=True 时连同提交一起做）。"""
        return self._sync_wait(
            lambda cb: self.fill_task(task_id, submit=bool(submit), on_done=cb),
            1200, "回填网页", True)

    def _sync_report(self, task_id):
        return self._sync_wait(
            lambda cb: self.gen_lab_report(task_id, on_done=cb), 1800, "生成报告", True)

    def _sync_upload(self, task_id):
        """上传：取任务已生成的文档路径，走 submit_file。"""
        task = self._find_task(task_id)
        path = ""
        try:
            extra = getattr(task, "extra", None) or {}
            for k in ("doc_path", "report_path", "docx_path"):
                v = extra.get(k)
                if v and os.path.exists(str(v)):
                    path = str(v)
                    break
                if v:
                    cand = str(BASE_DIR / str(v))
                    if os.path.exists(cand):
                        path = cand
                        break
        except Exception:
            path = ""
        if not path:
            return {"ok": False, "error": "没有可上传的文档（请先生成报告）"}
        return self._sync_wait(
            lambda cb: self.submit_file(task_id, path, on_done=cb),
            900, "上传文档", True)

    def run_experiment_on_server(self, task_id: str, experiment_id: str = "",
                                 cmd: str = "", log=None, on_done=None):
        """在服务器上跑实验：显式命令优先，否则用实验定义里的服务器脚本。"""
        if cmd:
            return self.run_lab_on_server(task_id, cmd, log=log, on_done=on_done)
        try:
            from plugins.experiment import service as _exp
            script = _exp.server_script_for(experiment_id) if experiment_id else ""
        except Exception:
            script = ""
        return self.run_lab_on_server(task_id, script, log=log, on_done=on_done)


    def upload_to_server(self, local_path: str, remote_path: str, on_done=None):
        def work():
            self.ensure_ssh().upload(local_path, remote_path)
            return "已上传: " + local_path + " -> " + remote_path
        self._run(work, on_done, "ssh_upload")

    def download_from_server(self, remote_path: str, local_path: str, on_done=None):
        def work():
            self.ensure_ssh().download(remote_path, local_path)
            return "已下载: " + remote_path + " -> " + local_path
        self._run(work, on_done, "ssh_download")

    def set_browser_visible(self, visible: bool, on_done=None):
        """**用户显式**切换自动化浏览器可见性（勾选框/菜单）——会持久保存。

        与 `open_task_in_browser` 的区别（这是原先混乱的根源）：
          · 本方法 = 用户改偏好 → 写配置，长期生效；
          · open_task_in_browser = 临时看一眼 → 不改配置，用完恢复。
        配置同步写；浏览器收尾排入浏览器线程队列执行——GUI 线程直接
        quit Playwright 会和后台任务互抢、可能死锁。
        """
        self.cfg.set("browser", "headless", not visible)
        self.cfg.save()
        self._notify_browser_visible(bool(visible))

        def teardown():
            try:
                if self.browser:
                    self.browser.quit()
            except Exception:
                pass
            self.browser = None
            self.auth = None
            self.scanner = None
            return "浏览器已按" + ("显示" if visible else "隐藏") + "模式收尾（下次操作自动生效）"
        self._run(teardown, on_done, "set_visible")

    def shutdown(self):
        self.stop_reminders()
        try:
            self.watcher.stop()
        except Exception:
            pass
        # 浏览器任务队列也必须停净：worker 是 daemon 线程，退出时它若还在跑
        # （同步 Playwright 调用 / 卡在任何等待上），解释器与 Qt 一边拆对象一边被它用
        # → 偶发 0xC0000005，表现就是"关窗口/点退出时闪退，日志里什么都没有"。
        # 先 cancel（丢排队 + 打断可中断等待）再 join，收紧队列里的自锁死链路。
        try:
            stopped = self._jobs.shutdown(join_timeout=3.0, cancel_first=True)
            if not stopped:
                self._event_log.append(
                    "退出时浏览器任务线程 3s 内未结束（可能在等页面/被锁死）；"
                    "已放弃 join，进程继续退出", level="warn")
        except Exception as e:
            try:
                self._event_log.append("任务队列停机异常: %s" % e, level="warn")
            except Exception:
                pass
        # 退出前把后台线程停净（join）：daemon 线程若还在跑就解释器/Qt teardown，
        # 会偶发 0xC0000005（表现：点退出/自检退出时偶发崩溃）。
        for t in (getattr(getattr(self, "reminder", None), "_thread", None),
                  getattr(getattr(self, "watcher", None), "_thread", None)):
            try:
                if t is not None and t.is_alive():
                    t.join(timeout=2.0)
            except Exception:
                pass
        try:
            if getattr(self, "ssh", None):
                self.ssh.close()
        except Exception:
            pass
        try:
            if self.browser:
                self.browser.close()
        except Exception:
            pass
        try:
            self.db.close()
        except Exception:
            pass


def _status_safe(s: str) -> TaskStatus:
    try:
        return TaskStatus(s)
    except Exception:
        return TaskStatus.NOT_STARTED


def _type_safe(s: str) -> TaskType:
    """容错读 `task_type` 列。

    **不能用 `TaskType(col)` 裸构造**：库里一旦有脏值（手工改库、旧版本
    写下过、或未来改过成员名），它会抛 `ValueError`；而 `load_cached_tasks`
    的循环是 `except: continue` —— 结果是**整条作业从列表里静默消失**，
    而不是"类型显示不对"。类型识别错了顶多重答一次，作业消失了用户
    根本无从下手，所以这里必须容错。与 `_status_safe` 同一口径。
    """
    try:
        return TaskType(s or "unknown")
    except Exception:
        return TaskType.UNKNOWN


def _safe_extra(t) -> dict:
    """容错读 `t.extra`，**保证返回 dict**。

    `extra` 是数据库里的一个 TEXT 列，历史/手工改库/旧版本都可能留下
    非 dict 的值（字符串、数组、数字）。一旦有人在内存里把它写成脏值，
    裸用 `t.extra or {}` 会在 `dict(...)`、`{**x}`、`.get(...)` 处抛
    `ValueError`/`TypeError`，把**整条任务行**从列表里打掉——与
    `_type_safe` 同一个道理：宁可类型/状态显示得保守，也不能让作业消失。

    实现优先走 `Task.safe_extra()`（`kernel.models`，唯一出处）；
    这里保留兜底是为了兼容测试桩等没有该方法的对象。
    """
    fn = getattr(t, "safe_extra", None)
    if callable(fn):
        try:
            got = fn()
            if isinstance(got, dict):
                return got
        except Exception:
            pass
    got = getattr(t, "extra", None)
    return got if isinstance(got, dict) else {}