# -*- coding: utf-8 -*-
"""截止前自动提交「体检」：只读评估每条任务会不会自动提交、为什么。

不启动 rescue 线程、不触发任务、不调模型、不提交；只读本地任务表 + 配置。
用来回答"为什么它没帮我交/为什么它可能会交"。

用法：
    python tools\\rescue_report.py
    python tools\\rescue_report.py --task 55648411
    python tools\\rescue_report.py --json
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def _fmt_dt(ts: float) -> str:
    if not ts:
        return "—"
    try:
        return time.strftime("%m-%d %H:%M", time.localtime(float(ts)))
    except Exception:
        return "—"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="截止前自动提交只读体检")
    ap.add_argument("--task", default="", help="只看某条任务 id")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    ap.add_argument("--strict", action="store_true",
                    help="按真实运行态评估（新进程会显示 no_scan）；默认假定数据新鲜，"
                         "只检查类型/题干/截止/尝试状态")
    ap.add_argument("--simulate-before", type=float, default=0.0, metavar="MIN",
                    help="模拟：把每条任务都当作『截止前 MIN 分钟』评估"
                         "（只看判定，不触发任何动作）")
    args = ap.parse_args(argv)

    from backend import create_backend
    from plugins.rescue.service import RESCUE_DEFAULTS, RescueGuard

    be = create_backend()
    try:
        ctrl = be.controller
        try:
            ctrl.load_cached_tasks()
        except Exception:
            pass
        cfg = be.host.config.plugin_section("rescue", RESCUE_DEFAULTS)
        guard = RescueGuard(ctrl, cfg=cfg, notify=None)
        now = time.time()
        tasks = list(getattr(ctrl, "tasks", []) or [])
        if not args.strict:
            # 体检进程没有正在运行的扫描线程；默认假定数据新鲜，
            # 这样输出能回答"类型/题干/截止/尝试次数"这些真正的问题。
            ctrl.last_scan_at = now
            ctrl.last_scan_ok_ids = {str(getattr(t, "course_id", "") or "")
                                     for t in tasks if getattr(t, "course_id", "")}
        if args.task:
            tasks = [t for t in tasks
                     if str(getattr(t, "task_id", "")) == str(args.task)]
        rows = []
        for t in tasks:
            ev_now = now
            if args.simulate_before > 0:
                try:
                    dl = float(getattr(t, "deadline_ts", 0) or 0)
                    if dl:
                        ev_now = dl - float(args.simulate_before) * 60.0
                except Exception:
                    ev_now = now
            d = guard.evaluate(t, now=ev_now, cfg=cfg)
            rows.append({
                "task_id": str(getattr(t, "task_id", "")),
                "title": str(getattr(t, "title", "") or "")[:40],
                "course": str(getattr(t, "course_name", "") or "")[:16],
                "type": guard._task_type(t),
                "status": str(getattr(getattr(t, "status", ""), "value",
                                      getattr(t, "status", ""))),
                "stage": str(getattr(t, "stage", "") or ""),
                "deadline": _fmt_dt(float(getattr(t, "deadline_ts", 0) or 0)),
                "eligible": bool(d.ok),
                "code": d.code,
                "reason": d.reason,
                "left_min": round(d.left_s / 60.0, 1) if d.left_s else None,
            })
        scan_age = None
        last = float(getattr(ctrl, "last_scan_at", 0) or 0)
        if last:
            scan_age = round((now - last) / 60.0, 1)
        out = {
            "now": time.strftime("%Y-%m-%d %H:%M:%S"),
            "scan_age_minutes": scan_age,
            "scan_ok_courses": sorted(getattr(ctrl, "last_scan_ok_ids", set()) or []),
            "config": {k: cfg.get(k) for k in (
                "enabled", "dry_run", "lead_minutes", "min_lead_seconds",
                "max_data_age_minutes", "max_attempts", "retry_delay_s",
                "require_llm", "types", "include_exams")},
            "tasks": rows,
        }
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0

        print("截止前自动提交体检  %s" % out["now"])
        print("配置：启用=%s 只提醒=%s 窗口=%s分钟 重试=%s次 数据龄上限=%s分钟"
              % (cfg.get("enabled"), cfg.get("dry_run"), cfg.get("lead_minutes"),
                 cfg.get("max_attempts"), cfg.get("max_data_age_minutes")))
        print("最近扫描：%s；成功课程：%s%s"
              % (("%.1f 分钟前" % scan_age) if scan_age is not None else "本次启动未扫描",
                 ", ".join(out["scan_ok_courses"]) or "—",
                 "" if args.strict else "（体检默认假定新鲜；加 --strict 看真实运行态）"))
        if args.simulate_before > 0:
            print("模拟口径：每条任务都按「截止前 %.0f 分钟」评估（不会执行任何动作）"
                  % args.simulate_before)
        print("")
        print("%-12s %-26s %-10s %-7s %-6s %-6s %s"
              % ("任务", "标题", "形式", "状态", "剩余", "结论", "原因"))
        for r in rows:
            left = ("%.0fm" % r["left_min"]) if r.get("left_min") is not None else "—"
            print("%-12s %-26s %-10s %-7s %-6s %-6s %s"
                  % (r["task_id"], r["title"], r["type"] or "—",
                     r["status"], left,
                     "会提交" if r["eligible"] else "不会提交", r["reason"]))
        n = sum(1 for r in rows if r["eligible"])
        print("\n共 %d 条；当前会自动提交 %d 条。" % (len(rows), n))
        return 0
    finally:
        try:
            be.stop()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
