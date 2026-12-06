"""核心数据模型：任务类型、状态、作业/考试/题目、答案。

内核共享领域语言：插件之间传递的 Task/Question/Answer 都在这里定义，
任何插件不得私自扩展字段语义（新增字段走 extra 字典）。
"""
from __future__ import annotations
from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Any
from datetime import datetime


class TaskType(str, Enum):
    """作业/任务内容分类（需求4）。"""
    CHOICE = "choice"           # 选择题
    FILL = "fill"               # 填空题
    JUDGE = "judge"             # 判断题
    SUBJECTIVE = "subjective"   # 简答/论述
    UPLOAD = "upload"           # 需上传文件（纸质作业照片等）
    LAB_REPORT = "lab_report"   # 实验报告
    EXAM = "exam"               # 考试
    MIXED = "mixed"             # 混合题型
    UNKNOWN = "unknown"

    @property
    def label(self) -> str:
        return _TYPE_LABEL.get(self.value, self.value)


_TYPE_LABEL = {
    "choice": "选择题", "fill": "填空题", "judge": "判断题",
    "subjective": "简答/论述", "upload": "上传文件",
    "lab_report": "实验报告", "exam": "考试",
    "mixed": "混合题型", "unknown": "未知",
}


class TaskStatus(str, Enum):
    NOT_STARTED = "not_started"   # 未开始/未交
    IN_PROGRESS = "in_progress"   # 进行中
    SUBMITTED = "submitted"       # 已提交/已交
    GRADED = "graded"             # 已评分
    OVERDUE = "overdue"           # 已逾期

    @property
    def label(self) -> str:
        return _STATUS_LABEL.get(self.value, self.value)


_STATUS_LABEL = {
    "not_started": "未交", "in_progress": "进行中",
    "submitted": "已交", "graded": "已评分", "overdue": "已逾期",
}


class QuestionType(int, Enum):
    """题目类型码（沿用超星接口）。"""
    SINGLE = 0      # 单选
    MULTI = 1       # 多选
    FILL = 2        # 填空
    JUDGE = 3       # 判断
    SHORT = 4       # 简答
    UNKNOWN = -1


def qid_sort_key(qid) -> tuple:
    """题号排序键：含数字的按数值排（避免 "10" 排在 "2" 前面导致整片错位）。

    兼容 "10"、"m10"、"q3-1" 等（材料题 qid 为 "m"+下标）。任何地方要按题号排序都走这里。
    """
    import re as _re
    s = str(qid or "")
    m = _re.search(r"(\d+)", s)
    return (0, int(m.group(1)), s) if m else (1, 0, s)


@dataclass
class Course:
    course_id: str
    class_id: str
    cpi: str
    name: str
    teacher: str = ""
    enc: str = ""
    url: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Question:
    qid: str
    content: str                       # 题干
    qtype: QuestionType                # 题型
    options: list = field(default_factory=list)   # 选项 [{label:A, text:...}]
    blanks: int = 0                    # 填空题空格数
    score: float = 0.0
    raw: dict = field(default_factory=dict)

    @property
    def type_label(self) -> str:
        return _QTYPE_LABEL.get(self.qtype, "未知")


_QTYPE_LABEL = {
    QuestionType.SINGLE: "单选", QuestionType.MULTI: "多选",
    QuestionType.FILL: "填空", QuestionType.JUDGE: "判断",
    QuestionType.SHORT: "简答", QuestionType.UNKNOWN: "未知",
}

# 本地阶段（P1-1）：未作答 → 已作答(未核对) → 已核对 → 已回填(草稿) → 已提交(待确认) → 平台已交
STAGE_LABELS = {
    "": "未作答",
    "answered": "已作答·待核对",
    "checked": "已核对",
    "filled": "已回填·草稿已存",
    "submitted_pending": "已提交·待确认",
    "platform_done": "平台已交",
}
STAGE_ORDER = {"": 0, "answered": 1, "checked": 2, "filled": 3,
               "submitted_pending": 4, "platform_done": 5}


@dataclass
class Answer:
    qid: str
    value: Any                         # 单选/多选/填空/判断/简答的作答值（最终值）
    confidence: float = 0.0            # 0~1：**模型自报置信度**（未经标定，仅作参考）
    source: str = "llm"                # llm / manual / omitted / humanized
    rationale: str = ""                # 解析/理由
    raw: Any = None                    # 净化前原文（P0-11，随答案落库可追溯）
    # 人设化"故意答错"时保存的**真答案**（AI 原本答对的版本）：
    # 核对框/核对单据此显示"正确答案是什么"，并可一键还原。
    # None / 空 表示从未被故意改错。
    true_value: Any = None
    # 可靠度记录：{ai_value, reliability:{trust,flags,...}, recheck} —— 与模型自报置信度分开存
    reliability: dict = field(default_factory=dict)

    @property
    def was_changed(self) -> bool:
        """当前答案与"真答案"不同（= 被故意答错过）。"""
        tv = self.true_value
        if tv is None or tv == [] or tv == "":
            return False
        return str(self.value) != str(tv)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Task:
    """一个作业或考试（需求1/2/4/8）。"""
    task_id: str                       # workId / examId
    title: str
    course_id: str = ""
    course_name: str = ""
    class_id: str = ""
    cpi: str = ""
    enc: str = ""
    url: str = ""
    task_type: TaskType = TaskType.UNKNOWN
    status: TaskStatus = TaskStatus.NOT_STARTED
    stage: str = ""                    # 本地阶段（P1-1）：见 STAGE_LABELS
    deadline: str = ""                 # 原始截止文本，如 剩余444小时20分钟
    deadline_ts: float = 0.0           # 解析后的截止时间戳，0 表示未知
    is_exam: bool = False
    questions: list = field(default_factory=list)
    extra: dict = field(default_factory=dict)

    @property
    def hours_left(self):
        """距离截止还有多少小时，未知返回 None。"""
        if not self.deadline_ts:
            return None
        return (self.deadline_ts - datetime.now().timestamp()) / 3600

    @property
    def deadline_dt(self):
        return datetime.fromtimestamp(self.deadline_ts) if self.deadline_ts else None

    @property
    def type_label(self) -> str:
        return self.task_type.label

    def safe_extra(self) -> dict:
        """**保证返回 dict** 的 `extra` 读取口（界面/插件都该走它）。

        为什么需要：`extra` 的契约是字典，但库里可能留下非 dict 的历史脏值
        （二次 json 编码 → 字符串；旧版本/外部脚本写入 → 列表/int）。
        代码里遍布 `(t.extra or {}).get(...)`，而 `or {}` **只挡 None/空**，
        拿到字符串就 `AttributeError`。其中几处（`_stage_text`、`_card_title`、
        `menu_spec.Ctx.__init__`）处在"右键改类型"与"右键菜单打开"的
        **必经之路**上 —— 一抛，整条交互链路就断了，用户看到"点了没反应"。

        `_task_from_row` 已在读库时收敛成 dict，这里是**第二道防线**
        （对象可能不经过那条路径就被构造/篡改）。
        """
        ex = getattr(self, "extra", None)
        return ex if isinstance(ex, dict) else {}

    def merge_extra(self, updates: dict) -> dict:
        """在保证 dict 的前提下合并写回 `extra`（**不改原字典**，便于回滚）。

        直接 `{**(t.extra or {})}` 遇到脏值会抛
        `TypeError: 'str' object is not a mapping` —— 又一条"点了没反应"。
        """
        merged = dict(self.safe_extra())
        merged.update(updates or {})
        try:
            self.extra = merged
        except Exception:
            pass
        return merged

    @property
    def status_label(self) -> str:
        return self.status.label

    @property
    def stage_label(self) -> str:
        return STAGE_LABELS.get(self.stage, "")

    def to_dict(self) -> dict:
        d = asdict(self)
        d["task_type"] = self.task_type.value
        d["status"] = self.status.value
        d["questions"] = [
            dict(asdict(q), qtype=q.qtype.value) for q in self.questions
        ]
        return d
