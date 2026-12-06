# -*- coding: utf-8 -*-
"""视觉设计系统（v3）—— 现代浅色，参考 Notion / Linear 的克制风格。

设计原则（针对"既不精致也不简洁"的反馈）：
 1. **一套 token 说话**：颜色/间距/字号/圆角全部集中在 `T`（Design Tokens）里，
    样式里不再散落魔法值。改一处即全局一致——"不精致"多半来自不一致。
 2. **层级靠字号与灰阶，而非边框与重色**：正文 13px、次要文字走灰阶，
    不用纯黑、不用重边框；分割线只用最浅一档。
 3. **留白优先**：间距取 4 的倍数（4/8/12/16/20/24），卡片内边距 16，
    控件高度 32；密度高但不挤。
 4. **一个主色**：强调色只用于主行动与选中态，其余一律中性色。
 5. **状态色克制**：成功/警告/危险只用在确有语义处（横幅、状态点）。

向后兼容：旧的 ACCENT / BG / CARD 等常量名继续导出，
`install_theme(app)` 签名不变——外部调用点无需改动。

注意：QSS 的 `*` 只强制文字色，背景只覆盖部分部件。系统开深色模式时，
未覆盖部件（QGroupBox/QScrollArea/QCheckBox/下拉列表等）会透出系统深色
palette → 深底深字看不清。所以必须 force_light_palette() 强制全局浅色。
"""
from __future__ import annotations

from pathlib import Path


# ---------------------------------------------------------------------------
# Design Tokens：唯一的取值来源
# ---------------------------------------------------------------------------
class T:
    # ---- 中性色（浅色主题，靠灰阶建立层级）----
    BG = "#f7f8fa"              # 应用底色（比纯白略灰，衬托卡片）
    SURFACE = "#ffffff"         # 卡片/内容面
    SURFACE_ALT = "#fafbfc"     # 次级面（表头、悬停底）
    SURFACE_SUNKEN = "#f1f3f5"  # 凹陷面（输入框、标签底）
    NAV_BG = "#fbfbfc"          # 左侧导航底

    # ---- 文字灰阶（不用纯黑，降低视觉噪音）----
    TEXT = "#1a1d21"            # 主文字
    TEXT_SUB = "#5b6470"        # 次要文字
    TEXT_MUTED = "#8b939e"      # 弱化文字/占位
    TEXT_DISABLED = "#b4bac2"

    # ---- 描边（三档，越往下越轻）----
    BORDER = "#e6e8eb"          # 卡片/分割线
    BORDER_STRONG = "#d5d9de"   # 输入框
    BORDER_FOCUS = "#94b8f5"

    # ---- 主色（唯一强调色：仅主行动 + 选中态）----
    ACCENT = "#3b6fe0"
    ACCENT_HOVER = "#3563c9"
    ACCENT_PRESSED = "#2d55ad"
    ACCENT_SOFT = "#eaf0fd"
    ACCENT_SOFT_HOVER = "#dde7fc"
    ACCENT_TEXT = "#ffffff"

    # ---- 语义色 ----
    OK = "#1f9d55"
    OK_SOFT = "#e8f6ee"
    WARN = "#b7791f"
    WARN_SOFT = "#fdf5e6"
    DANGER = "#d64545"
    DANGER_SOFT = "#fdecec"
    INFO = "#3b6fe0"
    INFO_SOFT = "#eaf0fd"

    # ---- 间距（4 的倍数）----
    S1, S2, S3, S4, S5, S6 = 4, 8, 12, 16, 20, 24

    # ---- 圆角 ----
    R_SM, R_MD, R_LG = 4, 6, 10

    # ---- 字号 ----
    FS_XS, FS_SM, FS_BASE, FS_MD, FS_LG, FS_XL = 11, 12, 13, 15, 18, 22

    # ---- 控件尺寸 ----
    H_CTRL = 32                 # 标准控件高度（按钮/输入框）
    H_ROW = 34                  # 表格行高
    NAV_W = 190                 # 左侧导航宽度


# 向后兼容：旧常量名继续可用（外部/测试仍在引用）
ACCENT = T.ACCENT
ACCENT_DARK = T.ACCENT_PRESSED
ACCENT_SOFT = T.ACCENT_SOFT
BG = T.BG
CARD = T.SURFACE
TEXT = T.TEXT
MUTED = T.TEXT_SUB
LINE = T.BORDER
LINE_STRONG = T.BORDER_STRONG
DISABLED_TEXT = T.TEXT_DISABLED
DISABLED_BG = T.SURFACE_SUNKEN


# ---------------------------------------------------------------------------
# 全局样式表
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# 内联图标（箭头 / 勾）
#
# 为什么需要这个：Qt 的 QSS **不支持** CSS 那种"用 border 拼三角形"的写法
# （实测下拉框只画出一个小方点），也不支持 data URI，只能 `url(文件路径)`。
# 所以这里把 SVG 落到 data/ui_icons/（.gitignore 已忽略）再引用。
# 文件名带颜色 hash：改了 token 就是新文件，绕开 Qt 的图片缓存。
# ---------------------------------------------------------------------------
_ICON_DIR = Path(__file__).resolve().parent.parent / "data" / "ui_icons"


def _icon(name: str, svg: str) -> str:
    """写一个内联 SVG 并返回 QSS 可用的路径（失败返回空串，样式自动退化）。"""
    try:
        import hashlib
        h = hashlib.sha1(svg.encode("utf-8")).hexdigest()[:8]
        _ICON_DIR.mkdir(parents=True, exist_ok=True)
        p = _ICON_DIR / ("%s-%s.svg" % (name, h))
        if not p.exists():
            p.write_text(svg, encoding="utf-8")
        return p.as_posix()
    except Exception:
        return ""


def _chevron(color: str, up: bool = False) -> str:
    d = "M1.6 6.4 L5 3 L8.4 6.4" if up else "M1.6 3.6 L5 7 L8.4 3.6"
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10" '
            'viewBox="0 0 10 10"><path d="%s" fill="none" stroke="%s" '
            'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>'
            % (d, color))


_ICON_CHEV_DOWN = _icon("chevron-down", _chevron(T.TEXT_SUB, up=False))
_ICON_CHEV_UP = _icon("chevron-up", _chevron(T.TEXT_SUB, up=True))
_ICON_CHEV_DOWN_MUTED = _icon("chevron-down-muted", _chevron(T.TEXT_DISABLED, up=False))
_ICON_CHEV_UP_MUTED = _icon("chevron-up-muted", _chevron(T.TEXT_DISABLED, up=True))
_ICON_CHECK = _icon("check", (
    '<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 12 12">'
    '<path d="M2.6 6.3 L4.9 8.6 L9.4 3.6" fill="none" stroke="#ffffff" stroke-width="1.9" '
    'stroke-linecap="round" stroke-linejoin="round"/></svg>'))
_ICON_DASH = _icon("dash", (
    '<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 12 12">'
    '<rect x="3" y="5.2" width="6" height="1.7" rx="0.85" fill="#ffffff"/></svg>'))
# 单选钮的**内芯实心点**：QSS 画不出"粗边框空心圆"以外的选中态，
# 只能给一个 image 当芯。颜色用 accent 蓝，白底上对比明确。
_ICON_RADIO_DOT = _icon("radio-dot", (
    '<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 12 12">'
    '<circle cx="6" cy="6" r="3.1" fill="%s"/></svg>' % T.ACCENT))
_ICON_RADIO_DOT_DISABLED = _icon("radio-dot-disabled", (
    '<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 12 12">'
    '<circle cx="6" cy="6" r="3.1" fill="%s"/></svg>' % T.TEXT_DISABLED))


# ---------------------------------------------------------------------------
# 齿轮（状态栏右下角「设置与其它功能」的唯一总入口）
# ---------------------------------------------------------------------------
# 用户要求："设置两字也可以改成齿轮图标，这样这两栏的显示空间就更大了"。
# 用**图形**而不是"⚙"字符：字体缺字形时会变成豆腐块，而 SVG 到哪都一样。
# 复用上面的 `_icon()`：写进 data/ui_icons/，文件名带颜色 hash（改 token 即换文件，
# 绕开 Qt 的图片缓存）。
_GEAR_PATH = ("M19.14 12.94c.04-.3.06-.61.06-.94 0-.32-.02-.64-.07-.94l2.03-1.58a.49.49 0 0 0 "
              ".12-.61l-1.92-3.32a.49.49 0 0 0-.59-.22l-2.39.96a7.03 7.03 0 0 0-1.62-.94l-.36-2.54"
              "a.484.484 0 0 0-.48-.41h-3.84c-.24 0-.43.17-.47.41l-.36 2.54c-.59.24-1.13.57-1.62.94"
              "l-2.39-.96a.49.49 0 0 0-.59.22L2.74 8.87c-.12.21-.08.47.12.61l2.03 1.58c-.05.3-.09.63"
              "-.09.94s.02.64.07.94l-2.03 1.58a.49.49 0 0 0-.12.61l1.92 3.32c.12.22.37.29.59.22l2.39"
              "-.96c.5.38 1.03.7 1.62.94l.36 2.54c.05.24.24.41.48.41h3.84c.24 0 .44-.17.47-.41l.36-2.54"
              "c.59-.24 1.13-.56 1.62-.94l2.39.96c.22.08.47 0 .59-.22l1.92-3.32c.12-.22.07-.47-.12-.61"
              "l-2.01-1.58zM12 15.6c-1.98 0-3.6-1.62-3.6-3.6s1.62-3.6 3.6-3.6 3.6 1.62 3.6 3.6-1.62 "
              "3.6-3.6 3.6z")


def gear_icon_path(color: str = "") -> str:
    """返回齿轮 SVG 文件路径（供 QIcon 直接用；失败返回空串）。"""
    return _icon("gear", (
        '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24">'
        '<path d="%s" fill="%s"/></svg>' % (_GEAR_PATH, color or T.TEXT_SUB)))


ICON_GEAR = gear_icon_path()


def _qss() -> str:
    t = T
    return f"""
/* ===================== 基础 ===================== */
* {{
    font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", sans-serif;
    font-size: {t.FS_BASE}px;
    outline: none;
}}
QWidget {{
    color: {t.TEXT};
    background: transparent;
}}
QMainWindow, QDialog {{
    background: {t.BG};
}}
QToolTip {{
    background: #2b3038;
    color: #f2f4f6;
    border: none;
    border-radius: {t.R_SM}px;
    padding: 6px 9px;
    font-size: {t.FS_SM}px;
}}

/* ===================== 左侧导航 ===================== */
QFrame#nav {{
    background: {t.NAV_BG};
    border: none;
    border-right: 1px solid {t.BORDER};
}}
QLabel#navBrand {{
    font-size: {t.FS_MD}px;
    font-weight: 600;
    color: {t.TEXT};
    padding: {t.S2}px {t.S3}px {t.S2}px {t.S3}px;
}}
QLabel#navSection {{
    font-size: {t.FS_XS}px;
    font-weight: 600;
    color: {t.TEXT_MUTED};
    padding: {t.S3}px {t.S3}px {t.S1}px {t.S3}px;
}}
QPushButton#navItem {{
    text-align: left;
    padding: 0 {t.S3}px;
    min-height: {t.H_CTRL}px;
    border: none;
    border-radius: {t.R_MD}px;
    background: transparent;
    color: {t.TEXT_SUB};
    font-size: {t.FS_BASE}px;
}}
QPushButton#navItem:hover {{
    background: {t.SURFACE_SUNKEN};
    color: {t.TEXT};
}}
QPushButton#navItem:checked {{
    background: {t.ACCENT_SOFT};
    color: {t.ACCENT};
    font-weight: 600;
}}
QPushButton#navItem:disabled {{
    color: {t.TEXT_DISABLED};
    background: transparent;
}}

/* ===================== 排版 ===================== */
QLabel#h1 {{ font-size: {t.FS_XL}px; font-weight: 600; color: {t.TEXT}; }}
QLabel#h2 {{ font-size: {t.FS_LG}px; font-weight: 600; color: {t.TEXT}; }}
QLabel#title {{ font-size: {t.FS_MD}px; font-weight: 600; color: {t.TEXT}; }}
QLabel#muted {{ color: {t.TEXT_MUTED}; font-size: {t.FS_SM}px; }}
QLabel#sub {{ color: {t.TEXT_SUB}; font-size: {t.FS_SM}px; }}
QLabel#detail {{ color: {t.TEXT_SUB}; font-size: {t.FS_BASE}px; }}

/* ===================== 卡片 ===================== */
QFrame#card {{
    background: {t.SURFACE};
    border: 1px solid {t.BORDER};
    border-radius: {t.R_LG}px;
}}
QFrame#cardFlat {{
    background: {t.SURFACE};
    border: 1px solid {t.BORDER};
    border-radius: {t.R_MD}px;
}}
QFrame#divider {{
    background: {t.BORDER};
    border: none;
    max-height: 1px;
    min-height: 1px;
}}
QFrame#statCard {{
    background: {t.SURFACE};
    border: 1px solid {t.BORDER};
    border-radius: {t.R_MD}px;
}}
QFrame#statCard:hover {{ border-color: {t.BORDER_STRONG}; }}
QLabel#statValue {{ font-size: {t.FS_XL}px; font-weight: 600; color: {t.TEXT}; }}
QLabel#statLabel {{ font-size: {t.FS_SM}px; color: {t.TEXT_MUTED}; }}

/* ===================== 按钮 ===================== */
QPushButton {{
    min-height: {t.H_CTRL}px;
    padding: 0 {t.S3}px;
    border: 1px solid {t.BORDER_STRONG};
    border-radius: {t.R_MD}px;
    background: {t.SURFACE};
    color: {t.TEXT};
    font-size: {t.FS_BASE}px;
}}
QPushButton:hover {{ background: {t.SURFACE_ALT}; border-color: #c3c9d0; }}
QPushButton:pressed {{ background: {t.SURFACE_SUNKEN}; }}
QPushButton:disabled {{
    background: {t.SURFACE_SUNKEN};
    color: {t.TEXT_DISABLED};
    border-color: {t.BORDER};
}}
QPushButton[accent="true"] {{
    background: {t.ACCENT};
    color: {t.ACCENT_TEXT};
    border: 1px solid {t.ACCENT};
    font-weight: 600;
    padding: 0 {t.S5}px;
}}
QPushButton[accent="true"]:hover {{
    background: {t.ACCENT_HOVER};
    border-color: {t.ACCENT_HOVER};
}}
QPushButton[accent="true"]:pressed {{ background: {t.ACCENT_PRESSED}; }}
QPushButton[accent="true"]:disabled {{
    background: #b9c8e8;
    border-color: #b9c8e8;
    color: #f2f5fb;
}}
QPushButton[flat="true"] {{
    background: transparent;
    border: none;
    color: {t.TEXT_SUB};
    padding: 0 {t.S2}px;
}}
QPushButton[flat="true"]:hover {{ background: {t.SURFACE_SUNKEN}; color: {t.TEXT}; }}
QPushButton[danger="true"] {{
    color: {t.DANGER};
    border-color: #f0c4c4;
    background: {t.SURFACE};
}}
QPushButton[danger="true"]:hover {{ background: {t.DANGER_SOFT}; }}
QPushButton[ghost="true"] {{
    background: transparent;
    border: 1px solid transparent;
    color: {t.TEXT_SUB};
}}
QPushButton[ghost="true"]:hover {{
    background: {t.SURFACE_SUNKEN};
    color: {t.TEXT};
}}

/* ===================== 输入控件 ===================== */
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    min-height: {t.H_CTRL}px;
    padding: 0 {t.S2}px;
    border: 1px solid {t.BORDER_STRONG};
    border-radius: {t.R_MD}px;
    background: {t.SURFACE};
    color: {t.TEXT};
    selection-background-color: {t.ACCENT_SOFT};
    selection-color: {t.TEXT};
}}
QPlainTextEdit, QTextEdit {{ padding: {t.S2}px; }}
QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QPlainTextEdit:hover {{
    border-color: #c3c9d0;
}}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus,
QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    border-color: {t.BORDER_FOCUS};
}}
QLineEdit:disabled, QComboBox:disabled, QPlainTextEdit:disabled {{
    background: {t.SURFACE_SUNKEN};
    color: {t.TEXT_DISABLED};
}}
QComboBox::drop-down {{ border: none; width: 24px; }}
/* 真图形：以前写的是 CSS 三角形（image:none + border），Qt 不支持 → 只剩一个小方点 */
QComboBox::down-arrow {{
    image: url("{_ICON_CHEV_DOWN}");
    width: 10px;
    height: 10px;
    margin-right: 8px;
}}
QComboBox::down-arrow:disabled {{ image: url("{_ICON_CHEV_DOWN_MUTED}"); }}
QComboBox QAbstractItemView {{
    border: 1px solid {t.BORDER};
    border-radius: {t.R_MD}px;
    background: {t.SURFACE};
    padding: 4px;
    selection-background-color: {t.ACCENT_SOFT};
    selection-color: {t.ACCENT};
}}

/* ===================== 复选/单选 ===================== */
QCheckBox, QRadioButton {{
    spacing: {t.S2}px;
    color: {t.TEXT_SUB};
    font-size: {t.FS_BASE}px;
}}
QCheckBox:hover, QRadioButton:hover {{ color: {t.TEXT}; }}
QCheckBox::indicator, QRadioButton::indicator {{
    width: 16px;
    height: 16px;
    border: 1px solid {t.BORDER_STRONG};
    background: {t.SURFACE};
}}
QCheckBox::indicator {{ border-radius: 3px; }}
QRadioButton::indicator {{ border-radius: 8px; }}
QCheckBox::indicator:hover, QRadioButton::indicator:hover {{ border-color: {t.ACCENT}; }}
QCheckBox::indicator:checked {{
    background: {t.ACCENT};
    border-color: {t.ACCENT};
    /* 关键：以前只有蓝底、没有勾 → 用户报"勾选箭头看不见" */
    image: url("{_ICON_CHECK}");
}}
QCheckBox::indicator:indeterminate {{
    background: {t.ACCENT};
    border-color: {t.ACCENT};
    image: url("{_ICON_DASH}");
}}
QRadioButton::indicator:checked {{
    /* 关键：以前只有"粗边框 + 浅色底"，内芯是 {t.SURFACE}（近白）——
       在白色对话框上呈现为一个"空心圈"，用户读成"没选中/被盖住了"
       （实测选中态中心像素 = #ffffff）。这里补一个实心圆点当内芯，
       与 QCheckBox 当年"只有蓝底、没有勾"是同一类问题。 */
    background: {t.SURFACE};
    border: 1px solid {t.ACCENT};
    image: url("{_ICON_RADIO_DOT}");
}}
QCheckBox::indicator:disabled, QRadioButton::indicator:disabled {{
    background: {t.SURFACE_SUNKEN};
    border-color: {t.BORDER};
}}
QCheckBox::indicator:checked:disabled {{
    background: {t.TEXT_DISABLED};
    border-color: {t.TEXT_DISABLED};
    image: url("{_ICON_CHECK}");
}}
/* 与上面 QCheckBox 的 checked+disabled 对齐：禁用但仍选中时，
   内芯要留下来（否则回退到 :disabled 规则 → 又变成空心圈）。 */
QRadioButton::indicator:checked:disabled {{
    background: {t.SURFACE_SUNKEN};
    border-color: {t.TEXT_DISABLED};
    image: url("{_ICON_RADIO_DOT_DISABLED}");
}}
/* 树/列表里的勾选框（2026-10-24 课程资料清单改成 QTreeWidget 后补）：
   不写这段时 Fusion 默认指示器是"实心黑块"，跟别处的蓝底白勾对不上。 */
/* 树控件整体（课程资料清单用成 QTreeWidget）：
   用户报"间距太小，打勾都显示不齐"——默认行高只有 ~19px，16px 的勾选框
   贴着上下边框、和文字基线对不齐。这里显式给行内边距 + 最小行高（另外
   界面侧给每个 item 设 sizeHint，双保险）。 */
QTreeView, QTreeWidget {{
    background: {t.SURFACE};
    border: 1px solid {t.BORDER};
    border-radius: {t.R_SM}px;
    outline: 0;
    padding: 2px;
}}
QTreeView::item, QListView::item {{
    min-height: 22px;
    padding: 4px 2px;
    border-radius: 4px;
}}
QTreeView::item:hover, QListView::item:hover {{
    background: {t.SURFACE_ALT};
}}
QTreeView::item:selected, QListView::item:selected {{
    background: {t.ACCENT_SOFT};
    color: {t.TEXT};
}}
QTreeView::indicator, QListView::indicator {{
    width: 16px;
    height: 16px;
    border: 1px solid {t.BORDER_STRONG};
    border-radius: 3px;
    background: {t.SURFACE};
}}
QTreeView::indicator:hover, QListView::indicator:hover {{
    border-color: {t.ACCENT};
}}
QTreeView::indicator:checked, QListView::indicator:checked {{
    background: {t.ACCENT};
    border-color: {t.ACCENT};
    image: url("{_ICON_CHECK}");
}}
QTreeView::indicator:indeterminate, QListView::indicator:indeterminate {{
    background: {t.ACCENT};
    border-color: {t.ACCENT};
    image: url("{_ICON_DASH}");
}}
QTreeView::indicator:disabled, QListView::indicator:disabled {{
    background: {t.SURFACE_SUNKEN};
    border-color: {t.BORDER};
}}

/* ---- 数字框上下箭头：显式给图形，别只靠系统默认的淡箭头 ---- */
QSpinBox::up-button, QSpinBox::down-button,
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border;
    width: 18px;
    border: none;
    background: transparent;
}}
QSpinBox::up-button, QDoubleSpinBox::up-button {{
    subcontrol-position: top right;
    /* **不要写 height: 50%**：Qt 的 QSS 不支持百分比，会把它当成 50 像素 ——
       于是上下按钮各自盖满整个控件、互相重叠，箭头看起来"位置反了"（实测：
       Up 矩形 y=0 h=50 / Down y=-16 h=50）。留空让 Qt 自己上下对半分。 */
}}
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-position: bottom right;
}}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
    image: url("{_ICON_CHEV_UP}");
    width: 9px;
    height: 9px;
}}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
    image: url("{_ICON_CHEV_DOWN}");
    width: 9px;
    height: 9px;
}}
QSpinBox::up-arrow:disabled, QDoubleSpinBox::up-arrow:disabled, QSpinBox::up-arrow:off,
QDoubleSpinBox::up-arrow:off {{
    image: url("{_ICON_CHEV_UP_MUTED}");
}}
QSpinBox::down-arrow:disabled, QDoubleSpinBox::down-arrow:disabled, QSpinBox::down-arrow:off,
QDoubleSpinBox::down-arrow:off {{
    image: url("{_ICON_CHEV_DOWN_MUTED}");
}}

/* ===================== 表格 ===================== */
QTableWidget, QTableView {{
    background: {t.SURFACE};
    alternate-background-color: {t.SURFACE};
    border: none;
    gridline-color: transparent;
    selection-background-color: {t.ACCENT_SOFT};
    selection-color: {t.TEXT};
    font-size: {t.FS_BASE}px;
}}
QTableWidget::item, QTableView::item {{
    padding: 0 {t.S2}px;
    border: none;
    border-bottom: 1px solid {t.BORDER};
}}
QTableWidget::item:hover {{ background: {t.SURFACE_ALT}; }}
QTableWidget::item:selected {{ background: {t.ACCENT_SOFT}; color: {t.TEXT}; }}
QHeaderView {{ background: {t.SURFACE}; border: none; }}
QHeaderView::section {{
    background: {t.SURFACE};
    color: {t.TEXT_MUTED};
    padding: {t.S2}px {t.S2}px;
    border: none;
    border-bottom: 1px solid {t.BORDER};
    font-size: {t.FS_SM}px;
    font-weight: 600;
}}
QHeaderView::section:hover {{ color: {t.TEXT}; background: {t.SURFACE_ALT}; }}
QTableCornerButton::section {{ background: {t.SURFACE}; border: none; }}

/* ===================== 滚动条（细、低调）===================== */
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{
    background: #cfd4da; border-radius: 5px; min-height: 28px;
}}
QScrollBar::handle:vertical:hover {{ background: #b4bac2; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0; }}
QScrollBar::handle:horizontal {{
    background: #cfd4da; border-radius: 5px; min-width: 28px;
}}
QScrollBar::handle:horizontal:hover {{ background: #b4bac2; }}
QScrollBar::add-line, QScrollBar::sub-line,
QScrollBar::add-page, QScrollBar::sub-page {{
    background: none; border: none; height: 0; width: 0;
}}

/* ===================== 菜单栏 ===================== */
QMenuBar {{
    background: {t.SURFACE};
    border-bottom: 1px solid {t.BORDER};
    padding: 2px {t.S2}px;
}}
QMenuBar::item {{
    padding: 5px 10px;
    background: transparent;
    border-radius: {t.R_SM}px;
    color: {t.TEXT_SUB};
}}
QMenuBar::item:selected {{ background: {t.SURFACE_SUNKEN}; color: {t.TEXT}; }}
QMenuBar::item:pressed {{ background: {t.ACCENT_SOFT}; color: {t.ACCENT}; }}
QMenu {{
    background: {t.SURFACE};
    border: 1px solid {t.BORDER};
    border-radius: {t.R_MD}px;
    padding: 5px;
}}
QMenu::item {{
    padding: 6px 26px 6px 12px;
    border-radius: {t.R_SM}px;
    color: {t.TEXT};
}}
QMenu::item:selected {{ background: {t.ACCENT_SOFT}; color: {t.ACCENT}; }}
QMenu::item:disabled {{ color: {t.TEXT_DISABLED}; }}
QMenu::separator {{ height: 1px; background: {t.BORDER}; margin: 4px 8px; }}

/* ===================== 状态栏 ===================== */
QStatusBar {{
    background: {t.SURFACE};
    border-top: 1px solid {t.BORDER};
    color: {t.TEXT_MUTED};
    font-size: {t.FS_SM}px;
}}
QStatusBar::item {{ border: none; }}
QStatusBar QPushButton {{
    min-height: 22px;
    padding: 0 {t.S2}px;
    font-size: {t.FS_SM}px;
}}

/* ===================== 进度条 ===================== */
/* 细进度线：8px 高、全圆角；文字不画在条里（见 ui/mixins/progress.py 的 lbl_pct） */
QProgressBar {{
    border: none;
    border-radius: 4px;
    background: {t.SURFACE_SUNKEN};
    height: 8px;
    min-height: 8px;
    max-height: 8px;
}}
QProgressBar::chunk {{
    border-radius: 4px;
    background: {t.ACCENT};
}}
/* 运行中才出现的「取消任务」：幽灵按钮的盒模型（padding 0 / 1px 透明同级边框），
   但用危险色点一下语义（它是中断动作，不该长得跟"清空日志"一样无所谓）。
   **纵向 padding 必须是 0**：写成 3px 会让它比旁边那几个按钮高 6px →
   任务一开始/结束，日志列头高度就跳一下、日志区跟着抖（实测 196→190px）。 */
QPushButton#runCancel {{
    color: {t.DANGER};
    border: 1px solid {t.DANGER_SOFT};
    background: transparent;
    border-radius: {t.R_SM}px;
    padding: 0 {t.S2}px;
    font-size: {t.FS_SM}px;
}}
QPushButton#runCancel:hover {{
    background: {t.DANGER_SOFT};
    border-color: {t.DANGER};
}}
QPushButton#runCancel:pressed {{
    background: {t.DANGER};
    color: #ffffff;
}}

/* 状态栏右下角齿轮：#唯一总入口，纯图标（用户要求把"设置"两字换成齿轮图标）。
   - `::menu-indicator` 去掉 InstantPopup 自带的小三角：它会让齿轮看着像
     "图标 + 一片杂物"，而且多占 2~3px；
   - 16px 图标 + 悬停底色，明确"这里能点"。 */
QToolButton#gearBtn {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: {t.R_SM}px;
    padding: 0;
}}
QToolButton#gearBtn:hover {{
    background: {t.SURFACE_SUNKEN};
    border-color: {t.BORDER};
}}
QToolButton#gearBtn:pressed {{ background: {t.BORDER}; }}
QToolButton#gearBtn::menu-indicator {{ image: none; width: 0; height: 0; }}

/* ===================== 标签页 ===================== */
QTabWidget::pane {{
    border: none;
    border-top: 1px solid {t.BORDER};
    background: {t.SURFACE};
}}
QTabBar::tab {{
    background: transparent;
    color: {t.TEXT_MUTED};
    padding: 8px 14px;
    border: none;
    border-bottom: 2px solid transparent;
    font-size: {t.FS_BASE}px;
}}
QTabBar::tab:hover {{ color: {t.TEXT}; }}
QTabBar::tab:selected {{
    color: {t.ACCENT};
    border-bottom-color: {t.ACCENT};
    font-weight: 600;
}}

/* ===================== 分栏手柄 ===================== */
QSplitter::handle {{ background: {t.BORDER}; }}
QSplitter::handle:horizontal {{ width: 1px; }}
QSplitter::handle:vertical {{ height: 1px; }}
QSplitter::handle:hover {{ background: {t.BORDER_STRONG}; }}

/* ===================== 滚动区域 ===================== */
QScrollArea {{
    border: none;
    background: transparent;
}}
QScrollArea > QWidget > QWidget {{
    background: transparent;
}}

/* ===================== 分组框 ===================== */
QGroupBox {{
    border: 1px solid {t.BORDER};
    border-radius: {t.R_MD}px;
    margin-top: 10px;
    padding: {t.S3}px {t.S2}px {t.S2}px {t.S2}px;
    background: {t.SURFACE};
    font-size: {t.FS_BASE}px;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
    color: {t.TEXT_SUB};
    font-weight: 600;
}}

/* ===================== 分隔条（列表 / 日志占比） ===================== */
/* 平时隐形（不干扰），悬停才浮出一条浅色提示 -> 既能拖又不占视觉重量 */
QSplitter#mainSplit::handle:vertical {{
    height: 6px;
    background: transparent;
}}
QSplitter#mainSplit::handle:vertical:hover {{
    background: {t.ACCENT_SOFT};
}}

/* ===================== 列表 ===================== */
QListWidget, QListView {{
    background: {t.SURFACE};
    border: 1px solid {t.BORDER};
    border-radius: {t.R_MD}px;
    padding: 4px;
    outline: none;
}}
QListWidget::item, QListView::item {{
    padding: 6px 8px;
    border-radius: {t.R_SM}px;
    color: {t.TEXT};
}}
QListWidget::item:hover, QListView::item:hover {{ background: {t.SURFACE_ALT}; }}
QListWidget::item:selected, QListView::item:selected {{
    background: {t.ACCENT_SOFT};
    color: {t.ACCENT};
}}

/* ===================== 新手引导 ===================== */
QFrame#guide {{
    background: {t.ACCENT_SOFT};
    border: 1px solid #d5e0fa;
    border-radius: {t.R_LG}px;
}}

/* ===================== 非模态横幅 ===================== */
QFrame#banner {{
    border-radius: {t.R_MD}px;
    border: 1px solid {t.BORDER};
    background: {t.SURFACE};
}}
QFrame#banner[level="info"]    {{ background: {t.INFO_SOFT};   border-color: #cfddfa; }}
QFrame#banner[level="success"] {{ background: {t.OK_SOFT};     border-color: #c3e6d1; }}
QFrame#banner[level="warn"]    {{ background: {t.WARN_SOFT};   border-color: #f0e0bd; }}
QFrame#banner[level="error"]   {{ background: {t.DANGER_SOFT}; border-color: #f5cbcb; }}
QLabel#bannerIcon {{ font-size: {t.FS_MD}px; background: transparent; }}
QLabel#bannerText {{ color: {t.TEXT}; font-size: {t.FS_BASE}px; background: transparent; }}
QPushButton#bannerAction {{
    min-height: 24px;
    padding: 0 10px;
    border-radius: {t.R_SM}px;
    border: 1px solid {t.BORDER_STRONG};
    background: {t.SURFACE};
    font-size: {t.FS_SM}px;
}}
QPushButton#bannerAction:hover {{ background: {t.SURFACE_ALT}; }}
QPushButton#bannerClose {{
    border: none;
    background: transparent;
    color: {t.TEXT_MUTED};
    min-height: 20px;
    padding: 0 4px;
    font-size: {t.FS_MD}px;
}}
QPushButton#bannerClose:hover {{
    color: {t.TEXT};
    background: {t.SURFACE_SUNKEN};
    border-radius: {t.R_SM}px;
}}

/* ===================== 状态点 ===================== */
QLabel#dotOk     {{ color: {t.OK};         font-size: {t.FS_XS}px; }}
QLabel#dotWarn   {{ color: {t.WARN};       font-size: {t.FS_XS}px; }}
QLabel#dotDanger {{ color: {t.DANGER};     font-size: {t.FS_XS}px; }}
QLabel#dotMuted  {{ color: {t.TEXT_MUTED}; font-size: {t.FS_XS}px; }}

/* ===================== 空状态 ===================== */
QLabel#emptyTitle {{ font-size: {t.FS_MD}px; color: {t.TEXT_SUB}; }}
QLabel#emptyHint  {{ color: {t.TEXT_MUTED}; font-size: {t.FS_SM}px; }}
"""


QSS = _qss()


# ---------------------------------------------------------------------------
# 菜单淡入动画（轻量，不改布局）
# ---------------------------------------------------------------------------
def install_menu_animations(app):
    try:
        from PySide6.QtCore import QEasingCurve, QPropertyAnimation
        from PySide6.QtWidgets import QGraphicsOpacityEffect
    except Exception:
        return

    def _fade(menu):
        try:
            eff = QGraphicsOpacityEffect(menu)
            menu.setGraphicsEffect(eff)
            anim = QPropertyAnimation(eff, b"opacity", menu)
            anim.setDuration(110)
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
            anim.setEasingCurve(QEasingCurve.OutCubic)
            anim.finished.connect(lambda: menu.setGraphicsEffect(None))
            menu._fade_anim = anim      # 持有引用防回收
            anim.start()
        except Exception:
            pass
    app._menu_fade = _fade


# ---------------------------------------------------------------------------
# 浅色调色板（系统深色下也保持浅底深字）
# ---------------------------------------------------------------------------
def force_light_palette(app):
    from PySide6.QtGui import QPalette, QColor
    p = QPalette()
    p.setColor(QPalette.Window, QColor(T.BG))
    p.setColor(QPalette.WindowText, QColor(T.TEXT))
    p.setColor(QPalette.Base, QColor(T.SURFACE))
    p.setColor(QPalette.AlternateBase, QColor(T.SURFACE_ALT))
    p.setColor(QPalette.Text, QColor(T.TEXT))
    p.setColor(QPalette.Button, QColor(T.SURFACE))
    p.setColor(QPalette.ButtonText, QColor(T.TEXT))
    p.setColor(QPalette.Highlight, QColor(T.ACCENT_SOFT))
    p.setColor(QPalette.HighlightedText, QColor(T.TEXT))
    p.setColor(QPalette.ToolTipBase, QColor("#2b3038"))
    p.setColor(QPalette.ToolTipText, QColor("#f2f4f6"))
    p.setColor(QPalette.PlaceholderText, QColor(T.TEXT_MUTED))
    p.setColor(QPalette.Link, QColor(T.ACCENT))
    p.setColor(QPalette.Disabled, QPalette.Text, QColor(T.TEXT_DISABLED))
    p.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(T.TEXT_DISABLED))
    p.setColor(QPalette.Disabled, QPalette.WindowText, QColor(T.TEXT_DISABLED))
    app.setPalette(p)
    try:
        app.setStyle("Fusion")   # 统一各平台基线，QSS 效果才可预期
    except Exception:
        pass


def install_theme(app):
    """安装主题：浅色调色板 + 全局 QSS + 菜单动画。签名保持兼容。"""
    force_light_palette(app)
    try:
        app.setStyleSheet(QSS)
    except Exception:
        pass
    install_menu_animations(app)
    return app
