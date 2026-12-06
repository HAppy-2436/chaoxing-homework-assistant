# -*- coding: utf-8 -*-
"""「查看/抓取作业内容」回归测试。

背景（用户报的）：扫描完打开「查看作业内容」，每一条都是
"（这个任务还没有抓取到题目内容）"，看起来像"所有作业内容都爬不到"。
实查结论：抓取代码没坏，是**入口问题**——作业内容只在「自动作答」或
「核对答案 → 现在抓题」里才会抓，纯扫描不抓；而且抓取失败原因只写进
GUI 内存日志，不落盘，事后完全查不到。

本测试锁定修好后的行为：
A. 题目渲染：Question 对象走 raw.stem + options（不打印 dataclass repr）；
B. 空内容时对话框给出「现在抓取作业内容」按钮，文案说明什么时候会抓；
C. 报告/上传类不说"再抓一次"——直接说内容在附件/材料里；
D. 点抓取 → 真的调 api.fetch_questions_for，成功后写回 task.questions；
E. 抓取失败 → 原因落盘（write_log），不再静默。
"""
from __future__ import annotations
import os
import sys
import pathlib
import time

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


def main():
    from PySide6.QtWidgets import QApplication, QDialog, QPlainTextEdit, QPushButton
    from PySide6.QtCore import QTimer
    app = QApplication.instance() or QApplication([])

    from plugins.controller.service import Controller
    from kernel.models import Task, TaskType, TaskStatus, Question, QuestionType
    from ui.main_window import MainWindow
    from backend import HomeworkAPI

    ctrl = Controller()
    win = MainWindow(HomeworkAPI(ctrl))
    win.show()
    for _ in range(8):
        app.processEvents()

    logged = []
    win.api.write_log = lambda msg, level="info": logged.append(str(msg)) or True

    def dialog_text_and_buttons(task):
        """打开查看内容对话框，抓走文本 + 按钮文案，再自动关掉。"""
        captured = {}
        done = {"v": False}

        def _close():
            # 取**最新**且仍可见的对话框：上一轮 exec 结束的对话框对象还在
            # topLevelWidgets() 里，先命中它会把上一轮的按钮当成本轮的。
            for w in reversed(list(app.topLevelWidgets())):
                if isinstance(w, QDialog) and w.isVisible():
                    captured["buttons"] = [b.text() for b in w.findChildren(QPushButton)]
                    w.accept()
                    done["v"] = True
                    break
        QTimer.singleShot(120, _close)
        orig = QPlainTextEdit.setPlainText

        def _spy(self, s):
            captured["text"] = str(s)
            return orig(self, s)
        QPlainTextEdit.setPlainText = _spy
        try:
            win._show_task_content(task)
        finally:
            QPlainTextEdit.setPlainText = orig
        deadline = time.time() + 0.5
        while not done["v"] and time.time() < deadline:
            app.processEvents()
            time.sleep(0.01)
        return captured

    print("== A. 题目渲染（Question 对象 / dict 两种来源）==")
    q = Question(qid="0", content="IPv4 首部最小多少字节？\nA. 20\nB. 40",
                 qtype=QuestionType.SINGLE,
                 options=[{"label": "A", "key": "A", "text": "20"},
                          {"label": "B", "key": "B", "text": "40"}],
                 raw={"stem": "IPv4 首部最小多少字节？"})
    lines = MainWindow._render_question_lines(1, q)
    body = "\n".join(lines)
    check("题干来自 raw.stem", "IPv4 首部最小多少字节？" in body)
    check("选项带字母渲染", "A. 20" in body and "B. 40" in body)
    check("不出现 dataclass repr", "Question(qid" not in body and "qtype=" not in body, body)
    d = MainWindow._render_question_lines(2, {"stem": "下列哪个是质数？",
                                              "options": ["15", "37"], "answer": "37"})
    dbody = "\n".join(d)
    check("dict 来源也能渲染", "质数" in dbody and "37" in dbody)

    # 真实页面抓下来就是这样：题号 + 一堆缩进制表符 + (单选题) 单独占一行
    q_raw = Question(qid="1",
                     content="1.\n\t\t\t\t\t(单选题)\n\t\t\t\t\tIPv4 首部最小多少字节？\n"
                             "A. 20\nB. 40",
                     qtype=QuestionType.SINGLE,
                     options=[{"label": "A", "key": "A", "text": "20"},
                              {"label": "B", "key": "B", "text": "40"}],
                     raw={"stem": "1.\n\t\t\t\t\t(单选题)\n\t\t\t\t\tIPv4 首部最小多少字节？"})
    rawbody = "\n".join(MainWindow._render_question_lines(1, q_raw))
    check("没有制表符（不再被顶到屏幕右边）", "\t" not in rawbody, repr(rawbody[:80]))
    check("没有重复题号（不是『1. 1.』）", not rawbody.startswith("1. 1."), rawbody[:40])
    check("题型标记跟在题号后面", rawbody.startswith("1. (单选题) IPv4"), rawbody[:40])
    check("题干不跨行（折叠成一个空格）",
          rawbody.splitlines()[0].count("IPv4") == 1 and "(单选题) IPv4" in rawbody)
    check("选项各自独立成行", rawbody.count("A. 20") == 1 and "B. 40" in rawbody)

    print("== A2. 核对界面用的题干同样规范化 ==")
    from plugins.review.service import question_stem, question_full
    check("question_stem 已折叠空白",
          "\t" not in question_stem(q_raw) and "\n" not in question_stem(q_raw),
          repr(question_stem(q_raw))[:80])
    check("question_full 题干与选项都在",
          "IPv4" in question_full(q_raw) and "A. 20" in question_full(q_raw),
          repr(question_full(q_raw))[:120])

    print("== B. 空内容：给出抓取入口 + 说明何时会抓 ==")
    t_choice = Task(task_id="T-CHOICE", title="第二章自测题", course_id="c1",
                    course_name="计算机网络", url="https://example.invalid/w",
                    status=TaskStatus.NOT_STARTED, task_type=TaskType.CHOICE)
    got = dialog_text_and_buttons(t_choice)
    txt = got.get("text", "")
    btns = got.get("buttons") or []
    check("正文说明第一次扫描会自动抓", "第一次扫描时会自动抓一次" in txt, txt[:200])
    check("正文跟上了新行为（不再说'只在作答时抓'）",
          "不是扫描时抓的" not in txt, txt[:200])
    check("有「现在抓取作业内容」按钮",
          any("抓取作业内容" in b for b in btns), btns)

    print("== C. 报告/上传类：说清内容在附件，不假称能抓在线题 ==")
    t_lab = Task(task_id="T-LAB", title="第七次(Socket编程)实践报告", course_id="c2",
                 course_name="计算机网络实验", url="https://example.invalid/w",
                 status=TaskStatus.NOT_STARTED, task_type=TaskType.LAB_REPORT)
    got = dialog_text_and_buttons(t_lab)
    btns = got.get("buttons") or []
    check("报告类查看内容 → 作业详情窗（四个核心按钮）",
          all(k in btns for k in ("下载资料", "查看网页", "上传报告", "关闭")), btns)
    check("报告类详情窗不再引导抓题/生成报告",
          not any(("抓取" in b or "生成报告" in b) for b in btns), btns)

    print("== D. 点抓取：真的调后端，成功写回 task.questions ==")
    calls = []
    win.api.fetch_questions_for = lambda tid, on_done=None: (
        calls.append(tid), on_done(True, [q]))[0]
    win._show_task_content = lambda task=None: calls.append("reopen")
    win._fetch_content_then_show(t_choice)
    for _ in range(20):
        app.processEvents()
    check("调用了 fetch_questions_for(本任务)", calls[:1] == ["T-CHOICE"], calls)
    check("抓到的题目写回 task.questions",
          list(getattr(t_choice, "questions", []) or []) == [q], t_choice.questions)

    print("== E. 失败不再静默：原因落盘 ==")
    logged.clear()
    seen = []
    try:
        win.bus.done.connect(lambda ok, msg: seen.append((bool(ok), str(msg))))
    except Exception as e:
        check("能挂 done 信号", False, e)
    win.api.fetch_questions_for = lambda tid, on_done=None: on_done(
        False, "页面上没抓到题目：未进入答题页（未找到题目/表单）")
    win._fetch_content_then_show(t_choice)
    for _ in range(20):
        app.processEvents()
    check("失败原因写进 app.log（write_log）",
          any("未进入答题页" in m for m in logged), logged)
    check("横幅提示带真原因",
          any(ok is False and "未进入答题页" in m for ok, m in seen), seen)

    print("== F. 核对框：6 列放得进固定宽度（不再横向滚动） ==")
    from PySide6.QtCore import Qt
    from ui.answer_review import AnswerReviewDialog
    t_rev = Task(task_id="T-REV", title="第一章自测题", course_id="c1",
                 course_name="计算机网络", url="https://example.invalid/w",
                 status=TaskStatus.NOT_STARTED, task_type=TaskType.CHOICE)
    t_rev.questions = [q_raw]
    try:
        rdlg = AnswerReviewDialog(t_rev, [], win)
        # 必须先让它按真实尺寸布局：未布局时视口宽度是"未定"的 638，
        # last-section 拉伸会把最后一列撑到 294，量出来就是假的。
        rdlg.resize(1180, 780)
        rdlg.show()
        for _ in range(8):
            app.processEvents()
        total = sum(rdlg.table.columnWidth(c) for c in range(rdlg.table.columnCount()))
        check("6 列总宽放得进视口（否则摘要列被挤出视口）",
              total <= rdlg.table.viewport().width(),
              (total, rdlg.table.viewport().width()))
        check("水平滚动条已关闭",
              rdlg.table.horizontalScrollBarPolicy() == Qt.ScrollBarAlwaysOff,
              rdlg.table.horizontalScrollBarPolicy())
        rdlg.accept()
        rdlg.deleteLater()
    except Exception as e:
        check("核对框能建起来", False, e)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + " / ".join(FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
