# -*- coding: utf-8 -*-
"""后端体检：把 HomeworkAPI 的能力挨个过一遍，给出 OK/SKIP/FAIL 清单。

用法：
    python tools\\backend_smoke.py              # 离线体检（默认）
    python tools\\backend_smoke.py --online     # 额外跑一次真实联网扫描（登录+抓课程，只读）
    python tools\\backend_smoke.py --json       # 机器可读

设计要点：
1. **分两阶段跑**，因为两类检查要的环境正好相反：
   - 只读检查用**真实库**（`data/app.db`）——要看到你真实的任务；
   - 写入检查用**临时库**（`DSH_TEST_MODE=1`）——绝不能污染你的数据。
2. 每个能力单独 try：一个失败不连坐（后端本来就是这个设计，这里顺着来）。
3. 明确区分三类结论，不含糊：
   - OK    = 真的跑通了；
   - SKIP  = 需要账号/网络/外部条件，默认不动（用 --online 才跑）；
   - FAIL  = 报错了，需要看。
"""
from __future__ import annotations

import argparse
import os
import sys
import time
import traceback
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

OK, SKIP, FAIL = [], [], []


def ok(name, detail=""):
    OK.append(name)
    print("  ✔ %-34s %s" % (name, detail))


def skip(name, why=""):
    SKIP.append((name, why))
    print("  ○ %-34s %s" % (name, why))


def bad(name, detail=""):
    FAIL.append((name, detail))
    print("  ✘ %-34s %s" % (name, detail))


def probe(name, fn, *, expect=None, allow=()):
    """跑一个能力；异常只记这一项，不连坐。"""
    try:
        r = fn()
    except Exception as e:
        if isinstance(e, allow):
            ok(name, "预期内失败：%s" % str(e)[:60])
            return None
        bad(name, "%s: %s" % (type(e).__name__, str(e)[:90]))
        return None
    if expect is not None and not isinstance(r, expect):
        bad(name, "返回类型 %s，期望 %s" % (type(r).__name__, getattr(expect, "__name__", expect)))
        return r
    ok(name, "" if r is None else _brief(r))
    return r


def _brief(v):
    s = repr(v)
    return s if len(s) <= 70 else s[:67] + "..."


def make_backend():
    """构造一个后端（不 start()：只读/写入检查都不需要驻留 worker）。"""
    from backend import create_backend
    return create_backend()


# ---------------------------------------------------------------------------
def pass_assembly():
    print("\n== A. 装配：宿主 / 插件 / 服务 ==")
    be = make_backend()
    st = be.status()
    loaded = st["plugins"]["loaded"]
    failed = st["plugins"]["failed"]
    print("  · 配置文件: %s" % st["config"])
    print("  · 数据库  : %s" % st["db"])
    print("  · 插件    : 装载 %d / 失败 %d" % (len(loaded), len(failed)))
    if failed:
        bad("插件装载", str(failed))
    else:
        ok("插件装载", "%d 个全部就绪" % len(loaded))
    d = be.api.describe()
    ok("服务注册", "%d 个" % len(d["services"]))
    ok("事件主题", "%d 个" % len(d["topics"]))
    return be


def pass_readonly(be):
    """只读能力：跑在**真实库**上，看得见你真实的任务。"""
    print("\n== B. 只读能力（真实库 data/app.db）==")
    api = be.api

    probe("is_busy", api.is_busy, expect=bool)
    probe("job_status", api.job_status, expect=dict)
    probe("cancel（空闲时）", api.cancel, expect=int)
    probe("browser_visible", api.browser_visible, expect=bool)
    probe("status_watch_paused", api.status_watch_paused, expect=bool)
    probe("target_accuracy", api.target_accuracy, expect=float)
    probe("llm_ready", api.llm_ready, expect=bool)
    probe("db_path", api.db_path, expect=str)

    tasks = probe("load_cached_tasks", api.load_cached_tasks, expect=list) or []
    print("      └ 读到 %d 条任务" % len(tasks))
    if tasks:
        t = tasks[0]
        tid = str(getattr(t, "task_id", ""))
        probe("task_by_id", lambda: api.task_by_id(tid))
        probe("task_progress", lambda: api.task_progress(tid), expect=tuple)
        probe("load_questions", lambda: api.load_questions(tid), expect=list)
        probe("load_answers", lambda: api.load_answers(tid), expect=list)
        probe("classify_task", lambda: api.classify_task(t))
        probe("list_materials", lambda: api.list_materials(t), expect=list)
        probe("matlib_best_match", lambda: api.matlib_best_match(t), expect=str)
        probe("is_task_running", lambda: api.is_task_running(tid), expect=bool)
        probe("experiment_catalog", api.experiment_catalog, expect=list)
        probe("experiment_problems", api.experiment_problems, expect=list)
        probe("match_experiment_for", lambda: api.match_experiment_for(tid), expect=tuple)
    probe("cached_task_ids", api.cached_task_ids, expect=list)

    probe("get_setting(startup.auto_scan)", lambda: api.get_setting("startup", "auto_scan", default=None))
    snap = probe("settings_snapshot(脱敏)", api.settings_snapshot, expect=dict) or {}
    leaked = _secret_leaks(snap)
    if leaked:
        bad("配置脱敏", "疑似未脱敏字段: %s" % leaked)
    else:
        ok("配置脱敏", "敏感字段已打码")
    probe("kv_get", lambda: api.kv_get("smoke_probe", None))
    probe("matlib_files", api.matlib_files, expect=list)
    probe("matlib_shared", api.matlib_shared, expect=list)
    probe("template_library_dir", api.template_library_dir, expect=str)
    probe("autostart_enabled", api.autostart_enabled, expect=bool)
    probe("storage_usage", api.storage_usage, expect=list)
    probe("storage_fmt_size", lambda: api.storage_fmt_size(1536), expect=str)
    probe("find_wireshark", api.find_wireshark, expect=tuple)
    probe("plugin_status", api.plugin_status, expect=dict)
    probe("plugin_commands", api.plugin_commands, expect=list)
    probe("plugin_settings_pages", api.plugin_settings_pages, expect=list)
    probe("plugin_tray_actions", api.plugin_tray_actions, expect=list)
    probe("service_names", api.service_names, expect=list)
    probe("profile（个人信息对象）", api.profile)
    probe("parse_schedule_text", lambda: api.parse_schedule_text("线性代数,周远,一教101,1-16周,周三,1-2节"),
          expect=tuple)
    probe("calibration_report", lambda: api.calibration_report(""), expect=tuple)
    probe("export_diagnostics", api.export_diagnostics, expect=tuple)
    probe("test_ssh（配置为空应优雅失败）", lambda: api.test_ssh({}), expect=tuple)
    probe("test_llm（真实连通性，会走一次网络）", lambda: api.test_llm(_llm_ns(api)), expect=tuple)


def pass_writes(be_tmp):
    """写入能力：跑在**临时库**上，绝不动你的真实数据。"""
    print("\n== C. 写入能力（临时库，隔离）==")
    api = be_tmp.api
    print("  · 临时库: %s" % api.db_path())

    probe("kv_set/kv_get", lambda: (api.kv_set("smoke", "1"), api.kv_get("smoke"))[1])
    probe("set_task_extra", lambda: api.set_task_extra("SMOKE1", {"smoke": 1}), expect=bool)
    probe("save_answers", lambda: api.save_answers("SMOKE1", []), expect=bool)
    probe("set_stage", lambda: api.set_stage("SMOKE1", "answered"))
    probe("emit_log（事件流）", lambda: api.emit_log("体检日志", level="info"), expect=int)
    probe("notify（事件流）", lambda: api.notify("体检", "内容"), expect=int)
    probe("publish_tasks（事件流）", lambda: api.publish_tasks([]), expect=int)
    probe("write_log（落盘日志）", lambda: api.write_log("体检写盘", level="info"), expect=bool)

    got = {}

    def _sub(msg="", level="info", task_id=""):
        got["log"] = msg

    sub = api.on_log(_sub)
    api.emit_log("订阅回调")
    if got.get("log") == "订阅回调":
        ok("事件订阅（文档签名）", "回调收到正确内容")
    else:
        bad("事件订阅（文档签名）", "回调收到 %r" % got.get("log"))
    api.off(sub)
    api.emit_log("退订之后")
    if got.get("log") == "订阅回调":
        ok("退订生效", "退订后不再回调")
    else:
        bad("退订生效", "退订后仍收到了 %r" % got.get("log"))


def pass_online(be):
    """联网能力：真实登录 + 扫描（只读课程页，不做任何提交）。"""
    print("\n== D. 联网能力（真实登录 + 扫描；只读，不提交）==")
    import threading
    api = be.api
    done = threading.Event()
    res = {}

    def _d(ok_, result=None, **_kw):
        res["ok"], res["result"] = bool(ok_), result
        done.set()

    logs = []
    api.on_log(lambda msg="", level="info", task_id="", **_kw: logs.append(str(msg)))
    api.on_status(lambda msg="", **_kw: logs.append(str(msg)))
    api.on_job(lambda phase="", label="", ok=None, msg="", **_kw:
               logs.append("[job:%s] %s %s" % (phase, label, msg)))
    print("  · 开始扫描（最长 8 分钟）…")
    t0 = time.time()
    api.scan(on_done=_d)
    if not done.wait(480):
        bad("真实扫描", "超时")
        return
    dt = time.time() - t0
    if res.get("ok"):
        tasks = api.load_cached_tasks()
        ok("真实登录+扫描", "%.1fs，本地 %d 条任务" % (dt, len(tasks)))
        print("      └ 过程日志 %d 条，例如：" % len(logs))
        for l in logs[:4]:
            print("         %s" % l[:88])
    else:
        bad("真实登录+扫描", str(res.get("result"))[:120])
        for l in logs[-6:]:
            print("      └ %s" % l[:100])


def _secret_leaks(snap):
    hits = []
    for k, v in (snap.get("account") or {}).items():
        if "pass" in k and v not in ("", "***"):
            hits.append("account.%s" % k)
    for k, v in (snap.get("llm") or {}).items():
        if "key" in k and v not in ("", "***"):
            hits.append("llm.%s" % k)
    return hits


def _llm_ns(api):
    from types import SimpleNamespace
    return SimpleNamespace(
        base_url=api.get_setting("llm", "base_url", default=""),
        api_key=api.get_setting("llm", "api_key", default=""),
        model=api.get_setting("llm", "model", default=""),
        temperature=0.0, timeout=30)


def main() -> int:
    ap = argparse.ArgumentParser(prog="backend_smoke")
    ap.add_argument("--online", action="store_true", help="额外跑真实登录+扫描")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    args = ap.parse_args()

    print("后端体检（HomeworkAPI）")
    be = pass_assembly()
    try:
        pass_readonly(be)
        # 写入检查：另起一个"测试模式"后端 → Database 护栏会自动落到临时库
        os.environ["DSH_TEST_MODE"] = "1"
        be_tmp = pass_assembly()
        pass_writes(be_tmp)
        try:
            be_tmp.stop()
        except Exception:
            pass
        if args.online:
            pass_online(be)
    finally:
        try:
            be.stop()
        except Exception:
            pass

    print("\n===== 汇总 =====")
    print("OK %d   SKIP %d   FAIL %d" % (len(OK), len(SKIP), len(FAIL)))
    for n, why in FAIL:
        print("  ✘ %s — %s" % (n, why))
    for n, why in SKIP:
        print("  ○ %s — %s" % (n, why))
    return 1 if FAIL else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(2)
