# -*- coding: utf-8 -*-
"""界面入口必须如实反映配置（防止"显示隐藏、实际却相反"这类回归）。

## 背景（真实事故）

界面改版曾把若干控件收进不可见区（"幽灵控件"），而创建逻辑是**无条件重建**：

    win.chk_show_browser = QCheckBox("显示浏览器")     # 覆盖！

这会换掉 `_build()` 里刚按配置设好状态、且已连好信号的**那个对象**，后果：
勾选框显示"隐藏"而配置是"显示" → 浏览器照样弹出来；`chk_review` 被重置为未勾选
→ 配置里的"提交前审查"被静默关掉（等于不核对答案就提交，功能级损害）。

后来给这些影子控件加了一堆"只创建缺失的、不覆盖已存在的"规则来兜——
但根因是**根本不该有影子控件**。前后端分离重构第 1 步把它们整层删除后，
"配置 → 行为"变成一条直接的、可测的线。

## 本测试锁定

A. 可见性偏好在**看得见的入口**（齿轮菜单 + 设置对话框）上与真实状态一致；
B. 改那个入口真的会写回后端；
C. **影子控件不得复活**（回归护栏：列出全部已删除名字逐个断言不存在）；
D. 原先靠影子控件承载的两个偏好（提交前审查 / 启动自动扫描）**直接读配置**，
   改配置立刻改变行为——不再有"控件状态 vs 配置"两份真相。
"""
from __future__ import annotations
import os
import sys
import pathlib

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)[:200]) if detail and not cond else ""))


# 已被删除的影子控件（v3 导航/页面栈/详情区/统计卡/兼容按钮/不可见勾选框/筛选框）
REMOVED_SHADOWS = (
    "btn_solve", "btn_check", "btn_fill", "btn_go", "btn_report", "btn_submit",
    "btn_view", "btn_refresh", "btn_page_action", "btn_next", "btn_cancel",
    "btn_materials", "btn_attach", "btn_shot", "btn_server", "btn_manual",
    "btn_settings", "btn_tpl", "btn_notify", "btn_storage",
    "chk_show_browser", "chk_auto_scan", "chk_review",
    "nav", "nav_items", "pages", "page_index", "detail", "detail_body",
    "btn_detail_toggle", "lbl_hint", "breadcrumb", "page_title", "page_sub",
    "stat_cards", "filter_box", "type_box", "split",
    "ov_summary", "rp_list", "rp_hint", "rp_recent",
)


def main():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from plugins.controller.service import Controller
    import ui.main_window as mwmod
    from ui.main_window import MainWindow
    from backend import HomeworkAPI
    from kernel.models import Task, TaskType, TaskStatus

    ctrl = Controller()
    try:
        win = MainWindow(HomeworkAPI(ctrl))
        win.show()
        for _ in range(6):
            app.processEvents()

        print("== A. 可见性偏好：设置是唯一入口，且与真实状态一致 ==")
        # 改版（用户取舍）：齿轮里那个开关删了 —— 同一偏好两个入口是混乱之源。
        check("齿轮里不再重复放可见性开关", not hasattr(win, "act_show_browser"))
        from ui.settings import SettingsDialog
        dlg = SettingsDialog(ctrl.cfg, api=HomeworkAPI(ctrl))
        check("设置对话框含浏览器可见性勾选框", hasattr(dlg, "show_browser"))
        if hasattr(dlg, "show_browser"):
            check("设置里的值也与真实可见性一致",
                  dlg.show_browser.isChecked() == ctrl.browser_visible(),
                  "设置=%s 实际=%s" % (dlg.show_browser.isChecked(),
                                      ctrl.browser_visible()))

        print("== B. 改设置 → 落盘 browser.headless ==")
        from ui.settings import SettingsDialog as _SD
        dlg2 = _SD(ctrl.cfg, api=HomeworkAPI(ctrl))
        before = bool(ctrl.cfg.get("browser", "headless", default=True))
        dlg2.show_browser.setChecked(not dlg2.show_browser.isChecked())
        dlg2._save()
        after = bool(ctrl.cfg.get("browser", "headless", default=True))
        check("勾选框 ↔ headless 取反写回", after != before,
              "before=%s after=%s" % (before, after))

        print("== C. 影子控件不得复活（回归护栏）==")
        alive = [n for n in REMOVED_SHADOWS if hasattr(win, n)]
        check("全部影子控件都不存在（%d 个）" % len(REMOVED_SHADOWS),
              not alive, alive)
        check("但动作一个都没少（动作表 >=20）", len(win.action_names()) >= 20,
              len(win.action_names()))

        print("== D. 偏好直接读配置（单一真相）==")
        now = 1.7e9
        t = Task(task_id="cfg1", course_name="c", title="t", stage="answered",
                 task_type=TaskType.CHOICE, status=TaskStatus.NOT_STARTED,
                 deadline_ts=now + 3600)
        # D1：提交前审查 —— 关掉它就不该弹核对框
        opened = []

        class FakeDlg:
            def __init__(self, *a, **k):
                opened.append(1)

            def exec(self):
                return 0

        orig_dlg = mwmod.AnswerReviewDialog
        mwmod.AnswerReviewDialog = FakeDlg
        # 核对框的构造现在发生在 ui/mixins/solving.py（重构第 2 步拆分），
        # 替换点要跟着方法走，否则弹的是真对话框（测试会卡死）。
        import ui.mixins.solving as _sol
        _sol.AnswerReviewDialog = FakeDlg
        try:
            ctrl.cfg.set("solver", "review_before_submit", False)
            win._review_answers(t, [], show_finish=False)
            check("关掉『提交前审查』→ 不弹核对框", not opened, opened)
            ctrl.cfg.set("solver", "review_before_submit", True)
            win._review_answers(t, [], show_finish=False)
            check("打开『提交前审查』→ 弹核对框", bool(opened), opened)
        finally:
            mwmod.AnswerReviewDialog = orig_dlg
            _sol.AnswerReviewDialog = orig_dlg

        # D2：启动自动扫描 —— 关掉它就不该自动跑流程
        # 改版：原因只写日志，**不再占统计位**（lbl_stat 是常驻计数的位子；
        # 过程说明的家是日志列头那行 + 运行日志）。
        ctrl.cfg.set("startup", "auto_scan", False)
        win.lbl_stat.setText("")
        win._auto_start()
        app.processEvents()
        check("关掉『启动自动扫描』→ 不自动扫描",
              "已跳过" in win.log.toPlainText(), win.log.toPlainText()[-80:])
        check("并给出可读原因（不是静默什么都不做）",
              "关闭了启动自动扫描" in win.log.toPlainText(), win.log.toPlainText()[-80:])
        check("统计位不被过程说明顶掉（仍由计数占用）",
              "已跳过" not in win.lbl_stat.text(), win.lbl_stat.text())
        ctrl.cfg.set("startup", "auto_scan", True)
    finally:
        try:
            ctrl.shutdown()
        except Exception:
            pass

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
