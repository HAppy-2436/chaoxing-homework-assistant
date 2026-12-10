"""主窗口（需求2/4/5/7/9）：任务列表、筛选、阶段状态机「下一步」、设置、日志。

说明：答案核对/回填报告/通知中心三个对话框已拆到独立文件并在此回导出，
避免 3000+ 行大文件；业务编排仍在 MainWindow。
"""
from __future__ import annotations
import os
import copy
import re
import threading
import time

from PySide6.QtCore import Qt, Signal, QObject, QUrl, QTimer, QSettings
from PySide6.QtGui import QAction, QColor, QBrush, QShortcut, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QTableWidget,
    QTableWidgetItem, QHeaderView, QComboBox, QPushButton, QLabel, QPlainTextEdit,
    QSplitter, QStatusBar, QFileDialog, QMessageBox, QAbstractItemView,
    QInputDialog, QCheckBox, QScrollArea, QLineEdit, QFrame, QMenu, QProgressBar,
    QDialog, QRadioButton,
)
from kernel.models import Task, TaskType, TaskStatus, STAGE_LABELS, STAGE_ORDER
from ui.deadline_display import (deadline_cells, is_submitted, is_urgent,
                                 status_line_text)
from kernel.paths import BASE_DIR
from ui.mixins import (ColumnsMixin, DeadlineMixin, ExperimentsMixin,
                       MaterialsMixin, ProgressMixin, RefreshMixin,
                       ReportOpsMixin, ScopesMixin, SolvingMixin)
from ui import menu_spec
from ui.settings import SettingsDialog
from ui.tray import make_icon
from ui.answer_review import AnswerReviewDialog
from ui.fill_report import FillReportDialog
from ui.notification_center import NotificationCenterDialog
from ui.widgets import SortItem as _SortItem, append_runtime_log, log_color, Banner


def _brief_ans(v) -> str:
    """答案摘要（日志里复述"正确答案 → 提交答案"用）。"""
    if isinstance(v, (list, tuple)):
        return "、".join(str(x) for x in v)[:24] or "(空)"
    return str(v if v is not None else "").strip()[:24] or "(空)"


# 「剩余时间」列的排序键：**(已交标志, 截止时间)** 二元组，一次排序即
# "未交在前、已交沉底，组内都按截止升序"。
#
# 为什么用元组而不是"加一个大偏移"：原实现是
#     (1 if submitted else 0) * 1e19 + deadline_ts
# 而 1e19 已超出 float64 的有效精度（1e19 附近相邻可表示数的间隔约 2048），
# 于是两个相差不到 ~34 分钟的截止时间会**加出同一个 double**，
# 排序键相等 → 顺序变成未定义（Qt 的排序不稳定）。
# 实测表现为"已交任务里谁在前时好时坏"（test_reliability 偶发失败）。
# 元组比较是精确的，且 SortItem.__lt__ 直接 `a < b` 就能用。
_NO_TS = 9e18                # 截止时间未知（组内排最后）

# 行高：双行（标题 + 进展信息）/ 单行（只有标题）
_ROW_H = 44
_ROW_H_SINGLE = 30


class Bus(QObject):
    log = Signal(str)
    status = Signal(str)
    tasks_ready = Signal(list)
    done = Signal(bool, str)
    review = Signal(object, object)   # (task, answers) 跨线程→GUI 线程
    fill_report = Signal(object, object)   # (task, report) 回填报告→GUI 线程
    finish = Signal(str, str, str, object)   # 完成→下一步询问（标题/正文/下一步按钮/回调）
    status_changed = Signal(object)   # 任务状态变化（自动确认/自动刷新）→GUI 线程
    login = Signal(object)            # 登录态三态(True/False/None=未检测)→GUI 线程
    browser_visible = Signal(bool)    # 浏览器可见性变化→GUI 线程（同步工具栏勾选框）
    refresh = Signal()                # 本地阶段/进度变化→GUI 线程刷新表格（P1-1）
    submit_summary = Signal(object, object)   # ⑤成功→提交摘要（P1-5/B5：不再重复弹回填报告）
    captcha_help = Signal(object, object)     # 需验证码/未确认→弹窗+切可见+继续（P1-5）
    fail_actions = Signal(object, object)     # 失败→重试/人工辅助/生成报告（P1-5/C4）
    alert = Signal(str, str, str)             # (msg, level, task_id) warn+ 告警（P1-6）


# 动作提示文案：说清"这个动作到底做什么"。置灰时会被替换成"为什么不能点"，
# 恢复可用后还原为这里的原文（见 _update_actions 的 seta）。
_ACTION_TIPS = {
    "cmd:_on_scan": "重新扫描所有作业/考试（F5）",
    "cmd:_reload_from_db": "只从本地缓存重读列表，不联网（Ctrl+R）",
    "cmd:_on_cancel": "丢弃排队任务，并让当前任务在下一个检查点停下（Ctrl+.）",
    "cmd:_on_view_task": "在自动化浏览器里打开这条作业的原始页面（Ctrl+O）",
    "cmd:_one_click": "按当前阶段一路做到底：作答 → 核对 → 回填",
}

# 合法作业形式值集合。写库前必须过这道闸：库里可能留着手工改库/旧版本
# 产生的脏值（如 "lab"），原样写进 task_type 列会让 `TaskType(...)` 抛错，
# 而 controller 读行时是 `except: continue` —— 整条作业会**静默消失**。
_TASK_TYPE_VALUES = frozenset(x.value for x in TaskType)


def task_extra(t) -> dict:
    """安全取 `t.extra`，**保证返回 dict**（界面侧唯一入口）。

    实现落在 `kernel.models.Task.safe_extra()`（那里是模型自己的知识，
    也避免 `ui.main_window` ↔ `ui.mixins` 的循环导入）。
    这里保留同名薄封装，是为了让界面代码读起来统一、且能接住
    任何"鸭子类型"的任务对象（测试桩、SimpleNamespace 等）。
    """
    fn = getattr(t, "safe_extra", None)
    if callable(fn):
        try:
            got = fn()
            if isinstance(got, dict):
                return got
        except Exception:
            pass
    ex = getattr(t, "extra", None)
    return ex if isinstance(ex, dict) else {}


def set_task_extra(t, updates: dict) -> dict:
    """在保证 dict 的前提下合并写回 `t.extra`（**不改原字典**，便于回滚）。"""
    fn = getattr(t, "merge_extra", None)
    if callable(fn):
        try:
            return fn(updates or {})
        except Exception:
            pass
    merged = dict(task_extra(t))
    merged.update(updates or {})
    try:
        t.extra = merged
    except Exception:
        pass
    return merged


def submenu_of(menu, keyword: str):
    """从右键菜单里按标题关键字取子菜单（**唯一安全的取法**）。

    为什么不能用 `QAction.menu()`：PySide 下它返回的包装器带 **Python 所有权**，
    这个临时对象一被回收，底层 C++ 的 QMenu 就被删掉了。实测同一个子菜单：

        menu._submenus[4]  → valid=True
        QAction.menu()     → 已 deleted（RuntimeError）

    所以 `build_task_context_menu` 把所有子菜单记在 `menu._submenus` 里（强引用），
    取子菜单一律走这里。
    """
    seen, stack, found = set(), list(getattr(menu, "_submenus", None) or []), []
    while stack:
        m = stack.pop(0)
        if id(m) in seen:
            continue
        seen.add(id(m))
        try:
            found.append(m)
            stack.extend(getattr(m, "_submenus", None) or [])
        except RuntimeError:
            continue                         # 已被销毁的跳过（不该发生，兜底）
    # 子菜单父项标题带扩展符（"手动步骤 · 下一步：… ▸"），比对前先剥掉它和空白，
    # 否则 keyword="手动步骤" 永远命中不了精确分支。
    def _bare(m):
        return m.title().replace("▸", "").strip()

    # **精确标题优先**：否则 keyword="实验" 会先命中「类型　当前：实验报告」
    for m in found:
        if _bare(m) == keyword:
            return m
    for m in found:
        if keyword in m.title():
            return m
    return None


class MainWindow(MaterialsMixin, ExperimentsMixin, SolvingMixin, ScopesMixin,
                 DeadlineMixin, ColumnsMixin, ProgressMixin, RefreshMixin,
                 ReportOpsMixin, QMainWindow):
    _main_call = Signal(object)   # 跨线程回主线程执行 GUI 操作（防卡死）

    def __init__(self, api):
        """`api` = 后端门面（backend.HomeworkAPI）。

        前端**只认这个门面**：不持有 Controller、不 import plugins.*、
        不碰 Controller 的子对象（cfg/llm/watcher/db/browser/…）。
        后端能力不够用时，正确做法是给 HomeworkAPI 加方法，而不是把门面捅穿。
        """
        super().__init__()
        self.api = api
        # GUI 线程身份证：后端 on_done 可能来自 worker 线程，必须排回这里才允许碰控件
        self._gui_thread = threading.current_thread()
        self._last_doc_path = None
        self._last_doc_task_id = None   # P1-4：文档按 task_id 绑定
        self._alerts = {}               # P1-6：task_id → warn/critical（表格行标红）
        self._notifications = []        # P2-5：通知中心（最近 50 条）
        self._unread = 0                # 未读通知数（状态栏角标）
        self._last_answers = None
        self._last_task = None
        # 审查框确认后要接着做的事（一键完成·"提交前停下"用它把作答→审查→回填接起来）
        self._after_review = None
        self.bus = Bus()
        self._tasks: list[Task] = []
        self._qs = QSettings("chaoxing-auto", "homework-auto")   # P3：几何/排序记忆
        self._build()
        self._wire()
        self._reload_table()
        self._restore_settings()   # P3：窗口几何/排序 + 日志展开状态持久化
        # 后端 on_done 一律排回 GUI 线程（worker 线程里碰 Qt 控件会闪退；
        # 见 `_dispatch_to_gui` 与 backend/api.py::set_callback_dispatcher）
        try:
            self.api.set_callback_dispatcher(self._dispatch_to_gui)
        except Exception as e:
            self._append_log("注入回调投递器失败（跨线程回调可能不安全）: " + str(e)[:80])

        # 日志：默认展开；存过就沿用用户上次的选择
        self._show_log(bool(getattr(self, "_log_open_pref", True)))

    # ---------- UI ----------

    def _busy(self) -> bool:
        try:
            return bool(self.api.is_busy())
        except Exception:
            return False

    def _browser_visible_now(self) -> bool:
        """浏览器当前是否可见——统一走后端门面的单一真相入口。

        前端不再自己算 `not headless`（三处默认值不一致曾导致"勾了隐藏还弹窗"）。
        """
        fn = getattr(self.api, "browser_visible", None)
        if callable(fn):
            try:
                return bool(fn())
            except Exception:
                pass
        try:
            return not bool(self.api.get_setting("browser", "headless", default=True))
        except Exception:
            return False

    def _safe_call(self, name, *args, **kwargs):
        """按方法名调用，异常只记日志不穿透事件循环（菜单点击用）。

        支持透传参数（如 `_run_experiment_ui(eid, name)`），
        没传参数时行为与原来完全一致。
        """
        fn = getattr(self, str(name), None)
        if fn is None:
            self._append_log("菜单动作不存在: " + str(name))
            return
        try:
            fn(*args, **kwargs)
        except Exception as e:
            import traceback
            self._append_log("菜单动作出错（%s）: %s" % (name, e))
            try:
                self._append_log(traceback.format_exc())
            except Exception:
                pass

    def _reload_from_db(self):
        """从本地缓存重新读取任务列表（不联网，区别于『扫描作业』）。"""
        try:
            tasks = self.api.load_cached_tasks()
            self._set_tasks(list(tasks or []))
            self._show_status("已刷新列表（本地缓存）", 3000)
        except Exception as e:
            self._append_log("刷新列表失败: " + str(e))

    def _clear_all_alerts(self):
        if not getattr(self, "_alerts", None):
            self._show_status("当前没有告警标红", 3000)
            return
        self._clear_alert("")

    def _build(self):
        self.setWindowTitle("超星学习通 · 作业自动化")
        self.setWindowIcon(make_icon())
        self.resize(1080, 720)

        # v5.2：**不再有菜单栏**（用户要求"顶上的菜单栏啥也不需要了"）。
        # 但动作清单本身必须保留——它是 enable 状态与快捷键的唯一来源。
        # 做法：把原来挂在 menuBar() 上的那些 QMenu 挂到一个**不显示的根菜单**上，
        # 再由右下角/右上角的齿轮按钮把它弹出来。
        # 于是：功能一个不少、快捷键照旧、`_menu_actions` 契约不变，界面上却看不到菜单栏。
        mb = QMenu(self)
        self._root_menu = mb

        # ------------------------------------------------------------------
        # 菜单 = 唯一的动作清单（逻辑分组：对象 → 动作 → 工具 → 帮助）
        #
        # 改版要点：
        #  1. 删掉"幽灵按钮"中间层——菜单项直接持有 enable 判定函数，
        #     不再反查从未上屏的 QPushButton（原设计让菜单状态来源于不可见控件）。
        #  2. 统一命名：同一动作在菜单/按钮/右键菜单里用同一个词。
        #  3. 补齐快捷键与"为什么不能点"的 tooltip。
        # ------------------------------------------------------------------
        self._menu_refs = []       # 持有 QMenu 引用（防 Shiboken 回收）
        self._menu_actions = {}    # key → QAction（供 _update_actions 直接启停）

        # 判定函数：返回 (enabled, 置灰原因)。选中任务后才可用的动作走 _need_task。
        def _need_task():
            if self._current_task() is None:
                return False, "先在上方列表选择一个任务"
            return True, ""

        def _need_task_idle():
            ok, why = _need_task()
            if not ok:
                return False, why
            if self._busy():
                return False, "有任务正在运行，请稍候"
            return True, ""

        def _need_answers():
            ok, why = _need_task_idle()
            if not ok:
                return False, why
            t = self._current_task()
            if not getattr(t, "stage", ""):
                return False, "先运行「自动作答」生成答案"
            return True, ""

        def _always():
            return True, ""

        def _need_busy():
            if not self._busy():
                return False, "当前没有正在运行的任务"
            return True, ""

        # 分组结构：(菜单名, ((项文案, key, 快捷键, 判定函数), ...))
        # key 用 "cmd:方法名" 或 "act:属性名"；"SEP" 表示分隔线。
        # ---- 扁平菜单：尽量不套子菜单（用户：尽量减少子菜单数量，能合并就合并）----
        # 分界线：**作用在一条作业上**的动作全在右键菜单里，齿轮里一个都不重复。
        # 扫描本身就会自动登录（_scan_work → _ensure_logged_in），所以不再单列「登录」，
        # 只在散装动作里保留 Ctrl+L 备用。
        # ------------------------------------------------------------------
        # 「散装动作」：留在动作表里，但**不进任何菜单**
        #
        # 为什么不进菜单：分步动作是按作业形式给的（选择/填空类走作答四步，
        # 报告类走生成报告→上传），全在右键菜单里，还带"步骤配置"；
        # 放进全局菜单只会得到一整列点不动的灰项。
        #
        # 但动作本身必须存在：
        #   · 快捷键 Ctrl+1..4 / Ctrl+G / Ctrl+U / Ctrl+L 绑在 QAction 上；
        #   · _update_actions() 靠 `_menu_actions[key]` 刷新启用状态；
        #   · 右键菜单与测试用 win.action("_on_solve") 取它。
        # 挂在窗口上（self.addAction）而不是挂在菜单里 → 快捷键照旧生效。
        # ------------------------------------------------------------------
        _loose = (
            # 齿轮顶部那个「⚙ 设置…」就是它（见 ui/shell.py）
            ("设置…", "cmd:_on_settings", "Ctrl+,", _always),
            # 唯一可见入口是 插件 ▸ 的第一项（见 _extend_plugin_menus）
            ("插件管理…", "cmd:_on_plugin_manager", "", _always),
            # 扫描本身会自动登录，菜单里不单列；Ctrl+L 仍可手动重登（过验证码/换号）
            ("登录超星（手动）", "cmd:_on_login", "Ctrl+L", _always),
            # 通知中心的**唯一入口**在齿轮菜单里（状态栏那个按钮已撤——用户："没必要占位置"）；
            # 未读数以角标形式带在这一项的文字上（见 `_refresh_notify_badge`）
            ("通知中心…", "cmd:_show_notifications", "", _always),
            # 测试通知是调试动作 → 移到「设置 → 提醒与监视」；动作留着供设置页调用
            ("测试通知", "cmd:_on_test_notify", "", _always),
            # 作答四步 + 报告两步
            ("自动作答", "cmd:_on_solve", "Ctrl+1", _need_task_idle),
            ("核对答案…", "cmd:_on_check", "Ctrl+2", _need_answers),
            ("回填网页", "cmd:_on_fill", "Ctrl+3", _need_answers),
            ("确认提交…", "cmd:_on_go", "Ctrl+4", _need_answers),
            ("生成报告…", "cmd:_on_report", "Ctrl+G", _need_task_idle),
            ("上传文档…", "cmd:_on_submit", "Ctrl+U", _need_task_idle),
            # 「当前任务」那一组也撤出菜单了（右键菜单已按类型覆盖），
            # 但动作必须留在表里：Ctrl+O 绑在 _on_view_task 上，
            # _update_actions() 也要用这些键刷新启用状态。
            ("查看作业内容…（双击同效）", "cmd:_m_detail", "", _need_task),
            ("在浏览器打开原网页", "cmd:_on_view_task", "Ctrl+O", _need_task),
            ("修改类型…", "cmd:_m_edit_type", "", _need_task_idle),
            ("自动识别类型（打开页面）…", "cmd:_m_inspect_type", "", _need_task_idle),
            ("一键完成…", "cmd:_m_one_click", "", _need_task_idle),
            ("解析在线附件", "cmd:_on_materials", "", _need_task_idle),
            # 材料 / 实验：同样只走右键菜单，但动作要留在表里
            ("关联本地材料…", "cmd:_m_attach", "", _need_task_idle),
            ("从课程资料关联…", "cmd:_m_course_files", "", _need_task_idle),
            ("管理关联材料…", "cmd:_m_manage_materials", "", _need_task),
            ("自定义提示词…", "cmd:_m_user_prompt", "", _need_task),
            ("结果页截图…", "cmd:_m_shot", "", _need_task_idle),
            ("材料库（自动绑定）…", "cmd:_m_material_lib", "", _need_task),
            ("本机实验（Wireshark 真抓包 + 截图）…", "cmd:_m_local_exp", "", _need_task_idle),
            ("服务器实验（tcpdump）…", "cmd:_m_server_exp", "", _need_task_idle),
            ("实验步骤指导（向导）…", "cmd:_m_guide_exp", "", _need_task_idle),
        )
        for _label, _key, _sc, _enabler in _loose:
            _a = QAction(_label, self)
            if _sc:
                _a.setShortcut(_sc)
            _a.setToolTip(_ACTION_TIPS.get(_key, ""))
            _meth = _key.split(":", 1)[1]
            _a.triggered.connect(
                lambda _checked=False, _mth=_meth: self._safe_call(_mth))
            self.addAction(_a)              # 挂在窗口上 → 快捷键照旧
            self._menu_actions[_key] = _a
            _a.setProperty("_enabler", _enabler)

        _flat = (
            ("首次使用引导…", "cmd:_on_first_run_guide", "", _always),
            ("扫描作业（自动登录 + 识别形式）", "cmd:_on_scan", "F5", _always),
            ("刷新列表（本地缓存，不联网）", "cmd:_reload_from_db", "Ctrl+R", _always),
            ("重新识别全部作业形式…", "cmd:_m_classify_all", "", _always),
            ("SEP", "", "", None),
            ("取消当前任务", "cmd:_on_cancel", "Ctrl+.", _need_busy),
            # 「人工辅助…」要选中一条作业才有意义 → 家在右键菜单（下面若丢失功能会露馅）
            ("存储管理…", "cmd:_on_storage", "", _always),
            # 通知中心：家是状态栏那个常显按钮（带未读角标），齿轮不重复
            # 测试通知：家是「设置 → 提醒与监视」的按钮，调试动作不占主菜单
            ("清除全部告警标红", "cmd:_clear_all_alerts", "", _always),
        )
        for _label, _key, _sc, _enabler in _flat:
            if _key == "SEP" or not _key:
                mb.addSeparator()
                continue
            _a = QAction(_label, self)
            if _sc:
                _a.setShortcut(_sc)
            _a.setToolTip(_ACTION_TIPS.get(_key, ""))
            _meth = _key.split(":", 1)[1]
            _a.triggered.connect(
                lambda _checked=False, _mth=_meth: self._safe_call(_mth))
            mb.addAction(_a)
            self._menu_actions[_key] = _a
            _a.setProperty("_enabler", _enabler)

        # 扁平化后不能再用"每个子菜单 aboutToShow 同步"的写法（根菜单从不显示）。
        # 把判定函数挂到实例上，供 shell 在**齿轮菜单弹出时**统一同步，
        # 也给实验清单项复用（它们由 mixin 动态重建，拿不到这里的局部函数）。
        self._en_always = _always
        self._en_need_task = _need_task
        self._en_need_task_idle = _need_task_idle
        self._en_need_busy = _need_busy
        # 2026-12-06：报告类不再由本程序生成报告/做实验 → 齿轮里移除
        # 「报告模板…」与「全部实验（按手册）…」两个入口（执行器代码保留，但不再暴露）。

        # 「显示浏览器窗口」开关：**必须有一个看得见的地方能改它**。
        # 背景：v5 把 chk_show_browser 收进了不可见区，结果这个偏好没了入口，
        # 用户"明明选的隐藏"却一直弹浏览器（配置里仍是可见）。
        # 做成齿轮菜单里的一个可勾选项——只占一行，但偏好可改、状态可见。
        # 帮助项**不再套子菜单**（用户：尽量减少子菜单数量）：直接平铺在齿轮末尾。
        # 齿轮现在只剩两个子菜单——「全部实验（按手册）」是天然的长列表，
        # 「插件」是插件扩展点约定的归集处。
        mb.addSeparator()
        act_flow = QAction("使用流程…", self)
        act_flow.setShortcut("F1")
        act_flow.triggered.connect(self._on_manual)
        act_calib = QAction("答案校准报告（置信度准不准）…", self)
        act_calib.setToolTip("用「AI 答案 vs 你核对后的最终答案」算真实错误率，"
                             "按置信度分桶，看自报置信度到底可不可信")
        act_calib.triggered.connect(self._on_calibration)
        act_logs = QAction("打开日志目录", self)
        act_logs.triggered.connect(self._open_log_dir)
        act_logs_clear = QAction("清空运行日志显示", self)
        act_logs_clear.setToolTip("只清空窗口里显示的日志（不影响 data/logs 下的磁盘日志）")
        act_logs_clear.triggered.connect(self._clear_log_view)
        act_logs_toggle = QAction("收起 / 展开运行日志", self)
        act_logs_toggle.setToolTip("也可直接拖动列表与日志之间的分隔条（比例会被记住）")
        act_logs_toggle.triggered.connect(self._toggle_log)
        act_diag = QAction("导出诊断包…", self)   # P2-8
        act_diag.triggered.connect(self._export_diagnostics)
        act_about = QAction("关于", self)
        act_about.triggered.connect(self._about)
        # 刻意不放 act_diag：diagnostics 插件已经把它贡献成「插件 ▸ 导出诊断包」，
        # 这里再放一次就是同一个功能两个入口（审计发现的字面重复）。
        mb.addActions([act_flow, act_calib, act_logs, act_logs_clear, act_logs_toggle,
                       act_about])
        # 日志相关三个动作留引用：它们取代了日志列头那几个常驻按钮（见 ui/shell.py），
        # 测试与后续代码要能直接拿到（不再靠遍历菜单找文字）。
        self.act_logs = act_logs
        self.act_logs_clear = act_logs_clear
        self.act_logs_toggle = act_logs_toggle
        self.act_login_mb = self._menu_actions.get("cmd:_on_login")
        self.act_scan_mb = self._menu_actions.get("cmd:_on_scan")

        self._extend_plugin_menus()   # P3：插件注册的 commands 进「插件」菜单（additive）

        # 常显开关：**全部收进菜单/设置**。v5 曾在窗口里挂三个不可见勾选框
        # （显示浏览器 / 启动自动扫描 / 提交前审查）当"状态容器"，
        # 界面里根本点不到，等于把偏好藏起来了。现在：
        #   · 「显示浏览器窗口」= 齿轮菜单里的可勾选项（_install_browser_menu）；
        #   · 「启动自动扫描」「提交前审查」= 设置对话框里的开关；
        #   · 程序内部统一从配置读（单一真相），不再有影子控件。

        # ---------- 布局：交给 ui/shell.py（列表为核心 + 折叠日志 + 状态栏）----------
        # UI 结构与业务逻辑分离：重排布局不再牵动业务代码。
        from ui.shell import build_shell
        build_shell(self)
        self._refresh_conn_label()
        self._refresh_notify_badge()

    # ------------------------------------------------------------------
    # 日志区（v5 的可折叠运行日志）
    # ------------------------------------------------------------------
    def _clear_log_view(self):
        try:
            self.log.clear()
        except Exception:
            pass

    def _reload_log_view(self):
        """日志页兜底：组件为空时从磁盘日志补最近若干行。"""
        try:
            if self.log.toPlainText().strip():
                return
        except Exception:
            return
        try:
            from kernel.paths import LOGS_DIR
            import glob as _glob
            files = sorted(_glob.glob(str(LOGS_DIR / "*.log")))
            if not files:
                return
            with open(files[-1], "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()[-300:]
            for ln in lines:
                self.log.appendPlainText(ln.rstrip("\n"))
        except Exception:
            pass

    def _toggle_log(self):
        """展开 / 收起日志（默认展开；选择会被记住，下次启动沿用）。

        入口在**齿轮菜单**（原来日志列头那个「隐藏运行日志」按钮已撤——用户："没必要占位置"）。
        另有更直接的方式：拖动列表与日志之间的分隔条（比例同样会被记住）。
        """
        try:
            show = not bool(getattr(self, "_log_open", True))
            self._show_log(show)
        except Exception:
            pass

    def _show_log(self, show: bool):
        """显示/隐藏日志正文：同时调整高度，收起时不占版面。

        同时维护**逻辑状态** `self._log_open`：`QWidget.isVisible()` 在窗口尚未
        show() 时恒为 False，只用它做 toggle 判断会在某些时序下失效。

        注意：日志列头（运行状态那一行）**不随收起隐藏**——它是"运行中看一眼在干什么"
        的地方，也是用户在日志收起时唯一能确认"程序还在动"的位置。
        """
        was_open = bool(getattr(self, "_log_open", True))
        self._log_open = bool(show)
        try:
            self.log.setVisible(bool(show))
            # 高度交给分隔条：**收起时把下半区压到只剩头部**，空间还给列表；
            # 展开时恢复用户上次拖出来的比例。
            # （不这么做的话，收起后下半区仍占着原高度，列表并不会变高 —— 实测过。）
            try:
                sp = self.main_split
                if show:
                    sizes = list(getattr(self, "_split_sizes", None) or [])
                    total = sum(sp.sizes()) or 1
                    # 兜底：记下来的比例若小得不可用（例如早期版本把"压扁值"存了进去），
                    # 直接回到默认比例，别让日志只剩几像素
                    # 下限只需区分"用户拖小"与"被压扁"：压扁值 = log_box 的最小高度，
                    # 所以取它 +8 即可（写 +40 会把用户合法拖到的 12% 也判成坏值）
                    floor = int(getattr(self, "log_box", None).minimumHeight()
                                if getattr(self, "log_box", None) else 56) + 8
                    if len(sizes) == 2 and sizes[1] >= floor and sum(sizes) > 0:
                        sp.setSizes(sizes)
                    else:
                        sp.setSizes([int(total * 0.76), int(total * 0.24)])
                elif was_open:
                    # **只有"从展开到收起"才记比例**：已经收起时再调一次，
                    # sizes() 是被压扁的值，记下来会让下次展开只剩几像素（实测踩过）
                    cur = list(sp.sizes())
                    if len(cur) == 2 and sum(cur) > 0:
                        self._split_sizes = cur
                    cur = list(sp.sizes())
                    if len(cur) == 2 and sum(cur) > 0:
                        head = max(0, int(getattr(self, "log_box", None).minimumHeight()
                                          if getattr(self, "log_box", None) else 0))
                        sp.setSizes([max(1, sum(cur) - head), head])
            except Exception:
                pass
            if show:
                self._reload_log_view()
        except Exception:
            pass

    def _is_running(self, t) -> bool:
        """该任务是否正在跑（交给控制器判断；无此接口则视为否）。"""
        return self.api.is_task_running(getattr(t, "task_id", ""))

    def top_menu(self):
        """承载**全部动作**的根菜单（v5.2 起界面不再有可见菜单栏）。

        为什么还要这个东西：动作清单（含快捷键与 enable 判定）必须有个家，
        而且必须能被测试与业务代码枚举。v5.2 之前这个家是 `menuBar()`，
        现在是 `_root_menu`，再由右下角齿轮把它弹出来。
        想枚举"程序支持哪些动作"就调这个，不要再依赖 `menuBar()`。
        """
        return getattr(self, "_root_menu", None) or self.menuBar()

    def _sync_action_states(self, menu=None):
        """按各动作的 `_enabler` 刷新启用状态（**菜单弹出前调用**）。

        扁平化之前是给每个子菜单接 `aboutToShow`；现在根菜单从不显示，
        必须在齿轮菜单真正弹出时同步，否则"取消当前任务/人工辅助"等会一直保持
        构建时的状态（该灰的不灰、该亮的不亮）。
        """
        menu = menu if menu is not None else getattr(self, "_root_menu", None)
        if menu is None:
            return
        for a in menu.actions():
            try:
                if a.isSeparator():
                    continue
                en = a.property("_enabler")
                if en is None:
                    continue
                try:
                    ok, why = en()
                except Exception:
                    ok, why = True, ""
                a.setEnabled(bool(ok))
                if not ok and why:
                    a.setToolTip(str(why))
            except RuntimeError:
                continue

    def top_menu_named(self, name: str):
        """按标题取顶层/持有的菜单（**不要用 `QAction.menu()`**）。

        `QAction.menu()` 在 PySide 下返回的包装器带 Python 所有权，临时对象一被回收
        底层 QMenu 就被删了（实测：赋值给变量后访问 `.actions()` 直接抛
        "Internal C++ object already deleted"）。`_menu_refs` 是主窗口自己持有的
        强引用列表，从那里按 `title()` 找才稳。
        """
        want = str(name or "").replace("&", "").strip()
        for m in list(getattr(self, "_menu_refs", None) or []):
            try:
                if m.title().replace("&", "").strip() == want:
                    return m
            except RuntimeError:
                continue
        return None

    def _extend_plugin_menus(self):
        """把插件的贡献收进一个「插件」菜单：**插件管理…** + 各插件注册的命令。

        additive——不动任何既有菜单/顺序，故 test_menu_actions / test_action_state 等
        固定顺序的断言不受影响。

        两条与旧版不同的地方：
        1. **即使没有任何插件命令也建这个菜单** —— 否则「插件管理…」没地方放
           （原来 `if not cmds: return`，于是插件菜单只在有命令时才出现）；
        2. 标题不再自带 `▸`（`QMenu("插件 ▸")` 会让 Qt 再画一个箭头 → 显示成「插件 ▸ ▸」）。

        点击用小写方法名约定走 _fire_command，失败不穿透事件循环。
        """
        try:
            cmds = list(self.api.plugin_commands())
        except Exception:
            cmds = []
        cmds.sort(key=lambda c: (c.group, c.order, c.label))
        self._plugin_commands = []          # 持有引用防 GC
        # 用 Python 显式创建 QMenu 再 addMenu：避免 QMenuBar.addMenu(str) 创建的内部
        # QMenu 在临时 QAction 包装回收时被 PySide 连带删除（_menu_refs 也持有引用）。
        menu = QMenu("插件", self)
        root = getattr(self, "_root_menu", None)
        if root is not None:
            root.addSeparator()          # 与上面平铺的帮助项分开
            root.addMenu(menu)
        # 分隔条拖动即存：此前只在退出时存一次，中途被强杀/崩了就丢。
        try:
            self.main_split.splitterMoved.connect(
                lambda *_a: self._save_split_now())
        except Exception:
            pass
        else:
            self.menuBar().addMenu(menu)
        self._plugin_menu = menu
        self._menu_refs.append(menu)

        # 插件管理永远是第一项（用户："应该可以调整每个部分的插件"）。
        # 复用注册表里那个动作 → 全程序只有这一处可见入口，不产生重复项。
        act_mgr = self.action("_on_plugin_manager")
        if act_mgr is None:
            act_mgr = QAction("插件管理…", self)
            act_mgr.triggered.connect(lambda _c=False: self._safe_call("_on_plugin_manager"))
        act_mgr.setToolTip("看谁在跑、谁挂了；逐个启用/停用与改配置")
        menu.addAction(act_mgr)
        self._plugin_commands.append((act_mgr, None))

        if cmds:
            menu.addSeparator()
        last_group = None
        for c in cmds:
            if c.group != last_group:
                if list(menu.actions()) and last_group is not None:
                    menu.addSeparator()
                last_group = c.group
            act = QAction(c.label, self)
            act.setToolTip(c.tooltip or "")
            act.triggered.connect(lambda _=False, h=c.handler, cid=c.id: self._fire_command(h, cid))
            menu.addAction(act)
            self._plugin_commands.append((act, c))

    def _on_plugin_manager(self):
        """插件管理对话框（一览 + 启停 + 配置）。"""
        try:
            from ui.plugin_dialog import PluginManagerDialog
            dlg = PluginManagerDialog(self.api, self)
            dlg.exec()
            self._refresh_conn_label()
            self._append_log("插件管理已关闭"
                             + ("（启停改动重启主程序后生效）" if dlg._dirty_plugins else ""))
        except Exception as e:
            self._append_log("打开插件管理失败: " + str(e))

    def _fire_command(self, handler, cid):
        """执行插件命令；ctx 传主窗口(self)，与托盘 handler(window, ctrl) 对齐。

        失败弹日志不穿透事件循环。
        """
        try:
            handler(self)
        except Exception as e:
            self._append_log("插件命令 %s 失败: %s" % (cid, str(e)[:80]))

    def _wire(self):
        """接"非菜单"控件。

        菜单动作（含快捷键与 enable 判定）在 `_build` 里由 QAction 自持，
        这里只接列表交互与总线，避免同一个动作被连两次而执行两遍。

        **列表交互是唯一接线处**：`ui/shell.py` 只搭布局、不再连信号
        （历史上两边都连过 `itemDoubleClicked` → 一次双击弹两个「作业内容」
        对话框，用户反馈"要关闭两次"；右键菜单同理弹两遍）。
        别再引入第二处 connect —— PySide 的 `Qt.UniqueConnection` 对 Python 槽
        不生效（会直接连不上），所以这条不变量由 `tests/test_single_wiring.py` 看守。
        """
        # ---- 列表交互（现代习惯：单击选中、双击打开、右键菜单）----
        self.table.itemSelectionChanged.connect(self._on_select)
        self.table.itemDoubleClicked.connect(self._on_row_double_clicked)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._table_menu)
        # 单击即显示详情（不必等选中信号丢失焦点）
        self.table.itemClicked.connect(lambda _it: self._on_select())
        # 回车 = 打开作业页面（键盘可达）
        QShortcut(QKeySequence("Return"), self.table, self._on_view_task)
        QShortcut(QKeySequence("Enter"), self.table, self._on_view_task)
        # 列宽：7 列都是 Interactive（都能拖）；窗口尺寸变化时按比例重排铺满、
        # 用户拖某一列改的是"比例"，拖完落盘（下次打开还是这个比例）。
        # 判断"用户真的拖了"要靠鼠标事件（`sectionResized` 在 Qt 自己的布局
        # 过程里也会发），见 `ui/mixins/columns.py` 的 `_HeaderDragWatch`。
        self._install_col_drag_watch()

        # 快捷键：与菜单一致（菜单里已有 F5/Ctrl+1..4，这里补全局行为）
        QShortcut(QKeySequence("Ctrl+Return"), self, self._on_next_step)
        QShortcut(QKeySequence("Ctrl+Enter"), self, self._on_next_step)
        self.bus.log.connect(self._do_log)
        self.bus.status.connect(self._on_status)
        self.bus.tasks_ready.connect(self._set_tasks)
        self.bus.done.connect(self._on_bus_done)
        self.bus.review.connect(self._review_answers)   # 审查弹窗只在 GUI 线程
        self.bus.finish.connect(self._finish)   # 向导式：完成→问下一步（GUI 线程）
        self._main_call.connect(self._on_main_call)   # 跨线程 GUI 操作统一回主线程
        # 运行状态**没有**独立窗口了（曾经有 _job_dlg/_job_timer 那套 QProgressDialog）：
        # 一切显示在主窗口日志列头那一行，由 500ms 的 `_act_timer` → `_update_run_label` 驱动。
        self.bus.fill_report.connect(self._show_fill_report)   # 回填报告弹窗只在 GUI 线程
        self.bus.login.connect(self.set_login_state)
        self.bus.browser_visible.connect(self._on_browser_visible_state)   # 浏览器可见性→GUI 线程
        self.bus.status_changed.connect(self._apply_status_changes)   # 状态监视→GUI 线程
        self.bus.refresh.connect(self._reload_table)   # 阶段/进度变化→刷新表格（P1-1）
        self.bus.submit_summary.connect(self._show_submit_summary)   # P1-5
        self.bus.captcha_help.connect(self._show_captcha_help)       # P1-5
        self.bus.fail_actions.connect(self._show_failure_actions)    # P1-5
        self.bus.alert.connect(self._on_alert)                       # P1-6
        # 按钮状态机定时器（P1-2）：运行态变化时按钮自动启/停
        self._act_timer = QTimer(self)
        self._act_timer.setInterval(500)
        self._act_timer.timeout.connect(self._update_actions)
        self._act_timer.start()
        # 倒计时刷新定时器：**列表里的"剩余时间"必须自己走字**。
        # 30s 一跳（相对文案精确到分钟，"0分钟"窗口最多也才 59s；30s 让跨过
        # 24h 线/到点变"已截止"最多迟到 30s，而成本只是改几个单元格文本）。
        # 只做"就地更新"，不重建表 → 不丢选中、不让行在你眼皮底下跳动。
        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(30 * 1000)
        self._countdown_timer.timeout.connect(self._refresh_countdowns)
        self._countdown_timer.start()
        # 状态监视回调：**订阅后端事件流**，转成 Qt 信号。
        # 原先是在这里给 Controller 的三个属性赋值（单播、且必须持有 Controller 本体）；
        # 现在前端只认门面的事件主题，谁在发、发几个订阅者都与前端无关。
        # 事件可能来自浏览器线程，走 Qt 信号自动排队回 GUI 线程。
        self.api.on_task_changed(
            lambda changes=None, **_kw: self.bus.status_changed.emit(changes or {}))
        self.api.on_watch(
            lambda msg="", level="info", task_id="", **_kw:
            # 监视器消息来自**后台线程**：经投递器回 GUI 线程再处理，
            # 免得以后有人在 `_on_watch_msg` 里加一句控件操作就变成"闪退"。
            self._dispatch_to_gui(self._on_watch_msg, msg, level, task_id))
        # 周期自动刷新：**整表推送**（后台线程）→ 刷新作业列表 + 提示新作业。
        # 没有这条接线时，自动扫描发现的新作业只进控制器/数据库，界面永远停在
        # 旧列表——用户看到的就是"从不自己刷新，老师新布置的作业没有，必须 F5"。
        self.api.on_tasks(
            lambda tasks=None, new_tasks=None, source="manual", **_kw:
            self._dispatch_to_gui(self._on_tasks_pushed,
                                  list(tasks or []), list(new_tasks or []),
                                  str(source)))
        self.api.on_browser_visible(
            lambda visible=False, **_kw: self.bus.browser_visible.emit(bool(visible)))
        # 后端日志/状态也走事件流：前端**订阅一次**就全量接管，
        # 不必再给每个动作单独传 log=/status_cb= 回调（那是旧接口的形状）。
        self.api.on_log(
            lambda msg="", level="info", task_id="", **_kw: self.bus.log.emit(str(msg)))
        self.api.on_status(
            lambda msg="", **_kw: self.bus.status.emit(str(msg)))
        try:
            self.api.start_status_watch()
        except Exception:
            pass

    # ---------- 数据展示 ----------
    def _set_tasks(self, tasks: list):
        # **拷贝一份**：`_adopt_authoritative()` 会**就地**改写 `self._tasks`
        # 的元素。直接持有调用方的 list（例如 `ctrl.tasks`）会把调用方的
        # 列表也悄悄改掉——传 `ctrl.tasks` 进来就等于改了控制器内部的表。
        self._tasks = list(tasks or [])
        self._heal_type_column(self._tasks)
        self._reload_table()

    def _authoritative(self, t):
        """把任意 Task 对象换成**控制器手里的权威对象**（按 task_id 找）。

        这是本次"右键指定类型后列表没变化"的根治点。链条：

          1. `Controller.load_cached_tasks()` 里 `self.tasks = out` —— 整张表
             被换成**一批全新 Task 对象**（扫描/识别/状态刷新都会走到）；
          2. 界面 `self._tasks` 还指向**旧对象**，`self._by_id` 也是旧的；
          3. `_task_at_row()/_current_task()` 会**故意**把行上对象换成权威对象
             （解决"勾了 A 行右键 B 行"的老事故），于是菜单 handler 拿到的是
             **权威对象**；
          4. 但 `_set_task_type()` 是**原地写** `t.task_type/t.extra`，
             而 `_reload_table()` 渲染的是 `self._tasks` 里的**旧对象** ——
             库写对了、单元格还是旧类型，用户看到的就是"改了没生效"，
             按 F5（`_reload_from_db`）后才对。

        所以：**凡是"按 id 改一条任务"的地方，都必须先换成权威对象，
        改完再把界面渲染源同步过来**，两边永远同一批对象。
        找不到权威对象时（控制器里没有这条，例如扫描被取消）退回原对象，
        保证离线/降级场景仍然可用。
        """
        if t is None:
            return None
        if self._is_authoritative(t):
            return t
        try:
            ref = self.api.task_by_id(str(getattr(t, "task_id", "") or ""))
        except Exception:
            ref = None
        if ref is not None:
            self._adopt_authoritative(ref)
            return ref
        return t

    def _is_authoritative(self, t) -> bool:
        """`t` 是否就是控制器当前持有的那个对象。"""
        try:
            return self.api.task_by_id(str(getattr(t, "task_id", "") or "")) is t
        except Exception:
            return False

    def _adopt_authoritative(self, ref):
        """把界面渲染源（`_tasks`/`_by_id`）里的同 id 条目换成权威对象。

        **就地把权威对象塞回渲染源**，而不是重读整张表：既不会丢界面上
        已有的顺序/额外字段，也不会触发额外的库读写。这样"改一条任务"
        之后 `_reload_table()` 渲染的就是刚被改的那个对象。
        """
        if ref is None:
            return
        tid = str(getattr(ref, "task_id", "") or "")
        if not tid:
            return
        try:
            tasks = getattr(self, "_tasks", None) or []
            for i, x in enumerate(tasks):
                if str(getattr(x, "task_id", "") or "") == tid:
                    # **不 break**：`_merge_tasks` 的 `all_tasks + keep`
                    # 理论上可能产生同 id 的重复项，只换第一个会让第二行
                    # 仍然渲染旧对象（那一行的「形式」列照样不动）。
                    tasks[i] = ref
            by_id = getattr(self, "_by_id", None)
            if isinstance(by_id, dict) and tid in by_id:
                by_id[tid] = ref
        except Exception:
            pass

    def _heal_type_column(self, tasks: list):
        """把「extra.manual_type 与 task_type 列分叉」的历史数据拉齐。

        旧版手动改形式时**只写 extra、不写列**，于是库里留下
        `manual_type=choice` 而列还是 `lab_report` 的行。显示那边
        （`_task_type`）认 manual_type 所以看着是对的，但任何按列走的地方
        （扫描回填、导出、外部脚本）都会拿到旧类型——就是用户看到的
        "改了但显示还是旧的"。这里一次性写回列，之后两处同源。
        """
        for i, t in enumerate(list(tasks or [])):
            try:
                mv = str(task_extra(t).get("manual_type") or "")
                if not mv:
                    continue
                # **必须校验合法性**：库里可能是手工改库/旧版本留下的脏值，
                # 原样灌进 task_type 列会让 `TaskType(...)` 抛错，而
                # controller 读行时 `except: continue` 会把**整条作业丢掉**。
                # 口径与 plugins/classifier 一致：非法值不采纳（退回按识别走）。
                if mv not in _TASK_TYPE_VALUES:
                    continue
                # 判据与写入对象**必须是同一个**。原先判据取界面对象的列、
                # 写入却落在 `api.task_by_id()` 的控制器对象上 —— 于是
                # 界面对象的 `task_type` 永不更新，heal 完反而**制造**分叉；
                # 且界面对象列若恰好已等 mv，就直接 `continue`，控制器对象
                # 的旧列永久无人拉齐。统一先取权威对象，再判、再写。
                ref = self._authoritative(t)
                if ref is None:
                    continue
                col = str(getattr(getattr(ref, "task_type", None), "value", "") or "")
                if col == mv:
                    continue
                self.api.set_task_extra(str(ref.task_id), ref.extra, task_type=mv)
                ref.task_type = TaskType(mv)
                # 渲染源就地换成权威对象（权威对象已被改对）
                self._adopt_authoritative(ref)
            except Exception:
                continue        # 自愈失败不影响使用（显示层本来就认 manual_type）

    # 状态列语义序：未交 < 逾期 < 进行中 < 已交 < 已评分（P1-1）
    _STATUS_RANK = {"not_started": 0, "overdue": 1, "in_progress": 2,
                    "submitted": 3, "graded": 4}
    _URGENT_BG = QBrush(QColor("#FFF1E0"))   # <24h 截止行底色
    _ALERT_BG = QBrush(QColor("#FFCDD2"))    # 告警行底色（P1-6）
    _PLAIN_FG = QBrush(QColor("#202124"))    # 普通行文字色（显式给定，见下）
    _DONE_FG = QBrush(QColor("#9AA0A6"))     # 已交行文字淡显（沉底后一眼区分）
    # 空刷子 = "恢复默认底色"。`_refresh_countdowns` 要让**跨过 24h 线**的行
    # 换底色，也得让"不再紧急"的行**换回默认**——`QBrush()` 是 null 刷子，
    # Qt 会用视图默认色（`background().color()` 读回 #000000，与旧测试口径一致）。
    _PLAIN_BG = QBrush()

    def _stage_text(self, t) -> str:
        """『8/10 · 已核对 · 草稿已存』式进度/阶段文案（P1-1）。"""
        try:
            ans, total = self.api.task_progress(t.task_id)
        except Exception:
            ans, total = 0, 0
        parts = []
        if total:
            parts.append("%d/%d" % (ans, total))
        parts.append(STAGE_LABELS.get(getattr(t, "stage", ""), "") or "未作答")
        # `or {}` 只挡得住 None/空——挡不住**非 dict 的 extra**
        # （历史/外部写入可能留下二次 json 编码的字符串）。
        # 这里在 `_set_task_type → _reload_table → _stage_text` 的**必经之路上**，
        # 一旦抛 AttributeError，整条"改类型"链路就断了、改动完全不落地。
        if task_extra(t).get("has_doc"):
            parts.append("生成文档")
        return " · ".join(parts)

    def _reload_table(self):
        # P1-4：刷新/排序后按 task_id 恢复选中（B4）
        keep_id = None
        try:
            r0 = self.table.currentRow()
            it0 = self.table.item(r0, 0) if r0 >= 0 else None
            keep_id = it0.data(Qt.UserRole) if it0 else None
        except Exception:
            keep_id = None
        self.table.setSortingEnabled(False)   # 填充时暂关，避免乱序
        rows = list(self._tasks)
        self._by_id = {t.task_id: t for t in self._tasks}
        self.table.setRowCount(len(rows))
        now = time.time()
        _state = {}                            # task_id → 此刻是否标急（见循环尾巴）
        for r, t in enumerate(rows):
            # 第 6/7 列（剩余时间 · 截止时间）的文案与提示只在这里算一次，
            # 之后由 `_refresh_countdowns()` 周期重算同一套文案（口径唯一）。
            cd, dl, _dl_tip = deadline_cells(t)
            stage_txt = self._stage_text(t)
            submitted = is_submitted(t)
            tt = self._task_type(t)
            # 双行卡片：主行信息 + 次行信息，用换行在一个单元格里叠两行
            # （行高 56px 由 shell 设定，正好容纳两行文字）
            col_course = t.course_name or ""
            col_title = self._card_title(t)
            # 形式未知时显示"—"而不是"未知"：表格里一列都是"未知"很吵，
            # 且"未知"读起来像出错；破折号更中性，也提示"还没识别出来"
            col_type = "—" if tt == TaskType.UNKNOWN else tt.label
            _type_tip = ("还没识别出形式。右键 → 类型 → 自动重新识别这条…，"
                         "或直接手动指定。" if tt == TaskType.UNKNOWN else "")
            col_status = t.status_label
            col_stage = stage_txt
            col_cd = cd
            col_dl = dl
            vals = [col_course, col_title, col_type, col_status, col_stage, col_cd, col_dl]
            # 已交的沉到底部、不再标"紧急"（交过就不用盯着截止了）
            urgent = is_urgent(t, now)
            for c, v in enumerate(vals):
                it = _SortItem(str(v))
                it.setData(Qt.UserRole, t.task_id)          # 每列存 task_id（排序后仍能定位）
                if c == 5:
                    # 剩余时间列：排序键 = (是否已交, 截止时间戳)。
                    # 于是"未交按截止升序在前、已交整体沉底"，一次排序就够，
                    # 且**不损失精度**（详见 _NO_TS 处的说明）。
                    it.setData(Qt.UserRole + 1,
                               (1 if submitted else 0, t.deadline_ts or _NO_TS))
                elif c == 6:
                    # 截止时间列：排序键 = (是否已交, 截止时间戳)，与第 5 列**同一套
                    # 语义**（未交按截止升序在前、已交沉底），只是这里显示的是**绝对
                    # 时间**而不是相对文案。按时间戳排、不按 "2026-10-14 23:59" 文本排
                    # （文本排序跨年/不补零时会错），未知截止用 _NO_TS 沉底。
                    it.setData(Qt.UserRole + 1,
                               (1 if submitted else 0, t.deadline_ts or _NO_TS))
                    it.setToolTip(_dl_tip)
                elif c == 3:
                    it.setData(Qt.UserRole + 1, self._STATUS_RANK.get(
                        str(getattr(t.status, "value", t.status)), 0))    # 状态按语义序
                elif c == 4:
                    it.setData(Qt.UserRole + 1, STAGE_ORDER.get(getattr(t, "stage", ""), 0))
                else:
                    it.setData(Qt.UserRole + 1, str(v))     # 其它列按文本排序
                if c == 2 and _type_tip:
                    it.setToolTip(_type_tip)          # 没识别出来 → 告诉他怎么弄
                if str(t.task_id) in getattr(self, "_alerts", {}):
                    it.setBackground(self._ALERT_BG)        # P1-6：告警行标红
                elif urgent:
                    it.setBackground(self._URGENT_BG)       # <24h 标急（P1-1）
                elif submitted:
                    it.setForeground(self._DONE_FG)         # 已交行淡显（P1-1）
                else:
                    # 普通行**显式**给深色文字：不显式给的话"恢复默认"要靠
                    # `QBrush()`（读回黑），而主题里真黑色是 #202124 —— 周期刷新
                    # 会让文字颜色在两种黑之间来回跳，看起来像闪。
                    it.setForeground(self._PLAIN_FG)
                self.table.setItem(r, c, it)
            # 记下"这行此刻急不急"：周期性刷新只认这个状态变化（跨过 24h 线）才
            # 重刷状态栏/动作态。用颜色反推不可靠——用户换主题后"默认底色"不是白。
            _state[str(t.task_id)] = bool(urgent)
            # 行高按内容给：有第二行（进展信息）→ 双行高；只有标题 → 单行高。
            # 这样"没什么进展可显示"的任务不会白占一行的高度，
            # 一屏能多看几条（列表是主视图，行数就是效率）。
            try:
                self.table.setRowHeight(
                    r, _ROW_H if "\n" in col_title else _ROW_H_SINGLE)
            except Exception:
                pass
        self._rows = rows
        self._urgent_state = _state     # 周期刷新比对基线（见 _refresh_countdowns）
        self.table.setSortingEnabled(True)
        self.table.sortItems(5, Qt.AscendingOrder)   # 默认：未交按截止升序，已交沉底
        if keep_id:   # P1-4：刷新后按 task_id 恢复选中
            for r in range(self.table.rowCount()):
                it = self.table.item(r, 0)
                if it and it.data(Qt.UserRole) == keep_id:
                    self.table.setCurrentCell(r, 0)
                    break
        self._update_actions()   # P1-2：选中行可能因排序/过滤变化
        self._refresh_stats()    # v5：更新底部状态栏统计
        if hasattr(self, "empty_hint"):
            self.empty_hint.setVisible(self.table.rowCount() == 0)   # P1-9：空状态
        if getattr(self, "tray", None):
            try:
                self.tray.update_summary(self._tasks)   # P2-5：动态 tooltip + 今日待办
            except Exception:
                pass
        if self.table.currentRow() >= 0:
            self._on_select()    # 刷新详情（阶段/下一步随数据变化）

    def _apply_status_changes(self, changes: dict):
        """任务状态变化（自动确认/自动刷新）→ 刷新表格 + 日志 + 托盘通知。"""
        try:
            msgs, done_msgs = [], []
            for tid, pair in (changes or {}).items():
                old, new = pair
                t = getattr(self, "_by_id", {}).get(str(tid))
                if t is None:
                    continue
                t.status = new
                msgs.append("《%s》%s → %s" % (str(t.title)[:16],
                                              getattr(old, "label", str(old)),
                                              getattr(new, "label", str(new))))
                if str(getattr(new, "value", new)) in ("submitted", "graded"):
                    done_msgs.append("《%s》%s" % (str(t.title)[:16],
                                                  getattr(new, "label", str(new))))
            self._reload_table()
            if msgs:
                self._append_log("状态自动更新：" + "；".join(msgs))
            if done_msgs:
                self._notify("任务状态已确认", "；".join(done_msgs))   # P2-5 统一通知
        except Exception as e:
            self._append_log("状态更新显示出错: " + str(e))


    def _task_at_row(self, r: int):
        """取**第 r 行**对应的任务对象（不看勾选状态）。

        右键菜单必须用它定位操作对象：`_current_task()` 优先返回**勾选行**，
        于是"勾了 A 行、右键 B 行"会把动作悄悄作用到 A 上（真实事故：
        用户右键 Lab1 改成选择题，类型却写到了另一条勾选的作业上，
        Lab1 的形式列自然"没变化"，看起来像刷新失效）。
        勾选只代表"批量操作选中了谁"，不代表"右键作用于谁"。
        """
        if r is None or r < 0 or r >= self.table.rowCount():
            return None
        it = self.table.item(r, 0)
        if it is None:
            return None
        t = getattr(self, "_by_id", {}).get(it.data(Qt.UserRole))
        if t is None:
            return None
        # 与 _current_task 同理：一律以控制器的权威任务对象为准
        return self.api.task_by_id(getattr(t, "task_id", it.data(Qt.UserRole))) or t

    def _current_task(self):
        # 勾选（复选框）也算选中：优先第一个勾选行，其次当前高亮行
        r = -1
        for i in range(self.table.rowCount()):
            it = self.table.item(i, 0)
            if it is not None and it.checkState() == Qt.Checked:
                r = i
                break
        if r < 0:
            r = self.table.currentRow()
        if r < 0:
            return None
        it = self.table.item(r, 0)
        if not it:
            return None
        t = getattr(self, "_by_id", {}).get(it.data(Qt.UserRole))
        if t is None:
            return None
        # 关键：一律以控制器的权威任务对象为准。GUI 表格快照对象可能过期
        # （扫描替换任务列表后 `_by_id` 还挂着旧对象）——关联材料/实验结果
        # 写的是控制器手里的对象，过期对象看不见 → 误报『还没有任何素材材料』。
        t = self.api.task_by_id(getattr(t, "task_id", it.data(Qt.UserRole))) or t
        return t

    # ---------- 动作清单（前端唯一可编程入口） ----------
    def action(self, name: str):
        """按名字取一个动作（QAction）。

        `name` 可写方法名 `"_on_scan"` 或完整键 `"cmd:_on_scan"`。
        这里是**界面上一切动作的权威对象**：菜单项、快捷键、右键菜单共用同一个
        QAction，测试与外部代码也用同一入口驱动，不再有"幽灵按钮"中间层。
        """
        if not name:
            return None
        key = name if ":" in str(name) else "cmd:" + str(name)
        return (getattr(self, "_menu_actions", None) or {}).get(key)

    def action_names(self) -> list:
        """全部动作键（诊断/自检用）。"""
        return sorted((getattr(self, "_menu_actions", None) or {}).keys())

    def run_action(self, name: str) -> bool:
        """触发一个动作（等价于点一下菜单项）。返回是否真的执行了。

        禁用状态下不执行（与 Qt 菜单一致）——这正是"运行中该置灰的都置灰"
        这条契约的可测形态。
        """
        a = self.action(name)
        if a is None or not a.isEnabled():
            return False
        a.trigger()
        return True

    def action_enabled(self, name: str) -> bool:
        a = self.action(name)
        return bool(a is not None and a.isEnabled())

    # ---------- 动作状态机（状态权威在菜单 QAction） ----------


    def _update_actions(self):
        """刷新动作可用性。**菜单 QAction 是唯一权威状态源**。

        原先这里还要把这套状态再同步到一批从未上屏的 `btn_*` 兼容按钮上，
        等于同一件事写两遍、还得处理"谁覆盖谁"。现在只有一处。
        """
        try:
            t = self._current_task()
        except Exception:
            t = None
        sel = t is not None
        stage = getattr(t, "stage", "") if sel else ""
        has_ans = sel and stage != ""
        has_doc = sel and bool(task_extra(t).get("doc_path")
                               or task_extra(t).get("has_doc"))
        is_report = sel and str(getattr(self._task_type(t) if sel else None,
                                        "value", "")) in ("lab_report", "upload")
        busy = self._busy()

        # —— 权威状态：直接写 QAction（菜单弹出时 also 用同一批判定函数兜底）——
        def seta(key, on, reason=""):
            a = getattr(self, "_menu_actions", {}).get(key)
            if a is None:
                return
            # 首次遇到时记住"正常态文案"，置灰后恢复原样——
            # 否则跑过一次任务后，README 里写的那个说明就永远被置灰原因顶掉了。
            if not hasattr(a, "_base_tip"):
                a._base_tip = a.toolTip() or ""
            a.setEnabled(bool(on))
            a.setToolTip(str(reason) if (not on and reason) else a._base_tip)

        no_sel = "先在上方列表选择一个任务"
        no_ans = "先运行「自动作答」生成答案"
        running = "有任务正在运行，请稍候"
        seta("cmd:_on_solve", sel and not busy, running if busy else no_sel)
        for k in ("cmd:_on_check", "cmd:_on_fill", "cmd:_on_go"):
            seta(k, sel and has_ans and not busy,
                 running if busy else (no_sel if not sel else no_ans))
        seta("cmd:_on_submit", sel and (has_doc or is_report) and not busy,
             running if busy else (no_sel if not sel else "先完成作答后再提交"))
        seta("cmd:_on_view_task", sel, no_sel)      # 查看不占队列，运行中也可用
        seta("cmd:_on_cancel", busy, "当前没有正在运行的任务")
        for k in ("cmd:_on_materials", "cmd:_m_attach", "cmd:_m_shot",
                  "cmd:_on_report", "cmd:_m_local_exp", "cmd:_on_manual"):
            seta(k, sel and not busy, running if busy else no_sel)

        self._update_run_label()   # P1-3：状态栏进度/排队

    # 说明：`_fmt_duration / _status_line / _update_run_label / _job_start /
    # _job_poll / _job_end / _on_job_cancel / _dispatch_to_gui / _focus_log`
    # 已移入 `ui/mixins/progress.py`（ProgressMixin）——既守住 main_window.py 的行数线，
    # 也让"运行状态可观测 + 跨线程安全"自成一域（运行状态只显示在主窗口那一行）。

    @staticmethod
    def _progress_percent(st) -> int | None:
        """把 job_status 的 progress 文本解析成 0-100 百分比；解析不出返回 None。"""
        try:
            p = str(st.get("progress") or "").strip()
            if not p:
                return None
            m = re.search(r"(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)", p)
            if m:
                num, den = float(m.group(1)), float(m.group(2))
                if den <= 0:
                    return None
                return int(round(100.0 * num / den))
            if p.endswith("%"):
                return int(round(float(p[:-1].strip())))
            return None
        except Exception:
            return None

    def _on_cancel(self):
        try:
            n = self.api.cancel()
            self._append_log("已请求取消（丢弃排队 %d 项；当前任务将在下一个检查点停止）" % n)
        except Exception as e:
            self._append_log("取消失败: " + str(e))

    # ---------- 事件 ----------
    def _on_select(self):
        """选中行变化 → 状态栏一句话 + 刷新动作可用性。

        原先还会把同一段文字再写进一个不可见的"详情标签"（v5 已无详情区），
        纯粹是重复劳动 + 影子控件；双击看内容走 `_show_task_content`。
        """
        try:
            t = self._current_task()
            if t:
                # 那一行文案由 `status_line_text` 统一产出：周期性倒计时刷新
                # （`_refresh_countdowns`）也要把同一行里的"剩余/截止"换成新值，
                # 两处各写一份必然会漂移（"列表变了、状态栏还是旧的"）。
                #
                # 走 `_set_status_context`（**上下文行**）而不是 `showMessage`：
                # ① Qt 的原生消息区不裁剪，长文案会画到常驻统计底下（实测重叠）；
                # ② Qt 显示消息时会把 normal 区控件整体隐藏——统计曾被挤没。
                self._set_status_context(
                    status_line_text(self, t, self._task_type(t), TaskType.UNKNOWN))
            else:
                r = self.table.currentRow()
                if r >= 0:
                    vals = [(self.table.item(r, c).text() if self.table.item(r, c) else "")
                            for c in range(self.table.columnCount())]
                    txt = "选中：" + "  |  ".join(vals)
                else:
                    txt = "未选中任务"
                self._set_status_context(txt)
            self._update_actions()        # P1-2：选中变化→动作启停
        except Exception as e:
            try: self._append_log("选中显示出错: " + str(e))
            except Exception: pass

    def _no_task_hint(self):
        """未选中任务的统一提示（P1-2：按钮置灰 + 状态栏提示，不再弹窗）。"""
        try:
            self._show_status("请先在上方表格选择一个任务", 4000)
        except Exception:
            pass
        self._append_log("请先在表格里选中一个任务")

    def _on_view_task(self, *_a):
        t = self._current_task()
        if not t:
            self._append_log("请先在表格里选中一个任务")
            return
        self._append_log("在浏览器打开: " + t.title)
        self.api.view_task(t.url, on_done=lambda ok, msg: self.bus.done.emit(ok, "查看: " + str(msg)))

    def _on_login(self):
        self._append_log("开始登录…")

        def done(ok, msg):
            self.bus.done.emit(ok, f"登录: {msg}")
            self._refresh_login_state()   # 登录后按真实检测更新标签
        self.api.login(on_done=done)

    def _scan_done(self, ok, result):
        """扫描结束。

        开机自启动常常赶在网络/登录就绪之前：扫描会“成功”返回 0 条。
        这时**不能用空列表覆盖本地缓存**，否则用户看到的就是“数据没了”；
        改为保留本地任务，按 60s/120s/300s 自动重试，并给托盘提示。
        """
        auto = bool(getattr(self, "_scan_auto", False))
        self._scan_auto = False
        if ok:
            cached = list(getattr(self, "_tasks", []) or [])
            if auto and not result and cached:
                why = ("启动扫描返回 0 条（可能网络/登录还没就绪），"
                       "已保留本地 %d 条" % len(cached))
                self._append_log(why)
                try:
                    if self.tray is not None:
                        self.tray.show_message("扫描暂未就绪", why + "；稍后自动重试")
                except Exception:
                    pass
                self._schedule_scan_retry(why)
                return
            self._scan_retry_count = 0
            self._cancel_scan_retry()
            self.bus.tasks_ready.emit(result)
            self._refresh_login_state()   # P0-10：真实检测登录态，不盲目宣称已登录
            self._append_log(f"扫描完成，共 {len(result)} 个任务")
            # 扫描完顺手识别作业形式（用户要求"自动打开网页识别"）
            self._auto_classify_after_scan()
        else:
            if auto and self._schedule_scan_retry("启动扫描失败：%s" % str(result)[:80]):
                return
            self._append_log(f"扫描失败: {result}")
            self._offer_scan_retry(str(result))

    def _cancel_scan_retry(self):
        t = getattr(self, "_scan_retry_timer", None)
        if t is not None:
            try:
                t.stop()
                t.deleteLater()
            except Exception:
                pass
        self._scan_retry_timer = None

    def _schedule_scan_retry(self, why: str = "") -> bool:
        """启动扫描空/失败时自动重试；返回是否已安排下一轮。"""
        self._cancel_scan_retry()
        try:
            n = int(getattr(self, "_scan_retry_count", 0) or 0)
        except Exception:
            n = 0
        delays = (60, 120, 300)
        if n >= len(delays):
            self._append_log("启动扫描连续 %d 次未拿到任务，停止自动重试；请检查登录/网络后按 F5" % n)
            self.show_banner(
                "启动扫描连续失败，可能是网络/登录未就绪。点这里重试。",
                level="danger", action_label="重试扫描",
                action_cb=self._on_scan, autohide_ms=0, key="scan_empty")
            return True
        delay = delays[n]
        self._scan_retry_count = n + 1
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda: self._auto_flow(force=True))
        self._scan_retry_timer = timer
        timer.start(delay * 1000)
        msg = ("%s；%d 秒后自动重试（%d/%d）"
               % (why or "扫描暂未就绪", delay, n + 1, len(delays)))
        self._append_log(msg)
        return True

    def _on_scan(self):
        self._scan_auto = False
        self._scan_retry_count = 0
        self._cancel_scan_retry()
        self._append_log("开始扫描作业/考试…")
        self.api.scan(on_done=self._scan_done)

    def _offer_scan_retry(self, why: str = ""):
        """扫描失败 → 可点的重试入口（横幅常驻 + 首次弹窗）。"""
        def retry():
            self._scan_retry_shown = False
            self._append_log("重试扫描…")
            self._auto_flow(force=True)

        self.show_banner("扫描没成功：%s" % (why[:100] or "未知原因"),
                         level="danger", action_label="重试扫描",
                         action_cb=retry, autohide_ms=0, key="scan")
        if self._interactive() and not getattr(self, "_scan_retry_shown", False):
            self._scan_retry_shown = True
            box = QMessageBox(self)
            box.setWindowTitle("扫描失败")
            box.setText("没能从超星拉到作业列表。\n\n原因：%s\n\n要重试吗？"
                        % (why[:300] or "未知"))
            b_retry = box.addButton("重试扫描", QMessageBox.AcceptRole)
            box.addButton("稍后（横幅上的按钮也能重试）", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() is b_retry:
                retry()

    def _auto_classify_after_scan(self):
        """扫描后自动识别作业形式 + **顺手抓第一次的作业内容**。

        作业布置下来后基本不再改，所以内容在这里抓一次落库就够了；
        controller 里判断"库里已有题目"的直接跳过，**连页面都不开**，
        所以第二次以后的扫描不会因此变慢。

        传全部任务（不是只传未识别的）：老数据可能"识别过类型但从没抓过内容"，
        只按 auto_type 过滤会把它们永久漏掉。
        """
        tasks = list(getattr(self, "_tasks", None) or [])
        if not tasks:
            return
        # 只写日志：**不再往状态栏推一遍**。这一条曾被说两次——
        # 列头那行显示「识别作业形式 · 1/21 · 已运行 5 秒」（带进度与耗时），
        # 状态栏又显示「正在识别作业形式、抓取作业内容…」（同样的信息、更少的信息量）。
        self._append_log("扫描后补齐：识别作业形式 + 抓取作业内容（%d 条）…" % len(tasks))

        def done(ok, res):
            if ok and isinstance(res, dict):
                checked = int(res.get("checked", 0) or 0)
                changed = int(res.get("changed", 0) or 0)
                failed = int(res.get("failed", 0) or 0)
                blocked = int(res.get("blocked", 0) or 0)
                got = int(res.get("content_fetched", 0) or 0)
                nq = int(res.get("content_questions", 0) or 0)
                miss = int(res.get("content_missing", 0) or 0)
                brief = "检查 %d · 纠正 %d · 失败 %d%s" % (
                    checked, changed, failed,
                    (" · 页面打不开 %d" % blocked) if blocked else "")
                if got or miss:
                    brief += "；作业内容新抓 %d 条（%d 题）%s" % (
                        got, nq, ("，%d 条页面上没有在线题目" % miss) if miss else "")
                self._append_log("扫描后补齐完成：" + brief)
                self._diag("扫描后补齐：task=%s checked=%d changed=%d failed=%d "
                           "blocked=%d content=%d(题 %d) no_online=%d"
                           % (len(tasks), checked, changed, failed, blocked,
                              got, nq, miss))
                self._reload_table()
                # **让用户看见它跑过了**：要开十几次网页、几十秒，
                # 只在日志里写一行 = 用户以为"根本没跑"。有变化/有异常就出横幅。
                if changed or failed or blocked or got:
                    detail = ("表格「形式」列已更新，作业内容已入库（右键 → 查看作业内容可看）。"
                              if (changed or got) else "详情见运行日志。")
                    self.bus.finish.emit("扫描后补齐完成", brief + "\n" + detail,
                                         "知道了", None)
            else:
                # 补齐失败不影响主流程（列表照样能用，类型可手改、内容可右键抓）
                self._append_log("扫描后补齐未完成: %s" % str(res))
                self._show_failure_actions(
                    "作业形式识别/内容抓取未完成",
                    "%s\n（不影响其它功能；类型可右键手动指定，内容可右键抓取）" % res)
        self.api.auto_classify_tasks(
            [t.task_id for t in tasks], only_unknown=True, with_content=True,
            on_done=done)

    def _refresh_login_state(self):
        """在浏览器线程里真实检测登录态，经信号回 GUI 线程更新标签（三态）。"""
        def done(_ok, state):
            self.bus.login.emit(state if (state is True or state is False) else None)
        self.api.check_login(on_done=done)

    def _auto_start(self):
        """启动后**全自动**：登录 → 扫描 → 识别作业形式。

        用户不该关心"登录"和"扫描"这两个动作——它们只是拿到列表的手段。
        所以这里不再看"启动自动扫描"复选框（默认恒开），失败时走
        `_offer_login_retry` / `_offer_scan_retry` 给一个可点的重试。
        """
        try:
            if not bool(self.api.get_setting("startup", "auto_scan", default=True)):
                # 原因写日志即可：统计位（lbl_stat）是**常驻计数**的位子，
                # 塞一句过程说明会把"共 N 条 · 待完成…"顶掉，而且下面列头那行
                # 本来就是"当前任务在做什么"的家。
                self._append_log("设置里关闭了启动自动扫描，已跳过（可在设置 → 基本里打开）")
                return
        except Exception:
            pass
        self._auto_flow()

    def _auto_flow(self, force: bool = False, retry: int = 0):
        """自动流程：登录 → 扫描 → 识别形式。失败给可点重试，不静默。"""
        try:
            if self.api.is_busy() and not force:
                return
        except Exception:
            pass
        # 不再写 lbl_stat（那是统计位）：扫描一开始，列头那行就会显示
        # 「扫描作业 · N/M 门课 · 已运行 X 秒」，过程态只有一个显示点。
        self._append_log("自动登录 + 扫描作业/考试…")
        self._scan_auto = True
        self.api.scan(on_done=self._scan_done)


    def _diag(self, msg: str):
        """把诊断写进 data/logs/app.log（GUI 日志不落盘，事后无从查证）。"""
        self.api.write_log(msg, level="warn")


    def _target_accuracy_now(self) -> float:
        """当前生效的整卷目标正确率（拿不到按 100% = 不改答案处理）。"""
        try:
            return float(self.api.target_accuracy() or 1.0)
        except Exception:
            return 1.0

    def _set_target_accuracy(self, acc: float):
        """立刻把目标正确率写进配置并生效（本次作答马上按新值走）。

        原先前端自己写三个配置键、再直接改拟人化器的内部配置对象——
        现在这是后端的一个原子操作（写配置 + 重建拟人化器 + 落盘）。
        """
        self.api.set_target_accuracy(float(acc))

    def _report_accuracy(self, task, answers):
        """作答后如实汇报本卷正确率与"故意答错"的题（用户不必再猜）。"""
        try:
            n = len(answers or [])
            changed = [a for a in answers if getattr(a, "source", "") == "humanized"]
            blank = [a for a in answers if getattr(a, "source", "") in ("missing", "omitted")]
            correct = n - len(changed) - len(blank)
            if n:
                self._append_log("本卷结果：答对 %d 题、故意答错 %d 题、未答 %d 题（共 %d 题）"
                                 % (correct, len(changed), len(blank), n))
            for a in changed[:12]:
                self._append_log("   · 第 %s 题：正确答案 %s → 提交 %s"
                                 % (a.qid, _brief_ans(getattr(a, "true_value", None)),
                                    _brief_ans(getattr(a, "value", None))))
            if changed:
                self._append_log("   （核对框里每道被改的题都能看到『AI 正确答案』并一键还原）")
        except Exception:
            pass

    # ---------- 回填 / 提交 ----------


    # ---------- ⑤ 结果分级反馈（P1-5） ----------


    # ---------- 告警分级（P1-6） ----------
    def _on_watch_msg(self, msg, level="info", task_id=""):
        """监视器消息按级分流：warn/critical → 醒目告警；info → 日志。"""
        if str(level) in ("warn", "critical"):
            self.bus.alert.emit(str(msg), str(level), str(task_id or ""))
        else:
            self.bus.log.emit(str(msg))

    def _on_alert(self, msg, level="warn", task_id=""):
        """醒目告警：日志 + 托盘 + 表格行标红 + 跳到该任务 + 主窗口横幅。

        改版（现代 UX）：**不再弹模态框**。原先这里 `QMessageBox.warning` 会盖在
        用户已最小化到托盘的窗口上、且与上面的 日志/托盘/标红/跳转 四条通道完全重复。
        现在走非模态横幅（banner）+ 通知中心，用户可继续干活、事后回看。
        """
        tag = ""
        self._do_log(tag + str(msg))
        if task_id:
            try:
                self._alerts[str(task_id)] = str(level)
            except Exception:
                pass
        self._notify("作业告警", str(msg)[:80], str(task_id or ""))   # P2-5 统一通知
        try:
            self._reload_table()
        except Exception:
            pass
        jumped = self._goto_task(task_id) if task_id else False
        # 非模态横幅：给出「定位 / 我知道了」两个动作，不打断
        try:
            self.show_banner(
                str(msg) + ("　（已定位到该任务）" if jumped else ""),
                level="error" if str(level) == "critical" else "warn",
                action_label="清除告警标红" if task_id else "",
                action_cb=(lambda: self._clear_alert(task_id)) if task_id else None)
        except Exception:
            pass

    def _clear_alert(self, task_id=""):
        """清除告警：把该任务（或全部）从 `_alerts` 摘掉并重绘。

        修复：原实现只写不删，行会一直红到程序重启——用户会以为程序坏了。
        """
        try:
            if task_id:
                self._alerts.pop(str(task_id), None)
            else:
                self._alerts.clear()
            self._reload_table()
            self._append_log("已清除告警标红" + ("。" if not task_id else "：%s" % str(task_id)[:12]))
        except Exception:
            pass

    def _clear_alerts_for(self, task_id):
        """任务状态实际推进后自动摘掉告警（避免"老黄历"长期挂红）。"""
        try:
            self._alerts.pop(str(task_id), None)
        except Exception:
            pass

    def show_banner(self, text, level="info", action_label="", action_cb=None,
                    autohide_ms=6000, key=""):
        """在主窗口顶部显示一条非模态横幅（可关闭、可带动作）。

        `key` 用于同主题去重：同 key 的旧横幅先撤掉，避免刷屏式堆叠。
        """
        try:
            if key:
                old = getattr(self, "_banners", {}).pop(key, None)
                if old is not None:
                    try:
                        old.dismiss()
                    except Exception:
                        pass
            host = getattr(self, "banner_host", None)
            if host is None:
                return None
            if not hasattr(self, "_banners"):
                self._banners = {}
            b = Banner(text, level=level, action_label=action_label,
                       action_cb=action_cb, autohide_ms=autohide_ms, parent=self)
            if key:
                self._banners[key] = b
            host.addWidget(b)
            b.closed.connect(lambda: self._banners.pop(key, None) if key else None)
            b.show()
            return b
        except Exception:
            return None


    def _goto_task(self, task_id) -> bool:
        """选中并滚动到指定任务行。"""
        tid = str(task_id)
        for r in range(self.table.rowCount()):
            it = self.table.item(r, 0)
            if it and it.data(Qt.UserRole) == tid:
                self.table.setCurrentCell(r, 0)
                self.table.scrollToItem(it)
                return True
        return False


    def _on_inspect_type(self):
        """打开页面做类型识别（题目构成/提交方式/要求文本），比标题可靠。"""
        t = self._current_task()
        if not t:
            self._no_task_hint()
            return
        self._append_log("正在打开页面识别类型《%s》…" % str(t.title)[:24])

        def done(ok, res):
            if ok and isinstance(res, dict) and res.get("ok"):
                for s in res.get("signals", []):
                    self.bus.log.emit("· 页面信号: " + str(s))
                self.bus.log.emit(str(res.get("note", "")))
                if res.get("changed"):
                    self.bus.refresh.emit()   # 回主线程刷新（worker 线程不碰表格）
            else:
                err = res.get("error") if isinstance(res, dict) else str(res)
                self.bus.log.emit("类型识别失败: " + str(err))
        self.api.inspect_task_type(t.task_id, on_done=done)

    def _on_shot_page(self):
        """P3：打开任务页/结果页截图归档（生成报告时自动附在文末）。"""
        t = self._current_task()
        if not t:
            self._no_task_hint()
            return
        url, ok = QInputDialog.getText(
            self, "结果页截图",
            "结果页地址（留空则用任务页地址）：", text=str(getattr(t, "url", "") or ""))
        if not ok:
            return
        self._append_log("正在截图…")
        self._job_start("正在打开页面截图…\n请稍候，完成后会提示你")

        def done(ok2, res):
            if ok2 and isinstance(res, dict) and res.get("ok"):
                self.bus.log.emit("截图已归档: " + str(res.get("path", "")))
                self.bus.finish.emit("截图已归档", "截图将自动附在报告文末。",
                                     "下一步：生成报告", self._on_report)
            else:
                err = res.get("error") if isinstance(res, dict) else str(res)
                self.bus.log.emit("截图失败: " + str(err))
        self.api.shot_result_page(t.task_id, url.strip(), on_done=done)


    def _on_main_call(self, cb):
        """主线程执行回调（worker 线程的 GUI 操作必须走这里，否则卡死）。"""
        try:
            if callable(cb):
                cb()
        except Exception as e:
            self._append_log("操作失败: " + str(e)[:120])

    # `_dispatch_to_gui / _focus_log` 已移入 `ui/mixins/progress.py`（ProgressMixin）。


    def _on_report(self):
        """生成报告：**已停用**（2026-12-06 起报告类不再由本程序写）。

        保留方法只为兼容旧快捷键（Ctrl+G）/测试引用：报告类任务被引导到
        新的「作业详情」（下载资料 → DSH 写 → 上传报告），其它类型直接提示。
        """
        t = self._current_task()
        if not t:
            self._no_task_hint()
            return
        if self._task_type(t) in (TaskType.LAB_REPORT, TaskType.UPLOAD):
            self._show_status("报告类已改为「下载资料 → 上传报告」，不再由本程序生成")
            self._open_report_task_dialog(t)
            return
        self._show_status("“生成报告”只适用于报告类作业；这条是答题类，请用作答流程")
        return

    def _on_submit(self):
        t = self._current_task()
        if not t:
            self._no_task_hint()   # P1-2：按钮已置灰，不再弹窗
            return
        # 报告/上传类：统一走「上传报告」面板（选择文件 / 拖入）。
        # 2026-12-06 起本程序不再生成报告，旧的"先找生成文档"链路对它们不再适用。
        if self._task_type(t) in (TaskType.LAB_REPORT, TaskType.UPLOAD):
            self._open_report_upload_dialog(t)
            return
        # P1-4：文档按 task_id 绑定——绝不带出别的任务的文件
        path, src = None, "手动选择"
        from plugins.storage.service import to_abs
        doc = to_abs(task_extra(t).get("doc_path"))
        if doc and os.path.exists(doc):
            path, src = doc, "生成报告"
        elif (getattr(self, "_last_doc_task_id", None) == t.task_id
              and getattr(self, "_last_doc_path", None)
              and os.path.exists(self._last_doc_path)):
            path, src = self._last_doc_path, "生成报告"
        # 答案审查只在手动挑文件时插（生成报告的上传不再审一遍答案）
        if src == "手动选择" and getattr(self, "_last_answers", None):
            self._review_answers(getattr(self, "_last_task", t) or t, self._last_answers,
                                 show_finish=False)   # 上传流程继续，不插"下一步"弹窗
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "选择要上传的文件")
        if not path:
            self._append_log("未选择文件")
            return
        # P1-4：上传前复述来源与目标
        ret = QMessageBox.question(
            self, "确认上传",
            "将上传 %s（来自%s）到《%s》。确定上传？" % (
                os.path.basename(path), src, t.title),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ret != QMessageBox.Yes:
            self._append_log("已取消上传")
            return
        def done(ok, res):
            # 与拖入提交同一套三态反馈（已确认 / 未确认 / 验证码），
            # 生成文档的「⑤ 上传文档」不再只打一行 dict。
            self._on_report_submit_done(t, ok, res)
        self.api.submit_file(t.task_id, path, on_done=done)
        self._append_log("正在上传提交…")


    # ---------- 实验框架：动态实验清单 / 选择运行 ----------

    @staticmethod
    def _exp_count(v) -> int:
        """summary() 里各字段既可能是列表也可能是数字（兼容两种）→ 统一取计数。"""
        if isinstance(v, (list, tuple, dict, set)):
            return len(v)
        try:
            return int(v)
        except Exception:
            return 0


    # ---- 顶部功能菜单（Photoshop 风格细分）----
    def _m_detail(self):
        """「查看作业内容…（双击同效）」的动作表入口。

        动作表里的 `cmd:_m_detail` 一度指向不存在的方法（`_safe_call` 只会记一行
        "菜单动作不存在"），于是齿轮里点它没反应——右键菜单走的是直接回调，所以
        一直没被发现。现在两个入口都落到同一个实现。
        """
        self._show_task_content()

    def _m_edit_type(self):
        t = self._current_task()
        if t:
            self._change_task_type(t)

    def _m_inspect_type(self):
        self._on_inspect_type()


    def _on_storage(self):
        """存储管理：过程文件看清楚/随手清，换磁盘后修复路径。"""
        try:
            from ui.storage_dialog import StorageDialog
        except Exception:
            return
        StorageDialog(self.api, self).exec()

    def _m_templates(self):
        """报告模板管理：按学科导入/管理实验报告模板（生成报告自动套用）。"""
        try:
            from ui.template_dialog import TemplateDialog
            try:
                lib = self.api.template_library_dir()
            except Exception:
                lib = None
            TemplateDialog(self, lib_dir=lib).exec()
        except Exception as e:
            try:
                QMessageBox.warning(self, "报告模板", "打开模板管理失败：%s" % e)
            except Exception:
                pass

    def _m_user_prompt(self):
        self._on_user_prompt()

    def _on_user_prompt(self):
        """自定义提示词：为这份作业追加特别要求（生成时最高优先级）。"""
        t = self._current_task()
        if not t:
            self._no_task_hint()
            return
        from PySide6.QtWidgets import (QDialog, QVBoxLayout, QLabel,
                                       QPlainTextEdit, QHBoxLayout, QPushButton)
        dlg = QDialog(self)
        dlg.setWindowTitle("自定义提示词 —《%s》" % str(t.title)[:24])
        dlg.resize(540, 400)
        v = QVBoxLayout(dlg)
        v.addWidget(QLabel(
            "为这份作业追加特别要求（生成报告/实验步骤时最高优先级遵守）：\n"
            "例：全文 3000 字以上；『实验原理』重点写 TCP 三次握手；"
            "数据用文字叙述不要表格；附录加参考文献……"))
        ed = QPlainTextEdit()
        ed.setPlainText(str(task_extra(t).get("user_prompt") or ""))
        v.addWidget(ed, 1)
        row = QHBoxLayout()
        b_save = QPushButton("保存")
        b_clear = QPushButton("清除提示词")
        b_cancel = QPushButton("取消")
        row.addWidget(b_save)
        row.addWidget(b_clear)
        row.addStretch(1)
        row.addWidget(b_cancel)
        v.addLayout(row)
        b_cancel.clicked.connect(dlg.reject)

        def _save(clear=False):
            extra = {**task_extra(t),
                     "user_prompt": "" if clear else ed.toPlainText().strip()}
            t.extra = extra
            try:
                self.api.set_task_extra(str(t.task_id), extra)
                self._append_log("自定义提示词已%s（下次生成报告/整理实验步骤时最优先遵守）"
                                 % ("清除" if clear else "保存"))
            except Exception as e:
                self._append_log("提示词保存失败: " + str(e)[:100])
            dlg.accept()
        b_save.clicked.connect(lambda: _save(False))
        b_clear.clicked.connect(lambda: _save(True))
        dlg.exec()


    def _on_manual(self):
        t = self._current_task()
        if not t:
            self._no_task_hint()   # P1-2：按钮已置灰，不再弹窗
            return
        self._append_log("人工辅助：请在浏览器中完成该任务（已打开对应页面）")

        def open_it():
            if t.url:
                self.api.open_url_in_browser(t.url)
            return "已打开任务页，请人工操作"
        self.api.run(open_it, lambda ok, m: self.bus.status.emit(str(m)), "manual")

    def _on_browser_visible_state(self, visible: bool):
        """后台切了浏览器可见性 → 同步齿轮菜单勾选态（blockSignals 防回环触发切换）。"""

    def _on_first_run_guide(self):
        """齿轮 →「首次使用引导…」：随时重看/补配置。"""
        self.maybe_show_onboarding(force=True)

    def maybe_show_onboarding(self, force: bool = False) -> bool:
        """首次启动时弹引导；返回是否真的弹过（供启动流程决定是否自动扫描）。"""
        try:
            from ui.onboarding import FirstRunWizard, needs_onboarding
            if not force and not needs_onboarding(self.api):
                return False
            dlg = FirstRunWizard(self.api, self, win=self)
            dlg.exec()
            return True
        except Exception as e:
            self._append_log("首次引导打开失败: " + str(e)[:160])
            return False

    def _on_settings(self, tab: str = ""):
        """打开设置。`tab` 可指定直接落在哪一页（供右键菜单的「…设置」入口用）。

        可取值：profile / basic / solve / watch / adv（未知值 = 第一页）。
        """
        dlg = SettingsDialog(self.api.config, self,
                             pages=self.api.plugin_settings_pages(),
                             app=self.api, api=self.api, tab=tab)
        if dlg.exec():
            self.api.save_config()
            self._refresh_conn_label()
            self._append_log("设置已保存")
            for note in getattr(dlg, "applied_notes", []) or []:
                self._append_log("· " + str(note))

    def _on_test_notify(self):
        if self.api.test_notify():
            self._append_log("测试通知已发出，请看屏幕右下角/通知中心")
        else:
            self._append_log("通知发送失败")

    # ---------- 工具 ----------
    def _refresh_conn_label(self):
        """大模型状态：文本如实，但只在**没配好**时才显示。

        用户要求界面简洁——"LLM: 已配置"这种一切正常的信息没必要常驻；
        文本仍保持诚实（只是不必常驻），可见性与文本分开控制。
        """
        try:
            ready = bool(self.api.llm_ready())
        except Exception:
            ready = False
        self.lbl_conn.setText("LLM: 已配置" if ready else "LLM: 未配置")
        try:
            self.lbl_conn.setVisible(not ready)
            if not ready:
                self.lbl_conn.setToolTip(
                    "自动作答/生成报告需要配置大模型的 API 地址与 Key（点设置）")
        except Exception:
            pass

    @staticmethod
    def _log_color(s: str) -> str:
        """日志配色（C1）：失败/告警红、成功绿、其余默认。（实现见 ui.widgets.log_color）"""
        return log_color(s)

    def _do_log(self, msg: str):
        append_runtime_log(self.log, msg)

    def _append_log(self, msg: str, level: str = "info", persist: bool = True):
        """界面上的一行日志 —— **同时落盘** data/logs/app.log。

        用户报障"日志信息太少"：以前界面日志只活在内存里（`_diag()` 是唯一
        主动落盘的例外），跑完就没了；事后拿 app.log 一查，几十步自动化只有
        一行结果。现在所有界面日志都进同一条落盘管线（2MB 轮转），
        「打开日志目录 / 导出诊断包」拿到的就是完整过程。
        """
        self.bus.log.emit(str(msg))
        if persist:
            try:
                self.api.write_log(str(msg), level=level)
            except Exception:
                pass

    def log_msg(self, msg: str):
        self._append_log(str(msg))

    def _on_status(self, msg: str):
        """后端状态一句话 → 状态栏临时消息。

        **必须带超时**：以前是 `showMessage(msg)`（timeout 默认 0 = 常驻），
        于是一条"配置已保存"能一直挂到下一次有人写状态栏，把"选中任务那行摘要"
        顶掉、看起来像卡住的旧信息。一次性反馈就该自己消失。
        """
        self._show_status(str(msg), 6000)

    # ---------- 向导式交互：按下→"在干啥请稍候"；完成→"做完了，要不要下一步" ----------
    @staticmethod
    def _interactive() -> bool:
        """offscreen（自动化测试）不弹窗只记日志；真机 GUI 正常弹。"""
        try:
            app = QApplication.instance()
            if app is not None and app.platformName() == "offscreen":
                return False
        except Exception:
            pass
        return os.environ.get("QT_QPA_PLATFORM") != "offscreen"

    # `_job_start / _job_poll / _job_end / _on_job_cancel` 已移入
    # `ui/mixins/progress.py`（ProgressMixin）——运行状态只显示在主窗口那一行，
    # 没有独立窗口了。这里**不要再留一份**（MainWindow 自己的方法会盖住 mixin，
    # 曾经就有两份实现各自演化，出问题时改了一处、生效的是另一处）。

    def _finish(self, title: str, msg: str, next_label: str = "", next_cb=None,
                modal: bool = False):
        """任务完成反馈。

        改版：**默认非模态**。原先每次任务结束都弹一个"关闭"框（16 处调用），
        而内容在上一行就已写进日志——纯重复劳动。现在走顶部横幅 + 状态栏，
        带一个可选的动作按钮「下一步：xxx」。只有不可逆/需要明确抉择时才 `modal=True`。

        「查看日志」按钮：用户报障"自动化完成时没法点击查看日志"——以前
        `bus.finish.emit(..., "查看结果", None)` 传了标签却没有回调，
        `Banner` 只在 **标签与回调都有**时才画按钮，于是那个"查看结果"从不出现。
        现在：有 next_cb 就用它；没有就给一个真能点的「查看日志」。
        """
        try:
            self._append_log(str(title) + "：" + str(msg))
        except Exception:
            pass
        if self._interactive():
            try:
                lvl = "error" if any(k in str(title) for k in ("失败", "出错", "错误")) else \
                      ("warn" if any(k in str(title) for k in ("注意", "未成功", "取消", "未能")) else "success")
                # 横幅显示完整正文（多行保留）：细节清单（如哪几份材料没解析成功）
                # 是用户做决定所需的，不能只截第一行。
                body = str(msg).strip()
                # 不再往状态栏再写一遍：完成这件事已经有顶部横幅（可点「查看日志」）
                # + 运行日志两条通道，状态栏那一句既看不见（被横幅抢视线）又
                # 会把"选中任务那行摘要"顶掉——一件事说三遍是纯噪声。
                if next_cb is not None:
                    act_label, act_cb, hide_ms = str(next_label or "下一步"), next_cb, 0
                else:
                    act_label, act_cb = "查看日志", self._focus_log
                    # 失败/部分完成常驻（用户要照着日志排查）；成功 10 秒后自动收
                    hide_ms = 0 if lvl != "success" else 10000
                self.show_banner("%s\n%s" % (str(title), body) if body else str(title),
                                 level=lvl, action_label=act_label, action_cb=act_cb,
                                 autohide_ms=hide_ms, key="finish")
            except Exception as e:
                self._append_log("完成提示显示出错: " + str(e))
        if not modal:
            return
        # 少数确需用户明确回应的场合（如提交前确认），保留模态框
        try:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Information)
            box.setWindowTitle(str(title))
            box.setText(str(msg))
            btn_next = None
            if next_label and next_cb:
                btn_next = box.addButton(str(next_label), QMessageBox.AcceptRole)
            box.addButton("关闭", QMessageBox.RejectRole)
            box.exec()
            if btn_next is not None and box.clickedButton() is btn_next:
                QTimer.singleShot(0, next_cb)
        except Exception as e:
            self._append_log("完成提示显示出错: " + str(e))

    def _on_bus_done(self, ok: bool, msg: str):
        self._append_log(str(msg))
        self._update_actions()   # P1-2：任务结束→按钮恢复

    def set_login_state(self, state):
        """state: True=已登录 / False=未登录 / None=未检测。

        文本**始终如实**（"登录: 已登录/未登录/未检测"），绝不谎称已登录；
        但界面上只在"没登录/状态未知"时才显示——正常登录时不占状态栏地方
        （用户要求登录这些别显示）。可见性与文本是两件事，别混在一起。
        """
        txt = ("登录: 未检测" if state is None
               else ("登录: 已登录" if state else "登录: 未登录"))
        try:
            self.lbl_login.setText(txt)
            # 正常已登录 → 隐藏；有问题才显示并把检查入口给出来
            self.lbl_login.setVisible(state is not True)
            if state is not True:
                self.lbl_login.setToolTip("点这里重新登录并扫描")
        except Exception:
            pass
        self._login_ok = bool(state)
        # 登录失败 → 给一个可点的重试入口（弹窗 + 常驻横幅）
        if state is False:
            self._offer_login_retry()

    def _offer_login_retry(self):
        """登录失败时：弹一次窗问要不要重来，同时留一条可点的横幅。"""
        if getattr(self, "_login_retry_shown", False):
            return
        self._login_retry_shown = True

        def retry():
            self._login_retry_shown = False
            self._append_log("重新登录并扫描…")
            self._on_login_then_scan()

        self.show_banner("没有登录成功，作业可能扫不到。", level="warn",
                         action_label="重新登录并扫描",
                         action_cb=retry, autohide_ms=0, key="login")
        if self._interactive():
            box = QMessageBox(self)
            box.setWindowTitle("需要重新登录")
            box.setText("自动登录没有成功，超星可能要求你手动登录一次"
                        "（比如需要输验证码）。\n\n要现在重新登录吗？")
            b_retry = box.addButton("重新登录并扫描", QMessageBox.AcceptRole)
            box.addButton("稍后（点横幅上的按钮也能重试）", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() is b_retry:
                retry()

    def _on_login_then_scan(self):
        """重新登录 → 接着扫描 → 再识别作业形式（一条龙，用户不用管）。"""
        self._append_log("重新登录并扫描…")

        def done(ok, res):
            if ok:
                self._append_log("登录完成，继续扫描…")
                self._auto_flow(force=True)
            else:
                self._append_log("登录失败: %s" % str(res))
                self.show_banner("登录失败：%s" % str(res)[:120], level="danger",
                                 action_label="再试一次",
                                 action_cb=self._on_login_then_scan,
                                 autohide_ms=0, key="login")
        self.api.login(on_done=done)

    def _can_auto_start(self) -> bool:
        """是否具备"启动后自动登录并扫描"的条件（已登录 或 配了账号）。

        从前这段判定用来启停一个不可见的勾选框；现在它就是判定本身，
        `_auto_start` 与设置对话框共用。
        """
        done1 = bool(getattr(self, "_login_ok", False))
        try:
            has_acc = bool(self.api.get_setting("account", "username", default=""))
        except Exception:
            has_acc = False
        return bool(done1 or has_acc)

    def _open_log_dir(self):
        d = os.path.join(str(BASE_DIR), "data", "logs")
        try:
            os.makedirs(d, exist_ok=True)
        except Exception:
            pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.abspath(d)))

    def _export_diagnostics(self):
        """P2-8：导出诊断包（日志 + 配置脱敏 + 任务快照），方便反馈问题。"""
        try:
            ok, path, err = self.api.export_diagnostics()
            if ok:
                QMessageBox.information(
                    self, "诊断包已生成",
                    "已生成（配置已脱敏，可放心发给开发者）：\n" + str(path))
                self._append_log("诊断包已生成: " + str(path))
            else:
                QMessageBox.warning(self, "导出诊断包失败", str(err))
                self._append_log("诊断包生成失败: " + str(err))
        except Exception as e:
            QMessageBox.warning(self, "导出诊断包失败", str(e))
            self._append_log("诊断包生成失败: " + str(e))

    def _about(self):
        QMessageBox.information(
            self, "关于",
            "作业自动化助手 —— 超星学习通作业/考试自动作答与回填工具。\n\n"
            "· 数据与凭据只保存在本机（config.yaml / app.db）\n"
            "· 提交流程永远需要人工点击「确认提交」\n"
            "· 运行日志：data/logs；核对单/报告：data/review\n"
            "· 出问题可把日志目录打包发给开发者")

    # ---------- 置信度校准报告 ----------
    def _on_calibration(self):
        """用「AI 答案 vs 核对后的最终答案」算真实错误率，检验自报置信度准不准。"""
        task = self._current_task()
        tid = getattr(task, "task_id", "") if task is not None else ""
        self._append_log("生成答案校准报告" + ("（仅当前任务）" if tid else "（全部任务）"))
        text, _rep = self.api.calibration_report(tid)
        if text is None:
            QMessageBox.warning(self, "校准报告", "生成失败：拿不到数据库或报告服务")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("答案校准报告 —— 置信度到底准不准")
        dlg.resize(780, 560)
        lay = QVBoxLayout(dlg)
        head = QLabel("口径：AI 答案 vs 你在核对阶段改过的最终答案，差异即判『AI 错』；"
                      "按模型自报置信度分桶，看它的自称和实测是否一致。")
        head.setWordWrap(True)
        lay.addWidget(head)
        te = QPlainTextEdit(text)
        te.setReadOnly(True)
        lay.addWidget(te, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        btn_copy = QPushButton("复制到剪贴板")
        btn_copy.clicked.connect(
            lambda: (QApplication.clipboard().setText(text),
                     self._append_log("校准报告已复制到剪贴板")))
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(dlg.accept)
        row.addWidget(btn_copy)
        row.addWidget(btn_close)
        lay.addLayout(row)
        dlg.exec()
        self._append_log(text.replace("\n", " | ")[:400])

    # ---------- P2-9：右键手动改类型（持久化） ----------
    # 双击作业行能做什么：**唯一取值来源**（设置页的下拉也用它，文案不会走样）
    #   键 → (下拉里的文案, 说明)
    DOUBLE_CLICK_CHOICES = (
        ("next", "执行「下一步」（按阶段自动选：作答→核对→回填→提交）",
         "程序替你判断该做哪一步。注意：新任务上一步就是『自动作答』，会真的调大模型。"),
        ("detail", "查看作业内容（题目 / 要求 / 材料）",
         "只看已爬下来的内容，不联网、不调模型 —— 最安全的一档。"),
        ("browser", "浏览器中打开", "打开超星原网页，适合自己去核对。"),
        ("oneclick", "一键完成（整条链路；提交方式每次弹窗确认）",
         "点一次跑完整条链路；提交/上传与否在弹窗里选（不记住）。"),
        ("none", "不做任何事", "双击只选中行，不触发动作（防误触）。"),
    )
    _DOUBLE_CLICK_DEFAULT = "next"

    def _double_click_action(self) -> str:
        """读用户设置的双击行为；**认不出的值一律回落到默认**（配置被手改坏也不炸）。"""
        try:
            v = str(self.api.get_setting("ui", "double_click",
                                         default=self._DOUBLE_CLICK_DEFAULT) or "")
        except Exception:
            v = ""
        return v if v in dict((k, 1) for k, _l, _t in self.DOUBLE_CLICK_CHOICES) else \
            self._DOUBLE_CLICK_DEFAULT

    def _on_row_double_clicked(self, item):
        """双击行：按**设置里选的**行为执行（默认 = 执行该任务当前的『下一步』）。

        历史坑：这个动作的实际行为一直是"执行下一步"，但 shell 示意图、
        `_show_task_content` 的 docstring、README 三处都写成了"查看内容" ——
        文档与代码长期不一致。现在行为可配，文案也从同一张表取，不会再各说各话。
        """
        try:
            r = item.row() if item is not None else self.table.currentRow()
            self.table.setCurrentCell(r, 0)
            # 双击未必先触发过 selectionChanged（例如用键盘/程序定位），
            # 这里显式刷新一次选中态，保证 _current_task() 拿得到。
            self._on_select()
            t = self._current_task()
            if t is None:
                return
            # 报告/上传类：双击**固定**打开作业详情（2026-12-06 改版）。
            # 这类作业在本程序里只剩"下载资料 / 上传报告"，没有"下一步"可执行。
            if self._task_type(t) in (TaskType.LAB_REPORT, TaskType.UPLOAD):
                self._open_report_task_dialog(t)
                return
            act = self._double_click_action()
            if act == "none":
                return
            fn = {
                "next": self._on_next_step,
                "detail": self._show_task_content,
                "browser": self._on_view_task,
                "oneclick": self._m_one_click,
            }.get(act)
            if fn is not None:
                fn()
        except Exception as e:
            self._append_log("双击操作出错: " + str(e))

    # ------------------------------------------------------------------
    # 右键菜单：按作业形式适配（用户要求 3/4）
    #
    # 结构固定为五段，**能做什么由类型决定**：
    #   ① 一键完成（含"提交前停下"两档）
    #   ② 完成步骤 —— 该类型下真正的分步动作，可单独跑
    #   ③ 步骤配置 —— 常用运行参数，选中即改（下次生效）
    #   ④ 类型 —— 自动重新识别 / 手动指定（一键，不弹框）
    #   ⑤ 更多 —— 查看/材料/实验/通知/存储等通用入口，收起来不占视线
    # ------------------------------------------------------------------

    # 每种作业形式 → 该显示哪些步骤（顺序即执行顺序）
    def build_task_context_menu(self, t):
        """按任务类型构造右键菜单（**只构造不弹出**）。

        配置表与渲染规则在 `ui/menu_spec.py` —— **菜单长什么样是数据，不是代码**。
        这里只做转发；旧实现是 270 行过程式 `add()`，新增一项只能"找地方塞"。

        返回 (menu, {QAction: 处理函数})。子菜单取用见 `submenu_of()`——
        **不要用 `QAction.menu()`**（PySide 下会误删子菜单）。
        """
        return menu_spec.render(self, t)

    def _table_menu(self, pos):
        """在鼠标位置弹出右键菜单（构造见 build_task_context_menu）。

        **右键操作的一定是鼠标底下那一行**，不是勾选行 —— 见 `_task_at_row`。
        """
        try:
            idx = self.table.indexAt(pos)
            if not idx.isValid():
                # 点在空白处：给"扫描作业"的兜底菜单（保持原有行为）
                menu = QMenu(self)
                act = menu.addAction("扫描作业")
                if menu.exec(self.table.viewport().mapToGlobal(pos)) is act:
                    self._on_scan()
                return
            self.table.setCurrentCell(idx.row(), 0)
            t = self._task_at_row(idx.row())
            if t is None:
                menu = QMenu(self)
                act = menu.addAction("扫描作业")
                if menu.exec(self.table.viewport().mapToGlobal(pos)) is act:
                    self._on_scan()
                return
            menu, handlers = self.build_task_context_menu(t)
            act = menu.exec(self.table.viewport().mapToGlobal(pos))
            if act is None:
                return
            fn = handlers.get(act)
            if fn is not None:
                self._safe_call_fn(fn)
                return
            # 走到这里 = 用户点的是**子菜单的父项**（「类型」「材料」「实验」
            # 「其它」「这条作业的设置」…）。Qt 对这类项只负责展开子菜单，
            # 本身没有动作——以前这里是**静默 return**，用户会以为
            # "我明明点过了却没生效"。给一条明确提示，别让他猜。
            txt = str(act.text() or "").strip()
            if txt:
                self._show_status("「%s」是子菜单：请指向它展开后，再点里面的选项"
                                    % txt, 6000)
                self._append_log("「%s」是子菜单，需要展开后选择具体项（点这一行不会生效）"
                                 % txt)
        except Exception as e:
            self._append_log("右键菜单出错: " + str(e))

    # ------------------------------------------------------------------
    def _set_task_type(self, t, tt):
        """手动指定作业形式（一键，不弹框）。

        写进 `task.extra["manual_type"]`：分类器把它当**最高优先级**
        （见 plugins/classifier/service.py），所以手动指定不会被下次自动识别覆盖。
        """
        if t is None or tt is None:
            return
        # 先把对象换成控制器手里的**权威对象**，并把界面渲染源同步过去。
        # 不这么做的话：库写对了、状态栏也对了，但 `_reload_table()` 渲染的
        # 是 `self._tasks` 里的**旧对象**，列表「形式」列纹丝不动——用户报的
        # "右键指定类型后列表中作业类型未发生变化"就是这个。
        t = self._authoritative(t)
        if t is None:
            return
        old = self._task_type(t)
        t.task_type = tt
        # 用 `set_task_extra` 保证合并基准是 **dict**：`{**(t.extra or {})}`
        # 遇到脏值（非 dict）会抛 `TypeError: 'str' object is not a mapping`，
        # 于是"改类型"直接失败、改动完全不落地 —— 又一个"点了没反应"。
        set_task_extra(t, {"manual_type": tt.value})
        # 渲染源可能还挂着另一个同 id 对象（_authoritative 已换，但保险起见再同步）
        try:
            self._adopt_authoritative(t)
        except Exception:
            pass
        # extra 和 db 列**一起写**：只写 extra 会让两处长期分叉，
        # 下次扫描/回填按列走就会把显示打回旧类型（"改了没生效"）。
        ok = self.api.set_task_extra(str(t.task_id), t.extra, task_type=tt.value)
        self._reload_table()
        # 刷新会按剩余时间重排序，右键那行可能已经跳位 —— 于是"改了却像没改"。
        # 直接把操作对象和结果写进日志，并高亮那一行，让用户看得见改到了谁身上。
        self._flash_row(str(t.task_id))
        self._append_log(
            "已手动指定《%s》的形式：%s → %s%s（自动识别不会再覆盖它）"
            % (str(t.title)[:16], getattr(old, "label", old), tt.label,
               "" if ok else "；但持久化失败，重启后会丢失"))

    def _flash_row(self, task_id: str):
        """把某行滚到可见处并高亮，缓解"刷新后行漂移 → 以为没生效"。

        **不调 `selectRow`**：主表是 ExtendedSelection，那会清掉用户的多选；
        移动当前格 + 滚动就够了（当前格本来就是行高亮的来源）。
        """
        try:
            for r in range(self.table.rowCount()):
                it = self.table.item(r, 0)
                if it and str(it.data(Qt.UserRole)) == str(task_id):
                    self.table.setCurrentCell(r, 0)
                    self.table.scrollToItem(it, self.table.PositionAtCenter)
                    return
        except Exception:
            pass

    def _task_type(self, t):
        """当前任务的作业形式——**界面判定类型的唯一入口**。

        优先级（与 `plugins/classifier` 同一口径）：
          手动指定 `extra["manual_type"]` > 页面识别 `extra["auto_type"]`
          > 题目构成 > 标题关键词　　→ 由 `api.classify_task` 统一算。

        退回链：分类器给不出结论（返回 UNKNOWN）或直接抛异常时，
        用任务自带 `task_type` 兜底。**"返回 UNKNOWN" 也必须兜底**——
        `HomeworkAPI.classify_task` 内部把异常吞掉并返回 UNKNOWN，
        只看异常是兜不住的（曾经因此把 lab_report 判成 solve）。
        """
        try:
            tt = self.api.classify_task(t)
        except Exception:
            tt = None
        if tt is None or str(getattr(tt, "value", "")) in ("", "unknown"):
            fallback = getattr(t, "task_type", None)
            if fallback is not None and str(getattr(fallback, "value", "")) not in ("", "unknown"):
                return fallback
        return tt if tt is not None else TaskType.UNKNOWN

    def _card_title(self, t) -> str:
        """双行卡片的"标题单元格"：第一行标题；**有进展信息时**才有第二行。

        第二行只放"做到哪了"这类**别的列看不到**的信息：
          实验三 IPv4 数据报格式与分片
          数据 10 项 / 作答 9 题 · 图 3 张
        没有这类信息就**只返回标题**（单行）——不留凑数的冗余行。

        踩过的坑：原来没信息时会用"课程名 · 类型"兜底，于是表格里出现
          「高等数学第3次作业 / 高等数学 · 未知」
          「计算机组成原理 实验报告 / 计算机组成原理 · 实验报告」
        这些字第一列（课程）和"形式"列**已经写着**，纯噪声，还白占一行高度。
        也去掉了"实验：<实验名>"——标题里通常已经写了，形式列也已标明"实验报告"。
        """
        title = str(getattr(t, "title", "") or "")
        extra = task_extra(t)
        bits = []
        # 实验产出覆盖度（真实进展，列里看不到）
        run = extra.get("experiment_run")
        if isinstance(run, dict):
            nf = len(run.get("facts") or {})
            na = len(run.get("answers") or [])
            if nf or na:
                bits.append("数据 %d 项 / 作答 %d 题" % (nf, na))
        # 已生成的图（自动插入报告的证据）
        shots = extra.get("result_shots")
        if isinstance(shots, (list, tuple)) and shots:
            bits.append("图 %d 张" % len(shots))
        # 已解析的题目数
        try:
            nq = len(getattr(t, "questions", None) or [])
            if nq:
                bits.append("%d 题" % nq)
        except Exception:
            pass
        # 已关联材料
        mats = extra.get("materials")
        if isinstance(mats, str) and mats.strip():
            bits.append("有材料")
        # 已生成的报告/文档
        if extra.get("doc_path") or extra.get("report_path"):
            bits.append("已出文档")
        if not bits:
            return title                 # 单行：不凑数
        return title + "\n" + " · ".join(bits)

    # ---------- 一键完成：一个入口 + 一个弹窗里选"提交政策" ----------
    # 用户定的规则：菜单只留一项，**始终弹窗确认**；不允许"记住选择"（永远人工确认）。
    # 弹窗里选"到提交前停下"→ 走答案审查；选"全自动提交"→ 不弹审查直接交。
    STOP_BEFORE_SUBMIT = "staged"
    AUTO_SUBMIT = "auto"

    def _one_click_chain(self, t, tt, staged: bool) -> str:
        """一键完成的**链路预览文案**（弹窗里给用户看"待会儿会做什么"）。

        必须与真实执行链一致：实验报告要么"做实验→生成报告"，
        要么（已有实验数据/已跳过的）直接"生成报告"。
        以前不管三七二十一都写"生成报告"，与 `_next_step` 说的
        "做实验"对不上，又是一次"说一套做一套"。
        """
        tv = str(getattr(tt, "value", "") or "")
        is_online = tv in ("choice", "fill", "judge", "subjective", "mixed", "exam")
        if is_online:
            return "自动作答 → 回填网页（不提交）" if staged else "自动作答 → 回填网页 → 提交"
        # 实验报告：还没真实验数据时，链路里含"做实验"（与 `_next_action_key` 同口径）
        # 措辞与「② 做实验（一步步指导）」对齐：做实验是**人工**过程，程序只指导
        head = "生成报告"
        if tv == "lab_report":
            try:
                if self._experiment_gate(t) == "guide":
                    head = "做实验（会一步步指导你） → 生成报告"
            except Exception:
                pass
        return head + ("（不上传）" if staged else " → 上传文档")

    def _one_click_prompt(self, t):
        """一键完成：**每次都问**"最后一步怎么办"，再分发到两条链路。"""
        if t is None:
            self._no_task_hint()
            return
        # 报告类不再有"一键完成"（不生成报告）：引导到详情窗。
        if self._task_type(t) in (TaskType.LAB_REPORT, TaskType.UPLOAD):
            self._show_status("报告类已改为「下载资料 → 上传报告」，没有一键完成")
            self._open_report_task_dialog(t)
            return
        mode = self._ask_one_click_mode(t)
        if not mode:
            return
        if mode == self.AUTO_SUBMIT:
            self._one_click_auto(t)
        else:
            self._one_click_staged(t)

    def _ask_one_click_mode(self, t):
        """弹窗返回 STOP_BEFORE_SUBMIT / AUTO_SUBMIT / None（取消）。"""
        tt = self._task_type(t)
        staged_chain = self._one_click_chain(t, tt, True)
        auto_chain = self._one_click_chain(t, tt, False)
        if not self._interactive():
            return self.STOP_BEFORE_SUBMIT          # 离屏/测试：按最安全的一档
        dlg = QDialog(self)
        dlg.setWindowTitle("一键完成")
        dlg.setMinimumWidth(460)
        lay = QVBoxLayout(dlg)
        head = QLabel("将对《%s》执行：" % str(getattr(t, "title", ""))[:40])
        head.setWordWrap(True)
        lay.addWidget(head)
        info = QLabel("作业形式：%s　　当前：%s"
                      % (tt.label, self._stage_text(t)))
        info.setObjectName("detail")
        lay.addWidget(info)
        lay.addSpacing(6)
        lay.addWidget(QLabel("最后一步怎么做？"))
        rb_staged = QRadioButton("到提交前停下，我自己确认")
        rb_staged.setToolTip("执行：%s\n停下后可以核对答案，再点「回填并提交」" % staged_chain)
        rb_staged.setChecked(True)
        rb_auto = QRadioButton("全自动提交（不可撤销）")
        rb_auto.setToolTip("执行：%s\n不再弹答案审查" % auto_chain)
        lay.addWidget(rb_staged)
        lay.addWidget(rb_auto)
        note = QLabel("· 停下这一档会在提交前弹出答案审查（可在设置里关）。\n"
                      "· 全自动这一档不弹审查，直接提交，提交后通常不可修改。")
        note.setObjectName("detail")
        note.setWordWrap(True)
        lay.addWidget(note)
        lay.addSpacing(6)
        row = QHBoxLayout()
        row.addStretch(1)
        b_ok = QPushButton("开始")
        b_ok.setProperty("accent", True)
        b_ok.clicked.connect(dlg.accept)
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(dlg.reject)
        row.addWidget(b_ok)
        row.addWidget(b_cancel)
        lay.addLayout(row)
        if not dlg.exec():
            return None
        return self.AUTO_SUBMIT if rb_auto.isChecked() else self.STOP_BEFORE_SUBMIT

    def _one_click_auto(self, t):
        """全自动：一条龙跑完（含提交/上传），**不弹答案审查**。"""
        tt = self._task_type(t)
        # 报告/上传类：一键完成已不存在，固定打开详情窗。
        if tt in (TaskType.LAB_REPORT, TaskType.UPLOAD):
            self._open_report_task_dialog(t)
            return
        chain = self._one_click_chain(t, tt, False)
        self._append_log("一键完成（全自动）《%s》：%s" % (str(t.title)[:20], chain))
        self._job_start("正在一键完成《%s》…\n%s" % (str(t.title)[:20], chain))

        def done(ok, res):
            # 注意：job 层的 ok 只表示"任务没崩"，**不等于业务成功**。
            # one_click_task 里有步骤失败时会返回 {"ok": False, "errors": [...]}，
            # 因此这里必须同时看 res["ok"]，否则"分步失败"会被误报成成功。
            #
            # 本回调经 `HomeworkAPI` 的投递器**排回 GUI 线程**执行
            # （见 `_dispatch_to_gui`）：以前这里有 QMessageBox 直接跑在 worker 线程里，
            # 属于"非 GUI 线程碰 Qt 控件"——自动化跑完那一刻**闪退**的元凶之一。
            biz_ok = (not isinstance(res, dict)) or (res.get("ok") is not False)
            if ok and biz_ok and isinstance(res, dict):
                steps = res.get("steps") or []
                txt = " · ".join("%s%s%s" % (s.get("name", ""),
                                             "" if s.get("ok") else "（未成功）",
                                             (" %.1fs" % s["elapsed"]) if s.get("elapsed") else "")
                                 for s in steps)
                self.bus.done.emit(True, "一键完成：%s" % txt)
                # 「查看结果」以前只传标签、回调传 None → Banner 不画按钮 →
                # 用户"完成时根本没法点开看日志"。现在挂一个真动作。
                self.bus.finish.emit(
                    "一键完成：《%s》" % str(t.title)[:24],
                    "已执行：%s" % txt, "查看日志", self._focus_log)
            elif isinstance(res, dict) and res.get("errors"):
                errs = res.get("errors") or []
                self.bus.done.emit(False, "部分完成：" + "；".join(errs[:2]))
                self.bus.finish.emit(
                    "一键完成部分完成：《%s》" % str(t.title)[:24],
                    "以下步骤没成功：\n" + "\n".join(errs[:6])
                    + "\n\n其它步骤已完成，可右键分步重试。",
                    "查看日志", self._focus_log)
            else:
                self.bus.done.emit(False, "一键完成失败: %s" % str(res))
                self.bus.finish.emit(
                    "一键完成失败：《%s》" % str(t.title)[:24],
                    str(res), "查看日志", self._focus_log)
        self.api.one_click_task(t.task_id, stop_before_submit=False, on_done=done)

    # `_one_click_staged` / `_one_click_staged_doc` / `_staged_doc_done`
    # 已移入 `ui/mixins/solving.py`（SolvingMixin）——它们是"按类型选哪条链路"
    # 的判定与分发，与 `_next_action_key` 同域；顺带守住 main_window.py 的行数线。

    def _m_classify_all(self):
        """菜单入口：重新识别全部作业形式（按钮已撤，默认是扫描后全自动）。"""
        self._auto_classify_all()

    def _m_one_click(self):
        """菜单入口：对当前选中任务一键完成（弹窗里选提交政策）。"""
        t = self._current_task()
        if t is None:
            self._no_task_hint()
            return
        self._one_click_prompt(t)

    def _auto_classify_all(self):
        """扫描后自动识别全部作业的形式（打开页面采样）。"""
        tasks = list(getattr(self, "_tasks", None) or [])
        if not tasks:
            self._no_task_hint()
            return
        if self._interactive():
            r = QMessageBox.question(
                self, "重新识别作业形式",
                "将逐个打开 %d 个作业页面，重新判断它是实验报告 / 选择 / 填空 / 上传…\n\n"
                "**已识别过的也会重新判**（识别规则改过之后就该点这个）；\n"
                "你手动改过的类型不会被覆盖。较慢，约 %d 秒。\n\n继续？"
                % (len(tasks), max(5, len(tasks) * 3)),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
            if r != QMessageBox.Yes:
                return
        self._job_start("正在识别作业形式（会打开每个作业页，较慢）…")

        def done(ok, res):
            if ok and isinstance(res, dict):
                self.bus.done.emit(True, "识别完成：纠正 %d 个" % res.get("changed", 0))
                self._reload_table()
                self.bus.finish.emit(
                    "作业形式识别完成",
                    "检查 %d 个，纠正 %d 个，失败 %d 个。\n"
                    "表格「形式」列已更新；任意一行右键可看对应操作。"
                    % (res.get("checked", 0), res.get("changed", 0),
                       res.get("failed", 0)),
                    "知道了", None)
            else:
                self.bus.done.emit(False, "识别失败: %s" % str(res))
        # only_unknown=False：这是"重新识别"，已识别过的也要按新规则重判
        self.api.auto_classify_tasks(only_unknown=False, on_done=done)

    def _safe_call_fn(self, fn):
        """调用一个无参可调用对象，异常只记日志。"""
        try:
            fn()
        except Exception as e:
            self._append_log("操作出错: " + str(e))
            # 只写日志是不够的：用户点完菜单，菜单关了、表格没动、日志区
            # 可能根本没在看 —— 观感就是"我点了，但什么也没发生"，
            # 与这次"改类型没生效"的报障形态一模一样。状态栏必须出声。
            try:
                self._show_status("操作失败：%s（详见日志）" % str(e)[:80], 8000)
            except Exception:
                pass

    def _change_task_type(self, t):
        labels = [tt.label for tt in TaskType]
        # 预选值同样走 `_task_type(t)` 唯一入口：读 `t.type_label`（DB 列）的话，
        # 库里列是 unknown 而实际认成 choice 的行，弹框会预选"未知"，
        # 用户一确认就把**对的类型改错**（把选择/简答写成未知）。
        _cur_tt = self._task_type(t)
        cur = "—" if _cur_tt == TaskType.UNKNOWN else _cur_tt.label
        if cur == "—":
            cur = TaskType.UNKNOWN.label
        idx = labels.index(cur) if cur in labels else 0
        label, ok = QInputDialog.getItem(
            self, "修改类型", "选择任务类型（手动指定优先于自动分类）:",
            labels, idx, False)
        if not ok:
            return
        tt = next((x for x in TaskType if x.label == label), None)
        if tt is not None:
            self._set_task_type(t, tt)

    # ---------- P2-5：统一通知渠道 + 通知中心 ----------
    def _notify(self, title: str, msg: str, task_id: str = "", toast: bool = True):
        """统一通知入口：进通知中心（最近 50 条）+ 托盘气泡（点击可跳任务）+ 状态栏角标。

        toast=False 用于"系统通知已经由别处发过"的场景（避免同一件事弹两次）：
        只进通知中心/未读角标，不再发系统气泡。
        """
        try:
            self._notifications.append({
                "ts": time.strftime("%H:%M:%S"), "title": str(title),
                "msg": str(msg), "task_id": str(task_id or "")})
            del self._notifications[:-50]
        except Exception:
            pass
        # 主窗口内可见的未读角标（原先只有托盘点得到，主窗口里看不到）
        try:
            self._unread += 1
            self._refresh_notify_badge()
        except Exception:
            pass
        if toast and getattr(self, "tray", None):
            try:
                self.tray.show_message(str(title), str(msg), str(task_id or ""))
            except Exception:
                pass

    def _refresh_notify_badge(self):
        """把未读数带在**齿轮菜单里那项**的文字上（`通知中心… (3)`）。

        状态栏那个常显「通知中心」按钮已撤（用户："没必要占位置"）：
        入口本来就在齿轮菜单（唯一总入口）与托盘菜单里，
        未读数作为角标挂在菜单项上即可——不占常驻版面，也不会两处入口重复。
        """
        try:
            n = int(getattr(self, "_unread", 0))
            total = len(getattr(self, "_notifications", []) or [])
            a = None
            try:
                a = self.action("cmd:_show_notifications")
            except Exception:
                a = None
            if a is not None:
                a.setText("通知中心…" if n <= 0 else "通知中心… (%d)" % n)
                a.setToolTip("最近 %d 条通知；未读 %d 条。点开可回看并跳到对应任务。"
                             % (total, n))
        except Exception:
            pass

    def _show_notifications(self):
        """通知中心：最近 50 条可回看，双击/点『跳转』到对应任务（P2-5）。"""
        try:
            self._unread = 0
            self._refresh_notify_badge()
            dlg = NotificationCenterDialog(self._notifications, self._goto_task, self)
            dlg.exec()
        except Exception as e:
            self._append_log("通知中心显示出错: " + str(e))

    def _on_pause_watch(self, on: bool):
        """托盘『暂停监视』开关（P2-5）。"""
        if self.api.pause_status_watch(bool(on)):
            self._append_log("已暂停状态监视（托盘可恢复）" if on else "已恢复状态监视")
        else:
            self._append_log("暂停监视失败")

    # ---------- P3：窗口几何/分栏/筛选/排序持久化 ----------
    @staticmethod
    def _ui_persist_enabled() -> bool:
        """offscreen（测试）下默认不读写 QSettings，避免测试互污染用户配置；
        测试可设 DSH_UI_PERSIST=1 显式开启（tests/test_persist_ui.py）。"""
        import os as _os
        if _os.environ.get("DSH_UI_PERSIST") == "1":
            return True
        try:
            from PySide6.QtGui import QGuiApplication
            return QGuiApplication.platformName() != "offscreen"
        except Exception:
            return True

    def _save_split_now(self):
        """拖动分隔条时立刻记住比例（日志收起状态下不覆盖，存"展开时"的比例）。"""
        try:
            if not bool(getattr(self, "_log_open", True)):
                return
            sz = list(self.main_split.sizes())
            if len(sz) == 2 and sum(sz) > 0:
                self._split_sizes = sz
                if self._ui_persist_enabled() and getattr(self, "_qs", None) is not None:
                    self._qs.setValue("split_sizes", sz)
        except Exception:
            pass

    def _save_settings(self):
        if not self._ui_persist_enabled():
            return
        try:
            qs = self._qs
            qs.setValue("geometry", self.saveGeometry())
            qs.setValue("log_open", bool(getattr(self, "_log_open", True)))
            try:
                _sz = list(self.main_split.sizes())                 # 列表/日志占比
                if not bool(getattr(self, "_log_open", True)):
                    # 收起状态下的 sizes 是"被压扁"的，存它会让下次启动也扁着
                    _sz = list(getattr(self, "_split_sizes", None) or _sz)
                qs.setValue("split_sizes", _sz)
            except Exception:
                pass
            try:
                hh = self.table.horizontalHeader()
                qs.setValue("sort_section", int(hh.sortIndicatorSection()))
                qs.setValue("sort_order",
                            1 if hh.sortIndicatorOrder() == Qt.DescendingOrder else 0)
            except Exception:
                pass
            try:
                # 列宽也要记住：用户手动排好的版面，"关掉再开"就该还在
                # （这是"调了没用"的另一半——之前只有几何/排序/分隔条被存）。
                _cw = self._col_widths()
                if _cw:
                    qs.setValue("col_widths", _cw)
            except Exception:
                pass
        except Exception:
            pass

    def _restore_settings(self):
        if not self._ui_persist_enabled():
            return
        try:
            qs = self._qs
            geo = qs.value("geometry")
            if geo is not None:
                self.restoreGeometry(geo)
            try:
                sz = qs.value("split_sizes")
                self._split_sizes = [int(x) for x in (sz or []) if str(x).isdigit()]
            except Exception:
                self._split_sizes = []
            raw = qs.value("log_open", True)
            # QSettings 在各平台可能回字符串，统一按"真值表"解析
            self._log_open_pref = str(raw).strip().lower() not in ("0", "false", "no", "")
            if str(raw).strip() == "":
                self._log_open_pref = True     # 没存过 → 默认展开
            sec = qs.value("sort_section")
            order = qs.value("sort_order", 0)
            if sec is not None:
                try:
                    from PySide6.QtCore import Qt as _Qt
                    o = _Qt.DescendingOrder if int(order) == 1 else _Qt.AscendingOrder
                    self.table.horizontalHeader().setSortIndicator(int(sec), o)
                except Exception:
                    pass
            # 列宽：存过就沿用（套不上/列数变了就保持默认，见 _apply_col_widths）
            self._apply_col_widths(qs.value("col_widths"))
        except Exception:
            pass

    def _quit(self):
        self._save_settings()   # P3
        self.api.shutdown()
        QApplication.instance().quit()

    # 关闭窗口（点叉）时做什么：**唯一取值来源**（设置页的下拉也用它，文案不会走样）
    #   键 → (下拉里的文案, 说明)
    CLOSE_ACTION_CHOICES = (
        ("tray", "最小化到托盘（继续后台运行）",
         "关闭窗口后程序留在系统托盘，提醒/状态监视继续工作；点托盘图标可再打开。"),
        ("exit", "直接退出程序",
         "关闭窗口即结束程序，提醒与状态监视同时停止（下次开机自启仍会拉起）。"),
        ("ask", "每次询问",
         "每次关闭都弹一次确认（首次使用时也是这一档）。"),
    )
    _CLOSE_ACTION_DEFAULT = "ask"

    def _close_action(self) -> str:
        """点叉时的行为（**认不出的值一律回落到默认**，配置被手改坏也不炸）。

        兼容旧键 `ui.tray_hint_done`：老版本只记住"不再提示"，而勾了之后的实际
        行为就是**静默进托盘**——所以老用户升级后行为不变，不会突然又开始弹窗。
        """
        try:
            v = str(self.api.get_setting("ui", "close_action", default="") or "")
        except Exception:
            v = ""
        if v in dict((k, 1) for k, _l, _t in self.CLOSE_ACTION_CHOICES):
            return v
        try:
            if bool(self.api.get_setting("ui", "tray_hint_done", default=False)):
                return "tray"
        except Exception:
            pass
        return self._CLOSE_ACTION_DEFAULT

    def _ask_close_action(self) -> str:
        """「每次询问」档：弹一次确认 → "tray" / "exit"；勾了记住就存成设置。"""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("最小化到托盘")
        box.setText("关闭窗口后程序将最小化到托盘继续运行（提醒/状态监视继续工作）。")
        cb = QCheckBox("记住我的选择（以后不再询问）")
        box.setCheckBox(cb)
        b_tray = box.addButton("最小化到托盘", QMessageBox.AcceptRole)
        box.addButton("直接退出", QMessageBox.RejectRole)
        box.exec()
        choice = "tray" if box.clickedButton() is b_tray else "exit"
        if cb.isChecked():
            try:
                self.api.set_setting("ui", "close_action", choice)
                self.api.save_config()
            except Exception:
                pass
        return choice

    def closeEvent(self, e):
        # 点叉的行为由设置决定：最小化到托盘 / 直接退出 / 每次询问
        e.ignore()
        self._save_settings()   # P3：关闭到托盘也记忆几何/筛选/排序
        action = self._close_action()
        if action == "ask":
            action = self._ask_close_action()
        if action == "exit":
            self._quit()
            return
        self.hide()
        # 刻意不通知：最小化是用户主动动作，弹气泡纯属打扰
