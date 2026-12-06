"""答题引擎（需求5/6/9）：对选择/填空/判断/简答自动作答，支持人工辅助。

流程：LLM 出答案 → 答案净化(剥离思考过程/格式噪声) → 拟人化层(正确率/留空/口吻) → 最终 Answer。
- LLM 失败自动重试一次；
- 不确定且开启 skip_on_uncertain 时留空/跳过，交人工处理；
- accept_uncertain=True（二轮补答）：不再随机/留空，低置信也给出答案，交由核对框标红。
"""
from __future__ import annotations
import contextlib
import threading
from dataclasses import replace as _dc_replace
from typing import Callable, Optional
from kernel.models import Question, Answer, QuestionType
from plugins.answer_clean.service import clean_value
from plugins.reliability.service import (
    assess, apply_recheck, needs_recheck, recheck_question, flag_label)

# 题型 → LLM key
_QKEY = {
    QuestionType.SINGLE: "single", QuestionType.MULTI: "multi",
    QuestionType.FILL: "fill", QuestionType.JUDGE: "judge",
    QuestionType.SHORT: "short",
}


class Solver:
    def __init__(self, llm, humanizer, cfg: dict | None = None):
        self.llm = llm
        self.hz = humanizer
        self.cfg = cfg or {}
        self._stop = threading.Event()   # 取消信号（P1-3：可中断作答）

    def stop(self):
        """请求停止逐题作答（当前题完成后立即中断）。"""
        self._stop.set()

    def reset_stop(self):
        self._stop.clear()

    def stopped(self) -> bool:
        return self._stop.is_set()

    # ---------- 作用域：临时套用课程/本作业的覆盖 ----------
    @contextlib.contextmanager
    def using(self, overrides: dict | None):
        """临时套用生效覆盖（`{section: {key: value}}`），退出即还原。

        为什么用"套用—跑完—还原"而不是把值一路透传：`solve_one` / `_recheck` /
        `_apply_planned_errors` 各自读 `self.cfg`、`self.hz.cfg`、`self.llm.cfg`，
        透传要改十几处签名且容易漏；而作答是**按任务串行**的（JobQueue 单线程），
        作用域内的替换不会串台。任何异常都保证还原（finally）。
        """
        ov = overrides or {}
        old_solver = self.cfg
        old_hz = getattr(getattr(self, "hz", None), "cfg", None)
        old_llm = getattr(getattr(self, "llm", None), "cfg", None)

        def _patch(cur, patch):
            """只把声明里存在的键打补丁，多余键忽略（防止写错键名把对象搞坏）。"""
            if cur is None or not patch:
                return cur
            fields = getattr(type(cur), "__dataclass_fields__", None)
            if not fields:
                return cur
            return _dc_replace(cur, **{k: v for k, v in patch.items() if k in fields})

        try:
            if ov.get("solver"):
                self.cfg = {**(old_solver or {}), **ov["solver"]}
            if ov.get("humanize"):
                self.hz.cfg = _patch(old_hz, ov["humanize"])
            if ov.get("llm"):
                self.llm.cfg = _patch(old_llm, ov["llm"])
            yield self
        finally:
            self.cfg = old_solver
            if old_hz is not None:
                self.hz.cfg = old_hz
            if old_llm is not None:
                self.llm.cfg = old_llm

    def solve_one(self, q: Question, course: str = "",
                  log: Callable[[str], None] | None = None,
                  context: str = "", accept_uncertain: bool = False,
                  retries: int = 1, recheck: bool = False) -> Optional[Answer]:
        """解答单题，返回 Answer（不确定且跳过时返回 None）。

        recheck=True 时对可疑答案追加一次复答校验（题面完整度 + 跨轮次一致性）。
        """
        key = _QKEY.get(q.qtype)
        if key is None:
            return None
        if log:
            log(f"解答 [{q.type_label}] {q.content[:30]}…")

        self.hz.think("answer")   # 拟人化停顿

        res = None
        for attempt in range(retries + 1):
            res = self.llm.answer_question(
                key, q.content, options=q.options, course=course,
                style=self.hz.prompt_style, blanks=q.blanks or 0, context=context,
            )
            if res.ok:
                break
            if attempt < retries:
                if log:
                    log(f"  第 {attempt + 1} 次失败（{res.error}），重试…")
                self.hz.think("action")
        if not res.ok:
            if log:
                log(f"  LLM 失败: {res.error}")
            return None

        data = res.data or {}
        raw_ans = data.get("answer")          # 净化前原文（P0-11：随答案落库可追溯）

        # 剥离思考过程/格式噪声（"答案是 B"、"空1：xx"、解析段落等 → 纯答案）
        cleaned, changed = clean_value(key, raw_ans, options=q.options, blanks=q.blanks or 0)
        if changed:
            if log:
                log(f"  已剥离思考过程/格式噪声 → {str(cleaned)[:40]}")
        raw = cleaned

        conf = res.confidence
        # 逐题型决策：这里**先一律按正确作答**（AI 的答案就是"正确答案"）。
        # 「故意答错」不在单题层面做——统一交给 solve_task 的整卷抽签
        # （否则两个地方一起改，正确率会翻倍偏、真答案也会被覆盖）。
        if accept_uncertain:
            decided = {"value": raw, "confidence": conf, "source": "llm_retry",
                       "rationale": data.get("reason", "")}
        elif q.qtype == QuestionType.FILL:
            vals = raw if isinstance(raw, list) else ([raw] if raw else [])
            decided = self.hz.apply_fill_policy(vals, conf)
        else:
            decided = {"value": raw, "confidence": conf, "source": "llm",
                       "rationale": data.get("reason", "")}

        # 不确定则跳过（人工辅助）：按 LLM 原始置信度判断，
        # 不能被拟人化随机化的 source 绕过（否则低置信题会被乱猜）
        # P0-5：阈值统一走配置 solver.min_confidence（默认 0.35）
        min_conf = 0.35
        try:
            min_conf = float(self.cfg.get("min_confidence", 0.35) or 0.35)
        except Exception:
            pass
        if not accept_uncertain:
            if decided.get("source") == "omitted":
                return None
            if self.cfg.get("skip_on_uncertain", True) and conf < min_conf:
                if log:
                    log("  置信度 %.2f 偏低（阈值 %.2f），留空交人工（二轮补答会再试）" % (conf, min_conf))
                return None
            if decided.get("source") == "humanized":
                # 随机猜出的答案：保留但强制标记"待人工确认"，核对框红标
                decided["rationale"] = (decided.get("rationale") or "") + "（随机猜测，待人工确认）"
        if decided.get("source") == "humanized" and log:
            log("  拟人化调整 → %s（注意：整卷抽签的改错在作答结束后统一进行）"
                % decided.get("value"))

        rel = self._reliability(q, decided.get("value"), conf,
                                recheck=recheck, log=log)
        return Answer(
            qid=q.qid, value=decided.get("value"),
            confidence=decided.get("confidence", conf),
            source=decided.get("source", "llm"),
            rationale=decided.get("rationale", ""),
            raw=raw_ans,          # 净化前原文（P0-11，可追溯；别动这个字段）
            reliability=rel,      # 可靠度体系另存一栏，与自报置信度分开
        )

    def _reliability(self, q, final_value, conf, recheck: bool = False, log=None) -> dict:
        """可靠度记录：AI 原始答案 + 可验证信号（含复答校验）。

        - `ai_value` 给「真实错误率审计」当预测值（人工最终答案当标签）；
        - `reliability` 是本次作答的可信依据（题面是否完整、答案是否落在选项里、
          模型自报置信度多少、复答是否改口）——核对单/GUI 据此排序和标红。
        复答校验失败绝不影响作答：异常一律吞掉并记 flag（宁可少一个信号，不能挂作答）。
        """
        try:
            ass = assess(q, final_value, conf)
            rc = None
            if recheck and needs_recheck(q, ass, final_value):
                rc = self._recheck(q, final_value, ass, log=log)
                if rc is not None:
                    ass = apply_recheck(ass, rc, q=q, value=final_value)
            return {"ai_value": final_value, "reliability": ass,
                    "recheck": (rc if rc and rc.get("ok") else None)}
        except Exception as e:
            return {"ai_value": final_value,
                    "reliability": {"trust": None, "flags": [], "flag_labels": [],
                                    "error": "%s: %s" % (type(e).__name__, str(e)[:80])}}

    def _recheck(self, q, final_value, ass: dict, log=None) -> Optional[dict]:
        """第二次独立复述：题目 + 拟定答案 → 是否维持 / 题面是否缺信息。"""
        def _ask(prompt):
            return self.llm.answer_question("recheck", prompt, options=None, course="",
                                            style=self.hz.prompt_style)
        rc = recheck_question(q, final_value, _ask, model_conf=ass.get("model_conf"))
        if log:
            if rc.get("flags"):
                log("  复答校验：%s（%s）" % ("；".join(flag_label(f) for f in rc["flags"]),
                                          rc.get("reason") or rc.get("error") or ""))
            elif rc.get("ok"):
                log("  复答校验：模型维持原判")
        return rc

    def solve_task(self, questions: list[Question], course: str = "",
                   progress: Callable[[int, int], None] | None = None,
                   log: Callable[[str], None] | None = None,
                   context: str = "", accept_uncertain: bool = False,
                   on_answer: Callable[[Answer], None] | None = None,
                   recheck: bool = False,
                   overrides: dict | None = None) -> list[Answer]:
        """逐题作答（`overrides` = 课程/本作业的生效覆盖，见 `using`）。"""
        with self.using(overrides):
            return self._solve_task_impl(
                questions, course=course, progress=progress, log=log,
                context=context, accept_uncertain=accept_uncertain,
                on_answer=on_answer, recheck=recheck)

    def _solve_task_impl(self, questions: list[Question], course: str = "",
                         progress: Callable[[int, int], None] | None = None,
                         log: Callable[[str], None] | None = None,
                         context: str = "", accept_uncertain: bool = False,
                         on_answer: Callable[[Answer], None] | None = None,
                         recheck: bool = False) -> list[Answer]:
        """逐题作答，然后在**整卷层面**按目标正确率决定故意答错哪几道。

        设计（与旧的"每题掷骰子"不同，见 plugins/humanize/service.py）：
        1. 第一轮：把所有题**按正确**作答——AI 的答案就是"正确答案"；
        2. 第二轮：按 `humanize.target_accuracy` 用难度加权抽签挑出要答错的题，
           把那几道改错，并把真答案存进 `Answer.true_value`（核对框可一键还原）。
        这样：同一份卷子每次跑出来的正确率一致；题目越难越容易成为"人做错的那道"；
        任何时刻都能看到正确答案是什么。
        """
        answers = []
        total = len(questions)

        def _log(m):
            if log:
                try:
                    log(m)
                except Exception:
                    pass

        for i, q in enumerate(questions):
            if self._stop.is_set():
                _log("已取消：停止作答（已完成 %d/%d 题）" % (i, total))
                break
            try:
                a = self.solve_one(q, course=course, log=_log, context=context,
                                   accept_uncertain=accept_uncertain, recheck=recheck)
            except Exception as e:
                _log(f"  第{i + 1}题作答异常（{type(e).__name__}: {str(e)[:60]}），已跳过")
                a = Answer(qid=q.qid, value=None, confidence=0.0,
                           source="missing", rationale="作答异常: " + str(e)[:120])
            if a is None:
                # 失败也留占位（含原因），核对单里可见"为什么没答"
                reason = "题型不支持或置信度过低，留空待人工"
                a = Answer(qid=q.qid, value=None, confidence=0.0,
                           source="missing", rationale=reason)
            answers.append(a)
            if on_answer:
                try:
                    on_answer(a)
                except Exception:
                    pass
            if progress:
                try:
                    progress(i + 1, total)
                except Exception:
                    pass
        self._apply_planned_errors(questions, answers, log=_log, on_answer=on_answer)
        return answers

    # ---------- 整卷「故意答错」抽签 ----------
    def _apply_planned_errors(self, questions: list, answers: list,
                              log=None, on_answer=None):
        """按目标正确率，在整卷上挑几道题故意答错（改完可一键还原）。"""
        try:
            target = self.hz.target_accuracy
        except Exception:
            target = 1.0
        if target >= 1.0 or not answers:
            return
        qmap = {str(getattr(q, "qid", "")): q for q in (questions or [])}
        items = []
        for a in answers:
            q = qmap.get(str(getattr(a, "qid", "")))
            if self._breakable(q, a):
                items.append({"key": str(a.qid), "difficulty": self._difficulty(q, a),
                              "confidence": getattr(a, "confidence", 0.0)})
        if not items:
            return
        planned = set(self.hz.plan_errors(items, target_accuracy=target))
        if not planned:
            return
        done = []
        for a in answers:
            if str(a.qid) not in planned:
                continue
            q = qmap.get(str(a.qid))
            qtype = _QKEY.get(getattr(q, "qtype", None))
            if qtype is None:
                continue
            res = self.hz.apply_planned_error(qtype, getattr(a, "value", None),
                                              getattr(q, "options", None))
            if res is None:
                continue
            # 真答案进 true_value —— 核对框/核对单里永远能看到"正确答案是什么"
            a.true_value = getattr(a, "value", None)
            a.value = res["value"]
            a.source = "humanized"
            a.rationale = (str(getattr(a, "rationale", "") or "") + " " + res["rationale"]).strip()
            done.append(str(a.qid))
            if on_answer:
                try:
                    on_answer(a)      # 立即覆盖落库（首轮存的是正确版本）
                except Exception:
                    pass
        if done and log:
            n_ok = len(answers) - len(done)
            log("整卷拟人化：目标正确率 %.0f%% → 故意答错 %d 题（%s），"
                "其余 %d 题答对；答错的题在核对框可一键还原正确答案"
                % (target * 100, len(done), "、".join(done[:10]), n_ok))

    @staticmethod
    def _breakable(q, a) -> bool:
        """这道题能不能"故意答错"：选择题 + 有答案 + 选项里确实有别的选项可选。"""
        if q is None or _QKEY.get(getattr(q, "qtype", None)) not in ("single", "multi"):
            return False
        v = getattr(a, "value", None)
        if v is None or (isinstance(v, str) and not v.strip()) \
                or (isinstance(v, (list, tuple)) and not v):
            return False
        from plugins.reliability.service import _opts_of, _labels
        labels = _labels(_opts_of(q))
        if len(labels) < 2:
            return False
        got = {str(x).strip().upper() for x in (v if isinstance(v, (list, tuple)) else [v])}
        return bool(set(labels) - got)

    @staticmethod
    def _difficulty(q, a) -> float:
        """题目难度（越大越像"人会做错的那道"）。

        用已有的可验证信号，不猜：
        - 可靠度低（题面缺信息/答案与选项不匹配）→ 更可能出错；
        - 多选题比单选难；判断题最简单；
        - 题干长（信息多、容易看漏）→ 稍难。
        """
        try:
            from plugins.reliability.service import assess
            trust = assess(q, getattr(a, "value", None),
                           getattr(a, "confidence", None)).get("trust")
        except Exception:
            trust = None
        trust = 0.85 if trust is None else float(trust)
        try:
            conf = float(getattr(a, "confidence", 0.0) or 0.0)
        except Exception:
            conf = 0.0
        qt = getattr(q, "qtype", None)
        base = {QuestionType.MULTI: 2.0, QuestionType.SINGLE: 1.0,
                QuestionType.JUDGE: 0.5}.get(qt, 1.0)
        try:
            length = len(str(getattr(q, "content", "") or "")) / 200.0
        except Exception:
            length = 0.0
        conf_term = (0.5 - conf) * 0.6
        return float(max(0.2, min(6.0, base + (1.0 - trust) * 3.0 + conf_term + length)))
