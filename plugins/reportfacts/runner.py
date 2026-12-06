# -*- coding: utf-8 -*-
"""实验执行编排：定义 → 采集 → 事实 → 答案 → 出图 → 可复用产物。

这是"把实验跑完"的唯一入口，供 controller 调用。
UI/报告都只消费它的返回值，不直接碰 tshark。

设计约束：
- **不碰 Qt、不碰 GUI**——纯计算，可在后台线程跑（controller 的 _run 里）；
- **不碰数据库**——只返回结果 dict，落库由 controller 决定；
- **失败要如实**：某阶段失败不影响其它阶段，错误进 `stages[].error` 与 `warnings`。
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from kernel.paths import BASE_DIR
from plugins.experiment import tshark as T
from plugins.experiment.catalog import catalog
from plugins.experiment.spec import ExperimentSpec
from plugins.reportfacts import diagrams as DG
from plugins.reportfacts.answers import derive_answers, render_answers_text
from plugins.reportfacts.facts import extract_all

__all__ = ["run_experiment", "experiment_dir", "render_result_text",
           "build_report_context", "list_experiments"]


def experiment_dir(task_id: str, eid: str = "") -> Path:
    """实验产物的落地目录：data/experiments/<task_id>[/<eid>]/"""
    safe = "".join(c for c in str(task_id) if c.isalnum() or c in "-_") or "task"
    d = BASE_DIR / "data" / "experiments" / safe
    if eid:
        d = d / str(eid)
    try:
        d.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return d


def list_experiments() -> list:
    return catalog.summary()


def _resolve_targets(spec: ExperimentSpec, user: dict | None) -> dict:
    """把定义里的 targets 默认值与用户覆盖合并。"""
    out = {}
    for t in spec.targets:
        k = str(t.get("key") or "")
        if not k:
            continue
        out[k] = str((user or {}).get(k) or t.get("default") or "")
    # 允许用户传入额外参数
    for k, v in (user or {}).items():
        out.setdefault(k, str(v))
    return out


def _fmt(s: str, targets: dict) -> str:
    """把 {key} 占位替换成目标值（缺值保持原样，便于暴露问题）。"""
    if not s:
        return s
    out = str(s)
    for k, v in (targets or {}).items():
        out = out.replace("{%s}" % k, str(v))
    return out


def _check_requirements(spec: ExperimentSpec) -> list:
    """依赖探测：返回缺失项列表 [{tool, hint}]。"""
    missing = []
    for r in spec.requires or []:
        tool = str((r or {}).get("tool") or "")
        if not tool:
            continue
        if not _tool_available(tool):
            missing.append({"tool": tool, "hint": str(r.get("hint") or "")})
    return missing


def _tool_available(tool: str) -> bool:
    import shutil as _sh
    t = str(tool).lower()
    if t in ("tshark", "wireshark"):
        return bool(T.find_tshark() if t == "tshark" else T.find_wireshark())
    for name in (t, t + ".exe"):
        if _sh.which(name):
            return True
    return False


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------
def run_experiment(eid: str, task_id: str = "", *, targets: dict | None = None,
                   log=None, allow_missing: bool = False,
                   spec=None) -> dict:
    """跑一个实验的完整流程 → 结果 dict。

    `spec` 可传入一个**临时定义**（如 AI 规划产出的计划）；不传则按 eid 从目录取。

    返回：
      {ok, experiment_id, experiment_name, stages:[...], facts:{...},
       answers:[...], outputs:[...], warnings:[...], missing_tools:[...],
       text, shots, duration_s}
    """
    t_start = time.time()
    spec = spec if spec is not None else catalog.get(eid)
    if spec is None:
        return {"ok": False, "experiment_id": eid,
                "error": "实验不存在: %s（可用: %s）"
                         % (eid, "、".join(s.id for s in catalog.all())),
                "stages": [], "facts": {}, "answers": [], "outputs": [],
                "warnings": [], "missing_tools": [], "text": "", "shots": []}

    def _log(m):
        if log:
            try:
                log(m)
            except Exception:
                pass

    tv = _resolve_targets(spec, targets)
    out_dir = experiment_dir(task_id, spec.id)
    warnings: list = []
    missing = _check_requirements(spec)

    _log("实验：%s（%s）" % (spec.name, spec.id))
    if tv:
        _log("  参数：" + "、".join("%s=%s" % (k, v) for k, v in tv.items() if v))

    if missing and not allow_missing:
        hints = "；".join("%s（%s）" % (m["tool"], m["hint"]) for m in missing)
        return {"ok": False, "experiment_id": spec.id, "experiment_name": spec.name,
                "error": "缺少必需工具：" + hints,
                "stages": [], "facts": {}, "answers": [], "outputs": [],
                "warnings": warnings, "missing_tools": missing, "text": "", "shots": [],
                "duration_s": round(time.time() - t_start, 2)}

    # ---- 1. 采集 ----
    stages: dict = {}
    ts = T.find_tshark()

    # linux 类实验（操作系统实践等）：不走抓包，走"在 WSL/Linux 里真跑命令 + 真窗口截图"
    if spec.environment == "linux":
        lin_res = _run_linux(spec, out_dir, tv, _log)
        stages.update(lin_res.get("stages") or {})
        warnings.extend(lin_res.get("warnings") or [])
        if not lin_res.get("ok"):
            return {"ok": False, "experiment_id": spec.id, "experiment_name": spec.name,
                    "error": lin_res.get("error") or "linux 实验未产出任何可用结果",
                    "stages": [dict(v, id=k) for k, v in stages.items()],
                    "facts": {}, "answers": [], "outputs": [],
                    "warnings": warnings, "missing_tools": missing, "text": "", "shots": [],
                    "duration_s": round(time.time() - t_start, 2)}

    # code 类实验（如 Socket 编程）：不走抓包，走"生成+编译+自测"
    elif spec.environment == "code" or spec.code:
        code_res = _run_code(spec, out_dir, tv, _log)
        stages["__code__"] = code_res
        if not code_res.get("ok"):
            warnings.append("代码实验未全部通过：%s" % (code_res.get("error") or "见自测结果"))
    else:
        for st in spec.collect:
            if st.server_only and not _on_server():
                # 服务器专用阶段：本机模式下跳过（否则会拿服务器脚本在本机 cmd 里跑）
                stages[st.id] = {"id": st.id, "caption": st.caption, "pcap": "",
                                 "packets": 0, "text": "", "evidence": [],
                                 "error": "", "skipped": "需要服务器环境"}
                _log("  跳过「%s」（服务器专用）" % (st.caption or st.id))
                continue
            rec = _run_stage(st, spec, tv, ts, out_dir, _log)
            stages[st.id] = rec
            if rec.get("error") and not rec.get("optional"):
                warnings.append("阶段「%s」失败：%s" % (st.caption or st.id, rec["error"]))

    captured = [r for r in stages.values() if r.get("pcap") and r.get("packets", 0) > 0]
    is_code = "__code__" in stages
    if (not is_code and spec.collect
            and any(s.capture_filter for s in spec.collect) and not captured):
        # 抓包类实验一个包都没抓到 → 明确失败，不要产出一份空报告
        errs = "；".join(str(r.get("error") or "") for r in stages.values()
                        if r.get("error"))
        return {"ok": False, "experiment_id": spec.id, "experiment_name": spec.name,
                "error": "未能抓到任何数据包。" + (errs[:300] if errs else ""),
                "stages": [dict(v, id=k) for k, v in stages.items()],
                "facts": {}, "answers": [], "outputs": [],
                "warnings": warnings, "missing_tools": missing, "text": "", "shots": [],
                "duration_s": round(time.time() - t_start, 2)}

    # ---- 2. 事实 ----
    ctx = {"ts": ts, "stages": stages, "spec": spec,
           "code_result": stages.get("__code__") or {}}
    # 旧实现是 `if ts:`——没装 Wireshark 的机器上**任何**实验的事实恒为空。
    # 现在把"阶段产出了命令输出"也算作可提取来源（linux/shell 类实验根本不需要 tshark）。
    has_text = any(str(r.get("text") or "").strip() for r in stages.values())
    if ts or has_text:
        facts = extract_all(spec, ctx)
        if not ts:
            _log("  未找到 tshark：仅按命令输出提取事实")
    else:
        facts = {}
        _log("  既无 tshark 也无命令输出，跳过事实提取")
    ok_facts = sum(1 for f in facts.values() if not f.get("error"))
    _log("  事实提取：%d/%d 成功" % (ok_facts, len(facts)))

    # ---- 3. 答案 ----
    answers = derive_answers(spec, facts, ctx)
    ok_ans = sum(1 for a in answers if a.get("ok"))
    if answers:
        _log("  问题作答：%d/%d 自动得出" % (ok_ans, len(answers)))

    # ---- 4. 出图 ----
    # 给绘图器补充它需要的上下文（本机 IP 等）
    dg_facts = dict(facts)
    dg_facts["spec"] = {"name": spec.name, "id": spec.id}
    dg_facts["_my_ip"] = _fact_value(facts, "my_ip") or _fact_value(facts, "my_mac")
    dg_facts["_addrs"] = {"my_ip": _fact_value(facts, "my_ip"),
                          "remote_ip": _fact_value(facts, "remote_ip")}
    outputs = []
    for d in spec.deliverables:
        builder = str(d.builder or "")
        if not builder:
            continue
        fname = "%s_%s.png" % (spec.id, builder)
        path = str(out_dir / fname)
        made = DG.build_diagram(builder, dg_facts, path)
        if made:
            outputs.append({"kind": d.kind, "title": d.title or builder,
                            "builder": builder, "path": made})
        else:
            warnings.append("交付物「%s」未能生成（数据不足或绘图器不支持 %s）"
                            % (d.title or builder, builder))

    # ---- 5. 汇总文本 ----
    text = render_result_text(spec, stages, facts, answers, outputs, warnings)
    shots = [o["path"] for o in outputs if o.get("path")]
    shots += [e["path"] for e in _evidence_paths(stages)]

    return {
        "ok": bool(ok_facts or answers or outputs or captured),
        "experiment_id": spec.id,
        "experiment_name": spec.name,
        "stages": [dict(v, id=k) for k, v in stages.items()],
        "facts": {k: dict(v) for k, v in facts.items()},
        "answers": answers,
        "outputs": outputs,
        "warnings": warnings,
        "missing_tools": missing,
        "text": text,
        "shots": shots,
        "targets": tv,
        "dir": str(out_dir),
        "duration_s": round(time.time() - t_start, 2),
    }


def _fact_value(facts: dict, key: str):
    fr = facts.get(key) or {}
    if fr.get("error"):
        return None
    return fr.get("value")


def _on_server() -> bool:
    """当前是否在"服务器模式"下跑（由环境变量显式开启；默认本机）。"""
    return str(os.environ.get("DSH_EXPERIMENT_ENV") or "").lower() in ("server", "ssh")


def _run_code(spec, out_dir: Path, tv: dict, log) -> dict:
    """跑代码类实验（生成源码 → 编译 → 自测）。"""
    try:
        from plugins.experiment.code_exec import run_code_experiment
    except Exception as e:
        return {"ok": False, "build_ok": False, "build_log": "",
                "files": [], "tests": [], "test_log": "",
                "error": "无法加载代码执行器: %s" % e}
    code_cfg = spec.code or {}
    user_tv = dict(tv)
    # code 段里可以给默认参数（语言/测试规模等）
    for k, v in (code_cfg.get("targets") or {}).items():
        user_tv.setdefault(k, v)
    log("代码实验：生成源码 → 编译 → 本地自测")
    res = run_code_experiment(spec, out_dir, targets=user_tv, log=log)
    return dict(res)


def _run_linux(spec, out_dir: Path, tv: dict, log) -> dict:
    """跑 linux 类实验（在 WSL / 本机 shell 里真跑命令 + 真窗口截图取证）。"""
    try:
        from plugins.experiment.linux_exec import run_linux_experiment
    except Exception as e:
        return {"ok": False, "stages": {}, "error": "无法加载 linux 执行器: %s" % e}
    log("linux 实验：真跑命令 + 真窗口截图取证")
    return dict(run_linux_experiment(spec, out_dir, targets=tv, log=log))


def _evidence_paths(stages: dict) -> list:
    out = []
    for r in stages.values():
        for e in (r.get("evidence") or []):
            if e.get("path"):
                out.append(e)
    return out


# ---------------------------------------------------------------------------
# 单阶段执行
# ---------------------------------------------------------------------------
def _run_stage(st, spec, tv: dict, ts: str, out_dir: Path, log) -> dict:
    """跑一个采集阶段 → {id, caption, pcap, packets, text, evidence, error}"""
    sid = st.id
    rec = {"id": sid, "caption": st.caption, "pcap": "", "packets": 0,
           "text": "", "evidence": [], "error": ""}
    _log = lambda m: log("  [%s] %s" % (st.caption or sid, m)) if log else None

    # --- 纯命令阶段（如 ipconfig / tracert）---
    if not st.capture_filter:
        cmd = _fmt(st.command or "", tv)
        if not cmd:
            trig = st.trigger or {}
            cmd = _fmt(str(trig.get("cmd") or ""), tv)
            if not cmd:
                rec["error"] = "阶段没有可执行的命令"
                return rec
        out = _exec_text(cmd, timeout=int(st.duration or 30) + 60)
        rec["text"] = out
        rec["evidence"] = _stage_evidence(spec, sid, out_dir, ts, "")
        if _looks_failed(out):
            rec["error"] = out[:200]
        if _log:
            _log("命令完成（%d 字符）" % len(out or ""))
        return rec

    # --- 抓包阶段 ---
    if not ts:
        rec["error"] = "未找到 tshark"
        return rec
    pcap = str(out_dir / ("%s.pcap" % sid))
    ifaces = T.pick_interfaces(ts, limit=3)
    filt = _fmt(st.capture_filter, tv)
    fallback = _fmt(str(getattr(st, "fallback_filter", "") or ""), tv)
    last_err = ""
    for i, iface in enumerate(ifaces):
        args = dict(capture_filter=filt,
                    duration=int(st.duration or 20),
                    packet_limit=int(st.packet_limit or 500),
                    trigger=_trigger_for(st, tv))
        if i == 0:
            res = T.capture(ts, iface, pcap, **args)
        else:
            # 回退接口：时间减半，避免反复长等
            args["duration"] = max(8, int(args["duration"] * 0.6))
            res = T.capture(ts, iface, pcap, **args)
        if res.get("ok"):
            rec.update({"pcap": res["pcap"], "packets": res["packets"],
                        "iface": iface, "trigger": res.get("trigger_desc", ""),
                        "error": ""})
            if _log:
                _log("抓到 %d 个包（接口 %s，过滤器 %r）"
                     % (res["packets"], iface, filt))
            break
        last_err = res.get("error") or ""
        if _log:
            _log("接口 %s 未抓到包，尝试下一个…" % iface)

    # 备用过滤器：如 "tcp and host <指定域名>" 解析不到时，退回通用过滤
    if not rec["pcap"] and fallback and fallback != filt:
        if _log:
            _log("主过滤器未抓到包，尝试备用过滤器 %r…" % fallback)
        for iface in ifaces[:2]:
            res = T.capture(ts, iface, pcap, capture_filter=fallback,
                            duration=int(st.duration or 20),
                            packet_limit=int(st.packet_limit or 500),
                            trigger=_trigger_for(st, tv))
            if res.get("ok"):
                rec.update({"pcap": res["pcap"], "packets": res["packets"],
                            "iface": iface, "error": ""})
                if _log:
                    _log("备用过滤器抓到 %d 个包（接口 %s）"
                         % (res["packets"], iface))
                break
            last_err = res.get("error") or last_err

    if not rec["pcap"]:
        rec["error"] = last_err or "抓包失败"
        if st.optional:
            rec["error"] = ""          # 可选阶段（如等背景广播）失败不算错
            if _log:
                _log("可选阶段未抓到流量（不影响整体）")
        return rec

    # 抓包成功后：文本导出 + 证据
    rec["text"] = _dump_summary(ts, rec["pcap"], filt)
    rec["evidence"] = _stage_evidence(spec, sid, out_dir, ts, rec["pcap"])
    return rec


def _trigger_for(st, tv: dict) -> dict:
    trig = dict(st.trigger or {})
    if trig.get("cmd"):
        trig["cmd"] = _fmt(trig["cmd"], tv)
    if trig.get("alt_cmd"):
        trig["alt_cmd"] = _fmt(trig["alt_cmd"], tv)
    post = st.__dict__.get("post_trigger") if hasattr(st, "__dict__") else None
    return trig


def _exec_text(cmd: str, timeout: int = 90) -> str:
    """跑一条命令拿文本输出（Windows 走 cmd /c）。"""
    import subprocess
    args = (["cmd", "/c", cmd] if os.name == "nt" else ["/bin/sh", "-c", cmd])
    try:
        p = subprocess.run(args, capture_output=True, timeout=timeout,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = (p.stdout or b"").decode("utf-8", errors="replace")
        err = (p.stderr or b"").decode("utf-8", errors="replace")
        return (out + (("\n[stderr]\n" + err) if err.strip() else "")).strip()
    except subprocess.TimeoutExpired:
        return "[命令超时 %ss] %s" % (timeout, cmd)
    except Exception as e:
        return "[命令失败] %s: %s" % (cmd, e)


def _looks_failed(out: str) -> bool:
    s = (out or "").strip()
    if not s:
        return True
    return s.startswith("[命令失败]") or s.startswith("[命令超时]")


def _dump_summary(ts: str, pcap: str, filt: str) -> str:
    """抓包文本摘要（供报告引用与人工核对）。"""
    lines = ["pcap: %s" % os.path.basename(pcap), "capture filter: %s" % (filt or "(无)"),
             "packets: %d" % T.count(ts, pcap)]
    rows = T.fields(ts, pcap,
                    ["frame.number", "ip.src", "ip.dst", "_ws.col.Protocol",
                     "frame.len", "_ws.col.Info"],
                    limit=40)
    if rows:
        lines.append("")
        lines.append("前 %d 个包：" % len(rows))
        for r in rows:
            lines.append("  #%-4s %-15s → %-15s %-6s %4s  %s"
                         % (r.get("frame.number"), r.get("ip.src") or "-",
                            r.get("ip.dst") or "-", r.get("_ws.col.Protocol") or "",
                            r.get("frame.len") or "",
                            str(r.get("_ws.col.Info") or "")[:60]))
    return "\n".join(lines)


def _stage_evidence(spec, sid: str, out_dir: Path, ts: str, pcap: str) -> list:
    """生成该阶段的证据截图（用真实 Wireshark 打开对应过滤器后截屏）。

    没有 Wireshark GUI 或截屏失败时，退化为"文本证据"（仍如实记录）。
    """
    out = []
    items = [e for e in spec.evidence if e.from_stage == sid]
    if not items:
        return out
    ws = T.find_wireshark()
    for e in items:
        rec = {"id": e.id, "caption": e.caption, "proves": e.proves,
               "filter": e.display_filter, "path": "", "kind": e.kind}
        if pcap and ws and e.kind == "screenshot":
            shot = _wireshark_shot(ws, pcap, e.display_filter,
                                   str(out_dir / ("%s.png" % e.id)))
            if shot:
                rec["path"] = shot
        if not rec["path"] and pcap and ts:
            # 退化为文本证据（该过滤器下的包列表）
            rows = T.fields(ts, pcap,
                            ["frame.number", "ip.src", "ip.dst",
                             "_ws.col.Protocol", "frame.len", "_ws.col.Info"],
                            display_filter=e.display_filter or "", limit=15)
            rec["kind"] = "text"
            rec["text"] = "\n".join(
                "  #%-4s %-15s → %-15s %-6s %s"
                % (r.get("frame.number"), r.get("ip.src") or "-",
                   r.get("ip.dst") or "-", r.get("_ws.col.Protocol") or "",
                   str(r.get("_ws.col.Info") or "")[:50])
                for r in rows) or "(该过滤器下没有包)"
        out.append(rec)
    return out


def _wireshark_shot(ws: str, pcap: str, display_filter: str, out_path: str) -> str:
    """用真实 Wireshark 打开 pcap（带显示过滤器）并截其窗口。

    复用 plugins/local_exp 里已验证的窗口截图逻辑（避免重复实现）。
    """
    import subprocess
    import time as _t
    try:
        from plugins.local_exp.service import _window_rect_for_pid, _grab_shot, _shot_is_blank
    except Exception:
        return ""
    proc = None
    try:
        cmd = [ws] + (["-Y", display_filter] if display_filter else []) + [pcap]
        proc = subprocess.Popen(cmd)
        _t.sleep(7.5)
        bbox = _window_rect_for_pid(getattr(proc, "pid", 0) or 0)
        if _grab_shot(out_path, bbox=bbox):
            if _shot_is_blank(out_path):
                _t.sleep(4)
                bbox = _window_rect_for_pid(getattr(proc, "pid", 0) or 0)
                _grab_shot(out_path, bbox=bbox)
            if not _shot_is_blank(out_path):
                return out_path
            try:
                os.remove(out_path)
            except Exception:
                pass
    except Exception:
        pass
    finally:
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                pass
    return ""


# ---------------------------------------------------------------------------
# 汇总文本（供报告与 UI）
# ---------------------------------------------------------------------------
def render_result_text(spec: ExperimentSpec, stages: dict, facts: dict,
                       answers: list, outputs: list, warnings: list) -> str:
    """把一次实验的结果渲染成结构化文本（报告直接引用其中的真实数值）。"""
    L = []
    L.append("=" * 66)
    L.append("实验：%s（%s）" % (spec.name, spec.id))
    if spec.objective:
        L.append("目的：%s" % spec.objective)
    if spec.textbook:
        L.append("对应教材：%s" % spec.textbook)
    L.append("=" * 66)

    # 采集
    L.append("")
    L.append("【采集过程】")
    for sid, r in stages.items():
        cap = r.get("caption") or sid
        if r.get("pcap"):
            L.append("  · %s：抓到 %s 个包（接口 %s，过滤器 %s）"
                     % (cap, r.get("packets"),
                        r.get("iface") or "-",
                        r.get("_filter") or "(见定义)"))
        elif r.get("text"):
            L.append("  · %s：命令输出 %d 字符" % (cap, len(r["text"])))
            body = _clip_text(r["text"], max_lines=40, max_chars=2200)
            if body:
                # 真实命令与输出直接进报告素材：旧实现只写"N 字符"，报告无据可引
                L.append("    [命令与真实输出]")
                L.append(_indent(body))
        if r.get("error"):
            L.append("    %s" % r["error"])

    # 事实
    L.append("")
    L.append("【实测数据（由本次抓包提取，报告须直接引用这些数值）】")
    for f in spec.facts:
        fr = facts.get(f.key) or {}
        label = f.label or f.key
        if fr.get("error"):
            L.append("  %s：未能提取（%s）" % (label, fr["error"]))
        else:
            L.append("  · %s：%s" % (label, _indent(fr.get("display"))))

    # 答案
    if answers:
        L.append("")
        L.append(render_answers_text(spec, answers))

    # 交付物
    if outputs:
        L.append("")
        L.append("【自动生成的交付物】")
        for o in outputs:
            L.append("  · %s（%s）→ %s" % (o.get("title"), o.get("kind"),
                                           os.path.basename(o.get("path") or "")))

    if warnings:
        L.append("")
        L.append("【提示】")
        for w in warnings:
            L.append("  · %s" % w)

    if spec.report_emphasis:
        L.append("")
        L.append("【报告写作要点（本实验专属）】")
        L.append(_indent(spec.report_emphasis.strip()))
    return "\n".join(L)


def _indent(s, prefix: str = "      ") -> str:
    return str(s).replace("\n", "\n" + prefix)


def build_report_context(extra: dict, spec=None) -> str:
    """把 extra["experiment_run"] 的结构化结果渲染成给 AI 的报告素材。

    背景（实测的链路缺口）：run_experiment 已经把 facts/answers/warnings 结构化写进了
    `extra["experiment_run"]`，但报告链路只读 `extra["server_output"]` 那一大段摊平文字，
    **结构化字段没有任何读取点**，实验定义里的 `report.sections` 也从未被使用。
    这里把结构化字段还原成逐条清单注入 prompt，让 AI 引用的是"一条条事实"而不是散文。
    """
    extra = extra or {}
    run = extra.get("experiment_run") or {}
    if not isinstance(run, dict) or not run:
        return ""
    labels = {}
    for f in (getattr(spec, "facts", None) or []):
        labels[getattr(f, "key", "")] = (getattr(f, "label", "") or getattr(f, "key", ""))

    L = ["【本次实验】%s" % (extra.get("experiment_name")
                            or run.get("experiment_id") or "实验")]
    L.append("以下数据由程序在真实环境中采集，报告中必须原样引用，不得改动或编造。")

    facts = run.get("facts") or {}
    if facts:
        L.append("")
        L.append("【实测数据清单】")
        for k, v in facts.items():
            v = v if isinstance(v, dict) else {}
            label = labels.get(k) or k
            if v.get("error"):
                L.append("  · %s：未能自动得出（%s）" % (label, str(v["error"])[:80]))
            else:
                L.append("  · %s：%s" % (label, v.get("display") or v.get("value")))

    answers = [a for a in (run.get("answers") or []) if isinstance(a, dict)]
    if answers:
        L.append("")
        L.append("【问题与自动作答（可直接采用，数值不得改写）】")
        for a in answers:
            q = str(a.get("text") or a.get("id") or "").strip()
            if a.get("ok") and a.get("answer"):
                L.append("  · %s" % q)
                L.append("    → %s" % str(a["answer"])[:600])
            else:
                L.append("  · %s" % q)
                L.append("    → （未自动得出：%s）" % str(a.get("note") or "")[:80])

    shots = extra.get("result_shots") or []
    if shots:
        L.append("")
        L.append("【证据截图】共 %d 张，已按顺序附在本报告末尾；正文可写「见图 N」引用。"
                 % len(shots))

    warnings = run.get("warnings") or []
    if warnings:
        L.append("")
        L.append("【过程中的问题（写作时如实说明，不要掩饰）】")
        for w in warnings[:6]:
            L.append("  · %s" % str(w)[:160])
    return "\n".join(L)


def _clip_text(s, max_lines: int = 40, max_chars: int = 2200) -> str:
    """截取命令输出用于报告素材（保头：报错与关键结果通常在前面）。"""
    text = str(s or "").strip()
    if not text:
        return ""
    lines = text.splitlines()[:max_lines]
    out = "\n".join(lines)
    if len(out) > max_chars:
        out = out[:max_chars] + "\n…（后续输出已省略）"
    elif len(text.splitlines()) > max_lines:
        out += "\n…（后续输出已省略）"
    return out
