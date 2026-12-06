# -*- coding: utf-8 -*-
"""P1-2 离线测试：**动作状态机**（offscreen）。

改版说明（前后端分离·前端重构第 1 步）：
原先这里断言的是 `win.btn_solve.isEnabled()` 这类**不可见的兼容按钮**——
它们只为让旧测试过而存在，用户从来看不到。现在断言的是
`win.action("_on_solve")`——**菜单里那个真实 QAction**，
也就是用户右键/齿轮菜单里真正点的东西。

A. 动作清单：逻辑分组、无重复、标签干净；
B. 无选中 → 动作置灰（tooltip 说明原因），不弹窗；
C. 选中后按阶段启停（未作答/已作答/已核对/已生成文档）；
D. 运行态置灰触发类动作，查看/扫描不受影响；
E. 『下一步』引导文案（状态栏）与实际分发同源。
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


def check(name: str, cond: bool, detail: str = ""):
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


# 动作键 → 用户看得懂的名字（断言失败时的报错更好读）
A_SOLVE = "_on_solve"
A_CHECK = "_on_check"
A_FILL = "_on_fill"
A_GO = "_on_go"
A_SUBMIT = "_on_submit"
A_VIEW = "_on_view_task"
A_SCAN = "_on_scan"


def main():
    print("== P1-2 动作状态机/布局分组（offscreen） ==")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox
    from ui.main_window import MainWindow
    from backend import HomeworkAPI
    from kernel.models import Task, TaskType, TaskStatus

    class StubCtrl:
        def __init__(self):
            self.cfg = FakeCfg()
            self.llm = SimpleNamespace(ready=False)
            self.reminder = SimpleNamespace(test_notify=lambda: True)
            self.on_status_change = None
            self.on_watch_log = None
            self.on_browser_visible = None
            self.busy = False
            self.calls = []

        def start_status_watch(self):
            self.calls.append("start_status_watch")

        def is_busy(self):
            return self.busy

        def task_progress(self, task_id):
            return (0, 0)

        def set_browser_visible(self, visible, on_done=None):
            self.calls.append(("set_browser_visible", bool(visible)))
            if on_done:
                on_done(True, "ok")

    app = QApplication.instance() or QApplication([])
    ctrl = StubCtrl()
    win = MainWindow(HomeworkAPI(ctrl))
    app.processEvents()

    # A. 动作入口与分组
    flow = [win.action(k) for k in (A_SOLVE, A_CHECK, A_FILL, A_GO)]
    check("作答流程 4 个动作都在动作表里", all(b is not None for b in flow))
    check("动作标签无①②③④⑤编号",
          all("①" not in (a.text() or "") and "②" not in (a.text() or "")
              and "③" not in (a.text() or "") and "④" not in (a.text() or "")
              and "⑤" not in (a.text() or "")
              for a in flow + [win.action(A_SCAN)] if a is not None),
          repr([a.text() for a in flow]))
    check("已移除冗余折叠行", not hasattr(win, "tools_row") and not hasattr(win, "btn_tools"))
    tops = [a.text() for a in win.top_menu().actions() if not a.isSeparator()]
    # 扁平化后：齿轮里只有「插件」一个子菜单（实验清单归右键），
    # 其余动作平铺（用户：尽量减少子菜单数量）
    check("顶层动作已平铺（关键项都在）",
          all(any(k in t for t in tops) for k in (
              "扫描作业", "刷新列表", "重新识别全部作业形式",
              "存储管理", "使用流程", "关于")),
          tops)
    check("子菜单很少（<=1：只剩插件；实验清单已归右键）",
          sum(1 for a in win.top_menu().actions() if a.menu() is not None) <= 1,
          [a.text() for a in win.top_menu().actions() if a.menu() is not None])
    check("菜单动作表非空", len(win.action_names()) >= 20, len(win.action_names()))
    # 影子控件不再存在（重构第 1 步：兼容按钮层已整体删除）
    check("不再有 btn_* 幽灵按钮", not hasattr(win, "btn_solve")
          and not hasattr(win, "btn_refresh") and not hasattr(win, "btn_view"))
    check("不再有不可见筛选框", not hasattr(win, "filter_box") and not hasattr(win, "type_box"))

    now = time.time()
    t0 = Task(task_id="t0", course_name="高数", title="作业A", stage="",
              deadline_ts=now + 72 * 3600)
    win._tasks = [t0]
    win._reload_table()
    app.processEvents()

    # B. 无选中 → 置灰 + 原因
    win.table.setCurrentCell(-1, -1)
    _saved_cur = win._current_task
    win._current_task = lambda: None
    win._update_actions()
    app.processEvents()
    check("无选中：自动作答置灰", not win.action_enabled(A_SOLVE))
    check("无选中：置灰附原因", "选择一个任务" in win.action(A_SOLVE).toolTip(),
          win.action(A_SOLVE).toolTip())
    check("无选中：核对置灰并提示先选任务",
          not win.action_enabled(A_CHECK)
          and "选择一个任务" in win.action(A_CHECK).toolTip())
    check("扫描不受选中影响", win.action_enabled(A_SCAN))
    win._current_task = _saved_cur

    # 弹窗消灭：直接调 handler 不弹 QMessageBox
    pops = []
    orig_info = QMessageBox.information
    QMessageBox.information = staticmethod(lambda *a, **k: pops.append(a))
    try:
        win._on_solve()
        win._on_fill()
        win._on_go()
    finally:
        QMessageBox.information = orig_info
    check("『请先选择一个任务』不再弹窗", not pops, repr(pops))
    check("改为状态栏提示", "选择一个任务" in win.lbl_msg.text(), win.lbl_msg.text())

    # C. 选中后按阶段启停
    def select(tid):
        for r in range(win.table.rowCount()):
            if win.table.item(r, 0).data(0x0100) == tid:
                win.table.setCurrentCell(r, 0)
                break
        win._on_select()   # 选同一行不触发 selection 变化，显式刷新
        app.processEvents()

    select("t0")
    check("选中后自动作答可用", win.action_enabled(A_SOLVE))
    check("未作答：核对置灰", not win.action_enabled(A_CHECK)
          and "自动作答" in win.action(A_CHECK).toolTip())
    check("未作答：回填置灰", not win.action_enabled(A_FILL)
          and "自动作答" in win.action(A_FILL).toolTip())
    check("未作答：提交置灰", not win.action_enabled(A_GO)
          and "自动作答" in win.action(A_GO).toolTip())
    check("未生成文档：上传置灰（提示先完成作答/回填）",
          not win.action_enabled(A_SUBMIT)
          and "先完成作答" in win.action(A_SUBMIT).toolTip(),
          win.action(A_SUBMIT).toolTip())
    check("下一步引导=自动作答（状态栏）",
          "下一步:自动作答" in win.lbl_msg.text(), win.lbl_msg.text())

    t0.stage = "answered"
    win._reload_table()
    app.processEvents()
    select("t0")
    check("已作答：核对可用", win.action_enabled(A_CHECK))
    check("已作答：回填可用", win.action_enabled(A_FILL))
    check("已作答：确认提交可用", win.action_enabled(A_GO))
    check("下一步=核对答案", "下一步:核对答案" in win.lbl_msg.text(),
          win.lbl_msg.text())

    t0.stage = "checked"
    win._reload_table()
    select("t0")
    check("已核对：下一步=回填网页", "下一步:回填网页" in win.lbl_msg.text(),
          win.lbl_msg.text())

    t0.stage = "filled"
    t0.extra = {"has_doc": True}
    win._reload_table()
    select("t0")
    check("已回填：下一步=确认提交", "下一步:确认提交" in win.lbl_msg.text(),
          win.lbl_msg.text())
    check("已生成文档：上传可用", win.action_enabled(A_SUBMIT))

    # D. 运行态置灰
    ctrl.busy = True
    win._update_actions()
    app.processEvents()
    check("运行中：自动作答置灰", not win.action_enabled(A_SOLVE))
    check("运行中：置灰提示运行", "运行" in win.action(A_SOLVE).toolTip(),
          win.action(A_SOLVE).toolTip())
    check("运行中：回填置灰", not win.action_enabled(A_FILL))
    check("运行中：查看仍可用", win.action_enabled(A_VIEW))
    check("运行中：扫描仍可用", win.action_enabled(A_SCAN))
    ctrl.busy = False
    win._update_actions()
    check("运行结束：自动作答恢复", win.action_enabled(A_SOLVE))

    # E. 浏览器可见性：**唯一入口是设置对话框**（偏好不该在齿轮里重复一份动作）
    check("齿轮里不再重复放可见性开关", not hasattr(win, "act_show_browser"))
    check("不再有 chk_show_browser 影子控件", not hasattr(win, "chk_show_browser"))
    # 只查"家"在不在（不构造整个对话框）：这个测试的 FakeCfg 是精简版，
    # 撑不起 9 个设置页；真正的同步语义由 test_ui_config_sync 覆盖。
    from ui.settings import SettingsDialog
    check("设置的「账号与登录」页存在（可见性偏好的家）",
          hasattr(SettingsDialog, "_account_tab"))

    # F. _next_step 映射
    for stage, want in [("", "自动作答"), ("answered", "核对答案"), ("checked", "回填网页"),
                        ("filled", "确认提交"), ("submitted_pending", "等待平台确认"),
                        ("platform_done", "无")]:
        got = win._next_step(SimpleNamespace(stage=stage))
        check("下一步(%s)→%s" % (stage or "未作答", want), got.startswith(want), got)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
