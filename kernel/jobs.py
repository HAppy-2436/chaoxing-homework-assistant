# -*- coding: utf-8 -*-
"""后台任务调度：通用单线程顺序执行器 + 托管守护线程。

为什么单线程顺序执行：本项目所有 Playwright 浏览器操作只能在【同一个专用线程】
里执行（同步 API 跨线程调用会死锁/卡死）。任何需要碰浏览器的操作都必须排队
进 JobQueue 串行执行；on_done/on_error 也在该线程回调，GUI 侧须经 Qt 信号桥回主线程。

设计与职责（从原 controller._worker_loop 提炼）：
- submit(fn, on_done, name)  非阻塞入队；**若已在 worker 线程内则就地执行**（见下）
- cancel()                  丢弃排队任务 + 打断当前等待，返回丢弃数
- job_status()              供 GUI 状态栏/进度框轮询：busy/name/label/progress/queued
                            + started_at/updated_at/elapsed/idle/step（"卡在哪"要能看出来）
- submit_blocking(fn, timeout) 非 worker 线程跨线程阻塞调用（监视线程回来取浏览器）
- shutdown(join_timeout)    停队列并 join worker 线程（退出时 daemon 线程还在跑会闪退）
- 异常隔离：单任务抛错不杀线程，记日志并 on_done(False, err)

## 为什么 submit() 要判断"当前就是 worker 线程"

真实事故（用户报障："进度条走半天不知道卡在哪，最后还闪退"）：
`Controller.one_click_task()` 本身就是队列里的一个 job，它内部却调用
`_sync_solve()/_sync_fill()/…`——那四个函数做的事是
【往同一个队列再提交一个 job，然后 `ev.wait(1800)`】。

本队列**只有一个 worker 线程**（Playwright 同步 API 要求所有浏览器操作同线程），
于是：worker 线程阻塞在 wait 上，它等的那份工作排在它自己后面，永远轮不到
→ 自锁死。第一次等待上限 1800s，第二次 1200s …用户看到的就是
"进度条一直走、没有任何步骤信息、最后关掉程序时闪退"。

修法：`submit()` 发现调用方就是本队列的 worker 线程时，**就地（同线程）执行**
并把 on_done 同步回调 —— 语义与"排队后立刻轮到我"完全一致，
但不会把自己锁死。这也顺带保住了"所有浏览器操作都在同一线程"这条不变量。
"""
from __future__ import annotations
import queue
import threading
import time
import traceback
from typing import Any, Callable, Optional


def _safe_call(fn: Callable, *args):
    """调用并吞掉调用方自己抛出的错——回调绝不能连坐执行器。"""
    try:
        return fn(*args)
    except Exception:
        return None


class JobQueue:
    """命名任务串行执行器。防呆：同一时刻只有一个 job 在执行；GUI 轮询 job_status。"""

    def __init__(self, name: str = "worker",
                 on_error: Optional[Callable[[str, Exception], None]] = None,
                 reset_hooks: tuple = (),
                 cancel_hooks: tuple = ()):
        self.name = name
        self._jobs: "queue.Queue" = queue.Queue()
        self._cancel_event = threading.Event()
        self._on_error = on_error or (lambda where, e: None)
        self._reset_hooks = list(reset_hooks)    # 每轮开始回调（如 solver.reset_stop/hz.reset）
        self._cancel_hooks = list(cancel_hooks)  # cancel 时回调（如 solver.stop/hz.interrupt）
        self._current_job: Optional[str] = None
        self._job_label = ""
        self._job_progress = ""
        self._sema = threading.BoundedSemaphore(1)   # 防止同 fn 重复排队（可选）
        # 计时/心跳：GUI 要能回答"这一步跑了多久、多久没动了"
        self._state_lock = threading.Lock()
        self._job_started_at = 0.0
        self._job_updated_at = 0.0
        self._job_step = 0              # 第几个"已完成的 job"（含嵌套）——进度轴
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="%s-queue" % name)
        self._running = True
        self._thread.start()

    # ---------- 状态 ----------
    def is_running(self) -> bool:
        """队列是否还接收任务（`shutdown()` 之后为 False）。"""
        return bool(self._running)

    def is_busy(self) -> bool:
        return self._current_job is not None or not self._jobs.empty()

    def is_worker_thread(self) -> bool:
        """调用方是不是本队列的 worker 线程（是 → 嵌套提交要就地执行）。"""
        return threading.current_thread() is self._thread

    def job_status(self) -> dict:
        now = time.time()
        with self._state_lock:
            started = float(self._job_started_at or 0)
            updated = float(self._job_updated_at or started)
            return {
                "busy": self.is_busy(),
                "name": self._current_job,
                "label": self._job_label,
                "progress": self._job_progress,
                "queued": self._jobs.qsize(),
                # ---- 观测字段：让"卡在哪 / 卡了多久"可见（GUI 直接显示）----
                "started_at": started,
                "updated_at": updated,
                "elapsed": (now - started) if started else 0.0,     # 本步已运行秒数
                "idle": (now - updated) if updated else 0.0,        # 距上次进度更新的秒数
                "step": self._job_step,
            }

    def cancel_event(self) -> threading.Event:
        """暴露取消标志：长时间运行的 fn 在内部检查 `.is_set()` 主动退出。"""
        return self._cancel_event

    # ---------- 入队 ----------
    def submit(self, fn: Callable, on_done: Optional[Callable] = None,
               name: str = "worker", label: str = "") -> bool:
        """非阻塞入队。on_done(ok, result) 在 worker 线程调用。
        返回 False 表示已关机不再接收。

        **嵌套调用**：若调用方就是本队列的 worker 线程，则就地执行（同线程）——
        否则会"等一份排在自己后面的工作"，把队列锁死（详见模块 docstring）。
        """
        if not self._running:
            return False
        job_name = name or getattr(fn, "_job_name", "worker")
        if self.is_worker_thread():
            self._run_inline(fn, on_done, job_name, label)
            return True
        self._jobs.put((fn, on_done, job_name, label))
        return True

    def _run_inline(self, fn: Callable, on_done: Optional[Callable],
                    job_name: str, label: str = "") -> None:
        """worker 线程内的嵌套 job：就地执行 + 同步回调。

        必须把外层 job 的状态（名字/标签/进度/计时）**恢复回去**，
        否则嵌套跑完后外层任务在界面上会变成"没有正在运行的任务"。
        """
        with self._state_lock:
            prev = (self._current_job, self._job_label, self._job_progress,
                    self._job_started_at, self._job_updated_at)
            now = time.time()
            self._current_job = job_name
            # 嵌套 job 没给 label 时**沿用外层的步骤文案**（例如
            # "正在一键完成 · 步骤 1/2：自动作答"）：这正是用户要看的"卡在哪一步"。
            # 直接写 job_name（"solve"）会把外层的步骤信息抹掉，界面又变成看不懂的单词。
            self._job_label = label or prev[1] or job_name
            self._job_progress = ""
            self._job_started_at = now
            self._job_updated_at = now
        ok, result = True, None
        try:
            result = fn()
        except Exception as e:
            ok, result = False, str(e)
            self._on_error("%s inline-job(%s)" % (self.name, job_name), e)
        finally:
            with self._state_lock:
                (self._current_job, self._job_label, self._job_progress,
                 self._job_started_at, self._job_updated_at) = prev
                self._job_step += 1
        if on_done:
            _safe_call(on_done, ok, result)

    def submit_blocking(self, fn: Callable, timeout: float = 120.0):
        """供【非 worker 线程】（如监视线程）跨线程执行 fn 并阻塞等结果。
        超时抛 TimeoutError；fn 抛错在此线程重新抛出 RuntimeError。

        在 worker 线程内调用同样就地执行（否则等于自己等自己 → 必然超时）。
        """
        if self.is_worker_thread():
            return fn()
        done = threading.Event()
        box = {}

        def _run():
            try:
                box["ok"], box["result"] = True, fn()
            except Exception as e:
                box["ok"], box["result"] = False, e
            finally:
                done.set()

        self.submit(_run, name="blocking")
        if not done.wait(timeout):
            raise TimeoutError("排队任务 %s 超时(%ss)" % (self.name, timeout))
        if not box.get("ok", True):
            raise RuntimeError(str(box["result"]))
        return box.get("result")

    # ---------- 取消 ----------
    def cancel(self) -> int:
        """丢队列 + 打断当前等待；返回被丢弃的任务数。"""
        dropped = 0
        while True:
            try:
                item = self._jobs.get_nowait()
            except queue.Empty:
                break
            _fn, on_done, _name, _label = item
            dropped += 1
            if on_done:
                _safe_call(on_done, False, "已取消（排队中未开始）")
        self._cancel_event.set()
        for h in self._cancel_hooks:
            _safe_call(h)
        return dropped

    def set_progress(self, label: str, progress: str = ""):
        with self._state_lock:
            # 只有真变化才刷新心跳？不：同一步反复报同样的进度也说明"还活着"，
            # 心跳按调用刷新，GUI 的 idle 才有意义。
            self._job_label = label
            self._job_progress = progress
            self._job_updated_at = time.time()

    # ---------- 执行 ----------
    def _loop(self):
        while True:
            item = self._jobs.get()
            if item is None:
                break
            fn, on_done, job_name, label = item
            self._current_job = job_name
            self._job_label = label
            self._job_progress = ""
            now = time.time()
            with self._state_lock:
                self._job_started_at = now
                self._job_updated_at = now
            # 每轮开始：恢复取消/等待状态（上一次取消不殃及新任务）
            self._cancel_event.clear()
            for h in self._reset_hooks:
                _safe_call(h)
            ok, result = True, None
            try:
                result = fn()
            except Exception as e:
                ok = False
                result = str(e)
                self._on_error("%s job(%s)" % (self.name, job_name), e)
            self._current_job = None
            self._job_label = ""
            self._job_progress = ""
            with self._state_lock:
                self._job_started_at = 0.0
                self._job_updated_at = 0.0
                self._job_step += 1
            if on_done:
                _safe_call(on_done, ok, result)

    # ---------- 停机 ----------
    def shutdown(self, join_timeout: float = 3.0, cancel_first: bool = True):
        """停队列并 **join worker 线程**。

        为什么必须 join：worker 是 daemon 线程，退出时若它还在跑（Playwright
        同步调用 / 被锁死的等待），解释器与 Qt 会一边拆对象一边被它用
        → 偶发 0xC0000005，表现就是"点退出/关窗口时**闪退**、日志里什么都没有"。

        先 cancel（丢排队 + 打断可中断等待），再投停止哨兵、再 join：
        这样卡在 ev.wait() 上的嵌套等待会被"排队任务已取消"的回调放行，
        通常几百毫秒内就能收干净。
        """
        self._running = False
        if cancel_first:
            try:
                self.cancel()
            except Exception:
                pass
        try:
            self._jobs.put_nowait(None)
        except Exception:
            pass
        if self._thread.is_alive():
            try:
                self._thread.join(timeout=join_timeout)
            except Exception:
                pass
        return not self._thread.is_alive()


class ManagedThread:
    """托管守护线程：统一 start/stop/is_alive + 异常落日志，供 worker 插件复用。"""

    def __init__(self, target: Callable, name: str,
                 on_error: Optional[Callable] = None,
                 daemon: bool = True):
        self._target = target
        self.name = name
        self._on_error = on_error or (lambda e: None)
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._daemon = daemon

    @property
    def stop_event(self) -> threading.Event:
        return self._stop

    def start(self) -> bool:
        if self.is_alive():
            return False
        self._stop.clear()

        def wrapper():
            try:
                self._target(self._stop)
            except Exception as e:
                self._on_error("线程 %s 异常崩溃: %s\n%s" % (
                    self.name, e, traceback.format_exc(limit=6)))
        self._thread = threading.Thread(target=wrapper, name=self.name,
                                        daemon=self._daemon)
        self._thread.start()
        return True

    def stop(self, join_timeout: float = 3.0):
        self._stop.set()
        if self._thread and self._thread.is_alive():
            try:
                self._thread.join(timeout=join_timeout)
            except Exception:
                pass

    def is_alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())