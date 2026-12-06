# -*- coding: utf-8 -*-
"""内核单元测试：事件总线 / 注册表 / 配置 / 插件加载器 / 任务队列。

离线、无 GUI、无网络。运行：python tests/test_kernel.py
"""
from __future__ import annotations
import os
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import kernel
from kernel.events import EventBus
from kernel.registry import Registry, Command, SettingsPage, TaskHandler, WorkerSpec, TrayAction
from kernel.config import AppConfig, LLMConfig, load_config
from kernel.app import PluginApp, PluginLoadError
from kernel.plugin import Plugin
from kernel.jobs import JobQueue, ManagedThread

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


# ---------------- 事件总线 ----------------
def test_events():
    bus = EventBus()
    got = []

    def h1(topic, x=None):
        got.append(("h1", topic, x))

    def h2(topic, x=None):
        got.append(("h2", topic, x))

    sub1 = bus.on("task.scanned", h1)
    bus.on("task.scanned", h2)
    n = bus.emit("task.scanned", x=5)
    check("events.emit 派发", n == 2, "called=%d" % n)
    check("events.有序", got == [("h1", "task.scanned", 5), ("h2", "task.scanned", 5)],
          str(got))
    # off
    bus.off(sub1)
    got.clear()
    bus.emit("task.scanned", x=1)
    check("events.off", got == [("h2", "task.scanned", 1)], str(got))
    # once
    got.clear()
    bus.once("x", lambda topic, **kw: got.append(topic))
    bus.emit("x")
    bus.emit("x")
    check("events.once 只触发一次", got == ["x"], str(got))
    # 通配符：接收所有主题
    got.clear()
    bus.on("*", lambda topic, **kw: got.append(("wild", topic)))
    bus.emit("anything", v=1)
    check("events.通配符", ("wild", "anything") in got and ("h2", "anything") not in got,
          str(got))
    # 异常隔离：一个处理器抛错不影响其它处理器也不炸发布方
    got.clear()
    bus.off(bus.on("*", lambda **kw: None))   # 移除上一个通配
    bus.on("*", lambda **kw: got.append(("w", kw.get("topic"))))
    bus.on("boom", lambda **kw: (_ for _ in ()).throw(RuntimeError("handler error")))
    bus.on("boom", lambda **kw: got.append("after-boom"))
    n = bus.emit("boom")
    check("events.异常隔离",
          "after-boom" in got and bus._subs.get("boom") is not None,   # 订阅仍保留
          "called=%d got=%s" % (n, got))


# ---------------- 注册表 ----------------
def test_registry():
    r = Registry()
    svc = object()
    r.register_service("llm", svc)
    check("registry.service", r.get_service("llm") is svc)
    check("registry.service_missing", r.has_service("nope") is False)
    try:
        r.register_service("llm", object())
        check("registry.service_dup", False)
    except ValueError:
        check("registry.service_dup", True)
    # services 冲突名
    r.register_command(Command(id="a", label="AA", handler=lambda c: None, group="main", order=20))
    r.register_command(Command(id="b", label="BB", handler=lambda c: None, group="main", order=10))
    r.register_command(Command(id="c", label="CC", handler=lambda c: None, group="tools"))
    cmds = r.commands("main")
    check("registry.commands_排序", [c.id for c in cmds] == ["b", "a"], str([c.id for c in cmds]))
    check("registry.commands_分组", len(r.commands("tools")) == 1)
    # task handler：具体类型优先于通配
    r.register_task_handler(TaskHandler(action="solve", handler=lambda t, c: 1,
                                        task_types=("lab_report",), plugin_id="p"))
    r.register_task_handler(TaskHandler(action="solve", handler=lambda t, c: 2,
                                        task_types=("*",), plugin_id="q"))
    h = r.find_task_handlers("solve", "lab_report")
    check("registry.taskhandler_具体优先",
          [x.plugin_id for x in h] == ["p", "q"], str([x.plugin_id for x in h]))
    # 通配 handler 对所有类型都匹配
    h2 = r.find_task_handlers("solve", "choice")
    check("registry.taskhandler_通配匹配任意类型",
          [x.plugin_id for x in h2] == ["q"], str([x.plugin_id for x in h2]))
    # 未注册动作 → 空
    check("registry.taskhandler_无动作", r.find_task_handlers("nope", "choice") == [])
    # settings / workers / tray
    r.register_settings_page(SettingsPage(id="p1", title="T", factory=lambda a: None, group="答"))
    check("registry.settings_pages", len(r.settings_pages()) == 1)
    r.register_worker(WorkerSpec(id="w1", start=lambda a: None, stop=lambda: None))
    check("registry.workers", len(r.workers()) == 1)
    r.register_tray_action(TrayAction(id="t1", label="L", handler=lambda: None))
    check("registry.tray_actions", len(r.tray_actions()) == 1)


# ---------------- 配置 ----------------
def test_config():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "config.yaml"
        cfg = AppConfig(raw={"llm": {"model": "gpt-x"}, "plugins": {"disabled": ["z"]}},
                        path=p)
        llm = cfg.llm
        check("config.llm", isinstance(llm, LLMConfig) and llm.model == "gpt-x")
        check("config.plugin_section 默认合并",
              cfg.plugin_section("solver", {"skip_on_uncertain": True})
              == {"skip_on_uncertain": True})
        cfg.set("reminder", "enable", True)
        cfg.save()
        # load back
        cfg2 = load_config(p)
        check("config.roundtrip", cfg2.get("reminder", "enable") is True)
        check("config.plugins元", cfg2.plugins.get("disabled") == ["z"])


# ---------------- 插件加载器 ----------------
_AP_TMP = "from kernel.plugin import Plugin\nclass APlugin(Plugin):\n    id='aplugin'\n    name='A'\n    provides=('svc_a',)\n    def setup(self, app):\n        app.registry.register_service('svc_a', 'A-SVC')\n"
_BP_TMP = "from kernel.plugin import Plugin\nfrom kernel.registry import Command\nclass BPlugin(Plugin):\n    id='bplugin'\n    name='B'\n    requires=('svc_a',)\n    def setup(self, app):\n        self.got = app.service('svc_a')\n        self.app.registry.register_command(Command(id='b.cmd', label='B', handler=lambda c: None))\n"
_BAD_TMP = "from kernel.plugin import Plugin\nclass BadPlugin(Plugin):\n    id='bad'\n    name='Bad'\n    def setup(self, app):\n        raise RuntimeError('boom in setup')\n"


def test_pluginapp():
    with tempfile.TemporaryDirectory() as td:
        pd = Path(td) / "plugins"
        for name, content in (("aplugin", _AP_TMP), ("bplugin", _BP_TMP), ("bad", _BAD_TMP)):
            d = pd / name
            d.mkdir(parents=True)
            (d / "__init__.py").write_text("", encoding="utf-8")
            (d / "plugin.py").write_text(content, encoding="utf-8")

        app = PluginApp(config=AppConfig(raw={}), plugins_dir=pd, log=_NullLog())
        app.db = None
        app.load()
        check("pluginapp.load aplugin", app.service("svc_a") == "A-SVC")
        bp = app.plugin("bplugin")
        check("pluginapp 依赖序", bp is not None and getattr(bp, "got", None) == "A-SVC")
        check("pluginapp 命令注册", len(app.registry.commands()) == 1)
        check("pluginapp bad 隔离", "bad" in app.failed, str(app.failed))
        check("pluginapp 其他插件不受影响", app.plugin("aplugin") is not None)
        # start/shutdown
        app.start()
        app.shutdown()
        check("pluginapp lifecycle", app._started is False)


class _NullLog:
    def append(self, *a, **k):
        pass


# ---------------- worker 生命周期（P3：PluginApp 启停 registry.workers） ----------------
def test_worker_lifecycle():
    log = []
    host = PluginApp(config=AppConfig(raw={}), plugins_dir=Path("."), log=_NullLog())
    host.registry.register_worker(WorkerSpec(
        id="w_auto", autostart=True,
        start=lambda a: log.append("start-auto"),
        stop=lambda: log.append("stop-auto")))
    host.registry.register_worker(WorkerSpec(
        id="w_manual", autostart=False,
        start=lambda a: log.append("start-manual"),
        stop=lambda: log.append("stop-manual")))
    host.start()
    check("worker.autostart 启动", "start-auto" in log, str(log))
    check("worker 非 autostart 不自动启动", "start-manual" not in log, str(log))
    check("worker._started_workers 仅 auto", [w.id for w in host._started_workers] == ["w_auto"],
          str([w.id for w in host._started_workers]))
    host.start()   # 幂等：重复 start 不重复启动已启动的
    check("worker.start 幂等", log.count("start-auto") == 1, str(log))
    host.shutdown()
    check("worker.shutdown 逆序停止", log[-1] == "stop-auto", str(log))
    check("worker.shutdown 清空记录", host._started_workers == [], str(host._started_workers))
    host.shutdown()   # 二次 shutdown 安全
    check("worker.shutdown 二次安全", log.count("stop-auto") == 1, str(log))


# ---------------- 任务队列 ----------------
def test_jobqueue():
    q = JobQueue(name="test")
    order = []

    def j1():
        time.sleep(0.05)
        order.append(1)
        return "r1"

    def j2():
        order.append(2)
        return "r2"

    results = {}
    q.submit(j1, lambda ok, res: results.update(j1=(ok, res)), name="s1")
    q.submit(j2, lambda ok, res: results.update(j2=(ok, res)), name="s2")
    dl = time.time()
    while len(results) < 2 and time.time() - dl < 5:
        time.sleep(0.01)
    check("jobqueue.串行有序", order == [1, 2], str(order))
    check("jobqueue.结果", results.get("j1") == (True, "r1") and results.get("j2") == (True, "r2"),
          str(results))
    check("jobqueue.busy 归零", q.is_busy() is False)
    # 取消：丢排队
    dropped = []
    q.submit(lambda: time.sleep(10), lambda ok, res: dropped.append("late"), name="slow")
    q.cancel()
    check("jobqueue.cancel 丢弃排队", dropped == ["late"], str(dropped))
    # blocking 跨线程
    from threading import Thread
    out = {}

    def run_block():
        out["v"] = q.submit_blocking(lambda: 42, timeout=3)
    t = Thread(target=run_block)
    t.start()
    t.join(timeout=4)
    check("jobqueue.blocking 跨线程", out.get("v") == 42, str(out))
    q.shutdown()


def main():
    test_events()
    test_registry()
    test_config()
    test_pluginapp()
    test_worker_lifecycle()
    test_jobqueue()
    print("\n===== SUMMARY =====")
    print("PASS: %d  FAIL: %d" % (_PASS, _FAIL))
    if _FAILURES:
        print("--- failures ---")
        for f in _FAILURES:
            print("  " + f)
        sys.exit(1)


if __name__ == "__main__":
    main()