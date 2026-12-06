# -*- coding: utf-8 -*-
"""P1-7 离线测试：核对框效率与安全（offscreen）。

A. 编辑副本：accept 才写回，取消真正回滚（原答案对象不被改动）；
B. 50 题导航：下一个低置信/下一个留空 直达；
C. 搜索过滤、摘要列开关；
D. 置信度标注文本（"0.35 低"）；
E. 还原初始答案。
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

from types import SimpleNamespace
from kernel.models import Answer, Question, QuestionType

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


def make_fixture(n=50):
    """n 题：奇数题低置信、每 10 题一空。"""
    qs, ans = [], []
    for i in range(1, n + 1):
        qs.append(Question(qid=str(i), content="题目内容%d 问质数" % i,
                           qtype=QuestionType.SINGLE,
                           options=[{"label": "A", "text": "15"}, {"label": "B", "text": "37"}]))
        if i % 10 == 0:
            a = Answer(qid=str(i), value=None, confidence=0.0, source="missing")
        elif i % 2 == 1:
            a = Answer(qid=str(i), value="A", confidence=0.3, source="llm")
        else:
            a = Answer(qid=str(i), value="B", confidence=0.9, source="llm")
        ans.append(a)
    task = SimpleNamespace(course_name="高数", title="作业X", questions=qs,
                           task_id="T1", url="")
    return task, ans


def main():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from ui.main_window import AnswerReviewDialog

    app = QApplication.instance() or QApplication([])
    task, answers = make_fixture(50)
    dlg = AnswerReviewDialog(task, answers)
    app.processEvents()

    print("== A. 取消真正回滚（编辑副本） ==")
    dlg.table.selectRow(0)
    app.processEvents()
    before = answers[0].value
    dlg.atext.setPlainText("改过了")
    app.processEvents()
    check("原答案对象不被改动（取消即回滚）", answers[0].value == before,
          repr(answers[0].value))
    check("副本已记录改动", dlg.edited_answers()[0].value == "改过了",
          repr(dlg.edited_answers()[0].value))
    dlg.atext.setPlainText("A")   # 恢复

    print("== B. 50 题导航 ==")
    dlg.table.selectRow(0)
    app.processEvents()
    seen = []
    for _ in range(26):
        if not dlg._goto_next(dlg._is_low):
            break
        seen.append(dlg.table.currentRow() + 1)
    # 低置信=奇数题；从第1题出发依次直达 3,5,…,49，回绕到 1，再 3
    check("低置信导航逐个直达", seen == list(range(3, 50, 2)) + [1, 3], repr(seen[:6]))

    dlg.table.selectRow(0)
    blanks = []
    for _ in range(5):
        if not dlg._goto_next(dlg._is_blank):
            break
        blanks.append(dlg.table.currentRow() + 1)
    check("留空导航直达", blanks == [10, 20, 30, 40, 50], repr(blanks))

    dlg.table.selectRow(49)
    app.processEvents()
    dlg._next_row()
    check("末行→右键不动", dlg.table.currentRow() == 49, str(dlg.table.currentRow()))
    dlg._prev_row()
    check("← 切上一题", dlg.table.currentRow() == 48, str(dlg.table.currentRow()))
    dlg._next_row()
    check("→ 切下一题", dlg.table.currentRow() == 49, str(dlg.table.currentRow()))

    print("== C. 搜索/摘要列 ==")
    dlg.search.setText("题目内容25")
    app.processEvents()
    hidden = [r for r in range(dlg.table.rowCount()) if dlg.table.isRowHidden(r)]
    check("搜索过滤出唯一命中", len(hidden) == 49, str(len(hidden)))
    dlg.search.setText("")
    app.processEvents()
    check("清空搜索恢复全部", not any(dlg.table.isRowHidden(r)
                                    for r in range(dlg.table.rowCount())))
    check("摘要列有内容", dlg.table.item(0, 4).text().startswith("题目内容"),
          dlg.table.item(0, 4).text())
    dlg.chk_summary.setChecked(False)
    app.processEvents()
    check("摘要列可隐藏", dlg.table.isColumnHidden(4) and dlg.table.isColumnHidden(5))
    dlg.chk_summary.setChecked(True)
    app.processEvents()
    check("摘要列可恢复", not dlg.table.isColumnHidden(4))

    print("== D. 置信符号 ==")
    check("低置信带『低』标注", "低" in dlg.table.item(0, 2).text(), dlg.table.item(0, 2).text())
    check("高置信无『低』标注", "低" not in dlg.table.item(1, 2).text(), dlg.table.item(1, 2).text())

    print("== E. 还原初始答案 ==")
    dlg.table.selectRow(0)
    app.processEvents()
    dlg.atext.setPlainText("乱改的答案")
    app.processEvents()
    check("改后副本生效", dlg.edited_answers()[0].value == "乱改的答案")
    dlg._reset_initial()
    app.processEvents()
    check("还原初始答案", dlg.edited_answers()[0].value == "A",
          repr(dlg.edited_answers()[0].value))
    check("还原后显示同步", dlg.atext.toPlainText() == "A", dlg.atext.toPlainText())

    dlg.deleteLater()
    app.processEvents()
    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
