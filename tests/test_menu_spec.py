# -*- coding: utf-8 -*-
"""右键菜单「配置逻辑」回归测试（v8）。

菜单不再靠 `add()` 的顺序表达结构，而是
    ui/menu_spec.ACTIONS（动作声明） + render（六条渲染规则）
这两处。本测试锁的就是**这套逻辑本身**：

A. 配置表自洽（key 唯一、槽位合法、顶层 ≤6、不可逆动作不靠前）；
B. 按类型收放（R5：不适用就不生成，不是灰一片）；
C. 手动步骤：标题带"下一步"，下一步那一项置顶，其余保持顺序；
D. 设置子菜单：带当前值/来源，有覆盖时标题标出处数；
E. 行级动作：没告警就根本不出现（R6）；
F. 一键完成：一个入口 + 弹窗里选提交政策（**始终问、不允许记住**）；
G. 两条链路：staged=作答→审查→回填草稿；auto=一条龙不弹审查；
H. 可扩充性：新增一个实验（YAML/清单多一项）菜单自动多一项，菜单代码零改动。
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
          + (("  -- " + str(detail)[:220]) if detail and not cond else ""))


def main():
    from PySide6.QtWidgets import (QApplication, QDialog, QRadioButton)
    from PySide6.QtCore import QTimer

    app = QApplication.instance() or QApplication([])
    from kernel.models import Task, TaskType, TaskStatus
    from ui import menu_spec
    from ui.main_window import MainWindow, submenu_of
    from backend import HomeworkAPI
    from plugins.controller.service import Controller

    ctrl = Controller()
    win = MainWindow(HomeworkAPI(ctrl))

    def mk(tid="T1", tt=TaskType.CHOICE, stage="", extra=None):
        t = Task(task_id=tid, title="示例作业", course_id="c1", course_name="计算机网络",
                 url="https://example.invalid/w", status=TaskStatus.NOT_STARTED,
                 task_type=tt)
        t.extra = dict(extra or {})
        t.extra.setdefault("manual_type", tt.value)   # 固定类型，避免标题分类干扰
        t.stage = stage
        return t

    def texts(t):
        menu, _h = win.build_task_context_menu(t)
        out = []

        def walk(m):
            for a in m.actions():
                if a.isSeparator():
                    continue
                out.append(a.text())
                if a.menu() is not None:
                    walk(a.menu())
        walk(menu)
        return out, menu

    print("== A. 配置表自洽 ==")
    keys = [a.key for a in menu_spec.ACTIONS]
    check("key 唯一", len(keys) == len(set(keys)),
          [k for k in keys if keys.count(k) > 1])
    slots = {menu_spec.PRIMARY, menu_spec.STEP, menu_spec.TOP,
             menu_spec.BIN, menu_spec.META, menu_spec.MORE, menu_spec.ROW}
    check("槽位合法", all(a.slot in slots for a in menu_spec.ACTIONS),
          [a.key for a in menu_spec.ACTIONS if a.slot not in slots])
    check("步骤动作都有 run", all(a.run for a in menu_spec.ACTIONS
                                if a.slot == menu_spec.STEP))
    t = mk()
    t0, menu0 = texts(t)
    tops = [a for a in menu0.actions() if not a.isSeparator()]
    check("顶层 ≤ 6 项（R1）", len(tops) <= 6, len(tops))
    check("第一项是一键完成（R2）", "一键完成" in tops[0].text(), tops[0].text() if tops else "")
    check("两种一键完成不再并列", sum(1 for a in tops if "一键完成" in a.text()) == 1,
          [a.text() for a in tops])
    # R2：不可逆动作（提交/上传）不在最前面
    first_two = [a.text() for a in tops[:2]]
    check("不可逆动作不在前两位", not any(("提交" in x and "回填" in x) for x in first_two),
          first_two)
    check("文件里没有把菜单写死的旧结构（_TYPE_STEPS 已搬到 menu_spec）",
          not hasattr(MainWindow, "_TYPE_STEPS"))

    print("== B. 按类型收放（R5：不适用就不生成）==")
    c_txt, _ = texts(mk(tt=TaskType.CHOICE))
    check("选择题：有作答四步",
          all(any(k in x for x in c_txt) for k in ("自动作答", "核对答案", "回填网页", "提交")))
    check("选择题：没有报告/上传项",
          not any(("生成报告" in x or "上传文档" in x) for x in c_txt))
    lab_txt, _ = texts(mk(tt=TaskType.LAB_REPORT))
    check("实验报告：只有详情/下载资料/浏览器/上传报告",
          all(any(k in x for x in lab_txt) for k in
              ("作业详情", "下载资料", "浏览器中打开", "上传报告")))
    check("实验报告：没有作答项/生成报告/做实验",
          not any(k in x for x in lab_txt for k in
                  ("自动作答", "回填网页", "生成报告", "做实验")))
    unk_txt, _ = texts(mk(tt=TaskType.UNKNOWN))
    check("未知类型：第一步是识别形式", any("识别这条作业的形式" in x for x in unk_txt))
    check("未知类型：不铺作答步骤", not any("自动作答" in x for x in unk_txt))

    print("== C. 手动步骤：下一步置顶 + 标题注明 ==")
    t_ans = mk(stage="answered")
    root_ans, _h_ans = win.build_task_context_menu(t_ans)
    sub_ans = submenu_of(root_ans, "手动步骤")
    check("有手动步骤子菜单", sub_ans is not None)
    check("标题注明下一步", sub_ans is not None and "下一步：② 核对答案" in sub_ans.title(),
          sub_ans.title() if sub_ans else "")
    items = [a.text() for a in sub_ans.actions() if not a.isSeparator()] if sub_ans else []
    check("下一步那一项排第一", items and "核对答案" in items[0], items)
    check("其余保持 ①②③④ 顺序",
          [x for x in items[1:]] == ["① 自动作答", "③ 回填网页", "④ 回填并提交…"], items)
    root_new, _h_new = win.build_task_context_menu(mk(stage=""))
    sub_new = submenu_of(root_new, "手动步骤")
    check("未作答时下一步=自动作答",
          sub_new is not None and "下一步：① 自动作答" in sub_new.title(),
          sub_new.title() if sub_new else "")

    print("== D. 设置子菜单：值 + 来源 + 覆盖条数 ==")
    binsub = submenu_of(root_ans, "这条作业的设置")
    check("有『这条作业的设置』子菜单", binsub is not None)
    btxt = [a.text() for a in binsub.actions() if not a.isSeparator()] if binsub else []
    check("带当前值与来源",
          any("目标正确率" in x and ("（全局）" in x or "（默认）" in x) for x in btxt),
          btxt[:4])
    check("含清除覆盖/生效设置/全局设置",
          all(any(k in x for x in btxt) for k in ("清除这条作业", "生效设置", "完整设置")), btxt)

    print("== E. 行级动作：没告警就不出现（R6）==")
    check("无告警：菜单里没有『清除本行告警标红』",
          not any("清除本行告警" in x for x in t0))
    win._alerts = {"T1": "warn"}
    root_alert, _h_alert = win.build_task_context_menu(mk(tid="T1"))
    check("有告警：出现『清除本行告警标红』",
          any("清除本行告警" in a.text() for a in root_alert.actions()
              if not a.isSeparator()))
    win._alerts = {}

    print("== F. 一键完成：一个入口 + 弹窗里选提交政策 ==")
    tt = mk()
    check("非交互环境默认走最安全的一档（提交前停下）",
          win._ask_one_click_mode(tt) == MainWindow.STOP_BEFORE_SUBMIT)
    win._interactive = lambda: True
    got = {}

    def _answer(mode):
        def _f():
            for w in reversed(list(app.topLevelWidgets())):
                if isinstance(w, QDialog) and w.isVisible():
                    rads = w.findChildren(QRadioButton)
                    got["n_radio"] = len(rads)
                    got["labels"] = [r.text() for r in rads]
                    got["default"] = [r.text() for r in rads if r.isChecked()]
                    if mode == "auto":
                        for r in rads:
                            if "全自动" in r.text():
                                r.setChecked(True)
                        w.accept()
                    elif mode == "cancel":
                        w.reject()
                    else:
                        w.accept()
                    return
        return _f
    QTimer.singleShot(120, _answer("staged"))
    check("弹窗默认=提交前停下", win._ask_one_click_mode(tt) == MainWindow.STOP_BEFORE_SUBMIT)
    check("弹窗给出两档", got.get("n_radio") == 2, got.get("labels"))
    check("默认勾选『到提交前停下』",
          got.get("default") and "停下" in got["default"][0], got.get("default"))
    QTimer.singleShot(120, _answer("auto"))
    check("选全自动 → AUTO_SUBMIT", win._ask_one_click_mode(tt) == MainWindow.AUTO_SUBMIT)
    QTimer.singleShot(120, _answer("cancel"))
    check("取消 → None（什么都不做）", win._ask_one_click_mode(tt) is None)
    win._interactive = lambda: False

    calls = []
    real_auto, real_staged = win._one_click_auto, win._one_click_staged
    win._ask_one_click_mode = lambda t: MainWindow.AUTO_SUBMIT
    win._one_click_auto = lambda t: calls.append("auto")
    win._one_click_staged = lambda t: calls.append("staged")
    win._one_click_prompt(tt)
    check("选全自动 → 走 auto 链路", calls == ["auto"], calls)
    win._ask_one_click_mode = lambda t: MainWindow.STOP_BEFORE_SUBMIT
    win._one_click_prompt(tt)
    check("选停下 → 走 staged 链路", calls == ["auto", "staged"], calls)
    win._ask_one_click_mode = lambda t: None
    win._one_click_prompt(tt)
    check("取消 → 两条链路都不跑", calls == ["auto", "staged"], calls)
    win._ask_one_click_mode = lambda t: MainWindow.STOP_BEFORE_SUBMIT
    win._one_click_auto, win._one_click_staged = real_auto, real_staged   # 还原真链路

    print("== G. 两条链路：staged 作答→审查→回填草稿；auto 一条龙 ==")
    seq = []
    win.api.solve_task = lambda tid, on_done=None: (
        seq.append("solve"), on_done(True, {"ok": True}))[1]
    win.api.load_answers = lambda tid: []
    win.api.fill_task = lambda tid, **kw: (
        seq.append("fill(submit=%s)" % kw.get("submit")), kw.get("on_done")(True, {"ok": True}))[1]
    win.api.get_setting = lambda *a, **k: True          # review_before_submit=True

    seen = []
    try:
        win.bus.review.disconnect()
    except Exception:
        pass
    win.bus.review.connect(lambda t, a: seen.append("review"))

    t_st = mk()
    win._one_click_staged(t_st)
    check("staged：先自动作答", seq[:1] == ["solve"], seq)
    check("staged：提交前弹审查", seen == ["review"], seen)
    check("staged：审查没确认前不回填", "fill(submit=False)" not in seq, seq)
    check("staged：审查框登记了后续动作（回填钩子）",
          callable(getattr(win, "_after_review", None)))
    win._after_review()          # 模拟"审查通过"
    check("staged：审查通过后回填草稿（不提交）", "fill(submit=False)" in seq, seq)

    # 真 _review_answers 的钩子行为（打桩对话框，避开模态）
    import ui.mixins.solving as SV

    class _Dlg:
        def __init__(self, *a, **k):
            pass
        def exec(self):
            return 1
        def edited_answers(self):
            return []
    old_dlg = SV.AnswerReviewDialog
    SV.AnswerReviewDialog = _Dlg
    try:
        fired = []
        win._after_review = lambda: fired.append(1)
        win._review_answers(t_st, [])
        check("审查框确认后触发 _after_review", fired == [1], fired)
        win._after_review = lambda: fired.append(2)
        SV.AnswerReviewDialog = type("_D", (), {
            "__init__": lambda self, *a, **k: None,
            "exec": lambda self: 0, "edited_answers": lambda self: []})
        win._review_answers(t_st, [])
        check("取消审查则不触发后续（也不会静默提交）", fired == [1], fired)
    finally:
        SV.AnswerReviewDialog = old_dlg
        win._after_review = None

    seq2 = []
    win.api.one_click_task = lambda tid, **kw: (
        seq2.append("one_click(stop=%s)" % kw.get("stop_before_submit")),
        kw.get("on_done")(True, {"ok": True, "steps": []}))[1]
    seen2 = []
    try:
        win.bus.review.disconnect()
    except Exception:
        pass
    win.bus.review.connect(lambda t, a: seen2.append("review"))
    win._one_click_auto(mk())
    check("auto：一条龙（stop_before_submit=False）",
          seq2 == ["one_click(stop=False)"], seq2)
    check("auto：不弹答案审查", seen2 == [], seen2)
    check("auto 链路文案含『提交』", "提交" in win._one_click_chain(mk(), TaskType.CHOICE, False))

    print("== H. 报告型菜单：只留资料进出（2026-12-06 改版）==")
    base = [a for a in menu_spec.experiment_children(win, mk(), menu_spec.Ctx(win, mk()))]
    n_base = len(base)
    check("实验 provider 仍可独立生成 Action 列表（可扩充性保留）", n_base >= 5 and all(
        isinstance(x, menu_spec.Action) for x in base), n_base)
    all_txt, _root = texts(mk(tt=TaskType.LAB_REPORT))
    check("报告型菜单里没有「实验 ▸」",
          not any(x.strip() == "实验 ▸" for x in all_txt),
          [x for x in all_txt if "实验" in x][:6])
    check("报告型只有四个核心动作（详情/下载资料/浏览器/上传报告）",
          all(any(k in x for x in all_txt) for k in
              ("作业详情", "下载资料", "浏览器中打开", "上传报告")), all_txt)
    check("报告型不再有生成报告/做实验/关联材料/一键完成/手动步骤",
          not any(k in x for x in all_txt for k in
                  ("生成报告", "做实验", "关联材料", "一键完成", "手动步骤",
                   "上传文档", "做实验（采集真实数据）")), all_txt)
    check("报告型仍有类型修正入口", any("类型" in x for x in all_txt), all_txt)
    old_exps = win._experiments
    win._experiments = lambda: list(old_exps()) + [{
        "id": "exp_new_probe", "name": "新增实验（探针）", "order": 99,
        "environment": "local"}]
    try:
        grown = menu_spec.experiment_children(win, mk(), menu_spec.Ctx(win, mk()))
        check("YAML/实验清单加一项 → provider 就多一项",
              len(grown) == n_base + 1, (n_base, len(grown)))
        check("新项带正确的名字",
              any("新增实验（探针）" in str(x.label) for x in grown))
    finally:
        win._experiments = old_exps

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + " / ".join(FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
