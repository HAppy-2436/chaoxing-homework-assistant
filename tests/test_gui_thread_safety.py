# -*- coding: utf-8 -*-
"""P1-10 离线测试：GUI 线程稳定性（offscreen）。

A. 「在浏览器中查看作业页」反复点击不冻结、每次排队进 worker；
B. 回填核对单导出后台执行（按钮禁用→完成→恢复）；
C. 答案核对单导出后台执行。
"""
from __future__ import annotations
import os
import sys
import time
import pathlib

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from types import SimpleNamespace
from kernel.models import Task, Answer, Question, QuestionType

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


def wait_idle(app, dlg, timeout=15.0):
    t0 = time.time()
    while getattr(dlg, "_exporting", False) and time.time() - t0 < timeout:
        app.processEvents()
        time.sleep(0.02)
    return not getattr(dlg, "_exporting", False)


def main():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox
    from ui.main_window import FillReportDialog, AnswerReviewDialog

    app = QApplication.instance() or QApplication([])
    infos = []
    orig_i = QMessageBox.information
    orig_w = QMessageBox.warning
    QMessageBox.information = staticmethod(lambda *a, **k: (infos.append(a), 0)[1])
    QMessageBox.warning = staticmethod(lambda *a, **k: (infos.append(a), 0)[1])

    class StubCtrl:
        def __init__(self):
            self.opened = []

        def open_task_in_browser(self, url):
            self.opened.append(url)

    ctrl = StubCtrl()
    task = Task(task_id="w1", title="第一次作业", course_name="测试课程",
                url="https://example.com/work")
    report = {"items": [{"idx": 0, "dom_qid": "1", "status": "filled",
                         "expected": "A", "actual": "A", "msg": "", "shot": ""}]}

    try:
        print("== A. 查看作业页连点不冻结 ==")
        dlg = FillReportDialog(task, report, api=ctrl)
        t0 = time.time()
        for _ in range(5):
            dlg.btn_view.click()
            app.processEvents()
        cost = time.time() - t0
        check("连点 5 次快速返回（不冻结）", cost < 2.0, "%.2fs" % cost)
        check("每次点击都排队进 worker", len(ctrl.opened) == 5, repr(ctrl.opened))
        # 改版：不再弹"已排队打开"模态框（"还没发生就先报成功"），改为非模态提示。
        # QDialog 没有 statusBar()，所以只断言"没弹模态框 + 确实调用了打开"。
        check("打开动作非模态（不再弹『已排队打开』框）",
              not any("已排队打开" in str(a[1]) for a in infos if len(a) > 1),
              repr([a for a in infos if len(a) > 1]))

        print("== B. 回填核对单导出后台 ==")
        infos.clear()
        dlg.btn_export.click()
        app.processEvents()
        check("导出中按钮禁用", not dlg.btn_export.isEnabled())
        check("导出中按钮文案", "导出中" in dlg.btn_export.text(), dlg.btn_export.text())
        done = wait_idle(app, dlg)
        check("后台导出完成", done and dlg.btn_export.isEnabled(),
              "%s %s" % (done, dlg.btn_export.isEnabled()))
        check("按钮文案恢复", "导出" in dlg.btn_export.text() and "中" not in dlg.btn_export.text(),
              dlg.btn_export.text())
        check("导出完成提示", any("回填核对单" in str(a[2]) for a in infos if len(a) > 2),
              repr([a[1:] for a in infos]))
        dlg.deleteLater()

        print("== C. 答案核对单导出后台 ==")
        infos.clear()
        q = Question(qid="1", content="题干", qtype=QuestionType.SINGLE,
                     options=[{"label": "A", "text": "1"}, {"label": "B", "text": "2"}])
        ans = [Answer(qid="1", value="A", confidence=0.9, source="llm")]
        task2 = Task(task_id="w2", title="作业2", course_name="课")
        task2.questions = [q]
        dlg2 = AnswerReviewDialog(task2, ans)
        dlg2.btn_export.click()
        app.processEvents()
        check("核对单导出中按钮禁用", not dlg2.btn_export.isEnabled())
        done = wait_idle(app, dlg2)
        check("核对单后台导出完成", done and dlg2.btn_export.isEnabled(),
              "%s %s" % (done, dlg2.btn_export.isEnabled()))
        check("核对单导出完成提示", any("核对单" in str(a[2]) for a in infos if len(a) > 2),
              repr([a[1:] for a in infos]))
        dlg2.deleteLater()
    finally:
        QMessageBox.information = orig_i
        QMessageBox.warning = orig_w
    app.processEvents()

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
