# -*- coding: utf-8 -*-
"""截止相关显示的 GUI 域（重构第 2 步：按功能域拆 mixin）。

这里只有两类方法，都属于"把截止时间变成屏幕上看得见的东西"：

  · `_refresh_stats()`      —— 底部统计（共 N 条 · 待完成 · 运行中 · **24h 内**）
                               与空状态显隐；"24h 内"跟着时间走，所以归这一域；
  · `_refresh_countdowns()` —— 定时（30s）把列表两列文案/标急底色刷成当前时间。

两列文案的**口径**在 `ui.deadline_display`（纯函数 + 就地刷新），
本 mixin 只负责"谁来触发、触发后状态栏说什么"。

方法之间照旧用 `self` 互相调用（与拆分前完全一致）：`_is_running`/`_on_select`/
`_current_task`/`_task_type` 等仍在 `MainWindow` 上。
"""
from __future__ import annotations

import time

from kernel.models import TaskType
from ui.deadline_display import refresh_deadline_cells, status_line_text


class DeadlineMixin:
    """底部统计 + 倒计时周期性刷新（见模块 docstring）。"""

    def _refresh_stats(self):
        """统计并写入**可见**的两处：状态栏摘要 + 空状态显隐。

        原先把同一份数据先塞进 4 张不可见的"统计卡"再往状态栏写，
        卡片纯粹是给旧测试看的影子对象。现在只算一次、只写看得见的地方。
        """
        try:
            tasks = list(getattr(self, "_tasks", []) or [])
            total = len(tasks)
            done_states = ("platform_done", "submitted")
            todo = sum(1 for t in tasks
                       if str(getattr(t, "stage", "") or "") not in done_states)
            running = sum(1 for t in tasks if self._is_running(t))
            now = time.time()
            urgent = 0
            for t in tasks:
                try:
                    ts = float(getattr(t, "deadline_ts", 0) or 0)
                except (TypeError, ValueError):
                    ts = 0
                if ts and 0 < (ts - now) <= 24 * 3600:
                    if str(getattr(t, "stage", "") or "") not in done_states:
                        urgent += 1
            # v5.2：底部状态栏左侧的统计摘要（取代原来的左侧导航摘要）
            # 注意用词：这里统计的是"**正在执行**的任务数"，
            # 而表格的「状态」列是任务在平台上的状态（未交/已交…）。
            # 原先两处都叫"进行中"，含义不同却同名，看图时极易误读
            # （实测截图里：状态列有"进行中"，底部却是"进行中 0"）。
            # 所以这里改用"运行中"。
            try:
                self.lbl_stat.setText(
                    ("共 %d 条 · 待完成 %d · 运行中 %d · 24h 内 %d"
                     % (total, todo, running, urgent)) if total else "尚未扫描")
            except Exception:
                pass
            # 表格空状态只在真的没有任务时出现
            try:
                self.empty_hint.setVisible(total == 0)
            except Exception:
                pass
        except Exception:
            pass

    def _refresh_countdowns(self):
        """周期性（默认 30s）让「剩余时间 / 截止时间 / 标急底色 / 底部统计」跟上时间。

        为什么必须有它：那两列是**渲染那一刻算出来的死字符串**。原先只有扫描、
        状态变化、手动操作才会走 `_reload_table()`，于是**开着窗口不动**时数字
        一直停在启动那一刻——任务到点了也不会变"已截止"，<24h 的行也不会自己
        变急，用户看到的是过期信息。

        为什么不是"每 30s 再 `_reload_table()` 一次"：重建整表会丢掉勾选/当前行
        （批量操作与右键定位全靠它们）、重新排序还会让行在眼皮底下跳，且要按行
        重算阶段/类型/进度（会走 `api.task_progress`）。所以刷新逻辑只**就地改**
        单元格文本与底色——见 `ui.deadline_display.refresh_deadline_cells`。
        """
        try:
            flipped = refresh_deadline_cells(self)
        except Exception:
            return
        try:
            if flipped:
                # 跨过 24h 线才重算状态栏与动作态（动作原因带时间，也要更新）
                self._on_select()
            t = self._current_task()
            if t is not None and self.table.currentRow() >= 0:
                # 常态：只把状态栏那句里的"剩余/截止"换成新数字，不动动作态
                # （走上下文行；`showMessage` 会画到常驻统计底下，见 ui/shell.py 注释）
                self._set_status_context(
                    status_line_text(self, t, self._task_type(t), TaskType.UNKNOWN))
        except Exception:
            pass
