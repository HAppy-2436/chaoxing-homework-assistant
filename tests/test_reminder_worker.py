# -*- coding: utf-8 -*-
"""P3 提醒以 WorkerSpec 交给宿主管理（offscreen）。

A. reminder 插件注册了 autostart WorkerSpec；
B. host.start() 拉起提醒线程（取代 main.py 的 ctrl.start_reminders() 特判）；
C. host.shutdown() 反向 stop 提醒线程、清空 _started_workers；
D. 无 controller 时 start 兜底不炸。
"""
from __future__ import annotations
import os
import sys
import pathlib
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


def main():
    from kernel.paths import PLUGINS_DIR
    from kernel.app import PluginApp

    print("== A. reminder 注册为宿主 worker ==")
    host = PluginApp(plugins_dir=PLUGINS_DIR)
    host.load()
    check("插件装载无失败", not getattr(host, "failed", {}), getattr(host, "failed", {}))
    ws = {w.id: w for w in host.registry.workers()}
    check("注册了 reminder worker", "reminder" in ws, list(ws))
    check("reminder 默认 autostart", bool(ws.get("reminder").autostart))

    print("== B. host.start() 拉起提醒线程 ==")
    ctrl = getattr(host, "controller", None)
    check("controller 可用", ctrl is not None)
    rm = getattr(ctrl, "reminder", None)
    t0 = getattr(rm, "_thread", None)
    check("启动前提醒线程未起", t0 is None or not t0.is_alive())
    host.start()
    t1 = getattr(rm, "_thread", None)
    check("启动后提醒线程运行", t1 is not None and t1.is_alive(), str(t1))
    ids = [w.id for w in host._started_workers]
    check("_started_workers 含 reminder", "reminder" in ids, ids)

    print("== C. host.shutdown() 反向 stop ==")
    host.shutdown()
    t2 = getattr(rm, "_thread", None)
    time.sleep(0.2)
    check("提醒线程已停止", t2 is None or not t2.is_alive(), "alive=%s" % (bool(t2 and t2.is_alive())))
    check("_started_workers 已清空", host._started_workers == [])

    print("== D. 无 controller 时 start 兜底不炸 ==")
    host2 = PluginApp(plugins_dir=PLUGINS_DIR)
    # 手动破坏 runner：清空 controller，验证 start 不崩溃
    host2.load()
    host2.controller = None
    try:
        host2.start()
        ok = True
    except Exception as e:
        ok = False
    check("无 controller 启动不炸", ok)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()