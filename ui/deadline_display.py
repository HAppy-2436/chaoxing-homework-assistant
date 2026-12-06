# -*- coding: utf-8 -*-
"""截止相关显示的**唯一口径**：文案格式 + 表格两列的"就地刷新"。

主窗口的作业列表有两列跟截止有关：
  · 第 6 列「剩余时间」= `describe_countdown` 的**相对**文案（`3天2小时` / `已截止`）；
  · 第 7 列「截止时间」= `format_deadline` 的**绝对**时间（`2026-10-14 23:59`）。

这两列是"渲染那一刻算出来的死字符串"，所以必须有人周期性重算——否则窗口
开着不动，数字会永远停在启动那一刻，任务到点也不会变「已截止」。
本模块把那件事所需的**全部判断**集中在这里（文案、工具提示、标急、已交、
以及"就地更新单元格"的循环），主窗口只负责定时器与转发回调：

  · `deadline_cells(t)`        → 两列文案 + 提示（纯函数，好测）
  · `is_urgent(t, now)`        → 是否 <24h 临期（未交才算）
  · `refresh_deadline_cells(win)` → 按当前时间更新整表两列与底色

为什么单独一个模块而不是塞进 `main_window.py`：那个文件有 3000 行的
**架构守卫**（`test_layout_pages.py` 的 G2 段），而且本文件覆盖的是一块
独立职责（截止显示），跟主窗口的编排逻辑不该混在一起。
"""
from __future__ import annotations

import time

from PySide6.QtCore import Qt

from plugins.deadline.service import describe_countdown, format_deadline

# 「已交」判定：status 可能是枚举，也可能只是从库里读到的字符串，两种都要认
_SUBMITTED_STATES = ("submitted", "graded")


def is_submitted(t) -> bool:
    """是否已交（已交/已评分）。交过的沉底、也不再催截止。"""
    try:
        st = getattr(t, "status", None)
        # 枚举取 .value；字符串按小写比（库里可能存 "SUBMITTED"）
        return str(getattr(st, "value", st)).lower() in _SUBMITTED_STATES
    except Exception:
        return False


def is_urgent(t, now: float) -> bool:
    """是否"临期"：**未交** 且 距今 24h 内截止（<24h 行标急底色，P1-1）。

    必须与整表重建时同一口径：定时刷新用的判定若和重建时不一样，
    底色会在两套规则之间来回跳。
    """
    if is_submitted(t):
        return False
    try:
        ts = float(getattr(t, "deadline_ts", 0) or 0)
    except (TypeError, ValueError):
        return False
    return ts > 0 and 0 < ts - now < 24 * 3600


def deadline_cells(t) -> tuple:
    """该任务的两列文案与提示 → (剩余时间, 截止时间, 提示)。

    - 剩余时间 = 相对文案（"3天2小时"/"已截止"）；
    - 截止时间 = 绝对时间（"2026-10-14 23:59"）；
    - 解析不出时间点时**如实回退**到原始截止文案（不谎报"未知"）。
    """
    ts = getattr(t, "deadline_ts", 0) or 0
    raw = getattr(t, "deadline", "") or ""
    if ts:
        cd = describe_countdown(ts)
        dl = format_deadline(ts)
        tip = "截止时间：%s" % format_deadline(ts, "%Y-%m-%d %H:%M:%S")
    else:
        cd = dl = raw or "未知"
        tip = ("原始截止文案：%s（未能解析成时间点，故无剩余时间）" % raw if raw
               else "没有解析到截止时间")
    return cd, dl, tip


def status_line_text(win, t, types, unknown) -> str:
    """状态栏那一行："【课程】标题 类型:… 状态:… 阶段:… 剩余:… 截止:… 下一步:…"。

    抽出来是为了让"选中变化"和"周期性刷新"写出**同一行**——两处各写一份
    必然漂移（列表数字变了、状态栏还是旧的）。
    """
    tt = win._task_type(t)
    tt_txt = "—" if tt == unknown else tt.label
    cd, dl, _tip = deadline_cells(t)
    return ("【%s】%s    类型:%s  状态:%s  阶段:%s  剩余:%s  截止:%s  下一步:%s"
            % (t.course_name, t.title, tt_txt, t.status_label,
               win._stage_text(t), cd, dl, win._next_step(t)))


def refresh_deadline_cells(win) -> bool:
    """按"现在"就地更新列表两列文案 + 标急底色 → 是否有行的"急不急"变了。

    **不重建表**：重建会丢勾选/当前行（批量操作与右键定位全靠它们），
    重新 `sortItems()` 还会让行在用户眼皮底下跳；而重建要按行重算
    阶段/类型/进度（会走 `api.task_progress`），成本高一个量级。
    这里只改单元格文本与底色，排序键（`UserRole+1`）与行对象都不动
    → 顺序不变、选中不丢。
    """
    table = getattr(win, "table", None)
    if table is None:
        return False
    try:
        n_rows = table.rowCount()
    except RuntimeError:        # C++ 对象已析构（窗口正在关闭）
        return False
    if n_rows == 0:
        return False
    now = time.time()
    by_id = getattr(win, "_by_id", {}) or {}
    alerts = getattr(win, "_alerts", {}) or {}
    prev = dict(getattr(win, "_urgent_state", {}) or {})
    # 先把"表里看得见的行"的真实状态取出来，末尾整体写回基线
    state = {str(getattr(t, "task_id", "")): is_urgent(t, now)
             for t in (getattr(win, "_tasks", []) or [])}
    flipped = False
    for r in range(n_rows):
        try:
            head = table.item(r, 0)
            if head is None:
                continue
            t = by_id.get(head.data(Qt.UserRole))
            if t is None:
                continue
            tid = str(getattr(t, "task_id", ""))
            cd, dl, _tip = deadline_cells(t)
            urgent = is_urgent(t, now)
            row_flipped = bool(prev.get(tid)) != urgent
            if row_flipped:
                flipped = True                      # 这行跨过了 24h 线
            for c, want in ((5, cd), (6, dl)):
                cell = table.item(r, c)
                if cell is not None and cell.text() != want:
                    cell.setText(want)
            # 只改底色，不碰文字颜色（前台/淡显由整表重建决定，这里重设会打架）。
            # 颜色没变且没跨线就不碰——每 30s 无谓重设会让整表重绘。
            want_bg = (win._ALERT_BG if tid in alerts
                       else win._URGENT_BG if urgent else win._PLAIN_BG)
            want_color = want_bg.color()
            for c in range(table.columnCount()):
                cell = table.item(r, c)
                if cell is not None and (row_flipped
                                         or cell.background().color() != want_color):
                    cell.setBackground(want_bg)
        except Exception:
            continue
    try:
        win._urgent_state = state
    except Exception:
        pass
    try:
        win._refresh_stats()        # "24h 内 N" 计数同样要跟着时间走
    except Exception:
        pass
    return flipped
