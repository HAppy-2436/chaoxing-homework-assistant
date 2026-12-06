# -*- coding: utf-8 -*-
"""AI 规划实验（planner）回归测试 —— 全部离线，不调真实 AI、不真跑命令。

覆盖：
A. 计划 → 实验定义：合法计划能转成通过校验的 spec；
B. **拒绝执行不认识的东西**：非法 kind / 白名单外解释器 / 空命令 /
   缺 argv 的截图步骤 / 引用不存在步骤的事实 → 一律丢弃并给出原因；
C. 生成物自洽：截图步骤自动带 evidence，事实自动带可作答的问题；
D. run_planned 的失败路径：没有 AI / 计划不可执行 / AI 明确失败；
E. 端到端编排：用桩替换真实执行器，确认计划被转成 spec 后交给执行器跑。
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
          + (("  -- " + str(detail)[:220]) if detail and not cond else ""))


GOOD_PLAN = {
    "reason": "从材料看需要确认 Linux 环境并留三张截图",
    "steps": [
        {"id": "env_info", "kind": "command", "interpreter": "wsl",
         "caption": "查看系统信息", "timeout": 90,
         "command": 'echo "=== WHOAMI ==="; whoami\n echo "=== IP ==="; hostname -I'},
        {"id": "ssh_check", "kind": "command", "interpreter": "powershell",
         "caption": "主机端 ssh 验证", "timeout": 60,
         "command": "ssh -o BatchMode=yes liyitong@localhost 'whoami'"},
        {"id": "shot_1", "kind": "shot", "caption": "ssh 登录截图",
         "shot_by": "new", "shot_wait": 35, "shot_settle": 12,
         "shot_title": ["OSLAB_1"],
         "shot_argv": ["powershell", "-NoLogo", "-NoExit", "-Command",
                       "$Host.UI.RawUI.WindowTitle='OSLAB_1'; cmd /c 'ssh -tt {user}@localhost < {stdin_file}'"],
         "shot_stdin": "whoami\nhostname\n"},
    ],
    "facts": [
        {"key": "login_user", "label": "登录用户", "from": "env_info",
         "pattern": "=== WHOAMI ===\\s*\\n(.+)", "group": 1},
        {"key": "host_ip", "label": "主机地址", "from": "env_info",
         "pattern": "=== IP ===\\s*\\n(.+)"},
    ],
}


class FakePlanLLM:
    """模拟 LLMClient：实现 plan_lab_execution / repair_lab_plan，返回 LLMResult。"""

    def __init__(self, data=None, ok=True, error="", repair_steps=None):
        from plugins.llm.service import LLMResult
        self._res = LLMResult(ok=ok, data=data, error=error,
                              raw="<stub>") if ok else LLMResult(ok=False, error=error)
        self.repair_steps = repair_steps
        self.seen_failures = None

    def repair_lab_plan(self, course, title, failures, targets=None):
        from plugins.llm.service import LLMResult
        self.seen_failures = failures
        if self.repair_steps is None:
            return LLMResult(ok=False, error="（本桩不提供纠错方案）")
        return LLMResult(ok=True, data={"steps": self.repair_steps}, raw="<stub-repair>")

    def plan_lab_execution(self, course, title, materials, targets=None, style=None):
        return self._res


def main():
    from plugins.experiment import planner as P
    from plugins.experiment.spec import validate_spec

    print("== A. 合法计划 → 可执行实验定义 ==")
    spec, err = P.build_spec(GOOD_PLAN, course="操作系统实践", title="Lab1 Linux基本使用")
    check("合法计划能转成 spec", spec is not None and not err, err)
    if spec is None:
        print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
        sys.exit(1)
    try:
        validate_spec(spec, "<test>")
        check("生成的 spec 通过 schema 校验", True)
    except Exception as e:
        check("生成的 spec 通过 schema 校验", False, e)
    check("环境为 linux（走 WSL/真截图执行器）", spec.environment == "linux", spec.environment)
    check("命令步骤与服务步骤都保留",
          [s.id for s in spec.collect] == ["env_info", "ssh_check", "shot_1"],
          [s.id for s in spec.collect])
    check("截图步骤保留截图参数（shot_by/new、settle、stdin）",
          spec.collect[2].shot_by == "new" and spec.collect[2].shot_settle == 12
          and bool(spec.collect[2].shot_stdin))
    check("事实用 text_regex 提取器接上",
          all(f.extract.get("op") == "text_regex" for f in spec.facts),
          [f.extract for f in spec.facts])
    check("截图步骤自动带 evidence（报告能引用）",
          any(e.from_stage == "shot_1" for e in spec.evidence),
          [(e.id, e.from_stage) for e in spec.evidence])
    check("每个事实都有可作答的问题（否则交不了作业）",
          len(spec.questions) >= len(spec.facts),
          "q=%d f=%d" % (len(spec.questions), len(spec.facts)))
    check("id 合法（小写字母开头）",
          bool(spec.id) and spec.id[0].isalpha()
          and all(c.islower() or c.isdigit() or c == "_" for c in spec.id), spec.id)

    print("== B. 拒绝执行不认识的东西（白名单 + 字段完整性）==")
    bad_plan = {
        "steps": [
            {"id": "ok_step", "kind": "command", "command": "echo hi"},
            {"id": "bad_kind", "kind": "capture", "capture_filter": "tcp port 80"},
            {"id": "bad_interp", "kind": "command", "interpreter": "telnet",
             "command": "echo hi"},
            {"id": "empty_cmd", "kind": "command", "command": "   "},
            {"id": "shot_no_argv", "kind": "shot", "shot_title": ["X"]},
            {"id": "shot_no_title", "kind": "shot",
             "shot_argv": ["cmd", "/c", "echo hi"]},
        ],
        "facts": [
            {"key": "good", "label": "好事实", "from": "ok_step", "pattern": "(hi)"},
            {"key": "ghost", "label": "引用不存在步骤", "from": "nope", "pattern": "(x)"},
            {"key": "nopat", "label": "没正则", "from": "ok_step"},
        ],
    }
    clean, dropped = P.sanitize_plan(bad_plan)
    check("只留下白名单内的可执行步骤",
          [s["id"] for s in clean["steps"]] == ["ok_step"], clean["steps"])
    check("丢弃的每一项都有原因（不是静默吞掉）",
          len(dropped) == 7, dropped)
    check("丢弃原因里点名了非法解释器/截图缺字段/事实引用不存在",
          any("解释器" in d for d in dropped)
          and any("shot_title" in d or "shot_argv" in d for d in dropped)
          and any("不存在" in d for d in dropped), dropped)
    check("引用不存在步骤的事实被丢掉",
          [f["key"] for f in clean["facts"]] == ["good"], clean["facts"])
    check("没有任何可执行步骤时明确报错（不硬跑）",
          P.build_spec({"steps": [{"id": "x", "kind": "capture"}]})[0] is None)

    # 回归：AI 会把命令步骤写成 shell/exec、把截图写成 screenshot。
    # 实测踩过：纠错阶段模型给出完全正确的修复，只因 kind='shell' 被白名单拒掉，
    # 整条修复被丢弃（"AI 改对了却执行不了"）。
    alias_clean, _ = P.sanitize_plan({"steps": [
        {"id": "a", "kind": "shell", "command": "echo hi"},
        {"id": "b", "kind": "exec", "command": "echo hi"},
        {"id": "c", "kind": "screenshot", "shot_title": ["T"],
         "shot_argv": ["cmd", "/c", "echo hi"]},
        {"id": "d", "kind": "capture", "capture_filter": "tcp"},
    ]})
    check("同义 kind（shell/exec/screenshot）被正确识别",
          [s["id"] for s in alias_clean["steps"]] == ["a", "b", "c"]
          and alias_clean["steps"][2]["kind"] == "shot", alias_clean["steps"])
    check("真正不支持的 kind（capture）仍被拒",
          all(s["id"] != "d" for s in alias_clean["steps"]))

    print("== C. run_planned 的失败路径 ==")
    r0 = P.run_planned("T1", "课", "题", "材料", None)
    check("没有 AI 客户端 → 明确报错", not r0["ok"] and "大模型" in r0["error"], r0)
    r1 = P.run_planned("T1", "课", "题", "材料", FakePlanLLM(ok=False, error="限流"))
    check("AI 规划失败 → 如实转述原因",
          not r1["ok"] and "限流" in r1["error"], r1)
    r2 = P.run_planned("T1", "课", "题", "材料",
                       FakePlanLLM(data={"steps": [{"id": "s", "kind": "capture"}]}))
    check("AI 给的计划不可执行 → 明确报错", not r2["ok"], r2)

    print("== D. 端到端编排：计划 → spec → 交给执行器（桩）==")
    import plugins.reportfacts.runner as R
    seen = {}

    def fake_run_experiment(eid, task_id="", *, targets=None, log=None,
                            allow_missing=False, spec=None):
        seen["eid"] = eid
        seen["spec"] = spec
        seen["task_id"] = task_id
        return {"ok": True, "text": "实测文本", "shots": [], "stages": [],
                "facts": {}, "answers": [], "outputs": [], "warnings": [],
                "dir": ""}

    orig = R.run_experiment
    R.run_experiment = fake_run_experiment
    try:
        out = P.run_planned("T9", "操作系统实践", "Lab1 Linux基本使用", "材料",
                            FakePlanLLM(data=GOOD_PLAN), targets={"user": "liyitong"})
    finally:
        R.run_experiment = orig
    check("规划成功后确实把临时 spec 交给了执行器",
          out.get("ok") and seen.get("spec") is not None
          and seen["eid"] == seen["spec"].id,
          (out.get("ok"), seen.get("eid"), seen.get("spec")))
    check("结果里带回了计划来源与丢弃说明",
          out.get("auto_planned") is True and "plan_reason" in out, out.get("plan_reason"))
    check("临时 spec 不写盘（不进实验目录）",
          not (ROOT / "experiments" / "builtin" / (seen["spec"].id + ".yaml")).exists())

    print("== E. 观察 → 纠错：失败步骤交给 AI 改写并补跑 ==")
    calls = {"n": 0}

    def flaky_run(eid, task_id="", *, targets=None, log=None,
                  allow_missing=False, spec=None):
        calls["n"] += 1
        if calls["n"] == 1:      # 首跑：env_info 失败（模拟 JSON 转义踩坑）
            return {"ok": True, "text": "", "shots": [], "outputs": [], "answers": [],
                    "facts": {}, "warnings": [],
                    "stages": [{"id": "env_info", "caption": "环境信息", "text": "boom",
                                "error": '退出码 1：gcc: missing terminating " character'},
                               {"id": "ssh_check", "caption": "ssh 验证", "text": "ok",
                                "error": ""}],
                    "dir": ""}
        return {"ok": True, "text": "", "shots": [], "outputs": [], "answers": [],
                "facts": {}, "warnings": [],
                "stages": [{"id": "env_info", "caption": "环境信息",
                            "text": "=== WHOAMI ===\nliyitong", "error": ""}],
                "dir": ""}

    llm = FakePlanLLM(data=GOOD_PLAN, repair_steps=[
        {"id": "env_info", "kind": "command", "interpreter": "wsl",
         "command": 'echo "=== WHOAMI ==="; whoami'}])
    orig2 = R.run_experiment
    R.run_experiment = flaky_run
    try:
        out_r = P.run_planned("T7", "操作系统实践", "Lab1", "材料", llm, max_repairs=1)
    finally:
        R.run_experiment = orig2
    check("失败步骤触发了纠错补跑（repairs=1）", out_r.get("repairs") == 1, out_r.get("repairs"))
    check("AI 拿到的是**真实报错**（不是猜的）",
          llm.seen_failures and "missing terminating" in llm.seen_failures[0]["error"],
          llm.seen_failures)
    check("补跑结果合并后重新提取到事实（不再是失败态）",
          ((out_r.get("facts") or {}).get("login_user") or {}).get("value") == "liyitong",
          (out_r.get("facts") or {}).get("login_user"))
    check("合并后保留未失败步骤的结果（已有分析不丢）",
          any(s.get("id") == "ssh_check" for s in (out_r.get("stages") or [])),
          [s.get("id") for s in (out_r.get("stages") or [])])

    # 一切正常时不该多花一次 AI 调用
    llm2 = FakePlanLLM(data=GOOD_PLAN, repair_steps=[{"id": "env_info", "kind": "command",
                                                      "command": "whoami"}])

    def clean_run(eid, task_id="", *, targets=None, log=None,
                  allow_missing=False, spec=None):
        return {"ok": True, "text": "=== WHOAMI ===\nliyitong", "shots": [], "outputs": [],
                "facts": {}, "answers": [], "warnings": [],
                "stages": [{"id": "env_info", "caption": "环境信息",
                            "text": "=== WHOAMI ===\nliyitong", "error": ""}], "dir": ""}

    orig3 = R.run_experiment
    R.run_experiment = clean_run
    try:
        out_ok = P.run_planned("T8", "课", "题", "材料", llm2, max_repairs=1)
    finally:
        R.run_experiment = orig3
    check("没有失败时不触发纠错（不白烧额度）",
          not out_ok.get("repairs") and llm2.seen_failures is None,
          (out_ok.get("repairs"), llm2.seen_failures))

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
