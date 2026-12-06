# -*- coding: utf-8 -*-
"""`python -m backend` —— 无 Qt 的后端命令行入口。

存在的意义：**证明后端不依赖界面也能跑**。以前想看一眼"作业列表"必须先起
QApplication；现在可以直接：

    python -m backend check      # 装配 + 插件装载 + 健康清单，退出码即结论
    python -m backend tasks      # 本地缓存任务（不联网）
    python -m backend scan       # 真实扫描（联网）

约定：
- 退出码 0 = 成功，1 = 失败（可直接用于 CI / 启动脚本 / 计划任务）；
- `--json` 输出机器可读结果（给将来的 Web 前端/外部工具预留）；
- 有 `--config` 可指向别的配置文件，便于多账号/隔离测试。
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from pathlib import Path


def _fix_console() -> None:
    """中文 Windows 控制台是 GBK，直接 print 中文会 UnicodeEncodeError。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m backend",
        description="作业自动化 · 后端命令行（无 Qt）",
    )
    p.add_argument("command", nargs="?", default="check",
                   choices=["check", "status", "plugins", "tasks", "scan",
                            "classify", "oneclick"],
                   help="check=自检（默认） status=健康快照 plugins=插件状态 "
                        "tasks=本地任务 scan=联网扫描 classify=批量识别类型 "
                        "oneclick=一键完成某个任务")
    p.add_argument("--config", default="", help="指定配置文件（默认 config.yaml）")
    p.add_argument("--json", action="store_true", help="输出 JSON（机器可读）")
    p.add_argument("--timeout", type=float, default=600.0,
                   help="联网命令的最长等待秒数（默认 600）")
    p.add_argument("task_id", nargs="?", default="", help="oneclick 用的任务 id")
    return p


class _Waiter:
    """把后端线程回调变成同步等待（headless 脚本要的是"跑完再返回"）。

    注意签名：事件总线用 `handler(topic=..., **payload)` 调用订阅者，
    所以每个方法都必须收下 `topic`（用默认参数吞掉），否则每次事件都会
    TypeError 被隔离——表现为"命令跑完了，但过程一条日志都没有"。
    """

    def __init__(self, label: str, timeout: float, quiet: bool = False):
        self.label = label
        self.timeout = timeout
        self.quiet = quiet
        self.done = threading.Event()
        self.ok = False
        self.result = None
        self.logs: list = []

    def on_log(self, topic="", msg="", level="info", task_id="", **_kw) -> None:
        self.logs.append((str(level), str(msg)))
        if not self.quiet:
            tag = {"error": "失败", "warn": "注意", "success": "OK"}.get(str(level), "·")
            print("  %s %s" % (tag, msg))

    def on_status(self, topic="", msg="", **_kw) -> None:
        if not self.quiet:
            print("  → %s" % msg)

    def on_job(self, topic="", phase="", label="", ok=None, msg="", **_kw) -> None:
        if not self.quiet and phase == "finished":
            print("  %s %s%s" % ("OK" if ok else "失败", label,
                                 ("：" + str(msg)[:80]) if msg else ""))

    def on_done(self, ok, result=None, **_kw) -> None:
        self.ok = bool(ok)
        self.result = result
        self.done.set()

    def wait(self) -> bool:
        if not self.done.wait(self.timeout):
            print("%s 超时（%.0fs）" % (self.label, self.timeout))
            return False
        return self.ok


def _cmd_check(be, args) -> int:
    """自检：装配 + 插件装载 + 健康清单。退出码即结论。"""
    st = be.status()
    loaded = st["plugins"].get("loaded") or []
    failed = st["plugins"].get("failed") or {}
    disabled = st["plugins"].get("disabled") or []
    problems = be.problems()
    if args.json:
        print(json.dumps({"status": st, "problems": problems},
                         ensure_ascii=False, indent=2))
        return 0
    print("后端自检")
    print("  配置文件 : %s" % st["config"])
    print("  数据库   : %s" % st["db"])
    print("  插件     : 装载 %d / 禁用 %d / 失败 %d"
          % (len(loaded), len(disabled), len(failed)))
    for pid, why in failed.items():
        print("    %s: %s" % (pid, why))
    print("  后端服务 : %d 个（%s）"
          % (len(st["api"].get("services") or []),
             ", ".join((st["api"].get("services") or [])[:8]) + ("…" if
                      len(st["api"].get("services") or []) > 8 else "")))
    print("  本地任务 : %s 条" % st["api"].get("cached_tasks"))
    print("  大模型   : %s" % ("已配置" if st["api"].get("llm_ready") else "未配置"))
    print("  状态监视 : %s" % ("已暂停" if st["api"].get("status_watch_paused")
                              else ("运行中" if st["started"] else "未启动")))
    if problems:
        print("\n需要注意（不影响后端骨架运行）：")
        for p in problems:
            print("  ! %s" % p)
    hard_fail = (not loaded) or bool(failed)
    print("\n结论：%s" % ("后端装配异常" if hard_fail else "后端可正常工作"))
    return 1 if hard_fail else 0


def _cmd_status(be, args) -> int:
    st = be.status()
    if args.json:
        print(json.dumps(st, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(st, ensure_ascii=False, indent=2))
    return 0


def _cmd_plugins(be, args) -> int:
    st = be.host.status()
    if args.json:
        print(json.dumps(st, ensure_ascii=False, indent=2))
        return 0
    print("已装载 %d 个插件：" % len(st.get("loaded") or []))
    for it in st.get("loaded") or []:
        print("  %-18s %-14s v%s" % (it.get("id"), it.get("name"), it.get("version")))
    if st.get("disabled"):
        print("已禁用：" + ", ".join(st["disabled"]))
    if st.get("failed"):
        print("装载失败：")
        for pid, why in st["failed"].items():
            print("  %s: %s" % (pid, why))
    return 0 if not st.get("failed") else 1


def _cmd_tasks(be, args) -> int:
    tasks = be.api.load_cached_tasks()
    if args.json:
        print(json.dumps([_task_dict(t) for t in tasks], ensure_ascii=False, indent=2))
        return 0
    if not tasks:
        print("本地没有缓存任务（先跑 `python -m backend scan` 或启动 GUI 扫描一次）")
        return 0
    print("共 %d 条（来自本地库，未联网）：" % len(tasks))
    print("  %-14s %-8s %-12s %-10s %s" % ("任务ID", "状态", "形式", "阶段", "标题"))
    for t in tasks:
        print("  %-14s %-8s %-12s %-10s %s" % (
            str(getattr(t, "task_id", ""))[:14],
            _val(getattr(t, "status", "")),
            _val(getattr(t, "task_type", "")),
            _val(getattr(t, "stage", "")),
            str(getattr(t, "title", ""))[:44]))
    return 0


def _cmd_scan(be, args) -> int:
    print("开始扫描（联网，可能需要先登录）…")
    w = _Waiter("扫描", args.timeout)
    be.api.on_log(w.on_log)
    be.api.on_status(w.on_status)
    be.api.on_job(w.on_job)
    be.api.scan(on_done=w.on_done)
    ok = w.wait()
    tasks = be.api.load_cached_tasks()
    if args.json:
        print(json.dumps({"ok": ok, "count": len(tasks),
                          "tasks": [_task_dict(t) for t in tasks]},
                         ensure_ascii=False, indent=2))
        return 0 if ok else 1
    if ok:
        print("扫描完成：本地现有 %d 条任务" % len(tasks))
        for t in tasks:
            print("  · %s  %s" % (str(getattr(t, "task_id", ""))[:14],
                                  str(getattr(t, "title", ""))[:60]))
    else:
        print("扫描未成功（看上面的日志；常见原因：未登录 / 验证码 / 网络）")
    return 0 if ok else 1


def _cmd_classify(be, args) -> int:
    print("批量识别作业形式（只处理未识别的）…")
    w = _Waiter("识别", args.timeout)
    be.api.on_log(w.on_log)
    be.api.on_job(w.on_job)
    be.api.auto_classify_tasks(on_done=w.on_done)
    ok = w.wait()
    if args.json:
        print(json.dumps({"ok": ok}, ensure_ascii=False))
    elif ok:
        print("识别完成")
    return 0 if ok else 1


#: 链路说明——**必须按任务类型分化**。
#: 曾经写死「作答 → 核对 → 回填」，于是实验报告任务也被描述成在线答题，
#: 用户看到的和实际跑的链路对不上（本项目反复批判的"说一套做一套"）。
_ONLINE_LINK = "自动作答 → 回填网页（不提交）"
_LAB_LINK = "生成报告（不上传）"
_UPLOAD_LINK = "生成报告/文档（不上传）"
_NEUTRAL_LINK = "按任务类型自动选择链路（到提交前停下）"

#: TaskType.value → 链路说明。与 controller 的分岔口径同源
#: （`plugins/controller/service.py` 的 `is_online` 判定）。
_TYPE_LINK = {
    "choice": _ONLINE_LINK,
    "fill": _ONLINE_LINK,
    "judge": _ONLINE_LINK,
    "subjective": _ONLINE_LINK,
    "mixed": _ONLINE_LINK,
    "exam": _ONLINE_LINK,
    "lab_report": _LAB_LINK,
    "upload": _UPLOAD_LINK,
}


def _oneclick_flow_text(be, task) -> str:
    """按任务实际类型给出链路说明；判不出来就中性话术，**不猜**。

    类型来源与界面同口径（`ui/main_window.py::_task_type` 的退回链）：
    `api.classify_task` → UNKNOWN/None 时回退 `task.task_type`。但这里
    **不 import ui、不 import PySide6**——backend 包必须能无头运行
    （`backend/__init__.py` 明确禁止 import Qt，测试用 import 钩子强校验）。

    任何一步失败都降级到中性话术：这只是打印给用户看的说明，
    **不该因为"类型判不出来"就抛异常、更不该挡住建链路**。
    """
    try:
        if task is None:
            return _NEUTRAL_LINK
        try:
            tt = be.api.classify_task(task)
        except Exception:
            tt = None
        key = str(getattr(tt, "value", "") or "")
        if key in ("", "unknown"):
            # 分类器给不出结论 → 用任务自带类型兜底（"返回 UNKNOWN" 也要兜）
            fallback = getattr(task, "task_type", None)
            fb = str(getattr(fallback, "value", "") or "")
            if fb not in ("", "unknown"):
                key = fb
        return _TYPE_LINK.get(key, _NEUTRAL_LINK)
    except Exception:
        return _NEUTRAL_LINK


def _cmd_oneclick(be, args) -> int:
    if not args.task_id:
        print("需要任务 id：python -m backend oneclick <task_id>")
        return 2
    tid = str(args.task_id)
    task = be.api.task_by_id(tid)
    if task is None:
        print("! 内存任务表里没有 %s，尝试从本地库加载…" % tid)
    print("一键完成 %s（%s；默认不自动提交）…" % (tid, _oneclick_flow_text(be, task)))
    w = _Waiter("一键完成", args.timeout)
    be.api.on_log(w.on_log)
    be.api.on_status(w.on_status)
    be.api.on_job(w.on_job)
    be.api.one_click_task(tid, stop_before_submit=True, auto_submit=False,
                          on_done=w.on_done)
    ok = w.wait()
    if args.json:
        print(json.dumps({"ok": ok, "result": str(w.result)}, ensure_ascii=False))
    return 0 if ok else 1


def _val(v) -> str:
    try:
        return str(getattr(v, "value", v))
    except Exception:
        return str(v)


def _task_dict(t) -> dict:
    return {
        "task_id": str(getattr(t, "task_id", "")),
        "title": str(getattr(t, "title", "")),
        "course": str(getattr(t, "course_name", "")),
        "status": _val(getattr(t, "status", "")),
        "task_type": _val(getattr(t, "task_type", "")),
        "stage": _val(getattr(t, "stage", "")),
        "deadline": str(getattr(t, "deadline", "") or ""),
        "url": str(getattr(t, "url", "") or ""),
    }


_DISPATCH = {
    "check": _cmd_check,
    "status": _cmd_status,
    "plugins": _cmd_plugins,
    "tasks": _cmd_tasks,
    "scan": _cmd_scan,
    "classify": _cmd_classify,
    "oneclick": _cmd_oneclick,
}


def main(argv: list[str] | None = None) -> int:
    _fix_console()
    args = _build_parser().parse_args(argv)

    from backend.app import create_backend

    t0 = time.time()
    try:
        be = create_backend(config_path=args.config or None)
    except Exception as e:
        import traceback
        print("后端装配失败：%s" % e)
        traceback.print_exc()
        return 1
    try:
        # check/status/plugins/tasks 不需要后台 worker；联网命令才 start()
        if args.command in ("scan", "classify", "oneclick"):
            be.start()
        rc = _DISPATCH[args.command](be, args)
        if not args.json:
            print("  （耗时 %.1fs）" % (time.time() - t0))
        return rc
    except KeyboardInterrupt:
        print("\n已中断")
        return 130
    except Exception as e:
        import traceback
        print("命令执行失败：%s" % e)
        traceback.print_exc()
        return 1
    finally:
        try:
            be.stop()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
