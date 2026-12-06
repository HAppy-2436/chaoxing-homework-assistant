# -*- coding: utf-8 -*-
"""P1-5 离线测试：提交前风险汇总 + 结果分级反馈（offscreen）。

A. 风险清单（留空/低置信 + 题号）；
B. 确认框含风险/课程/标题/截止/草稿新鲜说明，含『返回核对』；
C. ⑤ 草稿新鲜 → skip_refill 只走提交；
D. 结果分级：成功→提交摘要（B5 不再弹回填报告）；验证码→切可见+继续；失败→动作按钮；
E. ④ 回填仍弹回填报告。
"""
from __future__ import annotations
import os
import sys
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


def ans(qid, value, conf=0.9, source="llm"):
    return SimpleNamespace(qid=qid, value=value, confidence=conf, source=source)


def make_stub_ctrl():
    class StubCtrl:
        def __init__(self):
            self.cfg = FakeCfg()
            self.llm = SimpleNamespace(ready=False)
            self.reminder = SimpleNamespace(test_notify=lambda: True)
            self.on_status_change = None
            self.on_watch_log = None
            self.on_browser_visible = None
            self.calls = []
            self.fill_result = None

        def start_status_watch(self):
            pass

        def is_busy(self):
            return False

        def job_status(self):
            return {"busy": False, "label": "", "progress": "", "queued": 0}

        def task_progress(self, task_id):
            return (0, 0)

        def load_answers(self, task_id):
            return [ans("1", "A")]

        def fill_task(self, task_id, answers=None, submit=False, log=None,
                      on_done=None, confirm_overwrite=False, skip_refill=False):
            self.calls.append(("fill_task", task_id, submit, skip_refill, confirm_overwrite))
            if on_done and self.fill_result is not None:
                on_done(*self.fill_result)

        def set_browser_visible(self, visible, on_done=None):
            self.calls.append(("visible", visible))

        def resume_submit(self, task_id, log=None, on_done=None):
            self.calls.append(("resume_submit", task_id))

    return StubCtrl()


def main():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import ui.main_window as mw
    from PySide6.QtWidgets import QApplication, QMessageBox
    from ui.main_window import MainWindow
    from backend import HomeworkAPI
    from kernel.models import Task, TaskType, TaskStatus

    app = QApplication.instance() or QApplication([])
    ctrl = make_stub_ctrl()
    win = MainWindow(HomeworkAPI(ctrl))
    app.processEvents()

    # 保护：填充/报告对话框一律假实现（避免模态框阻塞测试）
    dlg_calls = []

    class FakeDlg:
        def __init__(self, *a, **k):
            dlg_calls.append(a)

        def exec(self):
            return 1

    mw.FillReportDialog = FakeDlg
    import ui.mixins.solving as _sol
    _sol.FillReportDialog = FakeDlg        # 方法已拆到 mixin，替换点跟着走

    print("== A. 风险清单 ==")
    answers = [ans("1", "A"), ans("2", "B", 0.9),
               ans("3", None, 0.0, "missing"), ans("7", "", 0.0, "omitted"),
               ans("5", "C", 0.3), ans("8", "D", 0.2), ans("11", ["x"], 0.45)]
    risk = win._risk_summary(answers)
    check("留空统计 2 题", "2 题留空" in risk, risk)
    check("留空题号", "3、7" in risk, risk)
    check("低置信统计 3 题", "3 题自报低置信" in risk, risk)
    check("低置信题号", "5、8、11" in risk, risk)
    check("全好答案无风险", win._risk_summary([ans("1", "A", 0.9)]) == "")
    # 没有可靠度记录的答案（旧数据）不该被乱标"可靠度低"
    check("无可靠度记录 → 不虚报可靠度低", "可靠度低" not in risk, risk)
    # 有记录的才标：按设定随机改错的题 + 题面缺失的题
    _hz = SimpleNamespace(qid="21", value="A", confidence=0.9, source="humanized",
                          reliability={"ai_value": "A",
                                       "reliability": {"trust": 0.85, "flags": []}})
    _bad = SimpleNamespace(qid="22", value="A", confidence=0.99, source="llm",
                           reliability={"ai_value": "A",
                                        "reliability": {"trust": 0.1, "flags": ["img_ocr_fail"]}})
    risk2 = win._risk_summary([_hz, _bad])
    check("随机改错的题被点名", "随机改过" in risk2 and "21" in risk2, risk2)
    check("题面缺失的题被点名", "可靠度低" in risk2 and "22" in risk2, risk2)

    print("== B. 确认框内容 ==")
    now = __import__("time").time()
    tA = Task(task_id="A", course_name="高数", title="期末作业", stage="filled",
              deadline_ts=now + 24 * 3600, deadline="1天")
    win._tasks = [tA]
    win._reload_table()
    for r in range(win.table.rowCount()):
        if win.table.item(r, 0).data(0x0100) == "A":
            win.table.setCurrentCell(r, 0)
            break
    app.processEvents()

    texts = []
    win._ask_submit_confirm = lambda text: texts.append(text) or "cancel"
    win._last_answers = list(answers)
    win._last_task = tA
    win._fill_flow(submit=True)   # 走真实确认框文本组装
    txt = texts[0] if texts else ""
    check("确认框有风险清单", "题留空" in txt and "题自报低置信" in txt, txt)
    check("确认框复述课程/标题/截止",
          "高数" in txt and "期末作业" in txt and "截止" in txt, txt)
    check("草稿新鲜有说明", "跳过重复回填" in txt, txt)

    print("== C. skip_refill ==")
    ctrl.calls.clear()
    win._do_fill(tA, [ans("1", "A")], True)
    hit = [c for c in ctrl.calls if c[0] == "fill_task"]
    check("stage=filled 提交 → skip_refill=True",
          hit and hit[0][3] is True, repr(ctrl.calls))
    ctrl.calls.clear()
    tA.stage = "checked"
    win._do_fill(tA, [ans("1", "A")], True)
    hit = [c for c in ctrl.calls if c[0] == "fill_task"]
    check("非草稿态提交 → 正常回填", hit and hit[0][3] is False, repr(ctrl.calls))

    print("== D. 结果分级 ==")
    infos = []
    orig_info = QMessageBox.information
    orig_q = QMessageBox.question
    QMessageBox.information = staticmethod(
        lambda *a, **k: (infos.append(a), 0)[1])
    questions = []
    QMessageBox.question = staticmethod(
        lambda *a, **k: (questions.append(a), QMessageBox.Yes)[1])
    try:
        # D1 成功 → 提交摘要（B5：不弹回填报告）
        dlg_calls.clear()
        ctrl.fill_result = (True, {"ok": True, "filled": 5, "failed": [], "skipped": [],
                                   "submit": {"submitted": True, "msg": "提交成功"}})
        ctrl.calls.clear()
        win._do_fill(tA, [ans("1", "A")], True)
        txt = ""
        for a in infos:
            if len(a) > 1 and a[1] == "提交成功":
                txt = a[2]
        check("成功 → 提交摘要弹窗", "提交成功" in txt, txt)
        check("摘要含题数", "5" in txt, txt)
        check("摘要含平台确认进度", "平台确认进度" in txt, txt)
        check("B5：⑤ 成功不再弹回填报告", len(dlg_calls) == 0, repr(dlg_calls))

        # D2 需验证码 → 切可见 + 继续
        dlg_calls.clear()
        infos.clear()
        questions.clear()
        ctrl.calls.clear()
        ctrl.fill_result = (True, {"ok": True, "filled": 5, "failed": [], "skipped": [],
                                   "submit": {"submitted": False, "need_captcha": True,
                                              "msg": "需要验证码"}})
        win._do_fill(tA, [ans("1", "A")], True)
        qtxt = questions[0][2] if questions else ""
        check("验证码弹窗含『我已过验证，继续』", "我已过验证，继续" in qtxt, qtxt)
        check("自动切可见浏览器", ("visible", True) in ctrl.calls, repr(ctrl.calls))
        check("继续 → resume_submit", any(c[0] == "resume_submit" for c in ctrl.calls),
              repr(ctrl.calls))
        check("验证码路径不弹回填报告", len(dlg_calls) == 0, repr(dlg_calls))

        # D3 失败 → 动作按钮
        dlg_calls.clear()
        ctrl.calls.clear()
        ctrl.fill_result = (True, {"ok": True, "filled": 0, "failed": ["1"],
                                   "skipped": [], "submit": {"submitted": False, "msg": "提交失败"}})
        acts = []
        win._ask_failure_action = lambda *a, **k: acts.append(a) or "close"
        win._do_fill(tA, [ans("1", "A")], True)
        check("失败 → 动作选择框", len(acts) == 1, repr(acts))
        win._ask_failure_action = lambda *a, **k: "manual"
        manual = []
        win._on_manual = lambda: manual.append(1)
        win._do_fill(tA, [ans("1", "A")], True)
        check("失败动作：人工辅助可派发", manual == [1], repr(manual))

        # E. ④ 回填仍弹回填报告
        dlg_calls.clear()
        ctrl.fill_result = (True, {"ok": True, "filled": 2, "failed": [], "skipped": [],
                                   "save": {"ok": True, "msg": "草稿已保存"}})
        win._do_fill(tA, [ans("1", "A")], False)
        check("④ 回填弹回填报告", len(dlg_calls) == 1, repr(dlg_calls))
    finally:
        QMessageBox.information = orig_info
        QMessageBox.question = orig_q

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
