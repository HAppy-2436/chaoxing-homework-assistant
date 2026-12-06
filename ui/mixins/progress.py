# -*- coding: utf-8 -*-
"""运行期进度 / 卡住识别 / 跨线程回调投递（从 ui/main_window.py 拆出）。

用户报障（2026-10）：
  「日志信息太少了，而且自动化完成时没法点击查看日志，进度条走了半天
    我都不知道卡在哪，最后还闪退了」

本模块负责其中的"看得见、点得动"三件事：

1. **进度不是一根无信息的条**：`_status_line()` 把 `job_status()` 拼成
   「正在作答《X》 · 3/10 · 已运行 1 分 5 秒」——步骤名 + 细分进度 + 耗时，
   正是"卡在哪"的答案；某一步超过 `STUCK_AFTER_S` 没有新进度还会写日志告警。
2. **运行状态只有一个显示点 = 主窗口日志列头那一行**（`lbl_run` + `lbl_pct` +
   细进度条 + 运行中才出现的「取消任务」）。曾经还有一个 QProgressDialog 弹窗
   说同一件事，先是被压成 8px 把百分比切了，然后用户直接拍板"这弹窗没必要，
   就用主页面那根进度条"——于是整条撤掉：少一个窗口、少一处会漂移的重复文案。
3. **后端回调一律回 GUI 线程**：`_dispatch_to_gui()` 兜住
   "worker 线程里碰 Qt 控件 → 闪退"这类问题（见 `backend/api.py`
   `set_callback_dispatcher`）。

方法只是换了文件，仍挂在同一个 `self`（MainWindow）上。
"""
from __future__ import annotations

import threading

from PySide6.QtCore import QTimer


class ProgressMixin:
    """进度可视化 + 卡住识别 + 跨线程投递 + 日志聚焦。"""

    # 多久没有进度更新就提示"可能卡在这一步"（浏览器翻页/大模型单题 30~60s 属正常）
    STUCK_AFTER_S = 120.0

    # ---------- 文案 ----------
    @staticmethod
    def _fmt_duration(sec) -> str:
        """秒 → 人话（"42 秒" / "3 分 20 秒" / "1 小时 4 分"）。"""
        try:
            s = max(0.0, float(sec or 0))
        except Exception:
            s = 0.0
        if s < 60:
            return "%.0f 秒" % s
        m, s2 = divmod(int(s), 60)
        if m < 60:
            return "%d 分 %d 秒" % (m, s2)
        h, m2 = divmod(m, 60)
        return "%d 小时 %d 分" % (h, m2)

    def _status_line(self, st) -> tuple:
        """job_status → (一行运行文案, 百分比或 None, 是否疑似卡住)。

        **这是"卡在哪"的唯一答案来源**：既有当前步骤名（label）+ 细分进度
        （progress，如 3/10），也有本步已耗时与"多久没动"，而不是只有一根
        没有任何信息的进度条。
        """
        if not st or not st.get("busy"):
            return ("", None, False)
        # 文案优先级：后端当前步骤 > `_job_start` 时用户看到的那句中文 > 后端 job 名 > 兜底。
        # 为什么要中间那一层：`Controller._run` 提交任务时不带 label，而 `job_status().name`
        # 是**内部标识**（"solve"/"scan"/"view_task"）——直接显示会把英文内部名露给用户。
        # `_job_start("正在自动作答《X》…")` 已经在按下那一刻告诉了用户在干什么，
        # 就用它，直到后端报出自己的步骤名。
        parts = [str(st.get("label") or getattr(self, "_job_base_label", "")
                     or st.get("name") or "任务运行中")]
        prog = str(st.get("progress") or "")
        if prog:
            parts.append(prog)
        try:
            if int(st.get("queued") or 0) > 0:
                parts.append("排队 %d" % int(st["queued"]))
        except Exception:
            pass
        elapsed = float(st.get("elapsed") or 0)
        if elapsed:
            parts.append("已运行 " + self._fmt_duration(elapsed))
        idle = float(st.get("idle") or 0)
        stuck = idle >= self.STUCK_AFTER_S
        core = " · ".join(parts)
        if stuck:
            # 警告放**最前面**：这行在窄窗口里会被省略号截断，
            # 把"可能卡住"放在尾巴上等于一截断就看不见了。
            core = "⚠ 已 %s 无新进度，可能卡在这一步 · %s" % (
                self._fmt_duration(idle), core)
        return (core, self._progress_percent(st), stuck)

    def _fit_pct_label(self):
        """把百分比标签的宽度按**当前字体实测**校正（防"文字显示不全"）。

        以前这里是写死的 `setMinimumWidth(52)`：在 10pt 下"进行中…"实测需要 50px，
        只剩 2px 余量；字体稍大、系统文字缩放、ClearCase/ClearType 差异、
        或窗口拖到 820 的窄态，标签就会被挤到 52px 而把文字裁掉
        （用户报障："你这进度条百分比文字显示不全"）。

        只在需要变宽时增长（不会随文案来回抖动），并在每次刷新时按当前字体复核。
        """
        try:
            lb = self.lbl_pct
        except Exception:
            return
        try:
            fm = lb.fontMetrics()
            need = max(fm.horizontalAdvance("进行中…"),
                       fm.horizontalAdvance("100%"),
                       fm.horizontalAdvance(str(lb.text() or ""))) + 10
            if int(lb.minimumWidth()) < need:
                lb.setMinimumWidth(int(need))
        except Exception:
            pass

    def _update_run_label(self, st=None):
        """**运行状态的唯一显示点**：主窗口日志列头那一行。

        以前这里还有个 `QProgressDialog` 弹窗（"正在运行（主界面照常可用）"），
        与这一行说的是同一件事，属于"同一份信息说两遍"——而且弹窗又丑又要管窗口。
        用户拍板：**开始任务后就用主页面这一行**，弹窗整条撤掉。所以现在：

        - `lbl_run`：步骤名 · 细分进度 · 已运行多久（超宽省略，tooltip 全文）
        - `lbl_pct` + `progress`：百分比与细进度线（算不出百分比时只留"进行中…"）
        - `btn_run_cancel`：运行中才出现的「取消任务」（点一下 = 后端 cancel）
        - 某一步超过 `STUCK_AFTER_S` 没进度 → 往日志写一行卡住告警（每步一次）

        `st` 可由调用方传入（轮询刚取过，别重复问后端）。
        """
        if st is None:
            try:
                st = self.api.job_status()
            except Exception:
                st = {}
        self._fit_pct_label()
        busy = bool(st.get("busy")) if st else False
        try:
            text, pct, stuck = self._status_line(st)
            self.lbl_run.setText(text)          # 空闲 → _status_line 返回 ""
            # 运行中才给"取消任务"入口（空闲时它是死的，就不该占地方）
            btn = getattr(self, "btn_run_cancel", None)
            if btn is not None:
                btn.setVisible(busy)
            if not busy:
                self.lbl_pct.hide()
                self.progress.hide()
                self._stuck_reported = None
                return
            # 进度：能算出百分比就画细条 + 右侧百分比。
            # 算不出（这一步没报细分进度）时**保留一条空轨道 + "进行中…"**：
            #   · 尾簇内部布局不抖（否则进度条一显一隐，文案宽度跟着变）；
            #   · 空轨道 ≠ "满格蓝块"——后者才是会被误读成卡死的东西。
            #   · 也**不能**用 range(0,0) 走 Qt 的忙碌动画：本项目的进度条是自定义
            #     chunk，动画画不出来，设了只会得到一条满格蓝块。
            self.lbl_pct.show()
            if pct is not None:
                p = max(0, min(100, int(pct)))
                self.lbl_pct.setText("%d%%" % p)
                self.progress.setRange(0, 100)
                self.progress.setValue(p)
            else:
                self.lbl_pct.setText("进行中…")
                self.progress.setRange(0, 100)
                self.progress.setValue(0)
            self.progress.show()
            self._warn_if_stuck(st, stuck)
        except Exception:
            pass

    def _warn_if_stuck(self, st, stuck):
        """某一步长时间没有进度更新 → 落一行日志（同上一步只报一次）。"""
        if not stuck:
            self._stuck_reported = None
            return
        key = (st.get("name"), st.get("label"), st.get("progress"), st.get("step"))
        if key == getattr(self, "_stuck_reported", None):
            return                             # 同一步只报一次，别刷屏
        self._stuck_reported = key
        self._append_log(
            "⚠ 步骤「%s」已 %s 没有新进度（细分进度：%s）。"
            "如果浏览器页面确实卡死，可点主界面进度条旁的「取消任务」后重试；"
            "运行中日志区/主界面不受影响。"
            % (st.get("label") or st.get("name") or "?",
               self._fmt_duration(st.get("idle")),
               st.get("progress") or "无"),
            level="warn")

    # ---------- 任务开始 / 结束（无弹窗：一切显示在主窗口那一行） ----------
    def _job_start(self, label: str):
        """按下按钮 → 立刻把"正在做什么"写进主窗口那一行（不再弹任何窗口）。

        后端任务可能在本次调用之后才真正入队，所以先**乐观显示**这句 label
        （≤500ms 后由 `_update_actions` 的轮询换成真实 job_status）。
        多行 label（"请稍候，完成后会提示你"那类）只取第一行显示，全文进 tooltip。
        """
        raw = str(label or "")
        first = raw.split("\n")[0].strip() or "正在运行…"
        self._job_base_label = first
        self._stuck_reported = None
        try:
            self._update_run_label({"busy": True, "label": first, "progress": "",
                                    "queued": 0, "elapsed": 0.0, "idle": 0.0, "step": 0})
            if raw.count("\n"):                 # 多行：细节留在悬停提示里
                self.lbl_run.setToolTip(raw)
        except Exception:
            pass

    def _job_poll(self):
        """轮询刷新那一行（保留这个名字：外部/测试都还按"轮询一下"来调）。

        真正的刷新逻辑在 `_update_run_label`；这里只是"取一次状态再刷一次"，
        方便调用方（以及不跑定时器的离屏测试）手动驱动。
        """
        try:
            st = self.api.job_status() if hasattr(self.api, "job_status") else \
                {"busy": bool(self.api.is_busy())}
        except Exception:
            st = {"busy": False}
        self._update_run_label(st)

    def _job_end(self, *_args, **_kwargs):
        """任务结束：立刻把那一行清干净（不必等下一次 500ms 轮询）。

        容忍多余实参：历史上 4 处按 (job_id, ok, msg) 调用，
        签名不匹配导致 TypeError 被 except 吞掉（详见交互体验诊断报告）。
        """
        self._job_base_label = ""
        self._stuck_reported = None
        try:
            self._update_run_label()
        except Exception:
            pass

    def _on_job_cancel(self):
        """进度条旁「取消任务」按钮：丢排队 + 打断当前任务的可中断等待。"""
        try:
            fn = getattr(self.api, "cancel", None)
            if fn:
                fn()
            self._append_log("已请求取消当前任务…")
        except Exception:
            pass

    # ---------- 跨线程回调 + 日志聚焦 ----------
    def _dispatch_to_gui(self, cb, *args, **kwargs):
        """后端 on_done 的**唯一投递口**：不是 GUI 线程就排回 GUI 线程。

        为什么必须有这一层：任务回调由 JobQueue 的 worker 线程发出，而前端
        回调里到处都是 `self.table… / self.sb… / QMessageBox / show_banner`。
        Qt 不允许在非 GUI 线程碰控件，踩了就是未定义行为——用户看到的正是
        "自动化跑到最后**闪退**，日志里什么都没有"。以前只有少数几处
        （_report_done/_staged_doc_done/材料库）手写了 `_main_call.emit`，
        其余全靠运气；现在在 API 层收口，谁也漏不掉。
        """
        try:
            if threading.current_thread() is self._gui_thread:
                return cb(*args, **kwargs)
        except Exception as e:
            self._append_log("回调执行失败: " + str(e)[:120])
            return None
        try:
            self._main_call.emit(lambda: cb(*args, **kwargs))
        except Exception as e:
            # 窗口都销毁了就别硬塞（退出过程中的回调本来也没意义）
            try:
                self.api.write_log("回调排队失败: %s" % str(e)[:120], "warn")
            except Exception:
                pass
        return None

    def _focus_log(self):
        """展开日志区、滚到底并聚焦——"完成时想看一眼日志"的唯一动作。"""
        try:
            self._show_log(True)
        except Exception:
            pass
        try:
            sb = self.log.verticalScrollBar()
            sb.setValue(sb.maximum())
            self.log.setFocus()
        except Exception:
            pass
        try:
            self._show_status("已展开运行日志（完整记录也会写到 data/logs/app.log）", 6000)
        except Exception:
            pass

    # ---------- 状态栏那一行（下方栏左侧） ----------
    def _status_set(self, text):
        """把一行字写进状态栏左侧（`lbl_msg`）。空串 = 清空。"""
        try:
            lbl = getattr(self, "lbl_msg", None)
            if lbl is not None:
                lbl.setText(str(text or ""))
        except Exception:
            pass

    def _set_status_context(self, msg):
        """**上下文**行（选中了哪条任务 / 它的下一步）。

        语义与旧的 `showMessage` 一致：**后写覆盖**——用户切了选中行，
        状态栏就该立刻显示新那条，而不是等一条旧的临时消息过期
        （曾经的实现会被 `_status_flash_on` 挡住，测试里立刻就看出来了）。
        因此这里顺手取消进行中的临时消息计时。
        """
        self._status_ctx = str(msg or "")
        self._status_flash_on = False
        try:
            t = getattr(self, "_status_timer", None)
            if t is not None:
                t.stop()
        except Exception:
            pass
        self._status_set(self._status_ctx)

    def _show_status(self, msg, ms=6000):
        """**临时**一行消息（操作结果 / 失败原因），到时自动回到上下文行。

        以前用 `sb.showMessage`：它不裁剪、会画到常驻统计底下（实测重叠），
        而且 Qt 在显示消息时会把 normal 区的控件整体隐藏。现在就是一个普通控件。
        """
        self._status_set(msg)
        self._status_flash_on = True
        try:
            t = getattr(self, "_status_timer", None)
            if t is None:
                t = QTimer(self)
                t.setSingleShot(True)
                t.timeout.connect(self._status_restore)   # 只连一次（重复 disconnect 会刷 stderr）
                self._status_timer = t
            t.start(max(500, int(ms or 6000)))
        except Exception:
            pass

    def _status_restore(self):
        """临时消息到期：退回上下文行。"""
        self._status_flash_on = False
        self._status_set(getattr(self, "_status_ctx", ""))


__all__ = ["ProgressMixin"]
