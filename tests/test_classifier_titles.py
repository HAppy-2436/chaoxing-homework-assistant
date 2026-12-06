# -*- coding: utf-8 -*-
"""任务类型识别回归（治"类型都没识别出来"）。

真实案例：「计算机网络实践第一次(Protocol Layer) 实践报告」曾被判 UNKNOWN——
词表只有"实验"没有"实践"，而"报告"是弱词（0.35<0.5 阈值）。
修法：同族词扩充（实践/实训/实习/课程设计…）+「XX报告」组合强信号 + 课程名兜底。

A. 真实/典型标题批量识别；B. 组合强信号；C. 课程名兜底；D. 手动类型仍最优先；E. 不瞎猜。
"""
from __future__ import annotations
import sys
import pathlib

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


def main():
    from plugins.classifier.service import Classifier
    from kernel.models import Task, TaskType
    c = Classifier()

    print("== A. 真实/典型标题 ==")
    cases = [
        ("计算机网络实践第一次(Protocol Layer) 实践报告", TaskType.LAB_REPORT),
        ("实验二：Wireshark 抓包实验报告", TaskType.LAB_REPORT),
        ("计算机网络实践第二次(Socket Programming) 实践报告", TaskType.LAB_REPORT),
        ("实训项目三 实训报告", TaskType.LAB_REPORT),
        ("课程设计报告", TaskType.LAB_REPORT),
        ("第3次作业（单选题）", TaskType.CHOICE),
        ("多选题专项练习", TaskType.CHOICE),
        ("章节测验", TaskType.EXAM),
        ("期末考试", TaskType.EXAM),
        ("期中测验", TaskType.EXAM),
        ("上传纸质作业照片", TaskType.UPLOAD),
        ("第5章练习：判断题", TaskType.JUDGE),
        ("填空题专项", TaskType.FILL),
        ("读书心得", TaskType.SUBJECTIVE),
        ("课程论文", TaskType.SUBJECTIVE),
    ]
    for title, want in cases:
        got = c.classify_title(title)
        check("「%s」→ %s" % (title[:22], want.value), got == want,
              "got=%s scores=%s" % (got.value, c.score_title(title)))

    print("== B. 组合强信号（XX报告）==")
    check("「设计报告」→ lab_report", c.classify_title("设计报告") == TaskType.LAB_REPORT)
    check("「调研报告」→ lab_report", c.classify_title("调研报告") == TaskType.LAB_REPORT)

    print("== C. 课程名兜底 ==")
    t = Task(task_id="X1", title="第一次(Protocol Layer)", course_name="计算机网络实践")
    check("标题无特征 → 课程名兜底 lab_report",
          c.classify_task(t) == TaskType.LAB_REPORT,
          c.classify_task(t).value)
    t2 = Task(task_id="X2", title="第2次作业", course_name="高等数学")
    check("课程名也无特征 → UNKNOWN 不瞎猜",
          c.classify_task(t2) == TaskType.UNKNOWN, c.classify_task(t2).value)

    print("== D. 手动类型最优先 ==")
    t3 = Task(task_id="X3", title="实验报告", course_name="课",
              extra={"manual_type": "upload"})
    check("manual_type 覆盖自动识别", c.classify_task(t3) == TaskType.UPLOAD)

    print("== E. 不瞎猜 ==")
    check("「第一次作业」→ UNKNOWN", c.classify_title("第一次作业") == TaskType.UNKNOWN)
    check("「图片材料」→ UNKNOWN（仅泛词）",
          c.classify_title("图片材料") == TaskType.UNKNOWN,
          c.score_title("图片材料"))

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
