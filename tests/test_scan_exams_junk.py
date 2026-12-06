# -*- coding: utf-8 -*-
"""扫描器：**不许把页面导航当作业/考试**（真实事故回归）。

## 背景（用户实际报的问题）

用户看到作业列表里有一条：

    课程: 计算机网络    标题: 申诉    形式: exam

「申诉」是平台页面上的一个**入口链接**，不是作业。它长这样：

    https://mooc1.chaoxing.com/keeper/appeal/page/submit
        ?clazzId=154284963&examId=&personId=482497399&answerId=&type=4

旧实现两处叠加导致它混进列表：

1. `exam_match` 只检查 URL 里有没有 `exam` 字样 —— 这条 URL 因为 `examId=`
   （**空值**）而命中；`_params_from_url` 又把空串当成"参数存在"；
2. `eid = p.get("examId") or p.get("workId") or href` —— 前两个都是空，
   于是 **整条 URL 成了 task_id**（`exam_https://mooc1.chaoxing.com/...`），
   造出一个没有真实 id、后续无法核对/提交的假考试。

修法：**判定考试的唯一硬条件是 URL 带非空 examId（或 workId）**，
拿不到就跳过（宁可漏抓，也不把页面导航当作业）。

离线、无网络：用假元素替身喂 URL，直接测 `_scan_exams`。
运行：python tests\\test_scan_exams_junk.py
"""
from __future__ import annotations
import os
import pathlib
import sys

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
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)) if detail and not cond else ""))


# --- 假元素：只要 evaluate / get_attribute / inner_text 三个方法 ---
class El:
    def __init__(self, href: str, text: str = ""):
        self.href = href
        self._text = text

    def evaluate(self, _js):
        return self.href

    def get_attribute(self, name):
        return self.href if name in ("href", "data") else None

    def inner_text(self):
        return self._text


APPEAL = ("https://mooc1.chaoxing.com/keeper/appeal/page/submit"
          "?clazzId=154284963&examId=&personId=482497399&answerId=&type=4")
REAL_EXAM = ("https://mooc1.chaoxing.com/exam-ans/exam/test/reVersionTestStartNew"
             "?courseId=266811011&classId=154284963&examId=987654&enc=abc")
REAL_EXAM2 = ("https://mooc1.chaoxing.com/mooc-ans/mooc2/exam/exam-list"
              "?courseId=1&clazzId=2&workId=555001")


def _scanner(elements):
    """造一个 Scanner，只把元素列表换掉（不碰 playwright）。"""
    from plugins.scanner.service import Scanner
    from kernel.config import DEFAULT_SELECTORS
    from kernel.models import Course

    sc = Scanner.__new__(Scanner)          # 不走 __init__（不需要真浏览器）
    sc.sel = dict(DEFAULT_SELECTORS)
    sc._query_all = lambda _selector: list(elements)
    sc._abs = lambda el: el.href
    course = Course(course_id="266811011", name="计算机网络", class_id="154284963",
                    cpi="", enc="", url="", teacher="")
    return sc, course


def main():
    from plugins.scanner.service import _params_from_url

    print("== A. 空参数等于「没有这个参数」 ==")
    p = _params_from_url(APPEAL)
    check("空的 examId 不再被当成存在", "examId" not in p, p)
    check("classId 等非空参数照常解析", p.get("classId") == "154284963", p)
    p2 = _params_from_url(REAL_EXAM)
    check("真考试的 examId 正常解析", p2.get("examId") == "987654", p2)

    print("\n== B. 「申诉」链接不得变成考试 ==")
    sc, course = _scanner([El(APPEAL, "申诉")])
    got = sc._scan_exams(course)
    check("申诉链接被跳过", got == [], [t.title for t in got])

    print("\n== C. 真考试照常抓到，且 id 是干净的 examId ==")
    sc, course = _scanner([El(REAL_EXAM, "期中考试"), El(REAL_EXAM2, "单元测试")])
    got = sc._scan_exams(course)
    check("两条真考试都抓到", len(got) == 2, [(t.task_id, t.title) for t in got])
    ids = {t.task_id for t in got}
    check("task_id = exam_<考试id>", ids == {"exam_987654", "exam_555001"}, ids)
    check("task_id 里不含 URL（旧实现会把整条 URL 塞进去）",
          all("http" not in i for i in ids), ids)
    check("课程信息照常带上",
          all(t.course_name == "计算机网络" and t.course_id == "266811011" for t in got),
          [(t.course_name, t.course_id) for t in got])
    check("标记为考试类型",
          all(bool(getattr(t.task_type, "value", "")) and t.is_exam for t in got))

    print("\n== D. 混合场景：申诉与真考试并存，只留真考试 ==")
    sc, course = _scanner([El(APPEAL, "申诉"), El(REAL_EXAM, "期中考试")])
    got = sc._scan_exams(course)
    check("只留真考试", [t.task_id for t in got] == ["exam_987654"],
          [(t.task_id, t.title) for t in got])

    print("\n== E. 其它没有真实 id 的 exam 字样链接也不放过 ==")
    noise = [
        El("https://x.chaoxing.com/help/exam/faq", "考试说明"),
        El("https://x.chaoxing.com/notice?title=exam", "考试通知"),
        El("", "空链接"),
    ]
    sc, course = _scanner(noise)
    check("全部被跳过（没有 examId/workId 就不算考试）",
          sc._scan_exams(course) == [], [t.title for t in sc._scan_exams(course)])

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
