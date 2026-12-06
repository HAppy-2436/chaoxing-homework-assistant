# -*- coding: utf-8 -*-
"""答案核对机制离线测试：

A. 核对单生成（纯函数）：图片 base64 内嵌、逐图 OCR 文本、题干原文、答案齐全；
   覆盖「全部题目」（未作答的题也进核对单）。
B. 审查对话框（QT_QPA_PLATFORM=offscreen）：行数覆盖全部题目、图片/OCR/原文分区、
   答案可编辑并被正确回收。

运行：python tests/test_review_sheet.py
"""
from __future__ import annotations
import os
import sys
import base64
import pathlib
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + detail) if detail and not cond else ""))


# 1x1 PNG
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def make_fixture(tmpdir: pathlib.Path):
    from kernel.models import Task, Question, QuestionType, Answer
    img1 = tmpdir / "q0_0_aaa.png"
    img2 = tmpdir / "q0_1_bbb.png"
    img1.write_bytes(_PNG)
    img2.write_bytes(_PNG)
    task = Task(task_id="w1", title="第一次作业", course_name="测试课程", url="http://x")
    q0 = Question(
        qid="0", content="下列哪个是质数？\n[图片题]\n图中有 15 37 51 63",
        qtype=QuestionType.SINGLE,
        options=[{"label": "A", "text": "15"}, {"label": "B", "text": "37"}],
        raw={"stem": "下列哪个是质数？", "ocr_text": "图中有 15 37 51 63",
             "img_files": [str(img1), str(img2)],
             "img_ocr": {str(img1): "图中有 15 37", str(img2): "51 63"},
             "dom_qid": "111", "cx_type": 0})
    q1 = Question(qid="1", content="简述 TCP 三次握手。", qtype=QuestionType.SHORT,
                  raw={"stem": "简述 TCP 三次握手。", "ocr_text": "", "img_files": [],
                       "dom_qid": "112", "cx_type": 4})
    q2 = Question(qid="2", content="填空：1+1=（ ）", qtype=QuestionType.FILL, blanks=1,
                  raw={"stem": "填空：1+1=（ ）", "ocr_text": "", "img_files": [],
                       "dom_qid": "113", "cx_type": 2})
    task.questions = [q0, q1, q2]
    answers = [
        Answer(qid="0", value="B", confidence=0.92, source="llm", rationale="37 是质数"),
        Answer(qid="1", value="第一次握手……\n第二次握手……", confidence=0.8, source="llm"),
        # qid=2 故意缺答案 → 应以「未作答」列入核对单
        Answer(qid="9", value="游离答案", confidence=0.5, source="manual"),  # 无对应题目
    ]
    return task, answers


def case_sheet(tmpdir: pathlib.Path):
    print("== A. 核对单生成 ==")
    from plugins.review.service import (build_review_sheet, iter_review_rows,
                                           question_images, answer_text, save_review_sheet)
    task, answers = make_fixture(tmpdir)
    rows = iter_review_rows(task.questions, answers)
    check("核对行覆盖全部题目 + 游离答案", len(rows) == 4, str(len(rows)))
    check("缺答案的题标记为未作答", rows[2]["answer"].source == "missing")
    check("游离答案也保留", rows[3]["question"] is None and rows[3]["answer"].value == "游离答案")

    html = build_review_sheet(task, task.questions, answers)
    check("图片以 base64 内嵌", "data:image/" in html and "base64," in html)
    check("逐图 OCR 文本在核对单里", "该图 OCR 识别：图中有 15 37" in html and "51 63" in html)
    check("OCR 合并识别文本在核对单里", "图中有 15 37 51 63" in html)
    check("题干原文独立呈现", "题干（页面原文）" in html and "下列哪个是质数？" in html)
    check("选项独立呈现（选择题题干不再只有题干）",
          "选项" in html and "A. 15" in html and "B. 37" in html)
    check("选项只渲染一次（题干区/选项区不重复）",
          html.count("A. 15") == 1 and html.count("下列哪个是质数？") == 1,
          "A.15=%d 题干=%d" % (html.count("A. 15"), html.count("下列哪个是质数？")))
    check("答案与说明在核对单里", "37 是质数" in html and "第二次握手" in html)
    check("未作答题目被列入并标记", "未作答" in html and "1+1" in html)
    check("课程/标题信息齐全", "测试课程" in html and "第一次作业" in html)

    p = save_review_sheet(task, task.questions, answers)
    ok = os.path.exists(p) and os.path.getsize(p) > 1000
    check("save_review_sheet 落盘", ok, p)
    return p


def case_fill_sheet(tmpdir: pathlib.Path):
    print("== C. 回填核对单生成 ==")
    from plugins.review.service import build_fill_report_html, save_fill_report
    from kernel.models import Task
    shot = tmpdir / "q1_shot.png"
    shot.write_bytes(_PNG)
    task = Task(task_id="w1", title="第一次作业", course_name="测试课程")
    report = {
        "ok": True, "filled": 1,
        "items": [
            {"idx": 0, "dom_qid": "201", "cx_type": 2, "qid": "0", "status": "filled",
             "expected": "牛顿、莱布尼茨", "actual": "空1=牛顿；空2=莱布尼茨",
             "msg": "填入 2/2 空（空1:ue✓ 空2:ue✓）", "shot": str(shot)},
            {"idx": 1, "dom_qid": "202", "cx_type": 4, "qid": "1", "status": "failed",
             "expected": "简答内容", "actual": "文本: （空）", "msg": "写入未生效", "shot": ""},
        ],
        "failed": [{"idx": 1}], "skipped": [],
    }
    html = build_fill_report_html(task, report)
    check("截图以内嵌 data URI 出现", "data:image/" in html and "base64," in html)
    check("期望答案与页面实际并排呈现",
          "期望答案" in html and "页面实际" in html and "空1=牛顿；空2=莱布尼茨" in html
          and "牛顿、莱布尼茨" in html)
    check("失败项标红列出", "回填失败" in html and "写入未生效" in html)
    check("汇总数字正确", "已回填 1" in html.replace("<b style='color:#2e7d32'>", "").replace("</b>", "")
          and "失败 1" in html.replace("<b style='color:#c62828'>", "").replace("</b>", ""))
    p = save_fill_report(task, report)
    ok = os.path.exists(p) and os.path.getsize(p) > 500
    check("save_fill_report 落盘", ok, p)
    return p


def case_dialog(tmpdir: pathlib.Path):
    print("== B. 审查对话框（offscreen） ==")
    from PySide6.QtWidgets import QApplication
    from ui.main_window import AnswerReviewDialog
    from plugins.review.service import question_images

    app = QApplication.instance() or QApplication([])
    task, answers = make_fixture(tmpdir)
    dlg = AnswerReviewDialog(task, answers)
    check("表格行数 = 全部题目+游离答案", dlg.table.rowCount() == 4, str(dlg.table.rowCount()))
    check("图片题类型列带(图)标记", "(图)" in dlg.table.item(0, 1).text())
    check("未作答来源标红标记存在", dlg.table.item(2, 3).text() == "未作答")

    # 选中图片题（第1行）
    dlg.table.selectRow(0)
    app.processEvents()
    thumbs = [dlg.img_lay.itemAt(i).widget() for i in range(dlg.img_lay.count())]
    thumbs = [w for w in thumbs if w is not None]
    check("图片题渲染出 2 张缩略图", len(thumbs) == 2, str(len(thumbs)))
    check("OCR 文本按图分段", "【图1】" in dlg.otext.toPlainText() and "【图2】" in dlg.otext.toPlainText())
    check("题干原文区正确", "下列哪个是质数？" in dlg.qtext.toPlainText())
    check("答案区显示当前答案", dlg.atext.toPlainText() == "B")

    # 编辑答案后回收
    dlg.atext.setPlainText("A")
    app.processEvents()
    out = dlg.edited_answers()
    check("编辑后的答案被回收", out[0].value == "A", repr(out[0].value))

    # 未作答的题可以补填并转为人工来源
    dlg.table.selectRow(2)
    app.processEvents()
    check("未作答题目答案区为空", dlg.atext.toPlainText() == "")
    dlg.atext.setPlainText("2")
    app.processEvents()
    out = dlg.edited_answers()
    check("补填答案并标记为人工", out[2].value == "2" and out[2].source == "manual",
          "%s %s" % (out[2].value, out[2].source))
    dlg.deleteLater()
    app.processEvents()


def case_fill_dialog(tmpdir: pathlib.Path):
    print("== D. 回填报告对话框（offscreen） ==")
    from PySide6.QtWidgets import QApplication
    from ui.main_window import FillReportDialog
    from kernel.models import Task
    shot = tmpdir / "q1_shot2.png"
    shot.write_bytes(_PNG)
    task = Task(task_id="w1", title="第一次作业", course_name="测试课程")
    report = {"items": [
        {"idx": 0, "dom_qid": "201", "status": "filled", "expected": "甲、乙",
         "actual": "空1=甲；空2=乙", "msg": "填入 2/2 空", "shot": str(shot)},
        {"idx": 1, "dom_qid": "202", "status": "failed", "expected": "简答",
         "actual": "文本: （空）", "msg": "写入未生效", "shot": ""},
    ]}
    app = QApplication.instance() or QApplication([])
    dlg = FillReportDialog(task, report)
    check("回填报告表格行数正确", dlg.table.rowCount() == 2)
    # P1-8：失败行置顶
    check("失败行置顶且标红提示", "失败" in dlg.table.item(0, 1).text())
    dlg.table.selectRow(0)
    app.processEvents()
    check("无截图行给出提示", "无截图" in dlg.shot_area.widget().text())
    dlg.table.selectRow(1)
    app.processEvents()
    w = dlg.shot_area.widget()
    check("选中行渲染题目截图", w is not None and type(w).__name__ == "_Thumb", type(w).__name__)
    dlg.deleteLater()
    app.processEvents()


def main():
    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="review_test_"))
    case_sheet(tmpdir)
    case_fill_sheet(tmpdir)
    case_dialog(tmpdir)
    case_fill_dialog(tmpdir)
    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
