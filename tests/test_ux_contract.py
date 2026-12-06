# -*- coding: utf-8 -*-
"""交互体验回归测试（offscreen）——补上"断言内部控件"测不到的缺口。

背景：原测试套件（63 文件）大量断言 `win.btn_x.isEnabled()` 这类**内部状态**，
而这类控件恰恰是用户看不到的（幽灵按钮）。于是"测试全绿"与"好用"之间没有联系，
交互问题得以长期存活。本文件针对**用户体验契约**断言：

A. 菜单 = 唯一动作清单：逻辑分组、无重复入口、每项有快捷键或明确归属
B. 幽灵按钮已消除：菜单项直接持有状态，不再反查不可见控件
C. 列表交互：单击选中、双击执行下一步、右键菜单存在且分组
D. 非模态反馈：告警/完成不再弹模态框，改为横幅；横幅可关闭
E. 告警可清除（原实现只写不删，行会红到重启）
F. 「下一步」文案与实际动作同源（原实现各判一次，可能说一套做一套）
G. 弹窗数量上限：生成报告全程只弹一个确认框（原来是多个 + while True 无限循环）
H. 无"幽灵交互"：界面上每个可见按钮都能真的点到
"""
from __future__ import annotations
import os
import sys
import time
import pathlib
from types import SimpleNamespace

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


class FakeCfg:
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


class StubCtrl:
    def __init__(self):
        self.cfg = FakeCfg()
        self.llm = SimpleNamespace(ready=False)
        self.reminder = SimpleNamespace(test_notify=lambda: True)
        self.on_status_change = None
        self.on_watch_log = None
        self.on_browser_visible = None
        self.busy = False
        self.cancelled = 0

    def is_busy(self):
        return self.busy

    def task_progress(self, task_id):
        return (0, 0)

    def start_status_watch(self):
        pass

    def load_cached_tasks(self):
        return []

    def cancel(self):
        self.cancelled += 1
        return 0

    def list_materials(self, task):
        return []


def _menus(win):
    """{菜单名: [项文案]} —— 从菜单栏遍历，并持有引用防止 QMenu 被 GC。"""
    out = {}
    held = getattr(win, "_ux_held_menus", None)
    if held is None:
        held = {}
        win._ux_held_menus = held
    for a in win.top_menu().actions():
        m = a.menu()
        if m is None:
            continue
        held[a.text()] = m
        try:
            out[a.text()] = [x.text() for x in m.actions() if not x.isSeparator()]
        except RuntimeError:
            pass
    return out


def main():
    print("== 交互体验回归（offscreen）==")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from ui.main_window import MainWindow
    from ui.mixins.solving import NEXT_STEP_LABELS
    from backend import HomeworkAPI
    from kernel.models import Task, TaskType

    app = QApplication.instance() or QApplication([])
    ctrl = StubCtrl()
    win = MainWindow(HomeworkAPI(ctrl))
    win.setWindowTitle  # touch
    app.processEvents()

    # ---------- A. 菜单 = 唯一动作清单 ----------
    print("\n== A. 菜单结构与逻辑分组 ==")
    menus = _menus(win)
    # 重排后：按"动作作用在什么上"分组，「解题/报告」的分步动作收进右键菜单
    # 扁平化 + 实验清单归右键后：顶层只剩「插件」一个子菜单
    check("顶层平铺，子菜单只剩「插件」",
          sorted(menus.keys()) == ["plugins"] or len(menus) <= 1, list(menus.keys()))
    check("无重复的『文件』菜单（已并入作业）", "文件" not in menus, list(menus.keys()))
    # 同一动作不应出现在两个菜单里（入口重复是原设计的主要混乱来源）
    seen = {}
    dup = []
    for mname, items in menus.items():
        for it in items:
            if it in seen:
                dup.append((it, seen[it], mname))
            seen[it] = mname
    check("同一动作不出现在两个菜单里", not dup, dup)
    # 关键动作必须在菜单里有唯一入口
    # 扁平化后大多数动作没有子菜单，必须把顶层文案也算进来
    flat = [i for items in menus.values() for i in items]
    flat += [a.text() for a in win.top_menu().actions() if not a.isSeparator()]
    # 登录项已并入扫描（扫描自动登录），故只断言它仍在动作表里
    for want in ("扫描作业", "重新识别全部作业形式…", "刷新列表"):
        check("菜单含『%s』" % want, any(want in t for t in flat), flat[:6])
    # 分步动作**不再进全局菜单**（它们是按作业形式给的，在右键菜单里），
    # 但动作本身必须在（快捷键 Ctrl+1..4 / Ctrl+G / Ctrl+U 靠它）
    for key in ("_on_solve", "_on_check", "_on_fill", "_on_go", "_on_report", "_on_submit"):
        check("分步动作 %s 仍在（只是不在菜单里）" % key, win.action(key) is not None)

    # ---------- B. 幽灵按钮已消除 ----------
    print("\n== B. 状态权威在菜单（不再反查不可见控件）==")
    check("菜单动作表存在且足够大", len(getattr(win, "_menu_actions", {})) >= 20,
          len(getattr(win, "_menu_actions", {})))
    ta = win._menu_actions.get("cmd:_on_solve")
    check("关键动作有 QAction", ta is not None)
    # 禁用时不能触发（Qt 语义），且必须给出原因
    _real_current = win._current_task
    win.table.setCurrentCell(-1, -1)
    win._current_task = lambda: None
    win._update_actions()
    app.processEvents()
    check("无选中→自动作答置灰", not ta.isEnabled())
    check("置灰带原因 tooltip", bool(ta.toolTip()), ta.toolTip())
    win._current_task = _real_current      # 还原，避免污染后续用例

    # ---------- C. 列表交互 ----------
    print("\n== C. 列表 单击/双击/右键 ==")
    now = time.time()
    tl = [Task(task_id="r%d" % i, course_name="课%d" % i, title="作业%d" % i,
               stage="", deadline_ts=now + (i + 1) * 3600) for i in range(3)]
    win._tasks = tl
    win._reload_table()
    app.processEvents()
    check("表格有 7 列（课程/标题/类型/状态/进度/剩余/截止）", win.table.columnCount() == 7,
          win.table.columnCount())
    check("剩余时间与截止时间两列并存",
          [win.table.horizontalHeaderItem(i).text() for i in (5, 6)]
          == ["剩余时间", "截止时间"],
          [win.table.horizontalHeaderItem(i).text() for i in (5, 6)])
    check("截止时间列显示具体时间（不是只有剩余）",
          win.table.item(0, 6).text().count(":") == 1
          and win.table.item(0, 6).text()[:4].isdigit(),
          win.table.item(0, 6).text())
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QAbstractItemView
    check("右键菜单策略=自定义",
          win.table.contextMenuPolicy() == Qt.CustomContextMenu, win.table.contextMenuPolicy())
    check("选择行为=整行",
          win.table.selectionBehavior() == QAbstractItemView.SelectRows)
    check("双击已接处理函数", win._on_row_double_clicked is not None)
    # 双击 = 执行「下一步」
    hit = []
    win._on_next_step = lambda: hit.append(1)
    win.table.setCurrentCell(0, 0)
    win._on_row_double_clicked(win.table.item(0, 0))
    app.processEvents()
    check("双击行→执行下一步", hit == [1], hit)

    # ---------- D. 非模态反馈 ----------
    print("\n== D. 告警/完成走非模态横幅 ==")
    win._interactive = staticmethod(lambda: True)
    import ui.main_window as MW
    modal_calls = []
    orig_warn, orig_info, orig_exec = MW.QMessageBox.warning, MW.QMessageBox.information, MW.QMessageBox.exec
    MW.QMessageBox.warning = staticmethod(lambda *a, **k: modal_calls.append("warning"))
    MW.QMessageBox.information = staticmethod(lambda *a, **k: modal_calls.append("info"))
    MW.QMessageBox.exec = lambda self: modal_calls.append("exec")
    try:
        win._on_alert("提交可能未成功", "critical", "r0")
        app.processEvents()
        check("告警不弹模态框", not modal_calls, modal_calls)
        check("告警出横幅", win.banner_host.count() >= 1, win.banner_host.count())
        bn = win.banner_host.itemAt(0).widget()
        check("告警横幅可关闭", bn.btn_close is not None)

        modal_calls.clear()
        win._finish("作答完成", "已生成 3 题答案", "下一步：核对答案", lambda: None)
        app.processEvents()
        check("任务完成不弹模态框", not modal_calls, modal_calls)
        check("完成横幅带动作按钮",
              win.banner_host.count() >= 1
              and win.banner_host.itemAt(0).widget().btn_action is not None)
        # 横幅可关闭且不残留
        n0 = win.banner_host.count()
        win.banner_host.itemAt(0).widget().dismiss()
        app.processEvents()
        check("横幅关闭后移除", win.banner_host.count() == n0 - 1,
              (n0, win.banner_host.count()))
    finally:
        MW.QMessageBox.warning, MW.QMessageBox.information = orig_warn, orig_info
        MW.QMessageBox.exec = orig_exec

    # ---------- E. 告警可清除 ----------
    print("\n== E. 告警可清除（原实现只写不删）==")
    win._alerts = {"r0": "warn"}
    win._reload_table()
    win._clear_alert("r0")
    app.processEvents()
    check("单条告警可清除", "r0" not in win._alerts, win._alerts)
    win._alerts = {"r0": "warn", "r1": "critical"}
    win._clear_all_alerts()
    check("全部告警可清除", not win._alerts, win._alerts)
    # 底部行底色不应是告警红
    from PySide6.QtGui import QColor
    bg = win.table.item(0, 0).background().color()
    check("清除后行不再标红", bg != QColor("#FFCDCD") and bg != QColor("#FFCDD2"), bg.name())

    # ---------- F. 下一步文案与动作同源 ----------
    print("\n== F. 「下一步」文案与实际动作同源 ==")
    for stage, key in (("", "solve"), ("answered", "check"), ("checked", "fill"),
                       ("filled", "go"), ("submitted_pending", "wait"),
                       ("platform_done", "done")):
        t = Task(task_id="s", course_name="c", title="x", stage=stage,
                 deadline_ts=time.time() + 999)
        check("阶段 %s → %s" % (stage or "(空)", key),
              win._next_action_key(t) == key, win._next_action_key(t))
    # 曾经的 bug：doc_path 有值但文件不存在 → 提示"上传"、实际"生成报告"
    t = Task(task_id="d", course_name="c", title="r", stage="",
             deadline_ts=time.time() + 999)
    t.task_type = TaskType.LAB_REPORT
    t.extra = {"doc_path": r"C:\definitely\missing\x.docx"}
    k = win._next_action_key(t)
    hint = win._next_step(t)
    # 核心断言：**绝不能**因为 doc_path 有值就说"上传文档"（文件根本不存在）。
    # 具体落到哪一步取决于有没有实验数据：没有 → 先"做实验"；有 → "生成报告"。
    # 所以这里断言"不是 submit_doc"，而不是钉死某一个具体步骤。
    check("文档缺失时绝不谎报『上传文档』", k != "submit_doc", k)
    check("报告类下一步固定为「打开作业详情」", k == "detail", k)
    check("文案与实际动作不可能分歧（同源于 _next_action_key）",
          win._next_step(t) == NEXT_STEP_LABELS[k])

    # ---------- G. 弹窗数量上限 ----------
    print("\n== G. 报告类不再由本程序生成（2026-12-06）==")
    import inspect
    src = inspect.getsource(MainWindow._on_report)
    check("_on_report 里没有 while True 循环", "while True" not in src,
          "仍有无限循环")
    check("_on_report 不再调用模型生成报告",
          "gen_lab_report" not in src and "gen_report" not in src, src[:200])
    check("_on_report 把报告类引导到作业详情窗",
          "_open_report_task_dialog" in src, src[:200])
    check("旧的连环确认框已移除",
          not hasattr(MainWindow, "_confirm_report_materials"))

    # ---------- H. 无幽灵交互 ----------
    print("\n== H. 可见按钮都能真的响应 ==")
    # 界面上真实进入布局的按钮必须可用（不是只创建了对象）。
    # 原先这里还检查 btn_next/btn_refresh/btn_view/btn_cancel —— 那四个是
    # "造出来给测试看的"影子按钮，重构第 1 步已删除，功能改由动作表承载。
    for nm in ("btn_sb_settings", "lbl_log_title", "btn_run_cancel"):
        w = getattr(win, nm, None)
        check("界面按钮 %s 存在且有父容器" % nm,
              w is not None and w.parent() is not None, nm)
    check("影子按钮不会复活",
          not any(hasattr(win, n) for n in
                  ("btn_next", "btn_refresh", "btn_view", "btn_cancel", "btn_page_action")))
    # 被删掉的那些动作，能力必须仍在动作表里（删的是空壳，不是功能）
    for key in ("_on_scan", "_on_view_task", "_on_cancel", "_m_attach"):
        check("动作 %s 仍在动作表（功能没跟着空壳一起删）" % key,
              win.action(key) is not None)
    # 通知中心入口在齿轮菜单里；未读数作为角标带在菜单项文字上
    # （状态栏那个常显按钮已撤：用户"没必要占用位置"）
    _na = win.action("cmd:_show_notifications")
    check("通知中心入口在齿轮菜单里", _na is not None)
    win._unread = 0
    win._refresh_notify_badge()
    check("无未读时菜单项不带数字", "(" not in _na.text(), _na.text())
    win._notify("标题", "内容", "")
    app.processEvents()
    check("有未读时菜单项带数字角标", "(1)" in _na.text(), _na.text())
    check("状态栏不再有常显通知按钮", not hasattr(win, "btn_notify_center"))

    # ---------- I. v3 设计系统 ----------
    print("\n== I. 设计系统 token 化（「不精致」多半来自不一致）==")
    from ui.style import T, QSS
    check("存在设计 token 类 T", T is not None)
    # 颜色必须集中：QSS 里不该再出现裸十六进制（token 之外的颜色）
    import re as _re
    _hex = _re.findall(r"#[0-9a-fA-F]{6}", QSS)
    _tok_vals = {v for k, v in vars(T).items()
                 if not k.startswith("_") and isinstance(v, str) and v.startswith("#")}
    _stray = sorted({h.lower() for h in _hex} - {v.lower() for v in _tok_vals})
    check("QSS 未大量散落硬编码颜色（<=12 个例外）", len(_stray) <= 12,
          "%d 个: %s" % (len(_stray), _stray[:8]))
    check("间距为 4 的倍数", all(int(getattr(T, n)) % 4 == 0
                                 for n in ("S1", "S2", "S3", "S4", "S5", "S6")))
    check("字号递增且齐全", T.FS_XS < T.FS_SM < T.FS_BASE < T.FS_MD < T.FS_LG < T.FS_XL)
    check("主色只有一档强调色", QSS.count('accent="true"') >= 1)
    # 关键部件样式必须存在（防"某个控件没样式 → 透出系统色"）
    for _sel in ("QFrame#nav", "QPushButton#navItem", "QFrame#card",
                 "QFrame#banner", "QTableWidget", "QMenu", "QScrollArea"):
        check("QSS 含 %s" % _sel, _sel in QSS)

    # ---------- J. 动作清单（前端唯一可编程入口）----------
    # 这里原先断言的是 v3 的"左导航容器 / 页面标题 / 4 张统计卡"——那些控件
    # 在 v5 被撤掉了，却作为不可见的影子对象留着让旧断言过。现在改为断言
    # **真正存在于界面上的东西**：动作表（菜单 QAction）与状态栏统计。
    print("\n== J. 动作清单与状态栏统计 ==")
    names = win.action_names()
    check("动作表成规模（>=20）", len(names) >= 20, "%d 个: %s" % (len(names), names[:6]))
    check("动作表键格式统一（cmd:）", all(k.startswith("cmd:") for k in names),
          [k for k in names if not k.startswith("cmd:")][:5])
    check("核心动作齐全（顶层平铺 + 动作表）",
          all(win.action(k) is not None for k in
              ("_on_scan", "_on_solve", "_on_check", "_on_fill", "_on_go",
               "_on_report", "_on_submit", "_on_view_task")),
          [k for k in ("_on_scan", "_on_solve", "_on_fill") if win.action(k) is None])
    # 未选任务 → 依赖选中的动作置灰，并给出"为什么不能点"
    win.table.setCurrentCell(-1, -1)
    _saved = win._current_task
    win._current_task = lambda: None
    win._update_actions()
    app.processEvents()
    check("未选任务：自动作答置灰", not win.action_enabled("_on_solve"))
    check("置灰时给得出原因", "选择" in (win.action("_on_solve").toolTip() or ""),
          win.action("_on_solve").toolTip())
    check("未选任务：扫描仍可用（不依赖选中）", win.action_enabled("_on_scan"))
    check("禁用动作 run_action 不执行", win.run_action("_on_solve") is False)

    # 统计确实随数据变化，且落在**看得见**的状态栏上（原先是写进不可见统计卡）
    now2 = time.time()
    win._tasks = [Task(task_id="s1", course_name="c", title="t1", stage="",
                       deadline_ts=now2 + 3600),
                  Task(task_id="s2", course_name="c", title="t2", stage="platform_done",
                       deadline_ts=now2 + 100 * 3600)]
    win._current_task = _saved
    win._reload_table()
    app.processEvents()
    stat = win.lbl_stat.text()
    check("状态栏统计：总数正确", "共 2 条" in stat, stat)
    check("状态栏统计：已完成不计入待完成", "待完成 1" in stat, stat)
    check("状态栏统计：24h 内截止正确", "24h 内 1" in stat, stat)
    check("空状态在有任务时隐藏", win.empty_hint.isHidden())
    # 日志区是真的（可展开/收起），不是影子控件
    check("日志默认展开", not win.log.isHidden(), "isHidden=%s" % win.log.isHidden())
    win._show_log(True)
    app.processEvents()
    check("日志可展开", not win.log.isHidden())
    win._show_log(False)
    app.processEvents()

    # ---------- K. 布局可用性（不靠肉眼，直接量）----------
    print("\n== K. 布局度量（可读性下限）==")
    win.show()
    for _ in range(10):
        app.processEvents()
    win.resize(1180, 760)
    for _ in range(10):
        app.processEvents()
    _tw = [win.table.columnWidth(i) for i in range(6)]
    check("标题列宽足够读（>=200px，曾只有 73px）", _tw[1] >= 200, _tw)
    check("表格高度够看多行（>=200px）", win.table.height() >= 200, win.table.height())
    win._show_log(False)
    app.processEvents()
    check("可收起（不再占版面）", win.log.isHidden(), win.log.isHidden())
    win._toggle_log()
    app.processEvents()
    check("可再展开（默认就是展开的，见上）", not win.log.isHidden())
    check("日志展开后有可用高度（>=90px）", win.log.height() >= 90, win.log.height())
    win._show_log(False)
    app.processEvents()

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
