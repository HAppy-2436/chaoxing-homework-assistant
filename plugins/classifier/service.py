# -*- coding: utf-8 -*-
"""任务分类器（需求4 + P2-9）：按标题/题型自动归类作业与考试。

P2-9：词边界匹配（英文词不误命中子串）、加权评分（多信号叠加）、
弱词降权（"图片/照片/附件/报告/材料"这类泛词权重低）、
支持手动改类型（task.extra["manual_type"] 优先，GUI 可设置并持久化）。
"""
from __future__ import annotations
import re
from typing import Iterable
from kernel.models import TaskType, Task, QuestionType


_DEFAULT_HINTS = {
    TaskType.EXAM: ["考试", "测验", "期末", "期中", "exam", "quiz"],
    TaskType.LAB_REPORT: ["实验报告", "实践报告", "实训报告", "实习报告", "实验", "实践",
                          "实训", "实习", "课程设计", "大作业", "调研", "report", "lab"],
    TaskType.UPLOAD: ["上传", "照片", "纸质", "图片", "拍照", "附件", "上传文件", "文件上传"],
    TaskType.CHOICE: ["选择题", "单选", "多选", "客观题", "选择", "自测", "quiz"],
    TaskType.FILL: ["填空题", "填空"],
    TaskType.JUDGE: ["判断题", "判断", "对错"],
    TaskType.SUBJECTIVE: ["简答", "论述", "主观", "作文", "论文", "心得", "感想", "essay"],
}

# P2-9：泛词降权（单独出现不足以定类）
_WEAK_WORDS = {"图片", "照片", "附件", "报告", "材料", "文档", "纸质", "拍照", "自测"}
_WEAK_WEIGHT = 0.35
_STRONG_WEIGHT = 1.0
_MIN_SCORE = 0.5   # 仅弱词命中（<0.5）→ UNKNOWN

# 组合强信号：「XX报告」类标题（"报告"是弱词，但前缀是实践/实验类就是实验报告）
_BOOST_PATTERNS = [
    (re.compile(r"(实践|实验|实训|实习|调研|调查|设计)\s*报告"), TaskType.LAB_REPORT, 1.5),
]

_ORDER = [TaskType.EXAM, TaskType.LAB_REPORT, TaskType.UPLOAD,
          TaskType.CHOICE, TaskType.FILL, TaskType.JUDGE, TaskType.SUBJECTIVE]

# 答题页正文里的**题型段落**关键词 → 任务类型。
# 超星会明写「一. 单选题（共35题，100分）」「二. 简答题（共10题）」，
# 这是页面里最可靠的信号（比数控件强：自定义控件数不到）。
# 顺序有讲究：多选要在单选之前判（"多选题"里含"选择题"）。
_QUESTION_KINDS = (
    (("多选题", "多项选择"), TaskType.CHOICE),
    (("单选题", "单项选择", "选择题"), TaskType.CHOICE),
    (("判断题", "判断对错"), TaskType.JUDGE),
    (("填空题",), TaskType.FILL),
    (("简答题", "论述题", "问答题"), TaskType.SUBJECTIVE),
)


def _hit(title_l: str, word: str) -> bool:
    """P2-9：英文/数字词用词边界（exam 不命中 examination），中文用子串。"""
    wl = word.lower()
    if re.search(r"[a-z0-9]", wl):
        return bool(re.search(r"\b" + re.escape(wl) + r"\b", title_l))
    return wl in title_l


class Classifier:
    def __init__(self, hints: dict | None = None):
        self.hints: dict[TaskType, list[str]] = dict(_DEFAULT_HINTS)
        if hints:
            for key, words in hints.items():
                try:
                    self.hints[TaskType(key)] = list(words)
                except Exception:
                    pass

    def score_title(self, title: str) -> dict:
        """P2-9：加权评分（strong 1.0 / weak 0.35，多词叠加 + 组合强信号）。"""
        t = (title or "").lower()
        scores = {}
        for tt, words in self.hints.items():
            s = 0.0
            for w in words:
                if not w:
                    continue
                if _hit(t, w):
                    s += _WEAK_WEIGHT if w in _WEAK_WORDS else _STRONG_WEIGHT
            if s > 0:
                scores[tt] = s
        for pat, tt, boost in _BOOST_PATTERNS:
            if pat.search(t):
                scores[tt] = scores.get(tt, 0.0) + boost
        return scores

    def classify_title(self, title: str) -> TaskType:
        """按标题关键词分类：最高分获胜，同分按优先级。"""
        scores = self.score_title(title)
        if not scores:
            return TaskType.UNKNOWN

        def key(kv):
            tt, s = kv
            prio = -_ORDER.index(tt) if tt in _ORDER else -len(_ORDER)
            return (s, prio)
        best_tt, best_s = max(scores.items(), key=key)
        if best_s < _MIN_SCORE:   # 仅泛词命中不定类
            return TaskType.UNKNOWN
        return best_tt

    def classify_inspection(self, info: dict) -> TaskType:
        """页面级分类（"点开就能看出来"）。

        判定顺序（可靠性从高到低）：

        1. 页面是"打不开"的（无权限/需登录）→ UNKNOWN，由调用方按**失败**上报
           （不能混成"信号不足"，那会把真原因吞掉）；
        2. 正文里的**题型段落** —— 超星答题页会明写「一. 单选题（共35题，100分）」
           「一. 简答题（共10题）」。这比数控件可靠得多：
           超星的单选/多选是自定义 `li`，`input[type=radio]` 数是 0（真实事故：
           一份 35 道单选题的自测卷被判成"简答题"）；
        3. 报告/实践类标题特征（原有 `_BOOST_PATTERNS`）；
        4. DOM 控件计数（原有逻辑，作为兜底）。
        """
        if not isinstance(info, dict):
            return TaskType.UNKNOWN
        if info.get("blocked"):
            return TaskType.UNKNOWN

        title = str(info.get("title") or "")
        body = str(info.get("body") or "")
        low = (title + "\n" + body).lower()

        # ---- 2) 标题就写明是"报告" → 直接定实验报告 ----
        #    放在正文题型之前：一份"实践报告"页面里也可能有"一. 简答题"小节，
        #    那就该走报告流程，而不是被判成简答题。
        for pat, tt, _b in _BOOST_PATTERNS:
            if pat.search(title):
                return tt

        # ---- 3) 正文题型段落（最可靠的题型信号）----
        kinds = {tt for words, tt in _QUESTION_KINDS if any(w in body for w in words)}
        if len(kinds) == 1:
            return next(iter(kinds))
        if len(kinds) > 1:
            return TaskType.MIXED

        # ---- 4) 正文里的报告/实践类词 ----
        for pat, tt, _b in _BOOST_PATTERNS:
            if pat.search(low):
                return tt

        # ---- 5) DOM 控件兜底（含超星的自定义选项控件）----
        try:
            radio = int(info.get("radio") or 0)
            checkbox = int(info.get("checkbox") or 0)
            choice_like = int(info.get("choice_like") or 0)
            textarea = int(info.get("textarea") or 0) + int(info.get("text_input") or 0)
            file_input = int(info.get("file_input") or 0)
        except Exception:
            return TaskType.UNKNOWN
        has_choice = (radio + checkbox + choice_like) > 0
        has_text_ans = textarea > 0
        if has_choice and has_text_ans:
            return TaskType.MIXED
        if has_choice:
            return TaskType.CHOICE
        if file_input > 0 and not has_text_ans:
            return TaskType.UPLOAD
        if has_text_ans:
            return TaskType.SUBJECTIVE
        if file_input > 0:
            return TaskType.UPLOAD
        return TaskType.UNKNOWN

    def classify_by_questions(self, questions: Iterable) -> TaskType:
        """根据实际题目构成分类（更准确）。"""
        types = set()
        for q in questions:
            qt = q.qtype if hasattr(q, "qtype") else q.get("qtype")
            types.add(qt)
        mapping = {
            QuestionType.SINGLE: TaskType.CHOICE, QuestionType.MULTI: TaskType.CHOICE,
            QuestionType.FILL: TaskType.FILL, QuestionType.JUDGE: TaskType.JUDGE,
            QuestionType.SHORT: TaskType.SUBJECTIVE,
        }
        mapped = {mapping.get(t) for t in types if t in mapping}
        if len(mapped) == 1:
            return next(iter(mapped))
        if len(mapped) > 1:
            return TaskType.MIXED
        return TaskType.UNKNOWN

    def classify_task(self, task: Task) -> TaskType:
        """综合分类：手动改类型（extra.manual_type）> 页面识别（extra.auto_type）
        > 题目构成 > 标题关键词。"""
        mv = str((getattr(task, "extra", None) or {}).get("manual_type") or "")
        if mv:
            for tt in TaskType:
                if tt.value == mv:
                    return tt
        if task.is_exam:
            return TaskType.EXAM
        av = str((getattr(task, "extra", None) or {}).get("auto_type") or "")
        if av:
            for tt in TaskType:
                if tt.value == av:
                    return tt
        by_title = self.classify_title(task.title)
        if task.questions:
            by_q = self.classify_by_questions(task.questions)
            if by_q != TaskType.UNKNOWN:
                return by_q
        if by_title == TaskType.UNKNOWN:
            by_title = self.classify_title(
                "%s %s" % (getattr(task, "course_name", "") or "", task.title or ""))
        return by_title