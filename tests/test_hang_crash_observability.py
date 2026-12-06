# -*- coding: utf-8 -*-
"""回归：四个用户报障的根因（进度卡住 / 点不动日志 / 日志太少 / 完成时闪退）。

用户原话：
  「日志信息太少了，而且自动化完成时没法点击查看日志，进度条走了半天
    我都不知道卡在哪，最后还闪退了」

对应的四个**代码事实**（本文件逐条锁死）：

A. 自锁死：`one_click_task` 是 JobQueue 里的一个 job，内部却调
   `_sync_solve()/_sync_fill()/…` —— 后者往**同一个** JobQueue 再提交 job 并
   `ev.wait(1800)`。单 worker 线程下 = 自己等自己排的队 → 卡住最多 30 分钟，
   界面上只有一根不动的条、没有任何步骤信息。
   → 修法：`JobQueue.submit` 发现调用方就是本队列 worker 线程时**就地执行**。

B. 非 GUI 线程碰 Qt 控件：`api` 的 on_done 在 worker 线程回调，而前端回调里有
   `QMessageBox` / `_reload_table()` / `show_banner()`。
   → 修法：`HomeworkAPI.set_callback_dispatcher` + `MainWindow._dispatch_to_gui` 收口。

C. 退出时闪退：`JobQueue` 的 worker 是 daemon 线程，**从来没有人 join 它**
   （`Controller.shutdown` 只 join 了 reminder/watcher）。
   → 修法：`Controller.shutdown` 里 `_jobs.shutdown(cancel_first=True)`。

D. 观测性：GUI 日志不落盘、进度没有步骤/耗时信息、完成横幅的按钮因为
   `action_cb=None` 从来不画出来（"没法点击查看日志"）。
   → 修法：`_append_log` 落盘、`job_status` 带 elapsed/idle/step、
   `_finish` 无 next_cb 时也挂一个真能点的「查看日志」、进度框改非模态。
"""
from __future__ import annotations
import os
import sys
import time
import pathlib
import threading
from types import SimpleNamespace

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("DSH_TEST_MODE", "1")

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


# ---------------------------------------------------------------------------
# A. JobQueue：worker 线程内嵌套提交必须就地执行（否则必然自锁死）
# ---------------------------------------------------------------------------
def case_nested_submit():
    print("== A. JobQueue 嵌套提交不自锁死 ==")
    from kernel.jobs import JobQueue
    q = JobQueue(name="probe")
    order, box = [], {}

    def inner():
        order.append("inner")
        return 7

    def outer():
        q.submit(inner, lambda ok, r: box.update(ok=ok, r=r), "inner")
        order.append("outer-tail")
        return "outer"

    done = {}
    q.submit(outer, lambda ok, r: done.update(ok=ok, r=r), "outer")
    t0 = time.time()
    while q.is_busy() and time.time() - t0 < 5:
        time.sleep(0.02)
    check("嵌套 job 在 5s 内跑完（没有自己等自己）", not q.is_busy(), q.job_status())
    check("嵌套 job 确实被执行", order == ["inner", "outer-tail"], repr(order))
    check("嵌套 on_done 同步拿到结果", box.get("ok") is True and box.get("r") == 7, repr(box))
    check("外层 job 正常结束", done.get("ok") is True and done.get("r") == "outer", repr(done))
    check("已完成的 job 计入 step 进度轴", q.job_status().get("step") == 2, q.job_status())
    q.shutdown(join_timeout=1.0)


# ---------------------------------------------------------------------------
# B. 一键完成链路真的能跑完，且过程中能看出"卡在哪一步"
# ---------------------------------------------------------------------------
def case_one_click_progress():
    print("== B. 一键完成：跑得完 + 过程中有步骤信息 ==")
    from kernel.models import Task, TaskType
    from plugins.controller.service import Controller

    ctrl = Controller()
    t = Task(task_id="probe-1", title="探针作业", course_name="探针课",
             task_type=TaskType.CHOICE)
    ctrl.tasks = [t]

    def fake_solve(task_id, log=None, on_done=None, force_full_accuracy=False):
        def work():
            time.sleep(0.15)          # 模拟"作答要花时间"，好让采样线程看到标签
            return {"ok": True, "answered": 3}
        ctrl._run(work, on_done, "solve")

    def fake_fill(task_id, submit=False, on_done=None, **kw):
        def work():
            time.sleep(0.05)
            return {"ok": True}
        ctrl._run(work, on_done, "fill")

    ctrl.solve_task = fake_solve
    ctrl.fill_task = fake_fill

    seen, stop = [], threading.Event()

    def sampler():
        while not stop.is_set():
            try:
                seen.append(str(ctrl.job_status().get("label") or ""))
            except Exception:
                pass
            time.sleep(0.02)

    th = threading.Thread(target=sampler, daemon=True)
    th.start()
    res = {}
    t0 = time.time()
    ctrl.one_click_task(t.task_id, stop_before_submit=False,
                        on_done=lambda ok, r: res.update(ok=ok, r=r))
    while not res and time.time() - t0 < 10:
        time.sleep(0.05)
    cost = time.time() - t0
    stop.set()

    check("链路 10s 内结束（修复前会卡 1800s）", bool(res), "res=%r 用时%.1fs" % (res, cost))
    check("链路业务成功", isinstance(res.get("r"), dict) and res["r"].get("ok") is True,
          repr(res.get("r")))
    steps = (res.get("r") or {}).get("steps") or []
    check("两步都记了结果与耗时", len(steps) == 2 and all("elapsed" in s for s in steps),
          repr(steps))
    check("过程中进度标签出现过『自动作答』（用户能看出卡在哪一步）",
          any("自动作答" in s for s in seen), repr([s for s in seen if s][:6]))
    check("过程中进度标签带『步骤 1/2』式序号",
          any("步骤" in s for s in seen), repr([s for s in seen if s][:6]))
    ctrl.shutdown()


# ---------------------------------------------------------------------------
# C. job_status 的观测字段 + shutdown 真的 join 掉 worker
# ---------------------------------------------------------------------------
def case_status_and_shutdown():
    print("== C. job_status 计时字段 + shutdown 收线程 ==")
    from kernel.jobs import JobQueue
    q = JobQueue(name="probe2")
    q.set_progress("正在作答《X》", "3/10")
    st = q.job_status()
    for k in ("started_at", "updated_at", "elapsed", "idle", "step"):
        check("job_status 含字段 %s" % k, k in st, repr(st))
    check("未运行时 elapsed 为 0", float(st.get("elapsed") or 0) == 0.0, repr(st.get("elapsed")))

    hold = threading.Event()
    q.submit(lambda: hold.wait(30), name="long")
    time.sleep(0.2)
    st2 = q.job_status()
    check("运行中 elapsed/idle 有值", float(st2["elapsed"]) > 0 and float(st2["idle"]) >= 0,
          repr(st2))
    hold.set()
    time.sleep(0.3)
    alive = q.shutdown(join_timeout=2.0)
    check("shutdown 返回 True（worker 已 join）", alive is True, repr(alive))

    q2 = JobQueue(name="probe3")
    stuck = threading.Event()
    q2.submit(lambda: stuck.wait(30), name="stuck")
    time.sleep(0.1)
    t0 = time.time()
    ok2 = q2.shutdown(join_timeout=1.0)
    check("卡住的 worker 超时后如实返回 False（不假称已停）", ok2 is False,
          "%.1fs %r" % (time.time() - t0, ok2))
    stuck.set()
    q2.shutdown(join_timeout=1.0)


# ---------------------------------------------------------------------------
# D. api 回调投递器：worker 线程里的 on_done 必须被投递出去
# ---------------------------------------------------------------------------
def case_dispatcher():
    print("== D. on_done 投递器（防非 GUI 线程碰控件） ==")
    from backend.api import HomeworkAPI
    from backend.events import BackendEvents

    main_thread = threading.current_thread()
    seen = []

    class Ctrl:
        def work(self, on_done=None):
            # 真实后端就是在 JobQueue 的 worker 线程里回调的
            th = threading.Thread(target=lambda: on_done(True, "ok"), daemon=True)
            th.start()
            th.join(5)

        def is_busy(self):
            return False

        def job_status(self):
            return {"busy": False}

    api = HomeworkAPI(Ctrl(), events=BackendEvents())
    api.set_callback_dispatcher(
        lambda cb, *a, **kw: (seen.append(threading.current_thread()), cb(*a, **kw)))
    got = {}
    api._call(api._ctrl.work, on_done=lambda ok, r: got.update(ok=ok, r=r))
    time.sleep(0.4)
    check("投递器被调用（回调不再裸跑在 worker 线程）", bool(seen), repr(seen))
    check("投递器里的线程身份被显式交给投递方决定", got.get("r") == "ok", repr(got))


# ---------------------------------------------------------------------------
# E. GUI（offscreen）：非模态进度框 / 可点的「查看日志」/ 日志落盘 / 状态文案
# ---------------------------------------------------------------------------
class _FakeCfg:
    """够用的配置桩：MainWindow 初始化会读 ui/browser/account 等几个键。"""

    def __init__(self):
        self.d = {}

    def get(self, *keys, default=None):
        v = self.d
        for k in keys:
            if not isinstance(v, dict) or k not in v:
                return default
            v = v[k]
        return v

    def set(self, *keys_and_value):
        *keys, val = keys_and_value
        v = self.d
        for k in keys[:-1]:
            v = v.setdefault(k, {})
        v[keys[-1]] = val

    def save(self):
        return True


class _StubCtrl:
    def __init__(self):
        self.cfg = _FakeCfg()
        self.llm = SimpleNamespace(ready=False)
        self.st = {"busy": False, "label": "", "progress": "", "queued": 0}
        self.cancelled = 0
        self.scanned = 0

    def start_status_watch(self):
        pass

    def is_busy(self):
        return self.st["busy"]

    def job_status(self):
        return dict(self.st)

    def cancel(self):
        self.cancelled += 1
        return 0

    def scan(self, status_cb=None, on_done=None, log=None):
        """与真实控制器同形：过程解说走 log（**不再**走 status_cb）。"""
        self.scanned += 1
        if log:
            log("扫描课程 1/1…")
        if on_done:
            on_done(True, [])


def case_gui():
    print("== E. GUI：进度框/横幅/落盘/文案（offscreen） ==")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from ui.main_window import MainWindow
    from backend.api import HomeworkAPI

    app = QApplication.instance() or QApplication([])
    # 生产链路（main.py）在建窗口**之前**就装了主题；这里照做，
    # 否则量到的是 Qt 默认样式而不是用户真正看到的界面（样式相关断言会失真）。
    from ui.style import install_theme
    install_theme(app)
    ctrl = _StubCtrl()
    api = HomeworkAPI(ctrl)
    win = MainWindow(api)
    app.processEvents()
    # offscreen 下 _interactive() 为 False（测试不弹窗）；这里要看真机行为 → 显式打开
    win._interactive = lambda: True

    # ---- E1. 运行状态**只有主窗口那一行**：不再弹任何独立窗口 ----
    # （用户拍板："这弹窗甚至都没必要，开始任务后直接用主页面那个进度条就行"）
    win._job_start("正在一键完成《探针作业》…")
    app.processEvents()
    check("按下后不再创建独立进度窗", getattr(win, "_job_dlg", None) is None,
          repr(getattr(win, "_job_dlg", None)))
    check("按下立刻在那一行显示正在做什么",
          "正在一键完成《探针作业》" in win.lbl_run.text(), repr(win.lbl_run.text()))
    check("运行中「取消任务」按钮可见（取消入口没有随弹窗一起丢）",
          (not win.btn_run_cancel.isHidden()))
    check("「取消任务」按钮文字明确", win.btn_run_cancel.text() == "取消任务",
          repr(win.btn_run_cancel.text()))

    # ---- E2. 轮询时把「当前步骤 + 细分进度 + 已耗时」写进那一行 ----
    ctrl.st = {"busy": True, "label": "正在作答《高数作业》", "progress": "3/10",
               "queued": 0, "elapsed": 65.0, "idle": 5.0, "step": 1}
    win._job_poll()
    app.processEvents()
    text = win.lbl_run.text()
    check("那一行显示当前步骤", "正在作答《高数作业》" in text, repr(text))
    check("那一行显示细分进度", "3/10" in text, repr(text))
    check("那一行显示已运行时长", "1 分 5 秒" in text, repr(text))
    check("百分比与进度条同屏（能算出百分比就画真实进度）",
          win.lbl_pct.text() == "30%" and win.progress.value() == 30
          and not win.progress.isHidden() and not win.lbl_pct.isHidden(),
          "%r %s" % (win.lbl_pct.text(), win.progress.value()))
    check("点击「取消任务」调后端 cancel",
          (win.btn_run_cancel.click() or True) and ctrl.cancelled == 1, repr(ctrl.cancelled))

    # ---- E3. 长时间没有新进度 → 日志里明说"卡在哪"（每步只报一次）----
    before = win.log.toPlainText()
    ctrl.st = {"busy": True, "label": "正在作答《高数作业》", "progress": "3/10",
               "queued": 0, "elapsed": 400.0, "idle": 300.0, "step": 1}
    win._job_poll()
    win._job_poll()
    now = win.log.toPlainText()
    check("卡住嫌疑写进日志（含步骤与停滞时长）",
          "没有新进度" in now and "5 分 0 秒" in now, repr(now[len(before):][:160]))
    check("同一步只报一次（不刷屏）", now.count("没有新进度") == 1,
          str(now.count("没有新进度")))

    ctrl.st = {"busy": False, "label": "", "progress": "", "queued": 0}
    win._job_poll()
    app.processEvents()
    check("任务结束那一行清空", win.lbl_run.text() == "", repr(win.lbl_run.text()))
    check("任务结束「取消任务」按钮收起", win.btn_run_cancel.isHidden())
    check("任务结束百分比与进度条都收起",
          win.lbl_pct.isHidden() and win.progress.isHidden())

    # ---- E4. 完成横幅必须有**能点**的动作：默认就是「查看日志」----
    win._finish("一键完成：《探针作业》", "已执行：自动作答 · 回填网页", "查看结果", None)
    app.processEvents()
    b = (getattr(win, "_banners", None) or {}).get("finish")
    check("完成横幅已显示", b is not None)
    check("横幅带可点按钮（不再因为 action_cb=None 而消失）",
          b is not None and getattr(b, "btn_action", None) is not None,
          repr(None if b is None else getattr(b, "btn_action", None)))
    check("按钮文案是「查看日志」",
          b is not None and b.btn_action is not None and b.btn_action.text() == "查看日志",
          repr(None if b is None else (b.btn_action.text() if b.btn_action else None)))
    # 收起来再点：必须真的把日志区展开（用户要的就是"完成时能点开看日志"）
    win._show_log(False)
    if b is not None and b.btn_action is not None:
        b.btn_action.click()
    app.processEvents()
    check("点「查看日志」→ 日志区展开", bool(getattr(win, "_log_open", False)),
          repr(getattr(win, "_log_open", None)))

    # ---- E5. 界面日志必须落盘（"日志信息太少"的另一半）----
    written = []
    api.write_log = lambda msg, level="info": (written.append((str(msg), str(level))), True)[1]
    win._append_log("探针：这条界面日志必须落盘")
    check("界面日志同步写进 app.log", any("探针：这条界面日志必须落盘" == m for m, _ in written),
          repr(written[-3:]))
    check("告警级日志按 level=warn 落盘",
          (win._append_log("探针告警", level="warn"),
           any(lv == "warn" for _, lv in written))[1], repr(written[-3:]))

    # ---- E6. 回调投递器：worker 线程里的 on_done 必须回 GUI 线程执行 ----
    marks = []
    win._dispatch_to_gui(lambda: marks.append(threading.current_thread()))
    app.processEvents()
    check("同线程回调就地执行", marks and marks[0] is threading.current_thread(), repr(marks))

    def from_worker():
        win._dispatch_to_gui(lambda: marks.append(threading.current_thread()))

    th = threading.Thread(target=from_worker, daemon=True)
    th.start()
    th.join(5)
    check("异线程回调不会在 worker 线程里直接执行（已排队）",
          len(marks) == 1, repr(marks))
    app.processEvents()
    check("排队后的回调在 GUI 线程执行",
          len(marks) == 2 and marks[1] is threading.current_thread(), repr(marks))

    # ---- E7. 状态监视消息（后台线程发）也必须回 GUI 线程处理 ----
    from backend.events import TOPIC_WATCH
    seen = []
    win._on_watch_msg = lambda msg, level="info", task_id="": \
        seen.append((threading.current_thread(), str(msg), str(level)))
    threading.Thread(target=lambda: api.events.emit(
        TOPIC_WATCH, msg="探针监视消息", level="info", task_id=""),
        daemon=True).start()
    time.sleep(0.3)
    check("监视消息在后台线程发出时不会就地处理", seen == [], repr(seen))
    app.processEvents()
    check("监视消息最终在 GUI 线程处理",
          len(seen) == 1 and seen[0][0] is threading.current_thread()
          and seen[0][1] == "探针监视消息", repr(seen))

    # ---- E8. 失败横幅必须是「错误」配色，不能长得像中性提示 ----
    from ui.widgets import _BANNER_STYLES
    check("level='danger' 有对应配色（扫描/登录失败不再渲染成蓝色『提示』）",
          _BANNER_STYLES.get("danger") == _BANNER_STYLES.get("error"),
          repr(_BANNER_STYLES.get("danger")))

    # ---- E9. 诊断包不许落到用户的 data/diag（否则真实证据里混进测试空包）----
    from plugins.diagnostics.service import build_diag_bundle
    from kernel.paths import DATA_DIR
    ok_d, p_d, err_d = build_diag_bundle(db=None)
    check("默认导出诊断包成功", bool(ok_d), repr(err_d))
    try:
        polluted = pathlib.Path(p_d).resolve().is_relative_to((DATA_DIR / "diag").resolve())
    except AttributeError:
        polluted = str((DATA_DIR / "diag").resolve()) in str(pathlib.Path(p_d).resolve())
    check("测试进程导出诊断包不写用户 data/diag（生产进程行为不变）",
          bool(ok_d) and not polluted, repr(p_d))

    # ---- E10. 百分比文字不许被裁（用户报障："进度条百分比文字显示不全"）----
    # 旧实现写死 `setMinimumWidth(52)`：10pt 下"进行中…"实测就要 50px（只剩 2px），
    # 字体稍大 / 系统文字缩放 / 800px 窄窗口下必然截断。
    from PySide6.QtGui import QFont
    pct_bad = []
    for pt in (10, 11, 13):
        app.setFont(QFont("Microsoft YaHei", pt))
        win.resize(800, 720)
        win._update_run_label({"busy": True, "label": "正在作答《高数作业》",
                               "progress": "", "queued": 0,
                               "elapsed": 3.0, "idle": 1.0, "step": 1})
        win.lbl_pct.setText("进行中…")
        app.processEvents()
        fm = win.lbl_pct.fontMetrics()
        for txt in ("进行中…", "100%"):
            if win.lbl_pct.width() < fm.horizontalAdvance(txt):
                pct_bad.append("%dpt %r 需要%d 只有%d"
                               % (pt, txt, fm.horizontalAdvance(txt), win.lbl_pct.width()))
    check("百分比文字在 800px 窄窗 + 大字体下都显示得全（宽度按字体实测给）",
          not pct_bad, pct_bad)
    app.setFont(QFont("Microsoft YaHei", 10))

    # ---- E11. 运行文案只占**一行**（以前换行 3~5 行，抢掉日志区）----
    win.show()
    win.resize(800, 720)
    app.processEvents()
    short_st = {"busy": True, "label": "正在作答《高数作业》", "progress": "",
                "queued": 0, "elapsed": 3.0, "idle": 1.0, "step": 1}
    win._update_run_label(short_st)
    app.processEvents()
    h_short = win.log.height()
    long_st = {"busy": True, "label": "一键完成 · 步骤 2/2：回填网页并提交",
               "progress": "3/10", "queued": 1, "elapsed": 725.0, "idle": 120.0, "step": 2}
    win._update_run_label(long_st)
    app.processEvents()
    h_long = win.log.height()
    from ui.widgets import ElidedLabel
    check("运行文案用单行省略标签（不再换行撑高列头）",
          isinstance(win.lbl_run, ElidedLabel) and not win.lbl_run.wordWrap(),
          type(win.lbl_run).__name__)
    check("文案变长不会挤压日志区（列头恒为一行）",
          abs(h_long - h_short) <= 4, "日志区高 %d → %d" % (h_short, h_long))
    check("省略的是显示层，text() 仍返回完整文案（脚本/复制拿到全文）",
          win.lbl_run.text() == win._status_line(long_st)[0],
          repr(win.lbl_run.text()[:40]))
    check("完整文案在 tooltip 里可读", bool(win.lbl_run.toolTip()), repr(win.lbl_run.toolTip()[:40]))
    check("卡住警告被提到最前面（一截断也不会丢掉最关键的信息）",
          win._status_line(long_st)[0].startswith("⚠"), repr(win._status_line(long_st)[0][:40]))

    # ---- E12. 撤掉弹窗后：不许再出现第二个"运行状态显示点" ----
    import ui.widgets as _W
    check("独立运行进度窗已整条撤掉（JobProgress 不再存在）",
          not hasattr(_W, "JobProgress"), "ui/widgets.py 里还有 JobProgress")
    _qss = (pathlib.Path(__file__).resolve().parent.parent
            / "ui" / "style.py").read_text(encoding="utf-8")
    check("为弹窗写的那条样式规则也一并删掉（不留死样式）",
          "jobPctBar" not in _qss and "ACCENT_MID" not in _qss,
          "ui/style.py 仍留有 jobPctBar/ACCENT_MID")
    check("运行中「取消任务」按钮有独立样式（危险色语义，不与『清空』混同）",
          "QPushButton#runCancel" in _qss, "缺少 #runCancel 样式")
    check("已安装的主题里带 #runCancel 规则",
          "QPushButton#runCancel" in app.styleSheet(), "样式表缺少 #runCancel")

    win.deleteLater()
    app.processEvents()
    app.processEvents()


# ---------------------------------------------------------------------------
# G. 通知通道 + 状态栏两栏分工
# ---------------------------------------------------------------------------
def case_notify_and_statusbar():
    print("== G. 通知走 Windows 系统通道 / 状态栏两栏各司其职 ==")
    import inspect
    import time as _t
    from kernel import notify as _notify

    # ---- G1. 原生投递收口成一份实现，reminder 与 UI 共用 ----
    _rsrc = (pathlib.Path(__file__).resolve().parent.parent
             / "plugins" / "reminder" / "service.py").read_text(encoding="utf-8")
    check("提醒插件的原生通知已委托给 kernel.notify（不再各写一份）",
          "kernel.notify" in _rsrc and "WindowsToaster" not in _rsrc,
          "reminder 里仍有自己的 windows-toasts 实现")
    _tsrc = (pathlib.Path(__file__).resolve().parent.parent
             / "ui" / "tray.py").read_text(encoding="utf-8")
    check("托盘通知**先走系统通道**、Qt 气泡只作兜底",
          "kernel.notify" in _tsrc and _tsrc.index("kernel.notify") < _tsrc.index("self.showMessage"),
          "tray.show_message 仍是先弹 Qt 托盘气泡")

    # ---- G2. 注入后端优先；测试进程绝不碰系统 ----
    seen = []
    _notify.set_backend(lambda t, m: (seen.append((t, m)), True)[1])
    check("注入的投递后端被调用且返回值被采纳",
          _notify.send("标题", "内容") is True and seen == [("标题", "内容")], repr(seen))
    _notify.set_backend(None)
    t0 = _t.time()
    got = _notify.send("标题", "内容")
    cost = _t.time() - t0
    check("测试进程不碰系统（不起 PowerShell/不建 toaster，快速返回 False）",
          got is False and cost < 2.0, "%.2fs %r" % (cost, got))

    # ---- G3. 托盘：系统通道成功就不再弹 Qt 气泡；失败才兜底 ----
    from PySide6.QtWidgets import QApplication
    from ui.main_window import MainWindow
    from ui.tray import Tray
    from backend.api import HomeworkAPI
    app = QApplication.instance() or QApplication([])
    ctrl = _StubCtrl()
    api = HomeworkAPI(ctrl)
    win = MainWindow(api)
    app.processEvents()
    tray = Tray(win, api)
    calls = []
    tray.showMessage = lambda *a, **k: calls.append(a)          # 记录 Qt 兜底
    _notify.set_backend(lambda t, m: True)
    tray.show_message("作业告警", "提交可能未成功", "T1")
    check("系统通道成功时不再叠加 Qt 托盘气泡（同一件事只说一遍）",
          calls == [], repr(calls))
    _notify.set_backend(lambda t, m: False)
    tray.show_message("作业告警", "提交可能未成功", "T1")
    check("系统通道不可用时 Qt 托盘气泡兜底", len(calls) == 1, repr(calls))
    check("兜底时仍记住任务 id（点击可跳转）",
          getattr(tray, "_last_task_id", "") == "T1", repr(getattr(tray, "_last_task_id", "")))
    _notify.set_backend(None)

    # ---- G4. 状态栏：常驻统计不会被临时消息挤掉、也不会被压住 ----
    win.lbl_stat.setText("共 21 条 · 待完成 5 · 运行中 0 · 24h 内 1")
    win.show()
    app.processEvents()
    _long_task = ("【某课程】某作业    类型:选择  状态:未交  阶段:3/10 · 未作答  "
                  "剩余:1小时59分钟  截止:2026-10-14 19:27  下一步:自动作答")
    win._set_status_context(_long_task)
    app.processEvents()
    check("显示临时消息时统计仍可见（不再被 Qt 隐藏）",
          win.lbl_stat.isVisible() and "共 21 条" in win.lbl_stat.text(),
          "%s / %r" % (win.lbl_stat.isVisible(), win.lbl_stat.text()))
    check("消息本身照常显示（全文可取）", "某作业" in win.lbl_msg.text(),
          repr(win.lbl_msg.text()[:40]))
    # 曾经的 bug：`sb.showMessage` 不裁剪，长文案画到常驻控件底下（文字糊在一起）；
    # 实测消息 x=0..639 压住统计 x=483..709。现在是真实控件，布局保证不重叠。
    check("消息区与常驻区**不重叠**（长文案不再压住统计）",
          win.lbl_msg.geometry().right() < win.lbl_stat.geometry().left(),
          "msg右=%d 统计左=%d" % (win.lbl_msg.geometry().right(),
                              win.lbl_stat.geometry().left()))
    # 临时消息 → 到期自动回到上下文行
    win._show_status("已刷新列表（本地缓存）", 1200)
    app.processEvents()
    check("临时消息立刻显示", "已刷新列表" in win.lbl_msg.text(), win.lbl_msg.text())
    win._status_restore()
    app.processEvents()
    check("临时消息消失后回到上下文行（选中任务那句）",
          "某作业" in win.lbl_msg.text(), repr(win.lbl_msg.text()[:30]))

    # ---- G6. 去杂乱：占地方的低频控件撤掉、设置改齿轮图标 ----
    # 用户："隐藏运行日志 / 清空 / 打开日志目录 / 通知中心…都是垃圾功能，没必要占用位置；
    #        设置两字也可以改成齿轮图标，这样这两栏的显示空间就更大了"
    from PySide6.QtCore import Qt as _Qt
    for _gone in ("btn_log_toggle", "btn_log_clear", "btn_log_open",
                  "btn_notify_center"):
        check("占地方的低频控件已撤：%s" % _gone, not hasattr(win, _gone))
    check("日志区仍有小标题（不是一条空白条）",
          hasattr(win, "lbl_log_title") and win.lbl_log_title.text() == "运行日志")
    check("撤掉的功能都搬进了菜单（不丢功能）",
          all(getattr(win, n, None) is not None for n in
              ("act_logs", "act_logs_clear", "act_logs_toggle"))
          and win.action("cmd:_show_notifications") is not None)
    check("齿轮是纯图标（文字已去掉）",
          win.btn_sb_settings.text() == ""
          and win.btn_sb_settings.toolButtonStyle() == _Qt.ToolButtonIconOnly,
          "%r %s" % (win.btn_sb_settings.text(), win.btn_sb_settings.toolButtonStyle()))
    check("齿轮图标真的加载出来了（SVG 生成管线可用）",
          not win.btn_sb_settings.icon().isNull())
    check("齿轮图标有 16px 图标尺寸 + 去掉了弹窗小三角（样式表里定）",
          win.btn_sb_settings.iconSize().width() == 16
          and "QToolButton#gearBtn::menu-indicator" in app.styleSheet())

    # ---- G7. 省下来的宽度真的给了运行文案（窄窗口实测） ----
    win.resize(800, 720)
    busyst = {"busy": True, "label": "正在一键完成 · 步骤 2/2：回填网页并提交",
              "progress": "3/10", "queued": 0, "elapsed": 725.0, "idle": 4.0, "step": 2}
    win._update_run_label(busyst)
    app.processEvents()
    check("800px 窄窗下运行文案可用宽度 >= 380px（撤按钮前约 238px）",
          win.lbl_run.width() >= 380, "%dpx" % win.lbl_run.width())
    check("长文案因此能完整显示（不靠省略号）",
          "回填网页并提交" in win.lbl_run.text(), repr(win.lbl_run.text()))

    # ---- G8. 过程解说**不许**在列头与状态栏各说一遍（用户复报）----
    # 现场：列头写「识别作业形式 · 1/21 · 已运行 5 秒」，状态栏又写
    #      「正在识别作业形式、抓取作业内容…」——同一件事两个地方。
    import inspect as _ins
    from backend.api import HomeworkAPI as _API
    _scan_src = _ins.getsource(_API.scan)
    check("扫描过程解说不再推状态栏（scan 不传 status_cb，自带 log 已经写了）",
          '"status_cb": self._status_sink()' not in _scan_src
          and '"log": self._log_sink()' in _scan_src, _scan_src[-200:])
    check("登录过程解说改走日志（不占状态栏）",
          "_log_sink" in _ins.getsource(_API.login)
          and "_status_sink" not in _ins.getsource(_API.login),
          _ins.getsource(_API.login)[-160:])
    check("『正在识别作业形式…』不再推状态栏",
          "bus.status.emit(\"正在识别作业形式" not in
          _ins.getsource(MainWindow._auto_classify_after_scan))
    check("『正在登录并扫描…』不再写统计位",
          "正在登录并扫描" not in _ins.getsource(MainWindow._auto_flow))
    # 行为面：真的跑一次自动流程，状态栏不该出现过程解说
    ctrl.scanned = 0
    win.sb.clearMessage()
    win._auto_flow(force=True)
    app.processEvents()
    _cur = win.lbl_msg.text()
    check("自动流程后状态栏没有过程解说",
          "正在登录并扫描" not in _cur and "自动登录 + 扫描" not in _cur, repr(_cur))
    check("过程解说进了运行日志",
          "自动登录 + 扫描作业/考试…" in win.log.toPlainText()
          or "扫描课程 1/1" in win.log.toPlainText(), win.log.toPlainText()[-90:])
    check("扫描确实被发起（不是把功能删了）", ctrl.scanned == 1, repr(ctrl.scanned))

    # ---- G9. 列头宽度在任何状态下都**不许变** ----
    # 用户报障："日志上方有信息时和没信息时宽度都不一样"。
    # 根因：尾簇（百分比/进度条/取消任务）是按需显隐的，一显一隐就改变
    # 「运行文案」的可用宽度（实测 空闲 740 / 无百分比 602 / 有百分比 462），
    # 于是文案的省略点与进度条左边界都会跳。
    # 修：尾簇装进**固定宽度容器**（`run_tail`），内部照旧按需显隐。
    win.resize(800, 720)
    _states = [
        ("空闲", {"busy": False, "label": "", "progress": "", "queued": 0}),
        ("有百分比", {"busy": True, "label": "正在作答《高数》", "progress": "3/10",
                  "queued": 0, "elapsed": 65.0, "idle": 4.0, "step": 1}),
        ("无百分比", {"busy": True, "label": "正在作答《高数》", "progress": "",
                  "queued": 1, "elapsed": 65.0, "idle": 4.0, "step": 1}),
        ("卡住告警", {"busy": True, "label": "正在作答《高数》", "progress": "3/10",
                  "queued": 0, "elapsed": 900.0, "idle": 300.0, "step": 1}),
    ]
    _widths, _tails = [], []
    for _tag, _st in _states:
        win._update_run_label(_st)
        app.processEvents()
        _widths.append(win.lbl_run.width())
        _tails.append(win.run_tail.width())
    check("运行文案宽度四态完全一致（不随有无信息抖动）",
          len(set(_widths)) == 1, dict(zip([s[0] for s in _states], _widths)))
    check("尾簇是固定宽度（内部控件照旧按需显隐）",
          len(set(_tails)) == 1 and _tails[0] > 0, _tails)
    check("无细分进度时给的是空轨道（不是满格蓝块、也不是整条消失）",
          (win._update_run_label(_states[2][1]), app.processEvents(),
           not win.progress.isHidden() and win.progress.value() == 0)[2],
          "value=%s hidden=%s" % (win.progress.value(), win.progress.isHidden()))
    win._update_run_label({"busy": False, "label": "", "progress": "", "queued": 0})
    app.processEvents()

    # ---- G5. 完成反馈不再在状态栏重复第三遍 ----
    _ssrc = inspect.getsource(MainWindow._finish)
    check("_finish 不再往状态栏重复写一遍（横幅 + 日志已够）",
          "showMessage" not in _ssrc, "仍在 showMessage")
    check("后端状态消息带超时（一次性反馈会自己消失）",
          "6000" in inspect.getsource(MainWindow._on_status),
          inspect.getsource(MainWindow._on_status).strip()[-120:])

    tray.hide()
    win.deleteLater()
    app.processEvents()


# ---------------------------------------------------------------------------
# F. 静态护栏：自锁死模式不许回来
# ---------------------------------------------------------------------------
def case_static_guards():
    print("== F. 静态护栏 ==")
    import inspect
    from plugins.controller.service import Controller
    from kernel.jobs import JobQueue

    src = inspect.getsource(Controller)   # noqa: F841 —— 保持"整文件口径"可读性
    holders = []
    for name, fn in inspect.getmembers(Controller, predicate=inspect.isfunction):
        try:
            if "ev.wait(" in inspect.getsource(fn):
                holders.append(name)
        except Exception:
            continue
    check("Controller 里等事件只集中在 _sync_wait 一处（不会散落成死等）",
          holders == ["_sync_wait"], repr(holders))
    check("_sync_wait 的等待是 0.2s 轮询（队列停机/超时都能立刻退出）",
          "ev.wait(0.2)" in inspect.getsource(Controller._sync_wait),
          inspect.getsource(Controller._sync_wait)[-200:])
    for fn_name in ("_sync_solve", "_sync_fill", "_sync_report", "_sync_upload"):
        fn = getattr(Controller, fn_name, None)
        body = inspect.getsource(fn) if fn is not None else ""
        check("%s 不再自己手写『提交+死等』" % fn_name, "ev.wait(" not in body, fn_name)
    jsrc = inspect.getsource(JobQueue.submit)
    check("JobQueue.submit 保留 worker 线程内就地执行分支",
          "is_worker_thread" in jsrc, jsrc[:200])
    check("Controller.shutdown 会停机并 join 任务队列",
          "_jobs.shutdown(" in inspect.getsource(Controller.shutdown),
          "shutdown 未收任务队列")


def main():
    case_nested_submit()
    case_one_click_progress()
    case_status_and_shutdown()
    case_dispatcher()
    case_gui()
    case_notify_and_statusbar()
    case_static_guards()
    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
