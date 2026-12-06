# -*- coding: utf-8 -*-
"""主窗口外壳：**只有三样东西 —— 列表、日志、状态**。

```
┌──────────────────────────────────────────────────────────────┐
│  [完成]/[注意] 横幅（任务完成、后台告警；没内容时高度为 0）      │
├──────────────────────────────────────────────────────────────┤
│                                                              │
│   作业列表（占满剩余全部高度）                                 │  ← 绝对核心
│   双击=可配置(默认执行下一步) · 右键=该作业能做的全部动作        │
│                                                              │
├──────────────────────────────────────────────────────────────┤
│  运行日志                                进度条（仅运行中）    │  ← 默认展开
│  （展开后才显示日志正文）                                      │
├──────────────────────────────────────────────────────────────┤
│ 共 12 条 · 待完成 5 · 24h 内 1     [通知] [LLM][登录] [设置]   │  ← 状态栏
└──────────────────────────────────────────────────────────────┘
```

## 这一版砍掉了什么（以及对应用户要求）

> 用户：「核心只展示列表和日志、状态」「尽量简化美化吧」

- **顶栏（品牌 + 计数）整条删掉**：窗口标题已经写了程序名，计数在状态栏里本来就有
  （`lbl_stat` 显示"共 N 条 · 待完成 X…"），留着只是把同一份信息说两遍。
- **首次引导条删掉**：它占 46px 常驻，说的三件事（登录/大模型/提醒）状态栏**本来就会**
  在出问题时显示（`lbl_login`/`lbl_conn` 只在未就绪时才出现）。首启用户看空列表里那句
  "按 F5 扫描"就够了。
- 剩下的每一样都有不可替代的作用：列表（主视图）、日志（排查）、状态栏（结论）、
  横幅（任务结束的唯一屏幕反馈）、进度条（运行中才知道在动）。

> 历史教训：这些东西曾经靠"造一批不可见控件让旧断言通过"来维持（`_mk_ghosts`，190 行）。
> 那是"测试在测影子、用户在用界面"的割裂，已整层删除。现在**建立的每个控件都上屏**。
"""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QMenu,
    QPlainTextEdit, QProgressBar, QPushButton, QSizePolicy, QSplitter, QStatusBar,
    QTableWidget, QToolButton, QVBoxLayout, QWidget,
)

from ui.style import T
from ui.widgets import ElidedLabel


# 双行卡片行高：一行标题 + 一行进展；实际每行高度由 main_window._reload_table
# 按"有没有第二行"逐行设置（单行更矮 → 一屏看得更多），这里只是缺省值。
_ROW_H = 44

# 窗口宽度：
#   下限 `_MIN_W` = 820：**必须留得住"把窗口拖窄"这个基本操作**。
#   历史教训：为了让标题列读得全，我把下限从 760 一路顶到 1100，结果是
#   "整体宽度无法有效调整"——`setMinimumSize` 一旦等于默认宽，用户就再也拖不窄了
#   （实测 resize(760/900/1000) 全被顶回 1100）。窗口能不能缩小，优先级高于
#   "缩小时每列都完整"：缩窄后固定列放不下就出横向滚动条，这是可接受的，
#   而不能拖宽窄是硬伤。
#   820 的来历：固定列合计 740 + 标题列 80 上下，仍能看清"哪门课/什么形式"。
_MIN_W = 820
# 首次运行的默认宽度：1100（7 列齐全 + 标题读得全），屏幕更窄就按可用宽度收。
_WIDE_W = 1100


def default_window_width() -> int:
    """默认窗口宽度 = 屏幕可用宽度与 `_WIDE_W`(1100) 取小。

    - 屏幕够宽（正常 1366+）→ 1100，7 列都完整；
    - 屏幕窄（小笔记本）→ 按屏幕可用宽度，避免一开就超出屏幕；
    - 拿不到屏幕信息 → 1100。
    **不会**撑到屏幕之外；而且它只是"首次运行"的默认值，
    用户之后可以自由拖宽拖窄（下限见 `_MIN_W`），几何由 QSettings 记住。
    """
    try:
        from PySide6.QtGui import QGuiApplication
        scr = QGuiApplication.primaryScreen()
        if scr is not None:
            avail = int(scr.availableGeometry().width())
            if avail > 0:
                return min(_WIDE_W, avail)
    except Exception:
        pass
    return _WIDE_W


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def card(*, flat: bool = False, margins: int = T.S4, spacing: int = T.S3) -> tuple:
    """返回 (QFrame, 内部 QVBoxLayout)。统一留白，视觉才整齐。"""
    f = QFrame()
    f.setObjectName("cardFlat" if flat else "card")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(margins, margins, margins, margins)
    lay.setSpacing(spacing)
    return f, lay


def divider() -> QFrame:
    d = QFrame()
    d.setObjectName("divider")
    d.setFixedHeight(1)
    return d


def section_title(text: str) -> QLabel:
    lb = QLabel(text)
    lb.setObjectName("title")
    return lb


def muted(text: str) -> QLabel:
    lb = QLabel(text)
    lb.setObjectName("muted")
    return lb


def _ghost_button(text: str, tip: str = "") -> QPushButton:
    """日志栏里的次要按钮（幽灵样式，平时不抢视线）。"""
    b = QPushButton(text)
    b.setProperty("ghost", True)
    b.setCursor(Qt.PointingHandCursor)
    if tip:
        b.setToolTip(tip)
    return b


# ---------------------------------------------------------------------------
# 外壳构建
# ---------------------------------------------------------------------------
def build_shell(win) -> None:
    """搭好布局，并在 win 上挂好控件属性（契约名见模块 docstring）。"""
    win.setWindowTitle("超星学习通 · 作业自动化")
    # 默认尺寸：**首次运行/没有存档**时的值（平时由 QSettings 记住用户自己的调整）。
    # 宽度用 `default_window_width()`（约 1000~1070，见其 docstring），高度沿用
    # 历史实测的 696。旧默认 934 的问题是「作业」列只剩 194px、长标题读不全。
    win.resize(default_window_width(), 696)
    # **稳定最小尺寸**：窗口"随内容多少自动变大"的根因是布局最小尺寸在跳
    # （空状态文案 232px / 展开日志 251px / 有无任务时宽度 130↔430）。
    # 用户把窗口拖小到这些值以下时，Qt 会为了满足最小尺寸把它顶回去。
    # 给一个固定下限后，这些瞬时内容就再也影响不到窗口尺寸了。
    # 宽度 = min(_MIN_W, 屏宽)：**必须让人能把窗口拖窄**（曾把下限顶到 1100，
    # 结果"整体宽度无法有效调整"）；屏幕本身比 _MIN_W 还窄时也不能反过来
    # 把窗口顶到比屏幕宽。缩窄后固定列放不下 → 出横向滚动条，这是可接受的。
    win.setMinimumSize(min(_MIN_W, default_window_width()), 440)

    central = QWidget()
    root = QVBoxLayout(central)
    # 整体收紧留白：列表是主角，边框越少看得越多
    root.setContentsMargins(T.S3, T.S2, T.S3, 0)
    root.setSpacing(T.S1)

    # ---- 横幅区（非模态提示；没内容时高度为 0，不占版面）----
    win.banner_host = QVBoxLayout()
    win.banner_host.setContentsMargins(0, 0, 0, 0)
    win.banner_host.setSpacing(T.S2)
    root.addLayout(win.banner_host)

    # ================= 核心：作业列表（占满剩余高度）=================
    # 双行卡片式：第 1 行标题，第 2 行摘要（实验数据/图片/题数）。
    # 用 QTableWidget（不是 QListView）：业务代码全部按 `table.item(r,c)` 读写单元格。
    win.table = QTableWidget(0, 7)
    win.table.setHorizontalHeaderLabels(
        ["课程", "作业", "形式", "状态", "进度/阶段", "剩余时间", "截止时间"])
    win.table.setContextMenuPolicy(Qt.CustomContextMenu)
    # 注意：交互信号的接线**只在 main_window._wire() 一处**。
    # 这里曾经也 connect 了 customContextMenuRequested / itemDoubleClicked，
    # 与 _wire() 形成"同一信号连两次"：一次双击弹出两个「作业内容」对话框
    # （关掉一个还有一个，用户反馈"要关闭两次"），右键菜单也会弹两遍。
    # 本模块只负责搭布局、挂控件属性。
    win.table.setSelectionBehavior(QAbstractItemView.SelectRows)
    win.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
    win.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    win.table.setShowGrid(False)
    win.table.setWordWrap(True)                 # 双行需要换行
    win.table.verticalHeader().setVisible(False)
    win.table.verticalHeader().setDefaultSectionSize(_ROW_H)
    win.table.setSortingEnabled(True)
    win.table.setAlternatingRowColors(False)
    win.table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
    hh = win.table.horizontalHeader()
    # ---- 列宽：**7 列全部可拖**，没有一列被锁 ----
    # 曾经把「作业」列设成 `QHeaderView.Stretch`（自动吃掉剩余宽度），代价是
    # **那一列用户拖不动**（Stretch 段只接受程序算出的宽度，用户拖动会被忽略），
    # 而它偏偏是最宽、最想调的一列——用户反馈"不是每一栏都可以调节"。
    # 现在统一 Interaction：想拖哪列拖哪列。
    # 列宽由 `ui/mixins/columns.py` 统一管：开窗按 `_COL_W` 的比例铺满可视区，
    # 窗口缩放时按比例重排（**不留右侧空白**），用户拖某一列改的是"比例"。
    for _c in range(win.table.columnCount()):
        hh.setSectionResizeMode(_c, QHeaderView.Interactive)
    # 收紧最小列宽：别让表格撑大窗口最小宽度（历史教训：列/内容的最小尺寸一涨，
    # 窗口就被 Qt 顶大，"用户拖不小"的投诉就是这么来的）。
    hh.setMinimumSectionSize(36)
    # 关掉 Qt 自带的"最后一列自动补满"：它会和我们自己的比例重排打架
    # （一个按像素补最后一列、一个按比例铺满），关掉后只有一套规则。
    hh.setStretchLastSection(False)
    hh.setHighlightSections(False)
    # ---- 各列默认宽：用**真实字体**量出来的，不是估的 ----
    # 量法：QSS 里 `QTableWidget` 是 13px、`::item` 左右各 8px 内边距；
    # `QHeaderView::section` 是 12px 粗体、也带 8px 内边距；列头还留 18px 排序箭头。
    # 于是每列需要 max(表头宽+箭头, 最宽内容宽+16)。
    # 实测（Segoe UI 9pt，DPR 1.0）"最宽现实内容 + 内边距"：
    #   课程 120（计算机组成原理/概率论与数理统计）/ 表头 40
    #   形式  73（简答/论述）     状态  55（进行中）     进度 159（1/1 · 平台已交 · 生成文档）
    #   剩余 107（未设置截止时间） 截止 134（2026-10-14 23:59）
    # 下面给的宽 = 实测值 + 少量余量，且**合计必须 <= 视口（1074）**：
    # 7 列宽度之和一旦超过视口就会出横向滚动条，反而"看不全"。
    # 所以每个固定列只多留 5~8px，不允许再随手加宽——真要更宽，用户自己拖。
    # 上一版按 offscreen 的字体量、又漏算了内边距，于是真机上
    # 截止/形式/进度 三列都在截断（重启后截图才发现）——所以这里按实测给足。
    _COL_W = {0: 140, 2: 80, 3: 70, 4: 160, 5: 116, 6: 134}
    for _c, _w in _COL_W.items():
        win.table.setColumnWidth(_c, _w)
    # 标题列默认 306：140+306+80+70+160+116+134 = 1006，比 1100 窗口的视口(1074)
    # 少 68px，这点余量由 `stretchLastSection` 补在最后一列（开窗不留空档）。
    win.table.setColumnWidth(1, 306)
    # ---- 列头点得动 ----
    # Qt 的排序指示器**只画在"当前正在排序的那一列"**上（不是每列都有箭头），
    # 所以"截止时间没有箭头"是正常的：点一下它，箭头就过去了（点哪列按哪列排）。
    # 历史：曾给每列表头挂过"点这里按「XX」排序"的 tooltip，用户反馈这种悬浮提示
    # 没用（还挡视线），已删除。不要把 tooltip 再加回表头。
    # itemDoubleClicked 的接线同样归 _wire()（见上：连两次会弹两个对话框）
    win.table.setMinimumHeight(140)          # 拖分隔条时别把列表压到不可用

    # 内容区（列表 + 空状态）单独装一层：它要作为分隔条的上半部分
    win.content_box = QWidget()
    # **表与空状态叠在同一格**（QGridLayout 同格 = 上层覆盖下层），而不是上下两行。
    # 上下两行时，空状态文案会占掉内容区底部一整块（实测 160px），于是分隔条
    # 看起来卡在"文案与日志标题栏中间"，位置不合逻辑（用户反馈）。
    # 叠放后：文案在列表区域**正中**，分隔条紧跟列表下沿。
    _cv = QGridLayout(win.content_box)
    _cv.setContentsMargins(0, 0, 0, 0)
    _cv.setSpacing(0)
    _cv.addWidget(win.table, 0, 0)

    # 空状态（叠在列表上，无任务时才显示）：**首启用户唯一的引导就在这句里**
    win.empty_hint = QLabel(
        "还没有作业。\n\n"
        "按 F5（或右键 → 扫描作业）从超星拉取；\n"
        "拉取后会自动识别每条的作业形式（实验报告 / 选择 / 填空 / 上传…），\n"
        "识别错了可以右键 → 类型 → 手动指定。\n\n"
        "双击任意一行 = 你设置的动作（默认执行「下一步」）；\n"
        "右键任意一行看它能做的全部动作。\n\n"
        "（双击行为可在「设置 → 界面与交互」里改成：查看内容 / 浏览器中打开 / 一键完成 / 不做任何事）")
    win.empty_hint.setObjectName("emptyHint")
    win.empty_hint.setAlignment(Qt.AlignCenter)
    win.empty_hint.setWordWrap(True)
    # 竖向 Ignored + 最小高 0：这段多行文案只是"没任务时"的提示，
    # 不该决定窗口最小高度（否则空列表时窗口最小高度会从 107 跳到 232）
    win.empty_hint.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
    win.empty_hint.setMinimumHeight(0)
    _cv.addWidget(win.empty_hint, 0, 0)      # 同格 → 叠在列表之上、居中
    win.empty_hint.setAttribute(Qt.WA_TransparentForMouseEvents, True)   # 别挡住列表的右键/双击

    # ============ 日志列头：一栏只说运行状态 ============
    # 这一行**只放"当前任务的过程"**：小标题 + 步骤文案 + 百分比 + 细进度条 + 取消任务。
    #
    # 撤掉的四个控件（用户："这些感觉都是垃圾功能啊没必要占用位置"）：
    #   「隐藏运行日志」按钮 —— 分隔条本来就能拖（且 childrenCollapsible=False 拖不到 0，
    #                          日志不会消失）；收起/展开移进齿轮菜单，功能没丢；
    #   「清空」           —— 移进齿轮菜单（找日志的人本来就在菜单那一片）；
    #   「打开日志目录」     —— 齿轮菜单里**本来就有**（重复的第二入口）；
    #   「通知中心」        —— 齿轮菜单里也有，未读数改在菜单项文字上带角标。
    # 省下来的宽度全给步骤文案：窄窗口（用户实测 800px）下能多显示 300px 左右。
    log_head = QHBoxLayout()
    log_head.setSpacing(T.S2)
    log_head.setContentsMargins(0, 0, 0, 0)
    # 小标题保留为**纯文字标签**（不是按钮）：标出这半区是日志，且不占交互面积。
    # （如果连它也不放，空闲时这一行就是一条空白条，既浪费又看不出是什么。）
    win.lbl_log_title = muted("运行日志")
    log_head.addWidget(win.lbl_log_title)
    # 运行文案：**单行 + 省略号**（完整文本在 tooltip 与日志里）。
    # 用可换行的 QLabel 时，一句"步骤 2/2：回填网页并提交 · 3/10 · 已运行 12 分 5 秒"
    # 会把这行撑成 3~5 行，抢掉正是用户要看的日志区。
    win.lbl_run = ElidedLabel("")
    win.lbl_run.setObjectName("muted")
    log_head.addWidget(win.lbl_run, 1)
    # 进度：**文字与细条分开**。
    # 以前是 setTextVisible(True) + QSS height:6px，结果是：文字逼着控件长到 24px，
    # Qt 把进度块画成一条 14~16px 的粗蓝块，灰字压在蓝底上几乎看不见（实测截图）；
    # 不确定态更糟 —— 一条没有文字的满格蓝块，看着像卡死。
    # 现在：条固定 8px 细线（文字在外面），不确定态只留文字不画块。
    win.lbl_pct = QLabel("")
    win.lbl_pct.setObjectName("muted")
    win.lbl_pct.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    # **不要写死宽度**：以前是 52px。10pt 下"进行中…"实测就要 50px（只剩 2px 余量），
    # 字体稍大 / 系统文字缩放 / ClearType 差异 → 直接显示不全（用户报障的正是这个）。
    # 这里按**当前字体实测**给足（ProgressMixin._fit_pct_label 还会在运行时校正）。
    _fm = win.lbl_pct.fontMetrics()
    win.lbl_pct.setMinimumWidth(
        max(_fm.horizontalAdvance("进行中…"), _fm.horizontalAdvance("100%")) + 10)
    win.lbl_pct.hide()
    # 注意：**不要**在这里 `log_head.addWidget(win.lbl_pct)` —— 它下面要装进
    # `run_tail`；先加进 log_head 再移走，Qt 会在旧布局里留一个**占位项**
    # 继续吃宽度（实测：运行中白白少 64px，`lbl_run` 463→399）。踩过一次，记着。
    win.progress = QProgressBar()
    win.progress.setTextVisible(False)      # 文字交给 lbl_pct
    win.progress.setRange(0, 100)
    win.progress.setValue(0)
    win.progress.setFixedHeight(8)          # 关键：不让布局把它拉成粗块
    win.progress.setFixedWidth(132)
    win.progress.setToolTip("当前任务的进度")
    win.progress.hide()
    # 「取消任务」：运行中才出现（空闲时藏起来，不占地方也不误导）。
    # 它取代了原来弹出窗口里的那个取消按钮——现在运行状态全部在这**一行**里：
    # 步骤文案 + 百分比 + 进度条 + 取消，不再有第二个窗口说同一件事。
    win.btn_run_cancel = _ghost_button("取消任务", "停止当前任务（会在下一个检查点停下）")
    win.btn_run_cancel.setObjectName("runCancel")
    win.btn_run_cancel.clicked.connect(lambda: win._safe_call("_on_job_cancel"))
    win.btn_run_cancel.setVisible(False)
    # ---- 尾簇（百分比 / 进度条 / 取消任务）装进**固定宽度容器** ----
    # 为什么不直接 addWidget 到 log_head：它们是按需显隐的，显隐会改变
    # 「运行文案」的可用宽度 —— 实测同一窗口下 空闲 740px / 无百分比 602px /
    # 有百分比 462px，于是文案的省略位置、进度条左边界都会跳（用户报障：
    # "日志上方有信息时和没信息时宽度都不一样"）。
    # 装进固定宽度容器后：里面的控件照样按需显隐，外壳宽度不变，文案宽度恒定。
    win.run_tail = QWidget()
    _tail = QHBoxLayout(win.run_tail)
    _tail.setContentsMargins(0, 0, 0, 0)
    _tail.setSpacing(T.S2)
    _tail.addWidget(win.lbl_pct)
    _tail.addWidget(win.progress, 0, Qt.AlignVCenter)
    _tail.addWidget(win.btn_run_cancel)
    try:
        win.run_tail.ensurePolished()
        _tail_w = (int(win.lbl_pct.minimumWidth()) + int(T.S2)
                   + int(win.progress.minimumWidth()) + int(T.S2)
                   + int(max(win.btn_run_cancel.sizeHint().width(),
                             win.btn_run_cancel.minimumSizeHint().width())))
        win.run_tail.setFixedWidth(_tail_w)   # 宽度按当前字体实测，改字体/缩放后重启即重算
    except Exception:
        pass
    log_head.addWidget(win.run_tail)
    # 日志区（头部一行 + 正文）单独装一层：作为分隔条的下半部分。
    # 头部**不随收起而隐藏**，它始终可用（也是"运行中看一眼在干什么"的地方）。
    win.log_box = QWidget()
    _lv = QVBoxLayout(win.log_box)
    _lv.setContentsMargins(0, 0, 0, 0)
    _lv.setSpacing(T.S1)
    _lv.addLayout(log_head)
    win.log_box.setMinimumHeight(56)

    win.log = QPlainTextEdit()
    win.log.setReadOnly(True)
    win.log.setPlaceholderText("运行日志…")
    # 不再写死高度：高度由分隔条决定（用户可拖），这里只保证一个可用下限
    win.log.setMinimumHeight(48)
    # 默认**展开**（用户要求）。真实显隐由 main_window._show_log(启动时按记忆值) 决定，
    # 这里先置为可见，避免启动瞬间闪一下。
    win.log.setVisible(True)
    _lv.addWidget(win.log, 1)

    # ---- 分隔条：列表 / 日志 的占比可拖，且默认给一个合理比例 ----
    win.main_split = QSplitter(Qt.Vertical)
    win.main_split.setObjectName("mainSplit")
    win.main_split.setChildrenCollapsible(False)     # 别让列表被拖成 0（那样没法右键任务）
    win.main_split.setHandleWidth(6)
    win.main_split.addWidget(win.content_box)
    win.main_split.addWidget(win.log_box)
    win.main_split.setStretchFactor(0, 3)
    win.main_split.setStretchFactor(1, 1)
    _h = max(360, win.height() - 120)           # 扣掉横幅/状态栏的大致可用高度
    win.main_split.setSizes([int(_h * 0.76), int(_h * 0.24)])
    root.addWidget(win.main_split, 1)

    # 日志区与状态栏之间加一条分隔线，避免"列表/日志/状态"三块糊在一起
    root.addWidget(divider())

    # ================= 底部状态栏 =================
    # 只显示"当下需要你知道的"：
    #   · 左侧：临时消息 / 选中任务摘要（真实控件 `lbl_msg`，见下）
    #   · 右侧永久区：常驻统计 + 异常时的登录/大模型 + 齿轮（唯一总入口）
    # 「通知中心」按钮已撤（用户：没必要占位置）：入口在齿轮菜单里，
    # 未读数以角标形式带在**菜单项文字**上（`_refresh_notify_badge`）。
    win.sb = QStatusBar()
    win.sb.setSizeGripEnabled(False)
    win.setStatusBar(win.sb)
    win.lbl_conn = QLabel("")
    win.lbl_conn.setVisible(False)
    win.lbl_login = QLabel("")
    win.lbl_login.setVisible(False)
    win.lbl_stat = QLabel("正在启动…")
    # ---- 临时消息 / 选中任务摘要：**自己画**（ElidedLabel），不用 `sb.showMessage` ----
    # 为什么不用 QStatusBar 的原生消息区：它**不裁剪**——消息一长就画到常驻控件底下，
    # 与「统计 / LLM / 齿轮」的文字叠在一起（实测：消息 x=0..639 压住统计 x=483..709，
    # 截图里能看到"类型:实验报告 状[共 2 条 · 待完成 2…]"这种糊在一起的画面）。
    # 换成一个真实控件放进 normal 区（stretch=1）后，布局保证它永远不会压到常驻区；
    # 超出宽度由 ElidedLabel 出省略号，**完整文本仍可取**（`text()` / tooltip）。
    win.lbl_msg = ElidedLabel("")
    win.lbl_msg.setObjectName("muted")
    # **最拐角（右下）的齿轮 = 唯一总入口**：点开是完整菜单。
    # 用户要求"设置两字改成齿轮图标"：图标比文字省一半宽度，且一眼认得出。
    # 用 SVG 而不是"⚙"字符 —— 字体缺字形会变豆腐块（复用 ui/style.py 的图标管线）。
    win.btn_sb_settings = QToolButton()
    win.btn_sb_settings.setObjectName("gearBtn")
    try:
        from PySide6.QtGui import QIcon
        from ui.style import ICON_GEAR
        if ICON_GEAR:
            win.btn_sb_settings.setIcon(QIcon(ICON_GEAR))
    except Exception:
        pass
    # 不用 setFixedSize：状态栏高度有限，写死高度会被裁掉半个齿轮（截图里能看到）。
    # 改成"给足内边距 + 自适应高度"，看起来更稳。
    win.btn_sb_settings.setMinimumSize(QSize(26, 0))
    win.btn_sb_settings.setIconSize(QSize(16, 16))
    win.btn_sb_settings.setToolButtonStyle(Qt.ToolButtonIconOnly)
    win.btn_sb_settings.setCursor(Qt.PointingHandCursor)
    win.btn_sb_settings.setToolTip("设置与其它功能（扫描 / 登录 / 实验 / 材料 / 通知 / 帮助…）")
    win.btn_sb_settings.setPopupMode(QToolButton.InstantPopup)
    _root = getattr(win, "_root_menu", None)
    if _root is not None:
        try:
            _gear = QMenu(win)
            # 齿轮顶部那一个「设置」= 注册表里那个动作（带 Ctrl+,），
            # 不再新建一个同名的 —— 同一功能在同一个菜单里出现两次是纯多余。
            _a_set = win.action("_on_settings")
            if _a_set is None:
                _a_set = _gear.addAction("设置…")
                _a_set.triggered.connect(win._on_settings)
            else:
                _gear.addAction(_a_set)
            # 「显示浏览器窗口」这类**偏好**不在齿轮里重复：它的家在
            # 「设置 → 账号与登录 → 浏览器」。齿轮只放动作。
            _gear.addSeparator()
            for _a in list(_root.actions()):
                _gear.addAction(_a)
            # 「退出」永远在最后一行（窗口应用的基本礼貌；以前只有托盘里有）
            _gear.addSeparator()
            _a_quit = QAction("退出", win)
            _a_quit.setShortcut("Ctrl+Q")
            _a_quit.triggered.connect(lambda _c=False: win._quit())
            _gear.addAction(_a_quit)
            win._gear_menu = _gear
            win._menu_refs.append(_gear)      # 防 GC
            # 齿轮是**真正弹出**的那个菜单：在这里刷新各动作的启用状态。
            # （扁平化后各项直接挂在从不显示的根菜单上，根菜单不会触发 aboutToShow）
            _gear.aboutToShow.connect(lambda _w=win, _m=_gear:
                                      _w._sync_action_states(_m))
            win.btn_sb_settings.setMenu(_gear)
        except Exception:
            win.btn_sb_settings.clicked.connect(win._on_settings)
    else:
        win.btn_sb_settings.clicked.connect(win._on_settings)
    # 统计摘要放**永久区**（不是 addWidget 的普通区）：
    # Qt 在显示临时消息时会把普通区控件**隐藏**，而"选中任务那行长摘要"、
    # 后端状态、倒计时刷新都在用 `showMessage`（且多为 timeout=0）——
    # 结果就是 `共 N 条 · 待完成 X · 24h 内 Z` 这行统计几乎永远看不见（实测：
    # showMessage 之后 lbl_stat.isVisible() 直接变 False，clearMessage 才回来）。
    # 放永久区后：消息照旧走左侧，统计永远在，两栏分工才成立。
    win.sb.addWidget(win.lbl_msg, 1)
    win.sb.addPermanentWidget(win.lbl_stat)
    win.sb.addPermanentWidget(win.lbl_conn)
    win.sb.addPermanentWidget(win.lbl_login)
    win.sb.addPermanentWidget(win.btn_sb_settings)

    win.setCentralWidget(central)
