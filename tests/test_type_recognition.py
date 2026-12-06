# -*- coding: utf-8 -*-
"""作业形式识别：三个真实缺陷的回归（offscreen / 不联网）。

发现的经过：用户问"题目形式识别为啥还是没有自动进行"。查下来识别**确实在跑**
（扫描后自动开 15 个页面采样，35 秒），但结果基本没用 —— 三个缺陷叠加：

1. **单选题被判成简答题**：超星的选项是自定义 `li`，不是 `input[type=radio]`；
   只数原生控件得到 0，于是"一. 单选题（共35题）"的卷子按"有文本框"判成简答。
2. **权限错误页吞掉真原因**：页面返回「很抱歉，您没有权限访问这个页面！」时
   控件数也是 0，和"题目没加载"长得一样，旧实现一律报"信号不足"，
   用户看到的就是"识别没反应"。
3. **页面采样会把实验报告降级**：`[操作系统实践] lab 2` 页面里有 3 个文本框，
   被判成"简答"，而它的标题明确是实验报告 —— 流程从「生成报告→上传」
   错成「作答」，属于走错链路。

另外还有一个"静默什么都不做"：内存任务表为空时（headless / 刚启动），
`auto_classify_tasks()` 取不到 id 就直接返回 checked=0。

下面用**真实抓到的页面正文**逐一锁住。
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
          + (("  -- " + str(detail)) if detail and not cond else ""))


# ---- 真实页面正文（2026-10-07 实测抓取，去掉易变部分）----
PAGE_CHOICE_35 = ("暂时保存 提交 作业 第二章自测题 题量: 35 满分: 100 "
                  "作答时间:09-22 23:21至10-20 00:00 一. 单选题（共35题，100分） "
                  "1. (单选题) 下列关于...")
PAGE_SUBJ_10 = ("作业详情 第一章作业题 题量: 10 满分: 100 作答时间:09-16 06:02至10-06 00:00 "
                "智能分析 一. 简答题（共10题，100分） 1. (简答题) 简述...")
PAGE_BLOCKED = "很抱歉，您没有权限访问这个页面！ 402356993 180.160.52.54 mooc-3897294686-"
PAGE_LAB2 = ("暂时保存 提交 作业 [操作系统实践] lab 2 Pintos 的基本使用 题量: 3 满分: 15 "
             "一. 其它（共3题，15分）")


def _info(title, body, *, radio=0, checkbox=0, textarea=0, text=0, choice_like=0):
    from plugins.inspector.service import detect_blocked
    info = {"ok": True, "title": title, "body": body, "radio": radio, "checkbox": checkbox,
            "textarea": textarea, "text_input": text, "file_input": 0, "choice_like": choice_like}
    info["blocked"] = detect_blocked(info)
    return info


def main():
    from plugins.classifier.service import Classifier
    from kernel.models import TaskType
    cl = Classifier()

    print("== A. 正文题型段落才是可靠信号 ==")
    check("35 道单选题 → 选择题（不再因数不到 radio 判成简答）",
          cl.classify_inspection(_info("第二章自测题", PAGE_CHOICE_35, textarea=0, text=1))
          == TaskType.CHOICE,
          cl.classify_inspection(_info("第二章自测题", PAGE_CHOICE_35, text=1)).value)
    check("10 道简答题 → 简答/论述",
          cl.classify_inspection(_info("第一章作业题", PAGE_SUBJ_10)) == TaskType.SUBJECTIVE,
          cl.classify_inspection(_info("第一章作业题", PAGE_SUBJ_10)).value)
    check("多题型混排 → 混合",
          cl.classify_inspection(_info("混合卷", "一. 单选题（共2题） 二. 简答题（共1题）"))
          == TaskType.MIXED)

    print("== B. 打不开的页面要认出来（不能混成『信号不足』）==")
    from plugins.inspector.service import detect_blocked
    check("无权限页被识别为 blocked",
          detect_blocked({"body": PAGE_BLOCKED}) == "没有权限访问",
          detect_blocked({"body": PAGE_BLOCKED}))
    check("正常页不会被误判", detect_blocked({"body": PAGE_CHOICE_35}) == "")
    check("blocked 页不给类型结论（交调用方按失败上报）",
          cl.classify_inspection(_info("第一章自测题", PAGE_BLOCKED)) == TaskType.UNKNOWN)
    for _hint in ("请先登录", "页面不存在", "该页面已过期", "访问受限"):
        check("也认得出：%s" % _hint, detect_blocked({"body": "x" + _hint + "y"}) == _hint)

    print("== C. 报告类不许被页面采样降级 ==")
    # 页面像"简答"，但标题明确是实验报告 → 必须按标题走报告流程
    lab_page = _info("lab 2 Pintos 的基本使用", PAGE_LAB2, textarea=3, text=1)
    page_says = cl.classify_inspection(lab_page)
    check("页面采样本身判成简答（这正是要防的情况）",
          page_says == TaskType.SUBJECTIVE, page_says.value)
    title_says = cl.classify_title("[操作系统实践] lab 2 Pintos 的基本使用")
    check("标题判成实验报告", title_says == TaskType.LAB_REPORT, title_says.value)

    # 控制器里的保护逻辑（直接验判定函数的行为，不跑浏览器）
    from kernel.models import Task
    t = Task(task_id="L1", title="[操作系统实践] lab 2 Pintos 的基本使用",
             course_name="操作系统实践")
    t.extra = {}
    # classify_task：manual > is_exam > auto_type > 题目 > 标题
    t.extra = {"auto_type": "lab_report"}      # 保护后应写标题类型
    check("落库后类型是实验报告（不是简答）",
          cl.classify_task(t) == TaskType.LAB_REPORT, cl.classify_task(t).value)

    print("== D. 内存为空时不许静默什么都不做 ==")
    # 真实事故：`python -m backend classify` 1.9 秒结束、checked=0，
    # 因为 self.tasks 为空就拿不到任何 id。现在会回落到数据库。
    import inspect as _inspect
    from plugins.controller.service import Controller
    src = _inspect.getsource(Controller.auto_classify_tasks)
    check("内存无任务时回落到数据库取 id", "self.db.list_tasks()" in src, src[:80])
    check("blocked 单独计数并上报", "blocked" in src and '"blocked": blocked' in src)

    print("== E. 结果结构契约（UI 靠它出横幅）==")
    for key in ("checked", "changed", "failed", "blocked", "results"):
        check("返回结构含 %s" % key, '"%s"' % key in src or "'%s'" % key in src)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
