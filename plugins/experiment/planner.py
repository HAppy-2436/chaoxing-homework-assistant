# -*- coding: utf-8 -*-
"""AI 规划：把老师材料变成**可执行实验**，交给既有执行器真跑。

设计取舍（都是刻意的）：

1. **不新造执行器**——把 AI 的计划转成 `ExperimentSpec`，复用
   `reportfacts/runner.run_experiment` 那条已被真实数据验证过的链路
   （采集 → 事实 → 答案 → 出图 → 汇总 → 落 extra）。AI 只负责"规划"，
   执行/取证/提取全部走确定性代码。
2. **不碰向导链路**——`LLMClient.plan_experiment` 的产物（给人看的操作指导）
   照旧只喂向导；本模块走独立的 `plan_lab_execution`。
3. **不写盘**——计划产生的 spec 是**临时对象**，不进 `experiments/`，
   因此不会影响 `test_experiment_framework` 对内置实验数量的断言。
4. **不执行不认识的东西**——解释器、步骤 kind 全在白名单内；
   缺必备字段的步骤**直接丢弃并如实报告**，绝不"猜着执行"。
"""
from __future__ import annotations

import re

__all__ = ["build_spec", "run_planned", "sanitize_plan"]

# 允许的解释器（空 = Windows cmd）。白名单之外一律不执行。
_INTERPRETERS = ("", "wsl", "bash", "sh", "powershell", "pwsh", "cmd")

# 步骤类型的**同义写法**。AI 常把命令步骤写成 shell/exec/run、把截图写成 screenshot——
# 不接受这些同义词会导致"AI 明明改对了，却被白名单拒掉"（实测踩过：
# 纠错阶段模型给出完全正确的修复，只因 kind 写成 'shell' 而整条修复被丢弃）。
_KIND_ALIASES = {
    "": "command", "command": "command", "cmd": "command", "shell": "command",
    "exec": "command", "run": "command", "terminal": "command", "bash": "command",
    "shot": "shot", "screenshot": "shot", "screen": "shot", "window": "shot",
}

_SECTIONS = ["实验目的", "实验内容与实验步骤", "实验环境",
             "实验过程与分析", "实验结果总结", "附录"]


def _slug(s, fallback: str = "") -> str:
    """转成实验 id/key 允许的形态：小写字母/数字/下划线，且以字母开头。"""
    t = re.sub(r"[^a-z0-9_]+", "_", str(s or "").strip().lower()).strip("_")
    t = re.sub(r"_+", "_", t)
    if not t or not t[0].isalpha():
        t = ("x" + t) if t else ""
    return t or fallback


def sanitize_plan(plan: dict) -> tuple:
    """把 AI 计划规范化 → (干净计划, 丢弃原因列表)。

    只做"能不能执行"的判断，不做内容改写；丢弃的每一步都记原因。
    """
    plan = plan if isinstance(plan, dict) else {}
    dropped = []
    steps, seen = [], set()
    for i, s in enumerate(plan.get("steps") or []):
        if not isinstance(s, dict):
            dropped.append("第%d步不是对象" % (i + 1))
            continue
        raw_kind = str(s.get("kind") or "").strip().lower()
        kind = _KIND_ALIASES.get(raw_kind, raw_kind)
        sid = _slug(s.get("id"), "step%d" % (i + 1))
        while sid in seen:
            sid = "%s_%d" % (sid, i + 1)
        if kind == "shot":
            titles = [str(x) for x in (s.get("shot_title") or []) if str(x)]
            argv = [str(x) for x in (s.get("shot_argv") or []) if str(x)]
            if not titles or not argv:
                dropped.append("截图步骤 %s 缺 shot_title/shot_argv" % sid)
                continue
            step = {"id": sid, "kind": "shot",
                    "caption": str(s.get("caption") or sid)[:60],
                    "shot_title": titles, "shot_argv": argv,
                    "shot_by": str(s.get("shot_by") or "new"),
                    "shot_wait": int(s.get("shot_wait") or 35),
                    "shot_settle": int(s.get("shot_settle") or 10),
                    "proves": str(s.get("proves") or "")}
            if s.get("shot_stdin"):
                step["shot_stdin"] = str(s["shot_stdin"])
        elif kind == "command":
            cmd = str(s.get("command") or "").strip()
            if not cmd:
                dropped.append("命令步骤 %s 是空的" % sid)
                continue
            interp = str(s.get("interpreter") or "").strip().lower()
            if interp not in _INTERPRETERS:
                dropped.append("步骤 %s 的解释器 %r 不在白名单" % (sid, interp))
                continue
            step = {"id": sid, "kind": "command",
                    "caption": str(s.get("caption") or sid)[:60],
                    "command": cmd, "interpreter": interp,
                    "duration": int(s.get("timeout") or 120)}
        else:
            dropped.append("步骤 %s 的 kind=%r 不支持（只支持 command/shot）"
                           % (sid, raw_kind))
            continue
        seen.add(sid)
        steps.append(step)

    facts = []
    for f in plan.get("facts") or []:
        if not isinstance(f, dict):
            continue
        key = _slug(f.get("key"))
        src = _slug(f.get("from"))
        pat = str(f.get("pattern") or "").strip()
        if not key or not pat:
            dropped.append("事实 %r 缺 key/pattern" % (f.get("key"),))
            continue
        if src not in seen:
            dropped.append("事实 %s 引用了不存在的步骤 %r" % (key, f.get("from")))
            continue
        facts.append({"key": key, "label": str(f.get("label") or key),
                      "from": src, "pattern": pat,
                      "group": int(f.get("group") or 1)})
    out = {"steps": steps, "facts": facts,
           "reason": str(plan.get("reason") or ""),
           "name": str(plan.get("name") or "")}
    return out, dropped


def build_spec(plan: dict, *, course: str = "", title: str = "",
               targets: dict | None = None):
    """可执行计划 → ExperimentSpec。返回 (spec, error)；error 非空表示不可执行。"""
    from plugins.experiment.spec import spec_from_dict, validate_spec

    clean, dropped = sanitize_plan(plan)
    steps, facts = clean["steps"], clean["facts"]
    if not steps:
        return None, "AI 计划里没有可执行的步骤" + (("；丢弃原因：" + "；".join(dropped[:3]))
                                                  if dropped else "")

    collect, evidence = [], []
    for s in steps:
        if s["kind"] == "shot":
            collect.append({"id": s["id"], "kind": "shot", "caption": s["caption"],
                            "shot_title": s["shot_title"], "shot_argv": s["shot_argv"],
                            "shot_by": s["shot_by"], "shot_wait": s["shot_wait"],
                            "shot_settle": s["shot_settle"],
                            **({"shot_stdin": s["shot_stdin"]} if s.get("shot_stdin") else {})})
            evidence.append({"id": "ev_" + s["id"], "from": s["id"], "kind": "window",
                             "caption": s["caption"],
                             "proves": s.get("proves") or "该步骤的真实界面截图"})
        else:
            collect.append({"id": s["id"], "kind": "command", "caption": s["caption"],
                            "command": s["command"], "duration": s["duration"],
                            **({"interpreter": s["interpreter"]} if s["interpreter"] else {})})

    spec_facts = [{"key": f["key"], "label": f["label"], "from": f["from"],
                   "extract": {"kind": "computed", "op": "text_regex",
                               "pattern": f["pattern"], "group": f["group"]}}
                  for f in facts]

    # 问题：材料没给问题就用事实自动生成（报告与测验都要有可作答的条目）
    questions = []
    for f in facts[:6]:
        questions.append({"id": "q_" + f["key"], "text": "请给出%s。" % f["label"],
                          "answer": {"kind": "fact", "fact": f["key"]}})
    for q in (plan.get("questions") or [])[:6]:
        if isinstance(q, dict) and str(q.get("text") or "").strip():
            ans = {"kind": "static", "value": str(q.get("answer") or "")}
            questions.append({"id": _slug(q.get("id"), "q%d" % (len(questions) + 1)),
                              "text": str(q["text"])[:200], "answer": ans})
    shots = [s for s in steps if s["kind"] == "shot"]
    deliverables = [{"kind": "screenshot", "title": s["caption"]} for s in shots] \
        or [{"kind": "questions", "title": "实验数据与问答"}]

    eid = _slug(plan.get("id"), "") or ("auto_" + (_slug(title) or "lab"))
    data = {
        "id": eid[:40],
        "name": (clean["name"] or title or "AI 规划实验")[:60],
        "order": 999,
        "course": course,
        "objective": clean["reason"][:300],
        "source": "AI 规划（plan_lab_execution）",
        "environment": "linux",
        "requires": [],
        "collect": collect,
        "evidence": evidence,
        "facts": spec_facts,
        "questions": questions,
        "deliverables": deliverables,
        "report": {"sections": list(_SECTIONS),
                   "emphasis": ("按材料要求的步骤逐步叙述；环境与结果只能引用"
                                "【实测数据清单】里的真实值，不得编造。")},
    }
    try:
        spec = spec_from_dict(data, "<ai_plan>")
        validate_spec(spec, "<ai_plan>")
    except Exception as e:
        return None, "AI 计划不合法：%s" % e
    spec.raw = dict(data, _dropped=dropped)
    return spec, ""


def _tail_of(text, n: int = 900) -> str:
    t = str(text or "").strip()
    return t[-n:] if len(t) > n else t


def failed_steps(spec, out: dict) -> list:
    """**观察**：哪些步骤出了问题。

    两类都算问题：① 阶段自己报错；② 命令跑通了，但它负责的事实**一条都没取到**
    （多半是正则配不上真实输出——实测踩过：模型写的 pattern 与实际输出对不上）。
    截图步骤不列入（AI 改不动窗口，且重拍一次要一分多钟）。
    """
    stages = {s.get("id"): s for s in (out.get("stages") or [])}
    facts = out.get("facts") or {}
    bad = []
    for st in spec.collect:
        if getattr(st, "kind", "") == "shot":
            continue
        rec = stages.get(st.id) or {}
        err = str(rec.get("error") or "").strip()
        if not err:
            owned = [f for f in spec.facts if f.from_stage == st.id]
            if owned and all((facts.get(f.key) or {}).get("error") for f in owned):
                err = "该步骤的实测值一条都没取到（提取正则没匹配上真实输出）"
        if err:
            bad.append({"id": st.id, "kind": getattr(st, "kind", "") or "command",
                        "caption": st.caption, "command": getattr(st, "command", ""),
                        "error": err[:400], "output": _tail_of(rec.get("text"))})
    return bad


def _merge_results(spec, out: dict, patch_out: dict, log) -> dict:
    """把补跑的阶段合并回原结果，并按合并后的阶段**重新推导**事实/答案/汇总文本。"""
    from plugins.reportfacts import facts as F
    from plugins.reportfacts.answers import derive_answers
    from plugins.reportfacts.runner import render_result_text

    stages = {}
    for s in (out.get("stages") or []):
        if s.get("id"):
            stages[s["id"]] = dict(s)
    for s in (patch_out.get("stages") or []):
        if s.get("id"):
            stages[s["id"]] = dict(s)
    ctx = {"ts": "", "stages": stages, "spec": spec, "code_result": {}}
    facts = F.extract_all(spec, ctx)
    answers = derive_answers(spec, facts, ctx)
    warnings = list(out.get("warnings") or []) + list(patch_out.get("warnings") or [])
    merged = dict(out)
    merged["stages"] = [dict(v, id=k) for k, v in stages.items()]
    merged["facts"] = facts
    merged["answers"] = answers
    merged["text"] = render_result_text(spec, stages, facts, answers,
                                        out.get("outputs") or [], warnings)
    merged["warnings"] = warnings
    return merged


def run_planned(task_id: str, course: str, title: str, materials: str,
                llm, targets: dict | None = None, log=None,
                max_repairs: int = 1) -> dict:
    """AI 规划 → 转 spec → 用既有执行器真跑 → （失败则）观察-纠错 → 返回结果。

    `max_repairs`：失败步骤交给 AI 重写并补跑的上限次数（默认 1，避免无限烧额度）。
    """
    def _log(m):
        if log:
            try:
                log(m)
            except Exception:
                pass

    if llm is None:
        return {"ok": False, "error": "没有可用的 AI 客户端（未配置大模型）"}
    _log("AI 规划：读老师材料 → 出可执行计划")
    res = llm.plan_lab_execution(course, title, materials, targets=targets)
    if not getattr(res, "ok", False):
        return {"ok": False, "error": "AI 规划失败：%s"
                % (getattr(res, "error", "") or "未知原因")}
    plan = getattr(res, "data", None) or {}
    spec, err = build_spec(plan, course=course, title=title, targets=targets)
    if spec is None:
        return {"ok": False, "error": err, "plan": plan}

    dropped = (spec.raw or {}).get("_dropped") or []
    _log("计划：%d 个步骤（%d 个截图）/ %d 条事实提取规则%s"
         % (len(spec.collect),
            len([s for s in spec.collect if s.kind == "shot"]),
            len(spec.facts),
            ("；丢弃 %d 项：%s" % (len(dropped), "；".join(dropped[:3]))) if dropped else ""))

    from plugins.reportfacts.runner import run_experiment
    out = run_experiment(spec.id, task_id, targets=targets, log=log, spec=spec)
    out["auto_planned"] = True
    out["plan_reason"] = str(plan.get("reason") or "")
    out["plan_dropped"] = dropped
    out["_spec"] = spec

    # ---- 观察 → 纠错：把真实报错交给 AI，只补跑失败的命令步骤 ----
    repairs = 0
    for attempt in range(max(0, int(max_repairs or 0))):
        bad = failed_steps(spec, out)
        if not bad:
            break
        _log("观察：%d 个步骤未达成预期，交给 AI 纠错（第 %d 次）" % (len(bad), attempt + 1))
        for b in bad:
            _log("  · %s：%s" % (b["id"], b["error"][:90]))
        rr = llm.repair_lab_plan(course, title, bad, targets=targets)
        if not getattr(rr, "ok", False):
            _log("纠错未给出可用方案：%s" % (getattr(rr, "error", "") or "未知"))
            break
        patch_spec, perr = build_spec({"steps": (getattr(rr, "data", {}) or {}).get("steps") or []},
                                      course=course, title=title, targets=targets)
        if patch_spec is None:
            _log("纠错方案不可执行：%s" % perr)
            break
        # 只认原本失败的那几步——防止 AI 顺手改掉已经跑通的步骤
        keep = {b["id"] for b in bad}
        patch_spec.collect = [s for s in patch_spec.collect if s.id in keep]
        if not patch_spec.collect:
            _log("纠错方案没有覆盖失败的步骤，放弃补跑")
            break
        _log("纠错方案覆盖：%s，开始补跑" % "、".join(s.id for s in patch_spec.collect))
        patch_out = run_experiment(patch_spec.id, task_id, targets=targets,
                                   log=log, spec=patch_spec)
        out = _merge_results(spec, out, patch_out, _log)
        out["auto_planned"] = True
        out["plan_reason"] = str(plan.get("reason") or "")
        out["plan_dropped"] = dropped
        out["_spec"] = spec
        repairs += 1
    if repairs:
        out["repairs"] = repairs
        left = failed_steps(spec, out)
        _log("纠错完成：补跑 %d 次，仍有 %d 个步骤未达成预期" % (repairs, len(left)))
    return out
