# -*- coding: utf-8 -*-
"""实验定义 schema：加载 / 校验 / 匹配。

设计要点：
1. **实验是数据，不是代码**——每个实验一个 YAML，改实验不改 Python；
2. **匹配要精确**——旧的泛词正则（"抓包"/"数据包"）会让手册 7 个实验
   全部命中同一个，这里用 strong/weak/exclude + priority 分级；
3. **校验要严格**——定义写错时给出「哪个文件、哪个字段、错在哪」，
   而不是运行到一半才崩；
4. **零依赖**——只用标准库 + 项目已有的 yaml（config 已在用）。

字段说明见 docs/实验框架设计.md。
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = [
    "ExperimentSpec", "SpecError", "load_spec_file", "load_specs", "validate_spec",
    "match_score", "EXPERIMENT_ID_RE",
]

EXPERIMENT_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")

# 允许的枚举值
#   local  = 本机抓包（tshark / Wireshark）
#   server = 在远端服务器上跑命令
#   both   = 本机 + 服务器
#   code   = 代码类实验（生成源码 → 编译 → 自测）
#   linux  = 在 Linux 环境（WSL / 本机 shell）跑真实命令 + 真窗口截图取证
ENVIRONMENTS = ("local", "server", "both", "code", "linux")
ANSWER_KINDS = ("fact", "static", "computed", "manual")
EXTRACT_KINDS = ("field", "count", "static", "distinct", "seq", "computed")
PICKS = ("most_common", "first", "last", "distinct", "min", "max")
TRIGGER_KINDS = ("command", "none", "http")
STAGE_KINDS = ("", "command", "shot")


class SpecError(Exception):
    """定义文件不合法（消息里带文件与字段，便于直接定位）。"""


def _str_list(v) -> list:
    """YAML 字段容错：字符串 → [字符串]；列表 → 逐项转字符串；空 → []。"""
    if v is None or v == "":
        return []
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v if str(x)]
    return [str(v)]


def _yaml_load(text: str):
    """用项目已有依赖解析 YAML；失败时给出清晰错误。"""
    try:
        import yaml
        return yaml.safe_load(text)
    except ImportError:  # pragma: no cover - pyyaml 是既有依赖
        raise SpecError("缺少 PyYAML（requirements.txt 已包含，请先安装依赖）")
    except Exception as e:
        raise SpecError("YAML 解析失败: %s" % e)


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------
@dataclass
class Stage:
    """一个采集阶段。"""
    id: str
    caption: str = ""
    capture_filter: str = ""
    fallback_filter: str = ""    # 主过滤器抓不到时的备用（如 host 名解析失败）
    display_filter: str = ""
    duration: int = 20
    packet_limit: int = 500
    trigger: dict = field(default_factory=dict)
    command: str = ""            # 服务器/shell 类实验用
    script: str = ""             # 内置脚本（迁移自旧 PROTO_LAYER_SCRIPT）
    optional: bool = False       # 允许失败（如"等背景流量"可能抓不到）
    server_only: bool = False    # 只在服务器上跑（本机模式跳过）

    # ---- linux（WSL / 本机 shell）类实验用；空值 = 旧行为，7 个旧 YAML 不受影响 ----
    kind: str = ""               # ""(按现状) | command | shot
    interpreter: str = ""        # ""(Windows cmd) | wsl | bash
    user: str = ""               # WSL 登录用户（空 = 发行版默认用户）
    distro: str = ""             # WSL 发行版（空 = 默认发行版）
    shot_title: list = field(default_factory=list)   # 截图要匹配的窗口标题关键词
    shot_argv: list = field(default_factory=list)    # 启动可见窗口的命令（argv 列表）
    shot_wait: int = 12          # 等窗口出现的秒数
    shot_stdin: str = ""         # 喂给窗口内程序的标准输入（写为 LF 文件，argv 里用 {stdin_file} 引用）
    shot_by: str = "auto"        # auto | title（标题稳定）| new（标题会被程序改写时用）
    shot_settle: int = 0         # 认出窗口后再等几秒（等输出画完）

    @staticmethod
    def from_dict(d: dict, where: str) -> "Stage":
        if not isinstance(d, dict):
            raise SpecError("%s: collect 项必须是对象" % where)
        sid = str(d.get("id") or "").strip()
        if not sid:
            raise SpecError("%s: collect 项缺 id" % where)
        trig = d.get("trigger") or {}
        if not isinstance(trig, dict):
            raise SpecError("%s: collect.%s.trigger 必须是对象" % (where, sid))
        return Stage(
            id=sid,
            caption=str(d.get("caption") or ""),
            capture_filter=str(d.get("capture_filter") or ""),
            fallback_filter=str(d.get("fallback_filter") or ""),
            display_filter=str(d.get("display_filter") or ""),
            duration=int(d.get("duration") or 20),
            packet_limit=int(d.get("packet_limit") or 500),
            trigger=dict(trig),
            command=str(d.get("command") or ""),
            script=str(d.get("script") or ""),
            optional=bool(d.get("optional")),
            server_only=bool(d.get("server_only")),
            kind=str(d.get("kind") or ""),
            interpreter=str(d.get("interpreter") or ""),
            user=str(d.get("user") or ""),
            distro=str(d.get("distro") or ""),
            shot_title=_str_list(d.get("shot_title")),
            shot_argv=_str_list(d.get("shot_argv")),
            shot_wait=int(d.get("shot_wait") or 12),
            shot_stdin=str(d.get("shot_stdin") or ""),
            shot_by=str(d.get("shot_by") or "auto"),
            shot_settle=int(d.get("shot_settle") or 0),
        )


@dataclass
class Evidence:
    """一条证据（一张截图/一份产物），带语义。"""
    id: str
    from_stage: str = ""
    display_filter: str = ""
    caption: str = ""
    proves: str = ""
    kind: str = "screenshot"      # screenshot | text | diagram

    @staticmethod
    def from_dict(d: dict, where: str) -> "Evidence":
        if not isinstance(d, dict):
            raise SpecError("%s: evidence 项必须是对象" % where)
        eid = str(d.get("id") or "").strip()
        if not eid:
            raise SpecError("%s: evidence 项缺 id" % where)
        return Evidence(
            id=eid,
            from_stage=str(d.get("from") or d.get("from_stage") or ""),
            display_filter=str(d.get("display_filter") or ""),
            caption=str(d.get("caption") or ""),
            proves=str(d.get("proves") or ""),
            kind=str(d.get("kind") or "screenshot"),
        )


@dataclass
class Fact:
    """一条事实：从抓包结果里提取的结构化数据。"""
    key: str
    label: str = ""
    from_stage: str = ""
    extract: dict = field(default_factory=dict)

    @staticmethod
    def from_dict(d: dict, where: str) -> "Fact":
        if not isinstance(d, dict):
            raise SpecError("%s: facts 项必须是对象" % where)
        key = str(d.get("key") or "").strip()
        if not key:
            raise SpecError("%s: facts 项缺 key" % where)
        ex = d.get("extract") or {}
        if not isinstance(ex, dict):
            raise SpecError("%s: facts.%s.extract 必须是对象" % (where, key))
        kind = str(ex.get("kind") or "field")
        if kind not in EXTRACT_KINDS:
            raise SpecError("%s: facts.%s.extract.kind 非法（%s），允许: %s"
                            % (where, key, kind, "/".join(EXTRACT_KINDS)))
        return Fact(
            key=key,
            label=str(d.get("label") or ""),
            from_stage=str(d.get("from") or ""),
            extract=dict(ex),
        )


@dataclass
class Question:
    """手册里的一个问题 + 答案推导规则。"""
    id: str
    text: str = ""
    answer: dict = field(default_factory=dict)

    @staticmethod
    def from_dict(d: dict, where: str) -> "Question":
        if not isinstance(d, dict):
            raise SpecError("%s: questions 项必须是对象" % where)
        qid = str(d.get("id") or "").strip()
        if not qid:
            raise SpecError("%s: questions 项缺 id" % where)
        ans = d.get("answer") or {}
        if not isinstance(ans, dict):
            raise SpecError("%s: questions.%s.answer 必须是对象" % (where, qid))
        kind = str(ans.get("kind") or "manual")
        if kind not in ANSWER_KINDS:
            raise SpecError("%s: questions.%s.answer.kind 非法（%s），允许: %s"
                            % (where, qid, kind, "/".join(ANSWER_KINDS)))
        return Question(id=qid, text=str(d.get("text") or ""), answer=dict(ans))


@dataclass
class Deliverable:
    """交付物（对应手册的 Turn-in）。"""
    kind: str                     # drawing | figure | questions | code | file
    title: str = ""
    builder: str = ""             # 绘图器 ID（diagrams.py）
    stage: str = ""
    note: str = ""

    @staticmethod
    def from_dict(d: dict, where: str) -> "Deliverable":
        if not isinstance(d, dict):
            raise SpecError("%s: deliverables 项必须是对象" % where)
        kind = str(d.get("kind") or "").strip()
        if not kind:
            raise SpecError("%s: deliverables 项缺 kind" % where)
        return Deliverable(
            kind=kind,
            title=str(d.get("title") or ""),
            builder=str(d.get("builder") or ""),
            stage=str(d.get("stage") or ""),
            note=str(d.get("note") or ""),
        )


@dataclass
class MatchRule:
    """匹配规则：strong 命中即高置信；weak 累计；exclude 一票否决。"""
    strong: list = field(default_factory=list)
    weak: list = field(default_factory=list)
    weak_min: int = 1
    exclude: list = field(default_factory=list)
    priority: int = 0

    @staticmethod
    def from_dict(d: dict) -> "MatchRule":
        if not isinstance(d, dict):
            return MatchRule()
        return MatchRule(
            strong=[str(x) for x in (d.get("strong") or [])],
            weak=[str(x) for x in (d.get("weak") or [])],
            weak_min=int(d.get("weak_min") or 1),
            exclude=[str(x) for x in (d.get("exclude") or [])],
            priority=int(d.get("priority") or 0),
        )


@dataclass
class ExperimentSpec:
    """一个实验的完整定义。"""
    id: str
    name: str
    order: int = 999
    course: str = ""
    objective: str = ""
    textbook: str = ""
    source: str = ""
    environment: str = "local"
    requires: list = field(default_factory=list)
    targets: list = field(default_factory=list)
    collect: list = field(default_factory=list)          # list[Stage]
    evidence: list = field(default_factory=list)         # list[Evidence]
    facts: list = field(default_factory=list)            # list[Fact]
    questions: list = field(default_factory=list)        # list[Question]
    deliverables: list = field(default_factory=list)     # list[Deliverable]
    match: MatchRule = field(default_factory=MatchRule)
    report: dict = field(default_factory=dict)
    code: dict = field(default_factory=dict)             # code 类实验配置
    raw: dict = field(default_factory=dict)
    path: str = ""

    # ---- 便捷查询 ----
    def stage(self, sid: str):
        for s in self.collect:
            if s.id == sid:
                return s
        return None

    @property
    def needs_capture(self) -> bool:
        return any(s.capture_filter or not s.script for s in self.collect) \
            and self.environment in ("local", "both")

    @property
    def report_sections(self) -> list:
        return list((self.report or {}).get("sections") or [])

    @property
    def report_emphasis(self) -> str:
        return str((self.report or {}).get("emphasis") or "")

    def to_dict(self) -> dict:
        """给 UI/诊断用的纯数据视图。"""
        return {
            "id": self.id, "name": self.name, "order": self.order,
            "course": self.course, "objective": self.objective,
            "textbook": self.textbook, "environment": self.environment,
            "requires": self.requires, "targets": self.targets,
            "stages": [{"id": s.id, "caption": s.caption,
                        "capture_filter": s.capture_filter,
                        "duration": s.duration} for s in self.collect],
            "facts": [{"key": f.key, "label": f.label} for f in self.facts],
            "questions": [{"id": q.id, "text": q.text} for q in self.questions],
            "deliverables": [{"kind": d.kind, "title": d.title,
                              "builder": d.builder} for d in self.deliverables],
        }


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------
def validate_spec(spec: ExperimentSpec, where: str = "") -> None:
    """结构校验：有问题直接抛 SpecError（消息带文件+字段）。"""
    where = where or spec.path or spec.id
    if not EXPERIMENT_ID_RE.match(spec.id or ""):
        raise SpecError("%s: id 非法（%r），须为小写字母开头的 a-z0-9_，2~41 字符"
                        % (where, spec.id))
    if not spec.name:
        raise SpecError("%s: 缺 name" % where)
    if spec.environment not in ENVIRONMENTS:
        raise SpecError("%s: environment 非法（%r），允许: %s"
                        % (where, spec.environment, "/".join(ENVIRONMENTS)))

    stage_ids = [s.id for s in spec.collect]
    dup = {x for x in stage_ids if stage_ids.count(x) > 1}
    if dup:
        raise SpecError("%s: collect 里 id 重复: %s" % (where, "、".join(sorted(dup))))

    # 引用完整性：evidence/facts 指向的 stage 必须存在
    for e in spec.evidence:
        if e.from_stage and e.from_stage not in stage_ids:
            raise SpecError("%s: evidence.%s 引用了不存在的阶段 %r（可用: %s）"
                            % (where, e.id, e.from_stage, "、".join(stage_ids) or "无"))
    for f in spec.facts:
        if f.from_stage and f.from_stage not in stage_ids:
            raise SpecError("%s: facts.%s 引用了不存在的阶段 %r（可用: %s）"
                            % (where, f.key, f.from_stage, "、".join(stage_ids) or "无"))

    # 答案引用的事实必须存在（static/manual 除外）
    fact_keys = {f.key for f in spec.facts}
    for q in spec.questions:
        kind = str(q.answer.get("kind") or "")
        if kind == "fact":
            fk = str(q.answer.get("fact") or "")
            if not fk:
                raise SpecError("%s: questions.%s 的 answer 缺 fact" % (where, q.id))
            if fk not in fact_keys:
                raise SpecError("%s: questions.%s 引用了不存在的事实 %r（可用: %s）"
                                % (where, q.id, fk, "、".join(sorted(fact_keys)) or "无"))

    # 已知的绘图器（未知只警告不报错：允许用户自定义）
    # 采集阶段必须有"如何取数"：capture_filter / script / command / trigger 之一。
    # 只有 trigger 也算合法——那是"跑个命令拿输出"的探测阶段（如 ipconfig 读本机参数）。
    # linux 类实验再加两种：纯命令阶段（command + interpreter）、截图阶段（shot）。
    if spec.environment == "linux" or any(s.kind for s in spec.collect):
        for s in spec.collect:
            if s.kind not in STAGE_KINDS:
                raise SpecError("%s: collect.%s.kind 非法（%r），允许: %s"
                                % (where, s.id, s.kind,
                                   "/".join(k for k in STAGE_KINDS if k)))
            if s.kind == "shot":
                if not s.shot_title:
                    raise SpecError("%s: collect.%s 是截图阶段但缺 shot_title"
                                    "（用于匹配窗口标题）" % (where, s.id))
                if not s.shot_argv:
                    raise SpecError("%s: collect.%s 是截图阶段但缺 shot_argv"
                                    "（用于启动可见窗口）" % (where, s.id))
                continue
            if not (s.command or s.script or s.capture_filter or s.trigger):
                raise SpecError("%s: collect.%s 既没有 command 也没有 script/"
                                "capture_filter/trigger" % (where, s.id))
        return

    for s in spec.collect:
        if not (s.capture_filter or s.script or s.command or s.trigger):
            raise SpecError("%s: collect.%s 既没有 capture_filter 也没有 script/command/trigger"
                            % (where, s.id))


# ---------------------------------------------------------------------------
# 加载
# ---------------------------------------------------------------------------
def load_spec_file(path: Path | str) -> ExperimentSpec:
    """读一个 YAML → ExperimentSpec（含校验）。"""
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except Exception as e:
        raise SpecError("读取 %s 失败: %s" % (p, e))
    data = _yaml_load(text)
    if not isinstance(data, dict):
        raise SpecError("%s: 顶层必须是对象（实验定义）" % p)
    spec = spec_from_dict(data, str(p))
    validate_spec(spec, str(p))
    return spec


def spec_from_dict(d: dict, where: str = "<dict>") -> ExperimentSpec:
    """字典 → ExperimentSpec（不做校验，由 validate_spec 负责）。"""
    def _list(key) -> list:
        v = d.get(key)
        return list(v) if isinstance(v, (list, tuple)) else []

    return ExperimentSpec(
        id=str(d.get("id") or "").strip(),
        name=str(d.get("name") or "").strip(),
        order=int(d.get("order") or 999),
        course=str(d.get("course") or ""),
        objective=str(d.get("objective") or ""),
        textbook=str(d.get("textbook") or ""),
        source=str(d.get("source") or ""),
        environment=str(d.get("environment") or "local"),
        requires=[r for r in _list("requires") if isinstance(r, dict)],
        targets=[t for t in _list("targets") if isinstance(t, dict)],
        collect=[Stage.from_dict(x, where) for x in _list("collect")],
        evidence=[Evidence.from_dict(x, where) for x in _list("evidence")],
        facts=[Fact.from_dict(x, where) for x in _list("facts")],
        questions=[Question.from_dict(x, where) for x in _list("questions")],
        deliverables=[Deliverable.from_dict(x, where) for x in _list("deliverables")],
        match=MatchRule.from_dict(d.get("match") or {}),
        report=dict(d.get("report") or {}),
        code=dict(d.get("code") or {}),
        raw=dict(d),
        path=where if where != "<dict>" else "",
    )


def load_specs(dirs: list) -> tuple:
    """扫描若干目录，返回 (specs, problems)。

    - 按 order 再按 id 排序；
    - **单个文件坏不影响其它**（problems 里如实报告），
      因为实验定义是用户可编辑的数据，一个写错不该让整个实验功能不可用。
    """
    found: list = []
    problems: list = []
    seen: set = set()
    for d in dirs or []:
        p = Path(d)
        if not p.is_dir():
            continue
        for f in sorted(p.glob("*.yaml")) + sorted(p.glob("*.yml")):
            try:
                spec = load_spec_file(f)
            except SpecError as e:
                problems.append(str(e))
                continue
            except Exception as e:                     # 兜底：绝不因一个文件崩
                problems.append("%s: %s" % (f, e))
                continue
            if spec.id in seen:
                problems.append("%s: 实验 id 重复（%s），已忽略后者" % (f, spec.id))
                continue
            seen.add(spec.id)
            found.append(spec)
    found.sort(key=lambda s: (s.order, s.id))
    return found, problems


# ---------------------------------------------------------------------------
# 匹配
# ---------------------------------------------------------------------------
def match_score(spec: ExperimentSpec, text: str, exclude_text: str | None = None) -> tuple:
    """给一段文本（任务标题+课程+要求）打分 → (score, reason)。

    - exclude 命中 → (-1, 原因)，一票否决；
    - strong 命中 → 每条 +10；
    - weak 命中 → 每条 +2，不足 weak_min 则整体判不匹配（返回 -1）；
    - priority 作为最终加权（越大越优先）。

    `exclude_text`：**排除词的判定文本**。默认与 `text` 相同；但如果 `text` 里
    混进了**老师材料**（课程指导书常把整学期的实验目录都列上），排除词会被
    别次实验的名字误伤——实测踩过：Lab1 的指导书第一页列着"Lab2 PintOS环境搭建"，
    而 Lab1 的定义里 `exclude: [pintos]` 本意是防 Lab2 串台，结果把**正确的 Lab1
    自己**否决掉（score=-1），系统退而匹配到了 TCP 实验。
    所以按任务匹配时，排除词只看标题/课程/要求，不看材料正文。
    """
    t = (text or "").lower()
    if not t.strip():
        return -1, "文本为空"
    rule = spec.match

    ex_t = (t if exclude_text is None else str(exclude_text or "").lower())
    for pat in rule.exclude:
        try:
            if pat and re.search(pat, ex_t, re.I):
                return -1, "命中排除词 %r" % pat
        except re.error:
            continue

    hits = []
    strong_hits = 0
    for pat in rule.strong:
        if _safe_search(pat, t):
            strong_hits += 1
            hits.append(str(pat))

    weak_hits = 0
    for pat in rule.weak:
        if _safe_search(pat, t):
            weak_hits += 1
            hits.append(str(pat))

    # 关键：没有 strong 命中时，weak 必须够数——否则"抓包"这类泛词
    # 会让手册 7 个实验全部命中同一个（这正是旧实现的 bug）。
    need_weak = max(1, int(rule.weak_min or 1))
    if strong_hits == 0 and weak_hits < need_weak:
        return -1, "无 strong 命中且 weak 不足（%d<%d）" % (weak_hits, need_weak)

    # 分层打分，杜绝"泛词靠 priority 抢占精确命中"：
    #   有 strong 命中 → 1000 档（strong 数越多越高，priority 只做同档微调）
    #   仅 weak 命中    → 100 档（永远输给任何 strong 命中）
    if strong_hits:
        score = 1000 + strong_hits * 40 + weak_hits * 4 + max(0, int(rule.priority or 0))
    else:
        score = 100 + weak_hits * 4 + max(0, int(rule.priority or 0))
    return score, "命中: " + "、".join(hits[:6])


def _safe_search(pat: str, text: str) -> bool:
    try:
        return bool(pat) and bool(re.search(pat, text, re.I))
    except re.error:
        return False
