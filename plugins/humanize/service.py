"""拟人化引擎（需求6）：改错概率（用户自定）、随机时延、作答口吻、留空策略。

P0-5 修正：
- 阈值全部配置化且与 solver 一致（unsure_threshold），不再三处硬编码打架；
- 「随机把答案改成错的概率」由用户直接设定（`choice_wrong_rate`，0 = 绝不改错）；
  未设定时回退旧口径 1 - choice_accuracy；
- LLM 答案为空 → 直接 omitted（不再被包装成"拟人化调整"）；
- 多选"人为失误"改为在正确答案基础上增/删一个选项（模拟看漏/多选，而非全错）；
- 随机改出来的答案一律带"待人工确认"标记 + 记下原答案（核对框红标）。
"""
from __future__ import annotations
import random
import threading
import time
from typing import Any

# 随机猜答案的来源标记（review/UI 据此红标"待人工确认"）
SOURCE_HUMANIZED = "humanized"
HUMANIZED_TAG = "（随机猜测，待人工确认）"


def _brief(v: Any) -> str:
    """答案摘要（写进 rationale 供人工核对"被改成了什么"）。"""
    if isinstance(v, (list, tuple)):
        s = "、".join(str(x) for x in v)
    else:
        s = str(v or "")
    return s[:24] or "(空)"


def _same(a: Any, b: Any) -> bool:
    """两个答案是否相同（多选按集合、忽略大小写/分隔符）。"""
    def _f(v):
        if isinstance(v, (list, tuple)):
            return tuple(sorted(str(x).strip().upper() for x in v))
        return str(v if v is not None else "").strip().upper()
    return _f(a) == _f(b)


class Humanizer:
    def __init__(self, cfg):
        """cfg: app.config.HumanizeConfig"""
        self.cfg = cfg
        self._evt = threading.Event()   # 可中断等待（P1-3：取消任务时提前唤醒）

    # ---------- 时延 ----------
    def _delay(self, span: list) -> float:
        lo, hi = (span + [0, 0])[:2] if isinstance(span, (list, tuple)) else (0, 0)
        return random.uniform(lo, hi) / 1000.0

    def think(self, kind: str = "action"):
        """模拟人的思考/操作停顿。kind: action / answer。可被 interrupt() 提前唤醒。"""
        span = self.cfg.answer_delay_ms if kind == "answer" else self.cfg.action_delay_ms
        self._evt.wait(self._delay(span))

    def interrupt(self):
        """打断所有等待（取消任务时调用）。"""
        self._evt.set()

    def reset(self):
        """恢复可等待状态（新一轮任务开始时调用）。"""
        self._evt.clear()

    @property
    def unsure_threshold(self) -> float:
        try:
            return float(getattr(self.cfg, "unsure_threshold", 0.4) or 0.4)
        except Exception:
            return 0.4

    # ---------- 选择题正确率控制 ----------
    @property
    def target_accuracy(self) -> float:
        """**整卷目标正确率**（1.0 = 全对、绝不动答案）。

        这是唯一的正确率旋钮：不是"每题按概率掷骰子"，而是整卷按目标决定放几道错题。
        旧配置仍被识别：choice_wrong_rate=0.15 → target_accuracy=0.85；
        choice_accuracy=1.0 → 1.0（要全对）。
        """
        def _clamp(x, d=1.0):
            try:
                return max(0.0, min(1.0, float(x)))
            except Exception:
                return d

        ta = getattr(self.cfg, "target_accuracy", None)
        if ta is not None:
            return _clamp(ta)
        wr = getattr(self.cfg, "choice_wrong_rate", None)
        if wr is not None:
            return 1.0 - _clamp(wr, 0.0)
        if _clamp(getattr(self.cfg, "choice_accuracy", 1.0)) >= 0.999:
            return 1.0
        return 1.0 - _clamp(1.0 - _clamp(getattr(self.cfg, "choice_accuracy", 1.0)))

    @property
    def wrong_rate(self) -> float:
        """旧口径：整卷错误率 = 1 - 目标正确率（保留给旧代码/日志读取）。"""
        return 1.0 - self.target_accuracy

    def plan_errors(self, items: list, target_accuracy: float | None = None) -> list:
        """整卷抽签：从 items 里挑出**要故意答错**的那些，返回它们的 key 列表。

        items: [{"key", "difficulty", "confidence"?, "label"?}]
        规则（都能一眼看懂，不再是"每题掷骰子"）：
        - 目标正确率 100% → 一道都不挑（绝不动答案）；
        - 错题数 = round(总题数 × (1 - 目标正确率))，至少 0、至多总题数；
        - 难度越高越容易被挑中（按难度加权随机，不是纯随机）；
        - 错题数固定 → **每次跑同一份卷子，最终正确率是一致的**（这才是可预期的）。
        """
        items = list(items or [])
        if not items:
            return []
        ta = self.target_accuracy if target_accuracy is None else max(0.0, min(1.0, float(target_accuracy)))
        n_wrong = int(round(len(items) * (1.0 - ta)))
        n_wrong = max(0, min(len(items), n_wrong))
        if n_wrong == 0:
            return []
        pool = list(items)
        chosen = []
        for _ in range(n_wrong):
            key = self._weighted_pick(pool)
            if key is None:
                break
            chosen.append(key)
            pool = [x for x in pool if x.get("key") != key]
        return chosen

    @staticmethod
    def _weighted_pick(pool: list):
        """按难度加权随机取一个（难度高 = 更容易成为"人做错的那道"）。"""
        weights = []
        for it in pool:
            try:
                d = float(it.get("difficulty") or 1.0)
            except Exception:
                d = 1.0
            weights.append(max(0.05, d))
        total = sum(weights)
        if total <= 0:
            return (pool[0] or {}).get("key") if pool else None
        r = random.uniform(0, total)
        acc = 0.0
        for it, w in zip(pool, weights):
            acc += w
            if r <= acc:
                return it.get("key")
        return (pool[-1] or {}).get("key") if pool else None

    def apply_planned_error(self, qtype: str, true_answer: Any, options: list) -> dict | None:
        """把某道题**故意答错**（真答案已保存在 true_value，随时可还原）。

        返回 {value, rationale}；无法构造错误（无选项/只有一项）时返回 None（保持正确）。
        """
        if true_answer is None or (isinstance(true_answer, str) and not true_answer.strip()) \
                or (isinstance(true_answer, (list, tuple)) and not true_answer):
            return None
        value = self._mistake(qtype, true_answer, options)
        if value is None or _same(value, true_answer):
            return None
        return {"value": value,
                "rationale": ("按整卷正确率设定故意答错；正确答案是 %s【可在核对框一键还原】"
                              % _brief(true_answer)) + HUMANIZED_TAG}

    @staticmethod
    def _mistake(qtype: str, llm_answer: Any, options: list):
        """模拟"人为失误"：单选换一个；多选在正确答案上增/删一项（看漏/多选），不是全错。"""
        labels = [o.get("label") for o in (options or []) if o.get("label")]
        if not labels:
            return None
        if qtype == "multi":
            cur = [str(x).upper() for x in (llm_answer if isinstance(llm_answer, (list, tuple))
                                            else [llm_answer]) if str(x).strip()]
            cur = [c for c in cur if c in labels] or list(labels[:1])
            pool = [l for l in labels if l not in cur]
            if pool and random.random() < 0.5:
                cur = cur + [random.choice(pool)]          # 多选一个
            elif len(cur) > 1:
                cur.remove(random.choice(cur))              # 看漏一个
            return sorted(set(cur))
        # single / 其它：换一个不同的选项
        others = [l for l in labels if str(l).upper() != str(llm_answer).upper()]
        return random.choice(others) if others else llm_answer

    # ---------- 填空题留空策略 ----------
    def apply_choice_accuracy(self, qtype: str, llm_answer: Any, llm_conf: float,
                              options: list) -> dict:
        """兼容入口（旧代码/旧测试调用）：按"整卷错误率"折算成单题决定。

        新的正确路径是 `plan_errors` + `apply_planned_error`（整卷抽签，见 solve_task）。
        这里保持"错误率 ≥1 一定改、=0 一定不改"的确定性语义，不掷骰子。
        """
        if llm_answer is None or (isinstance(llm_answer, str) and not llm_answer.strip()) \
                or (isinstance(llm_answer, (list, tuple)) and not llm_answer):
            return {"value": None, "confidence": llm_conf, "source": "omitted",
                    "rationale": "AI 未给出答案"}
        res = None
        if self.wrong_rate >= 1.0:
            res = self.apply_planned_error(qtype, llm_answer, options)
        if res is not None:
            return {"value": res["value"], "confidence": llm_conf,
                    "source": SOURCE_HUMANIZED, "rationale": res["rationale"]}
        return {"value": llm_answer, "confidence": llm_conf, "source": "llm", "rationale": ""}

    def apply_fill_policy(self, answers: list, llm_conf: float) -> dict:
        """不确定时留空（避免乱填），返回 {value, confidence, source, rationale}。"""
        if self.cfg.fill_allow_omit and llm_conf < self.unsure_threshold:
            return {"value": [], "confidence": llm_conf, "source": "omitted",
                    "rationale": "置信度过低，按策略留空"}
        return {"value": answers, "confidence": llm_conf, "source": "llm", "rationale": ""}

    # ---------- 提示词口吻 ----------
    @property
    def prompt_style(self) -> str:
        return self.cfg.fill_style or "student"
