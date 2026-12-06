# -*- coding: utf-8 -*-
"""后端层（backend/）验证：无 Qt 可跑 + 门面契约完整 + 事件流可用 + 异常不穿透。

这是「前后端分离」的守门测试。它保证四件事：

A. **后端真的不需要 Qt**：在子进程里装 import 钩子禁止 PySide6，仍能建起整个后端
   （28 个插件、33 个服务）—— 用 `python -m backend check` 的退出码收口；
B. **门面不漏能力**：静态扫 `ui/` 里每一处 `ctrl.X`，断言 `HomeworkAPI` 都有对应成员
   （少数被刻意收编的内部访问走显式映射表）。这条能防止"分离做着做着又漏回去"；
C. **门面签名对得上**：AST 扫 `backend/api.py` 里所有 `_call(self._ctrl.X, ...)`，
   用 `inspect.signature` 校验位置参数/关键字参数与真实 Controller 方法兼容；
D. **异常不穿透**：后端方法抛错时，前端拿到的是 (False, 文案) 回调 + 事件，不是异常。

离线、无 GUI、无网络。运行：python tests\\test_backend_api.py
"""
from __future__ import annotations

import ast
import inspect
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import textwrap
import time

BASE = pathlib.Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

_PASS = 0
_FAIL = 0
_FAILURES = []


def check(name, cond, detail=""):
    global _PASS, _FAIL
    if cond:
        _PASS += 1
        print("PASS %s" % name)
    else:
        _FAIL += 1
        _FAILURES.append("%s | %s" % (name, detail))
        print("FAIL %s | %s" % (name, detail))


# ---------------------------------------------------------------------------
# 夹具：隔离的配置 + 数据库（绝不碰用户真实 config.yaml / data/app.db）
# ---------------------------------------------------------------------------
def _temp_env(tmp: pathlib.Path) -> str:
    """写一份最小 config.yaml，db 落在临时目录，返回其路径。"""
    db = (tmp / "app.db").as_posix()
    cfg = tmp / "config.yaml"
    cfg.write_text(textwrap.dedent("""\
        storage:
          db_path: "%s"
        llm:
          base_url: "https://api.openai.com/v1"
          api_key: ""
          model: "gpt-4o-mini"
        account:
          username: ""
          password: ""
        browser:
          headless: true
        selectors: {}
        humanize: {}
        """) % db, encoding="utf-8")
    return str(cfg)


def _hooked_import_script(cfg_path: str) -> str:
    """子进程脚本：禁止 PySide6，然后完整建一次后端 + 读一次自述。"""
    return textwrap.dedent("""\
        import sys, importlib.abc, json
        BANNED = ("PySide6", "shiboken6", "PyQt5", "PyQt6")
        class _Ban(importlib.abc.MetaPathFinder):
            def find_spec(self, name, path=None, target=None):
                if name.split(".")[0] in BANNED:
                    raise ImportError("Qt 被本测试禁止: " + name)
                return None
        sys.meta_path.insert(0, _Ban())
        sys.path.insert(0, %r)
        from backend import create_backend
        be = create_backend(config_path=%r)
        d = be.api.describe()
        print(json.dumps({
            "qt_loaded": [m for m in sys.modules if m.split(".")[0] in BANNED],
            "plugins": len(be.host.status()["loaded"]),
            "failed": be.host.status()["failed"],
            "services": len(d["services"]),
            "has_topics": len(d["topics"]),
        }, ensure_ascii=False))
        be.stop()
        """) % (str(BASE), cfg_path)


# ---------------------------------------------------------------------------
# A. 后端不需要 Qt
# ---------------------------------------------------------------------------
def test_qt_free(tmp: pathlib.Path):
    cfg = _temp_env(tmp)
    r = subprocess.run([sys.executable, "-X", "utf8", "-c", _hooked_import_script(cfg)],
                       cwd=str(BASE), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=180)
    out = (r.stdout or "").strip()
    last = out.splitlines()[-1] if out else ""
    try:
        info = json.loads(last)
    except Exception:
        info = None
    check("A1 禁用 Qt 后仍能建起后端", r.returncode == 0 and info is not None,
          "rc=%s stderr=%s" % (r.returncode, (r.stderr or "")[-400:]))
    if info:
        check("A2 全程没有加载 Qt 模块", info["qt_loaded"] == [], str(info["qt_loaded"]))
        check("A3 插件全部装载成功", info["plugins"] >= 20 and not info["failed"],
              "loaded=%s failed=%s" % (info["plugins"], info["failed"]))
        check("A4 后端服务注册可用", info["services"] >= 20, str(info["services"]))
        check("A5 事件主题自述完整", info["has_topics"] >= 9, str(info["has_topics"]))

    # 命令行入口：退出码即结论
    r2 = subprocess.run([sys.executable, "-X", "utf8", "-m", "backend", "check",
                         "--config", cfg],
                        cwd=str(BASE), capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=180)
    check("A6 `python -m backend check` 退出 0", r2.returncode == 0,
          "rc=%s out=%s" % (r2.returncode, (r2.stdout or "")[-500:]))
    check("A7 自检输出含结论行", "后端可正常工作" in (r2.stdout or ""),
          (r2.stdout or "")[-200:])

    r3 = subprocess.run([sys.executable, "-X", "utf8", "-m", "backend", "tasks",
                         "--config", cfg, "--json"],
                        cwd=str(BASE), capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=180)
    ok_json = False
    try:
        ok_json = isinstance(json.loads((r3.stdout or "").strip()), list)
    except Exception:
        ok_json = False
    check("A8 headless 能读任务列表（空库也给 []）", r3.returncode == 0 and ok_json,
          "rc=%s out=%s" % (r3.returncode, (r3.stdout or "")[:200]))


# ---------------------------------------------------------------------------
# B. 门面契约完整（ui 里用到的每个 api.X 都能在门面上找到）
# ---------------------------------------------------------------------------
# ui/ 里**不允许**再出现的东西（前后端分离的护栏）。
_FORBIDDEN_IN_UI = {
    "self.ctrl": "前端不得再持有 Controller（应走 api.*）",
    "win.ctrl": "同上",
    "ctrl.cfg": "配置读写走 api.get_setting/set_setting",
    "ctrl.db": "库层走 api.kv_*/set_task_extra",
    "ctrl.watcher": "见 api.pause_status_watch",
    "ctrl.hz": "见 api.target_accuracy/set_target_accuracy",
    "ctrl.browser.": "见 api.open_url_in_browser",
    "ctrl._run": "见 api.run",
    "ctrl._template_lib_dir": "见 api.template_library_dir",
}
# 前端不得直接调用的**状态化后端入口**（有连接/进程/注册表/文件状态的那类）。
# 纯函数工具（to_abs/to_rel/describe_countdown/risk_of/模板格式化）不在此列：
# 它们是无状态的数据变换，前端共用不构成越界，也搬走不会带来任何解耦收益。
_FORBIDDEN_CALLS = (
    "LLMClient(", "SSHClient(", "Controller(",
    "build_diag_bundle(", "build_calibration_report(",
    "storage.usage(", "storage.clean(", "storage.clean_process_files(",
    "storage.repair_paths(", "storage.fmt_size(",
    "Profile(", "Profile.parse_schedule_text(",
    "autostart.service", "lab_experiments.match_experiment(",
)


def _ui_api_names() -> set:
    names = set()
    for p in (BASE / "ui").rglob("*.py"):
        txt = p.read_text(encoding="utf-8", errors="replace")
        names |= set(re.findall(r"(?:self|win)\.api\.([A-Za-z_][A-Za-z0-9_]*)", txt))
    return names


def _ui_sources() -> dict:
    return {p.name: p.read_text(encoding="utf-8", errors="replace")
            for p in (BASE / "ui").rglob("*.py")}


def test_facade_complete():
    from backend.api import HomeworkAPI
    names = _ui_api_names()
    check("B0 ui/ 里确实在走门面（>20 个 api 成员）", len(names) > 20, str(len(names)))
    missing = sorted(n for n in names if not hasattr(HomeworkAPI, n))
    check("B1 HomeworkAPI 覆盖 ui/ 用到的全部后端能力", not missing,
          "缺失: %s" % ", ".join(missing))

    # 护栏：Controller 本体与其子对象不得再出现在前端
    src = _ui_sources()
    hits = []
    for fname, txt in src.items():
        for needle, why in _FORBIDDEN_IN_UI.items():
            if needle in txt:
                hits.append("%s: %s（%s）" % (fname, needle, why))
    check("B2 前端不再持有 Controller / 不捅其子对象", not hits, "; ".join(hits[:5]))

    # 护栏：状态化后端入口不得被前端直接调
    # 用词边界匹配——否则 `_EmptyProfile()` 会被 "Profile(" 误伤（踩过一次）
    call_hits = []
    for fname, txt in src.items():
        for needle in _FORBIDDEN_CALLS:
            if re.search(r"(?<![\w.])" + re.escape(needle), txt):
                call_hits.append("%s -> %s" % (fname, needle))
    check("B3 前端不直接调状态化后端入口（LLM/SSH/存储/Profile/自启…）",
          not call_hits, "; ".join(call_hits[:6]))

    # 护栏：前端不自己 new Controller
    ctrl_hits = [f for f, t in src.items() if re.search(r"\bController\s*\(", t)]
    check("B4 前端不自己 new Controller", not ctrl_hits, str(ctrl_hits))

    check("B5 门面不暴露宿主/注册表内胆",
          not any(hasattr(HomeworkAPI, x)
                  for x in ("host", "registry", "_run_raw")))


# ---------------------------------------------------------------------------
# C. 门面签名与真实 Controller 对得上
# ---------------------------------------------------------------------------
def test_signatures():
    from plugins.controller.service import Controller
    src = (BASE / "backend" / "api.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    issues = []
    checked = 0
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "_call"):
            continue
        tgt = node.args[0] if node.args else None
        if not (isinstance(tgt, ast.Attribute) and isinstance(tgt.value, ast.Attribute)
                and getattr(tgt.value, "attr", "") == "_ctrl"):
            continue
        name = tgt.attr
        npos = len(node.args) - 1
        kw = set()
        for k in node.keywords:
            if k.arg == "pass_kwargs" and isinstance(k.value, ast.Dict):
                kw |= {kk.value for kk in k.value.keys if isinstance(kk, ast.Constant)}
        fn = getattr(Controller, name, None)
        if fn is None:
            issues.append("%s: Controller 里没有这个方法" % name)
            continue
        checked += 1
        params = list(inspect.signature(fn).parameters.values())[1:]   # 去 self
        has_kw = any(p.kind == p.VAR_KEYWORD for p in params)
        ordered = [p for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
        allowed = {p.name for p in params}
        if npos > len(ordered):
            issues.append("%s: 位置参数 %d 个，方法只有 %d 个" % (name, npos, len(ordered)))
        if not has_kw:
            if "on_done" not in allowed:
                issues.append("%s: 不接受 on_done（门面靠它发完成事件）" % name)
            for k in sorted(kw):
                if k in allowed:
                    pass
                else:
                    issues.append("%s: 不接受关键字 %s" % (name, k))
            # 必填参数必须由位置参数或 pass_kwargs 提供
            supplied = {p.name for p in ordered[:npos]} | kw
            for p in ordered:
                if p.default is p.empty and p.name not in supplied:
                    issues.append("%s: 必填参数 %s 没传" % (name, p.name))
        # 位置参数与关键字不得重复传同一个形参
        for p in ordered[:npos]:
            if p.name in kw:
                issues.append("%s: %s 既按位置又按关键字传了" % (name, p.name))
    check("C1 扫到足够多的门面调用点（>25）", checked > 25, str(checked))
    check("C2 全部门面调用与 Controller 签名兼容", not issues,
          "; ".join(issues[:8]))


# ---------------------------------------------------------------------------
# D. 事件流 + 异常不穿透
# ---------------------------------------------------------------------------
class _FakeCtrl:
    """最小替身：只为验证门面的包装语义（事件/回调/异常兜底）。"""

    def __init__(self):
        self.raise_on = ""
        self.seen = []

    def check_login(self, on_done=None):
        if self.raise_on == "check_login":
            raise RuntimeError("后端炸了")
        self.seen.append("check_login")
        on_done(True, {"logged_in": True})

    def is_busy(self):
        return False

    def job_status(self):
        return {"busy": False, "name": None, "label": "", "progress": "", "queued": 0}

    def cancel(self):
        return 0


def test_events_and_isolation():
    from backend.api import HomeworkAPI
    from backend.events import TOPIC_LOG, TOPIC_JOB, TOPIC_STATUS

    ctrl = _FakeCtrl()
    api = HomeworkAPI(ctrl)
    jobs, logs, status = [], [], []
    api.on(TOPIC_JOB, lambda **kw: jobs.append(kw))
    api.on(TOPIC_LOG, lambda **kw: logs.append(kw))
    api.on(TOPIC_STATUS, lambda **kw: status.append(kw))

    got = {}
    api.check_login(on_done=lambda ok, res: got.update(ok=ok, res=res))
    check("D1 on_done 收到 (True, 结果对象)", got.get("ok") is True
          and got.get("res") == {"logged_in": True}, str(got))
    check("D2 发出 job.started / job.finished",
          [j.get("phase") for j in jobs] == ["started", "finished"], str(jobs))
    check("D3 完成后事件带 label", jobs[-1].get("label") == "检查登录", str(jobs[-1]))

    api.emit_log("前端写的日志", level="warn", task_id="T1")
    check("D4 emit_log 走同一条事件管线",
          logs and logs[-1]["msg"] == "前端写的日志" and logs[-1]["level"] == "warn",
          str(logs[-1:]))

    # 广播：同一个主题能挂多个订阅者（旧方案是单播属性回调，第二个人会覆盖第一个）
    second = []
    api.on(TOPIC_LOG, lambda **kw: second.append(kw["msg"]))
    api.emit_log("广播测试")
    check("D5 一个主题支持多个订阅者（旧属性回调是单播）",
          second == ["广播测试"] and len(logs) >= 2, "%s / %s" % (second, len(logs)))

    # 异常不穿透
    ctrl.raise_on = "check_login"
    boom = {}
    jobs.clear()
    try:
        api.check_login(on_done=lambda ok, res: boom.update(ok=ok, res=res))
        raised = None
    except Exception as e:      # noqa: BLE001
        raised = e
    check("D6 后端异常不穿透到前端", raised is None, repr(raised))
    check("D7 异常被转成 (False, 文案) 回调", boom.get("ok") is False
          and "后端炸了" in str(boom.get("res")), str(boom))
    check("D8 异常也发到日志事件流",
          any(kw.get("level") == "error" for kw in logs), str(logs[-2:]))

    # 坏订阅者不连坐
    api.on(TOPIC_LOG, lambda **kw: 1 / 0)
    n = api.emit_log("坏订阅者在场")
    check("D9 订阅者抛错不影响派发", n >= 1, str(n))

    # 查询类方法失败给安全空值，而不是抛
    class _Broken:
        pass
    api2 = HomeworkAPI(_Broken())
    check("D10 查询失败给安全空值",
          api2.load_cached_tasks() == [] and api2.is_busy() is False
          and api2.job_status().get("busy") is False, "")


def test_redact():
    from backend.api import _redact
    raw = {"llm": {"api_key": "sk-secret", "model": "gpt-4o-mini"},
           "account": {"username": "u1", "password": "p1"},
           "ssh": {"key_filename": "C:/k.pem"}, "storage": {"db_path": "data/app.db"}}
    out = _redact(raw)
    check("D11 配置脱敏命中敏感键", out["llm"]["api_key"] == "***"
          and out["account"]["password"] == "***" and out["ssh"]["key_filename"] == "***",
          str(out))
    check("D12 脱敏不动普通键", out["llm"]["model"] == "gpt-4o-mini"
          and out["account"]["username"] == "u1"
          and out["storage"]["db_path"] == "data/app.db", str(out))


def test_subscriber_signatures():
    """便捷订阅方法的**文档签名必须真的能用**。

    真实事故：事件总线是 `handler(topic=..., **payload)` 调订阅者的，
    而 `HomeworkAPI.on_log` 的 docstring 写的是 `handler(msg, level, task_id)`，
    实现却直接把 handler 挂上去 —— 结果按文档写的订阅者一收到事件就
    TypeError（被总线隔离）。headless 扫描时表现为：**命令跑完了，
    52 秒里一条进度都没打出来**，只有 offscreen 测试看不出来。
    """
    from backend.api import HomeworkAPI

    ctrl = _FakeCtrl()
    api = HomeworkAPI(ctrl)

    seen = {}

    def log_handler(msg, level="info", task_id=""):          # 严格按 docstring 写
        seen["log"] = (msg, level, task_id)

    def status_handler(msg):
        seen["status"] = msg

    def watch_handler(msg, level="info", task_id=""):
        seen["watch"] = (msg, level, task_id)

    api.on_log(log_handler)
    api.on_status(status_handler)
    api.on_watch(watch_handler)

    api.emit_log("一行日志", level="warn", task_id="T9")
    check("D13 on_log 按文档签名可用（不多传 topic）", seen.get("log") == ("一行日志", "warn", "T9"),
          str(seen.get("log")))
    api.events.emit("status", msg="状态栏一句")
    check("D14 on_status 按文档签名可用", seen.get("status") == "状态栏一句",
          str(seen.get("status")))
    api.events.emit("watch", msg="监视消息", level="warn", task_id="T1")
    check("D15 on_watch 按文档签名可用", seen.get("watch") == ("监视消息", "warn", "T1"),
          str(seen.get("watch")))

    # 原始 on() 仍然透传 topic（高级用法）
    raw = {}
    api.on("log", lambda topic="", msg="", **kw: raw.update(topic=topic, msg=msg))
    api.emit_log("原始订阅")
    check("D16 原始 on() 仍能拿到 topic", raw.get("topic") == "log" and raw.get("msg") == "原始订阅",
          str(raw))


def test_cli_subscribers_accept_topic():
    """`python -m backend` 的 _Waiter 必须收下 topic —— 否则进度全被吃掉。"""
    import backend.__main__ as cli

    w = cli._Waiter("探测", timeout=1, quiet=True)
    try:
        # 事件总线会带 topic 关键字调用
        w.on_log(topic="log", msg="m", level="info", task_id="")
        w.on_status(topic="status", msg="s")
        w.on_job(topic="job", phase="finished", label="L", ok=True, msg="done")
        w.on_done(True, "res")
    except TypeError as e:
        check("D17 _Waiter 能接下总线带 topic 的调用", False, repr(e))
        return
    check("D17 _Waiter 能接下总线带 topic 的调用", True)
    check("D18 _Waiter 仍能收到日志/完成", w.logs and w.done.is_set() and w.ok,
          (w.logs, w.done.is_set(), w.ok))


# ---------------------------------------------------------------------------
# E. 真实组装：Backend 生命周期 + 自述
# ---------------------------------------------------------------------------
def test_backend_lifecycle(tmp: pathlib.Path):
    from backend import create_backend
    (tmp / "life").mkdir(parents=True, exist_ok=True)
    cfg = _temp_env(tmp / "life")
    be = create_backend(config_path=cfg)
    try:
        st = be.status()
        check("E1 Backend 装载出插件", len(st["plugins"]["loaded"]) >= 20,
              str(len(st["plugins"]["loaded"])))
        d = be.api.describe()
        check("E2 describe() 给出前端需要的字段",
              {"busy", "llm_ready", "browser_visible", "status_watch_paused",
               "target_accuracy", "cached_tasks", "services", "topics"} <= set(d),
              str(sorted(d)))
        check("E3 数据库是隔离的临时库", "life" in st["db"].replace("\\", "/"), st["db"])
        check("E4 未启动时 started=False", st["started"] is False, str(st["started"]))
        be.start()
        check("E5 start() 后可重复调用且不炸",
              be.start() is be and be.status()["started"] is True, "")
        # 配置读写走门面
        be.api.set_setting("humanize", "target_accuracy", 0.9)
        check("E6 门面能写配置", abs(be.api.get_setting("humanize", "target_accuracy",
                                                       default=0) - 0.9) < 1e-9, "")
        snap = be.api.settings_snapshot()
        check("E7 快照默认脱敏", snap.get("account", {}).get("password") in (None, "", "***"),
              str(snap.get("account")))
        # kv（原来 ui 直接捅 ctrl.db）
        check("E8 键值读写走门面", be.api.kv_set("t_key", "v") and
              be.api.kv_get("t_key") == "v", "")
        check("E9 set_task_extra 走门面", be.api.set_task_extra("__nope__", {"a": 1}) is True, "")
    finally:
        be.stop()
        be.stop()      # 幂等
    check("E10 stop() 幂等", True)


def test_problems_lists_cause(tmp: pathlib.Path):
    from backend import create_backend
    (tmp / "probs").mkdir(parents=True, exist_ok=True)
    be = create_backend(config_path=_temp_env(tmp / "probs"))
    try:
        probs = be.problems()
        # 临时配置里没有 API Key，所以必然报"大模型未配置"——而不是插件/控制器问题
        check("E11 problems() 如实点名未配置项",
              any("大模型未配置" in p for p in probs), str(probs))
        check("E12 健康后端不报插件失败",
              not any("装载失败" in p for p in probs), str(probs))
    finally:
        be.stop()


def main():
    tmp_root = pathlib.Path(tempfile.mkdtemp(prefix="dsh_backend_test_"))
    t0 = time.time()
    try:
        test_facade_complete()
        test_signatures()
        test_events_and_isolation()
        test_subscriber_signatures()
        test_cli_subscribers_accept_topic()
        test_redact()
        test_backend_lifecycle(tmp_root)
        test_problems_lists_cause(tmp_root)
        test_qt_free(tmp_root)
    finally:
        if os.environ.get("KEEP_TMP") != "1":
            import shutil
            shutil.rmtree(tmp_root, ignore_errors=True)
    print("\n===== SUMMARY =====")
    print("PASS: %d  FAIL: %d   (%.1fs)" % (_PASS, _FAIL, time.time() - t0))
    if _FAILURES:
        print("--- failures ---")
        for f in _FAILURES:
            print("  " + f)
        sys.exit(1)


if __name__ == "__main__":
    main()
