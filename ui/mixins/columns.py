# -*- coding: utf-8 -*-
"""列表**列宽**的用户交互与持久化（重构第 2 步：按功能域拆 mixin）。

只干三件事：

1. `_apply_col_widths()`   —— 启动时套用存下来的列宽（坏存档则忽略，用默认）；
2. `_on_col_resized()`     —— 用户拖完列宽的落盘（**拖动结束**那一帧才写 QSettings）；
3. `refresh()`（resizeEvent）—— 窗口尺寸一变，**按比例重排所有列**填满可视区。

为什么要有第 3 条：用户反馈「拖动整体尺寸时内部都不带变化的吗？直接右侧空白？」
起因是"拖过列宽就不再自动拉伸"——那只解决了"别把我拖好的宽度顶掉"，
副作用是窗口再变宽时**多出来的宽度没人要**，全成了右侧空白（实测 1400 窗口下
空 318px、1600 下空 518px）。现在的规矩是：

    · 窗口变宽/变窄 → 7 列**按各自比例**一起缩放，永远铺满可视区，不留空白；
    · 用户拖动某一列 → 改变的是"比例"，之后窗口缩放都按新比例重排；
    · 列宽仍然记得住（QSettings），重开还是你排的比例。

关于"用户真的拖过"：`sectionResized` 在 Qt 自己布局时也会发，所以靠表头上的
鼠标按下/松开事件（`_HeaderDragWatch`）判定，不能只看信号。
"""
from __future__ import annotations

from PySide6.QtCore import Qt, QObject, QEvent

# 列宽下限（与 shell 的 minimumSectionSize 对应）：小于它说明存档坏了
_MIN_COL_W = 36


class _HeaderDragWatch(QObject):
    """盯住表头：用户按住/松开列分隔条时打标记。

    为什么需要它：`QHeaderView.sectionResized` **既**在用户拖动时发，**也**在
    Qt 自己的布局过程（比如开窗时把最后一列拉伸去填满空白）里发，两者参数一样。
    只判断"鼠标没按住"就当成用户拖完了——结果**开窗那一下**会被误判成
    "用户动过列宽"（真机表现为自动拉伸立刻失效）。所以必须真的看到
    "按在表头上 → 松开"这一串。
    """

    def __init__(self, win):
        super().__init__(win)
        self._win = win
        self._pressed = False

    def eventFilter(self, obj, ev):
        try:
            t = ev.type()
            if t == QEvent.MouseButtonPress:
                self._pressed = True
                # 让重排知道"手指按着"：拖动过程中 Qt 会改列宽 → 触发可视区尺寸事件，
                # 这时若按旧比例重排，会把用户正在拖的宽度直接抹掉（实测拖完还是原宽）。
                # 用**自己的标志**而不是 `QApplication.mouseButtons()`：合成事件
                # （测试、脚本）不会让 Qt 记下按键状态，那个判断在这儿是失效的。
                self._win._col_dragging = True
            elif t == QEvent.MouseButtonRelease:
                if self._pressed:
                    self._pressed = False
                    self._win._col_dragging = False
                    # 松手才算拖完：只有这一刻才记录比例 / 落盘
                    self._win._on_col_resized()
        except Exception:
            pass
        return False        # 不吃事件，表头照常处理


class _ViewportResizeWatch(QObject):
    """盯住表格的**可视区**尺寸变化 → 按比例重排列宽。

    为什么盯 viewport 而不是主窗口的 resizeEvent：主窗口尺寸没变时，内部布局
    照样可能变（实测：开窗那一刻窗口还是 800 宽、可视区却从 638 涨到 774），
    那时主窗口的 resizeEvent **一次都不发**，列宽就停在"被压扁的 638"，
    右侧留一大片空白。可视区自己的 resize 事件才是这个动作的正确触发点
    （也顺带覆盖了"日志展开/收起改变列表宽度"这类情况）。
    """

    def __init__(self, win):
        super().__init__(win)
        self._win = win

    def eventFilter(self, obj, ev):
        try:
            if ev.type() == QEvent.Resize:
                self._win._reflow_cols()
        except Exception:
            pass
        return False        # 不吃事件


class ColumnsMixin:
    """列宽：读取 / 套用 / 拖动落盘 / 跟随可视区尺寸重排。"""

    def _install_col_drag_watch(self):
        """在 `_wire()` 里调用一次：装好"用户拖动"与"可视区尺寸"两个监听 +
        初始化重排比例。"""
        try:
            if getattr(self, "_col_drag_watch", None) is None:
                self._col_drag_watch = _HeaderDragWatch(self)
                self.table.horizontalHeader().viewport().installEventFilter(
                    self._col_drag_watch)
            if getattr(self, "_col_vp_watch", None) is None:
                self._col_vp_watch = _ViewportResizeWatch(self)
                self.table.viewport().installEventFilter(self._col_vp_watch)
        except Exception:
            pass
        if not getattr(self, "_col_preset", None):
            # `_apply_col_widths`（启动时读过存档）已经定了基准就别覆盖
            self._snap_col_preset()

    def _snap_col_preset(self, force: bool = True):
        """把"当前列宽"记为重排基准（比例来源）。

        - `force=True`（用户拖完列宽时）：无论空间够不够，都按当前宽度重记比例；
        - `force=False`（尺寸变化时顺带校正）：只在"当前合计 <= 视口"（说明没被
          压缩过）时才记。

        为什么需要 `force=False` 这条：开窗那一瞬视口还没最终确定（实测拿到的是
        未布局的窄值 ~638），若那时把被 Qt 压扁的列宽当成比例，之后拉宽到 800/1100
        时合计只有 638 → **右侧一片空白**（测试断言"开窗就铺满"就是这么抓到的）。
        所以视口一稳定、只要没被压缩，就用真实宽度校正基准。
        """
        try:
            vals = [int(self.table.columnWidth(c))
                    for c in range(self.table.columnCount())]
            if not force:
                # 用户已经定过比例（拖过列 / 恢复过存档）就别再自动校正：
                # 否则"被缩放后的值"会被当成新基准，用户拖宽的效果会一轮轮衰减。
                if getattr(self, "_col_preset_locked", False):
                    return False
                if sum(vals) > int(self.table.viewport().width()) + 2:
                    return False        # 被压缩过 → 这次的值不是真实比例，别记
            self._col_preset = vals
            return True
        except Exception:
            self._col_preset = None
            return False

    def _col_widths(self) -> list:
        """当前各列宽度（列表），异常时给空列表。"""
        try:
            return [int(self.table.columnWidth(c))
                    for c in range(self.table.columnCount())]
        except Exception:
            return []

    def _reflow_cols(self) -> bool:
        """按 `_col_preset` 的比例把 7 列铺满可视区 → 是否真的改过宽度。

        - 余量（正/负）**居中补**：窗口变宽时每列都按比例变宽，变窄时一起收窄；
        - 任何一列都不许低到 `_MIN_COL_W`；真放不下（窗口很窄）时合计会超过视口，
          这时由横向滚动条兜住，**绝不把列挤成一条**；
        - 只改宽度，不动排序键/行对象：不重排、不丢选中。
        """
        table = getattr(self, "table", None)
        preset = getattr(self, "_col_preset", None)
        if table is None or not preset:
            return False
        # **手指还按着就不重排**（见 `_HeaderDragWatch` 里的说明）：
        # 拖动过程中表头会改列宽 → 可视区尺寸事件 → 若这时按旧比例重排，
        # 会把用户刚拖的宽度直接抹掉（实测拖完还是原宽）。
        # 松手那一帧 `_on_col_resized` 会记录新比例，之后再重排就没问题了。
        if getattr(self, "_col_dragging", False):
            return False
        try:
            n = table.columnCount()
            if len(preset) != n:
                return False
            base = sum(preset) or 1
            avail = int(table.viewport().width())
            if avail <= 0:
                return False
            # 没被压缩（合计 <= 视口）说明当前宽度就是用户的真实意图 → 用它校正基准
            self._snap_col_preset(force=False)
            preset = getattr(self, "_col_preset", preset)
            base = sum(preset) or 1
            changed = False
            for c, w in enumerate(preset):
                want = max(_MIN_COL_W, int(round(w * avail / float(base))))
                if table.columnWidth(c) != want:
                    table.setColumnWidth(c, want)
                    changed = True
            return changed
        except Exception:
            return False

    def _apply_col_widths(self, widths) -> bool:
        """套用存下来的列宽 → 是否套上了。

        存档不可信：列数对不上（升级加过列）、窄到看不清、或总和远小于视口
        （整表挤成一条看着像坏了）都直接忽略，保持默认宽——**宁可用户重调一次，
        也不要把界面摆烂**。
        """
        try:
            ws = [int(x) for x in (widths or [])]
            if len(ws) != self.table.columnCount() or any(w < _MIN_COL_W for w in ws):
                return False
            if sum(ws) < self.table.viewport().width() * 0.5:
                return False
            for c, w in enumerate(ws):
                self.table.setColumnWidth(c, w)
            # 用户定过的排版：之后由比例重排接管
            self._col_preset = list(ws)
            self._col_preset_locked = True      # 别被"缩放后的值"覆盖
            self._reflow_cols()
            return True
        except Exception:
            return False

    def _on_col_resized(self, *_a):
        """用户拖完列宽 → 记下新的比例 + 落盘。

        只应由 `_HeaderDragWatch`（真按过鼠标再松开）调用；`sectionResized` 自己
        也会在 Qt 布局过程中发，不能直接当"用户拖了"用（见 `_HeaderDragWatch`）。
        仍然保留 `mouseButtons()` 兜底判断，防有人在拖动中途同步调到这里。
        """
        try:
            from PySide6.QtWidgets import QApplication as _App
            if _App.mouseButtons() != Qt.NoButton:
                return
        except Exception:
            pass
        self._snap_col_preset()        # 用户排的比例成为新基准
        self._col_preset_locked = True  # 之后不再让"缩放后的值"覆盖它
        # 拖宽可能让合计超过可视区 → 立刻按新比例重排一次（补上可能没来的
        # 可视区 resize 事件），既不留横向滚动条、也不留右侧空白。
        self._reflow_cols()
        try:
            ws = self._col_widths()
            if ws and self._ui_persist_enabled() and getattr(self, "_qs", None) is not None:
                self._qs.setValue("col_widths", ws)
        except Exception:
            pass
