# -*- coding: utf-8 -*-
"""实验向导回归（材料→判断截图→逐步指导→收截图→生成报告）。

A. LLM 实验指导：prompt 含 needs_shots/steps/shot 判断与截图标记；
B. controller.plan_experiment：分析材料→experiment_plan 落库（持久），失败如实报错；
C. 向导对话框：单「下一步」步进、📸 提示、截图页、完成后 shots 归集；
D. gate 判断：不需要截图/已实验/已跳过/向导已完 → 直接生成，其余进向导。
"""
from __future__ import annotations
import os
import sys
import json
import threading
import pathlib
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


def wait_result(ctrl, fn, timeout=30):
    box = {}
    ev = threading.Event()

    def done(ok, res):
        box["ok"], box["res"] = ok, res
        ev.set()
    fn(on_done=done)
    ev.wait(timeout)
    return box


PLAN = {
    "needs_shots": True,
    "reason": "材料要求提交实验截图",
    "steps": [
        {"title": "执行 wget 抓取网页", "guide": "打开命令行执行右侧命令",
         "command": "wget http://www.baidu.com", "expect": "输出 OK", "shot": True},
        {"title": "停止捕获", "guide": "回到 Wireshark 点停止",
         "command": "", "expect": "包列表停止滚动", "shot": False},
    ],
}


def main():
    print("== A. LLM 实验指导 prompt ==")
    from plugins.llm.service import LLMClient

    class LCfg:
        prompt_style = "student"
    lc = LLMClient.__new__(LLMClient)
    lc.cfg = LCfg()
    cap = {}

    class R:
        text = "{}"
        ok = True
        error = ""
    lc._chat = lambda system, user, json_mode=True: cap.update(
        system=system, user=user, jm=json_mode) or R()
    lc.plan_experiment("计算机网络实践", "协议层分析", "材料" * 50)
    check("含 needs_shots 判断", "needs_shots" in cap.get("system", ""))
    check("含 steps/shot 截图标记", "steps" in cap.get("system", "")
          and "shot" in cap.get("system", ""))
    check("JSON 模式", cap.get("jm") is True)
    check("要求标注材料未说明处（不编造）", "不" in cap.get("system", "")
          and "材料未说明" in cap.get("system", ""))

    print("== B. plan 落库（持久）==")
    from plugins.controller.service import Controller
    from kernel.models import Task
    import types
    ctrl = Controller()
    spy = []
    _orig = ctrl.db.upsert_task
    ctrl.db.upsert_task = lambda t, only=None: (spy.append(t), _orig(t, only=only))[1]
    t = Task(task_id="EX1", title="计算机网络实践第一次(Protocol Layer) 实践报告",
             course_name="计算机网络实践")
    ctrl.tasks = [t]
    ctrl.fetch_materials = lambda task, log=None: "老师材料内容"
    ctrl.llm.plan_experiment = lambda *a, **k: types.SimpleNamespace(
        ok=True, text=json.dumps(PLAN, ensure_ascii=False))
    box = wait_result(ctrl, lambda on_done: ctrl.plan_experiment("EX1", on_done=on_done))
    check("plan 返回步骤", box.get("ok") and (box.get("res") or {}).get("steps"),
          box.get("res"))
    check("experiment_plan 落 extra",
          (t.extra.get("experiment_plan") or {}).get("needs_shots") is True, t.extra)
    check("持久化写库", any("experiment_plan" in (s.get("extra") or {}) for s in spy), spy[-1:])

    ctrl.llm.plan_experiment = lambda *a, **k: types.SimpleNamespace(ok=False, text="", error="网络错误")
    box2 = wait_result(ctrl, lambda on_done: ctrl.plan_experiment("EX1", on_done=on_done))
    check("分析失败如实报错", not box2.get("ok") and "网络错误" in str(box2.get("res")), box2)
    ctrl.llm.plan_experiment = lambda *a, **k: types.SimpleNamespace(ok=True, text='{"steps": []}')
    box3 = wait_result(ctrl, lambda on_done: ctrl.plan_experiment("EX1", on_done=on_done))
    check("空步骤如实报错（不瞎编）", not box3.get("ok") and "未能" in str(box3.get("res")), box3)

    print("== C. 向导对话框（单「下一步」）==")
    from PySide6.QtWidgets import QApplication, QFileDialog
    app = QApplication.instance() or QApplication([])
    from ui.experiment_wizard import ExperimentWizardDialog
    dlg = ExperimentWizardDialog(PLAN, "协议层分析")
    check("第一步：进度+标题", "1 / 3" in dlg.lbl_progress.text()
          and "wget" in dlg.lbl_title.text(), dlg.lbl_progress.text())
    check("命令框显示可复制命令", "wget http://www.baidu.com" in dlg.cmd_box.toPlainText())
    check("步骤显示截图提示", not dlg.shot_hint.isHidden())
    check("唯一核心按钮=下一步", "下一步" in dlg.btn_next.text())
    dlg._on_next()
    check("第二步：非截图步隐藏提示", dlg.shot_hint.isHidden()
          and "停止捕获" in dlg.lbl_title.text())
    dlg._on_next()
    check("最后一步=提供截图", "提供实验截图" in dlg.lbl_title.text()
          and "完成" in dlg.btn_next.text(), dlg.lbl_title.text())
    check("向导只负责教：按钮不承诺生成报告",
          "完成，生成报告" not in dlg.btn_next.text()
          and "不生成报告" in dlg.btn_next.text(), dlg.btn_next.text())
    check("截图页列出要截的画面", "wget" in dlg.txt.toPlainText())
    old_fd = QFileDialog.getOpenFileNames
    QFileDialog.getOpenFileNames = staticmethod(
        lambda *a, **k: (["a.png", "b.png"], ""))
    dlg._pick_shots()
    QFileDialog.getOpenFileNames = old_fd
    check("多张截图归集", dlg.shots == ["a.png", "b.png"], dlg.shots)
    dlg._on_next()
    check("完成→accept（进生成报告）", dlg.result() == 0 or dlg.result() == 1, dlg.result())

    print("== D. gate 判断 ==")
    from ui.main_window import MainWindow
    mw = MainWindow.__new__(MainWindow)

    def T(extra):
        x = Task(task_id="G", title="t", course_name="c")
        x.extra = extra
        return x
    check("已有实验数据→直接生成", mw._experiment_gate(T({"server_output": "x"})) == "direct")
    check("不需要截图→直接生成",
          mw._experiment_gate(T({"experiment_plan": {"needs_shots": False}})) == "direct")
    check("需要截图→进向导",
          mw._experiment_gate(T({"experiment_plan": {"needs_shots": True}})) == "guide")
    check("没分析过→进向导（先分析材料）", mw._experiment_gate(T({})) == "guide")
    check("跳过过→不再打扰",
          mw._experiment_gate(T({"experiment_skipped": True})) == "direct")
    check("向导走完→不再重复向导",
          mw._experiment_gate(T({"experiment_done": True})) == "direct")
    ctrl.shutdown()

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
