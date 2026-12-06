# -*- coding: utf-8 -*-
"""linux（WSL / 本机 shell）类实验执行器。

与 `code_exec.py` 同构：**单一入口** `run_linux_experiment()`，供
`plugins/reportfacts/runner.py` 调用。不碰 Qt、不碰数据库、不碰网络实验那套
tshark 逻辑——只做三件事：

1. **纯命令阶段**：把 `command` 交给解释器执行，真实输出落到
   `<out_dir>/<stage>.log` 并进 `rec["text"]`（供 facts 用正则提取）；
2. **截图阶段**：启动一个可见窗口，等标题命中后**只截该窗口本体**
   （真截图，不是把文本渲染成"像终端"的图）；
3. **失败如实**：某阶段失败只记 `rec["error"]`，不编造输出。

解释器（`interpreter`）：
- `wsl`  → `wsl.exe -d <distro> -u <user> -- bash -lc "<script>"`
- `bash` → `bash -lc "<script>"`
- 其它   → Windows `cmd /c "<command>"`（与 runner 的旧行为一致）

为什么用 `bash -lc` 而不是 `sh`：实验脚本里要用 `command -v`、管道、`&&`
等 bash 语法；`-l` 保证 PATH 与登录环境一致。
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

__all__ = ["run_linux_experiment", "wsl_distros"]

_MAX_TEXT = 20000          # 单阶段输出进 text 的上限（防止爆内存）


def _fmt(s: str, targets: dict) -> str:
    """把 {key} 占位替换成目标值（缺值保持原样，便于暴露问题）。"""
    if not s:
        return s
    out = str(s)
    for k, v in (targets or {}).items():
        out = out.replace("{%s}" % k, str(v))
    return out


def _run_argv(argv: list, timeout: int = 180) -> tuple:
    """跑一条命令 → (rc, 文本)。输出走管道捕获后落盘，失败不抛。"""
    try:
        p = subprocess.run(
            list(argv), capture_output=True, timeout=max(5, int(timeout)),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = (p.stdout or b"").decode("utf-8", errors="replace")
        err = (p.stderr or b"").decode("utf-8", errors="replace")
        text = out + (("\n[stderr]\n" + err) if err.strip() else "")
        return int(p.returncode or 0), text
    except subprocess.TimeoutExpired:
        return 124, "[命令超时 %ss] %s" % (timeout, " ".join(map(str, argv))[:200])
    except FileNotFoundError as e:
        return 127, "[找不到可执行文件] %s" % e
    except Exception as e:
        return 1, "[命令失败] %s" % e


def wsl_distros() -> list:
    """当前 WSL 发行版列表（列不出来就返回空）。"""
    if os.name != "nt":
        return []
    try:
        p = subprocess.run(["wsl.exe", "-l", "-q"], capture_output=True, timeout=30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        raw = (p.stdout or b"").decode("utf-16-le", errors="replace")
        if not raw.strip():
            raw = (p.stdout or b"").decode("utf-8", errors="replace")
        return [x.strip() for x in raw.splitlines() if x.strip()]
    except Exception:
        return []


def _wsl_argv(st: dict, script: str) -> list:
    """拼 wsl.exe 的 argv（-d/-u 为空时省略，交给 WSL 用默认值）。"""
    argv = ["wsl.exe"]
    if st.get("distro"):
        argv += ["-d", str(st["distro"])]
    if st.get("user"):
        argv += ["-u", str(st["user"])]
    argv += ["--", "bash", "-lc", script]
    return argv


def _interpreter_argv(st: dict, command: str, targets: dict | None = None) -> list:
    """按 interpreter 拼 argv；distro/user 也要做 {key} 替换（定义里常写 {distro}）。"""
    tv = targets or {}
    it = str(st.get("interpreter") or "").strip().lower()
    if it == "wsl":
        resolved = {"distro": _fmt(str(st.get("distro") or ""), tv).strip(),
                    "user": _fmt(str(st.get("user") or ""), tv).strip()}
        return _wsl_argv(resolved, command)
    if it in ("bash", "sh"):
        return [it, "-lc", command]
    if it in ("powershell", "pwsh"):
        # cmd /c 会把嵌套双引号原样透传（实测：远端 bash 收到带引号的整串，
        # 报 "echo SSH_OK; ...: command not found"）。PowerShell 的引号规则可预测：
        # 定义里用单引号包住远端命令，即可作为一个参数传给 ssh。
        exe = "powershell" if it == "powershell" else "pwsh"
        return [exe, "-NoProfile", "-NonInteractive", "-Command", command]
    if os.name == "nt":
        return ["cmd", "/c", command]
    return ["/bin/sh", "-c", command]


def _warmup(spec, targets: dict, log) -> str:
    """用到 WSL 时先唤醒发行版（WSL 空闲会自动关机，sshd 随之消失）。"""
    used = [s for s in spec.collect if str(s.interpreter or "").lower() == "wsl"]
    if not used:
        return ""
    if os.name != "nt":
        return "当前不是 Windows，无法使用 WSL 解释器"
    distros = wsl_distros()
    if not distros:
        return "没有检测到任何 WSL 发行版（请先安装并初始化 WSL）"
    first = used[0]
    want = _fmt(str(first.distro or ""), targets).strip()
    want_user = _fmt(str(first.user or ""), targets).strip()
    if want and want not in distros:
        # 大小写差异不作为错误（WSL 列出的名字大小写不完全一致）
        same = [d for d in distros if d.lower() == want.lower()]
        if same:
            want = same[0]
        else:
            return "定义指定的 WSL 发行版 %r 不存在（现有：%s）" % (want, "、".join(distros))
    argv = ["wsl.exe"] + (["-d", want] if want else []) + \
           (["-u", want_user] if want_user else []) + ["--", "true"]
    rc, text = _run_argv(argv, timeout=90)
    if rc != 0:
        return "唤醒 WSL 失败：%s" % (text or rc)
    if log:
        log("  WSL 就绪：%s" % (want or distros[0]))
    return ""


def _stage_evidence(spec, st, out_path: str, info: str) -> list:
    """按定义生成该阶段的证据记录（evidence 里 from 指向本阶段的条目）。"""
    out = []
    declared = [e for e in spec.evidence if e.from_stage == st.id]
    if not declared:
        declared = [None]
    for e in declared:
        if e is None:
            out.append({"id": st.id, "caption": st.caption, "proves": "",
                        "kind": "window", "path": out_path, "text": info})
        else:
            out.append({"id": e.id, "caption": e.caption, "proves": e.proves,
                        "kind": e.kind or "window", "path": out_path, "text": info})
    return out


def _run_shot_stage(st, spec, tv: dict, out_dir: Path, log) -> dict:
    """截图阶段：启动可见窗口 → 等标题命中 → 只截窗口本体。"""
    rec = {"id": st.id, "caption": st.caption, "pcap": "", "packets": 0,
           "text": "", "evidence": [], "error": ""}
    from plugins.shots.window import launch_and_shoot
    # shot_stdin：写成 LF 文件供窗口内程序读取（如 `ssh -tt ... < file`）。
    # 必须 LF——PowerShell 管道会给每行加 \r，远端 bash 会把最后一条命令读成 "exit\r"。
    stdin_path = ""
    if st.shot_stdin:
        stdin_path = str(out_dir / ("%s.stdin" % st.id))
        try:
            Path(stdin_path).write_bytes(_fmt(st.shot_stdin, tv).encode("utf-8"))
        except Exception:
            stdin_path = ""
    argv = [_fmt(str(x), tv).replace("{stdin_file}", stdin_path)
            for x in (st.shot_argv or [])]
    titles = [_fmt(str(x), tv) for x in (st.shot_title or [])]
    out_path = str(out_dir / ("%s.png" % st.id))
    if log:
        log("  启动窗口：%s" % " ".join(argv)[:150])
    ok, info = launch_and_shoot(argv, titles, out_path,
                                wait_s=int(st.shot_wait or 12),
                                shot_by=str(getattr(st, "shot_by", "") or "auto"),
                                settle_s=int(getattr(st, "shot_settle", 0) or 0))
    if ok:
        rec["text"] = info
        rec["evidence"] = _stage_evidence(spec, st, out_path, info)
        if log:
            log("  %s" % info)
    else:
        rec["error"] = info
        if log:
            log("  截图失败：%s" % info)
    return rec


def _run_command_stage(st, tv: dict, out_dir: Path, log, default_timeout: int) -> dict:
    """纯命令阶段：真实执行 → 落 .log → 进 text。"""
    rec = {"id": st.id, "caption": st.caption, "pcap": "", "packets": 0,
           "text": "", "evidence": [], "error": ""}
    cmd = _fmt(st.command or "", tv)
    if not cmd:
        cmd = _fmt(str((st.trigger or {}).get("cmd") or ""), tv)
    if not cmd:
        rec["error"] = "阶段没有可执行的命令"
        return rec
    argv = _interpreter_argv(st.__dict__, cmd, tv)
    timeout = int(st.duration or default_timeout)
    rc, text = _run_argv(argv, timeout=timeout)
    log_path = out_dir / ("%s.log" % st.id)
    try:
        log_path.write_text(text or "", encoding="utf-8")
    except Exception:
        pass
    rec["text"] = (text or "")[:_MAX_TEXT]
    rec["rc"] = rc
    if log:
        log("  命令完成（退出码 %s，%d 字符）→ %s"
            % (rc, len(text or ""), log_path.name))
    # 退出码非 0 视为失败，但保留输出（报告里能看到真实报错）
    if rc != 0:
        head = (text or "").strip().splitlines()
        rec["error"] = "退出码 %s：%s" % (rc, head[0][:160] if head else "(无输出)")
    return rec


def run_linux_experiment(spec, out_dir, targets: dict | None = None, log=None) -> dict:
    """跑一个 linux 类实验的完整流程。

    返回 {ok, stages: {sid: rec}, error}；`rec` 结构与 runner 的抓包阶段兼容
    （id/caption/pcap/packets/text/evidence/error），因此 runner/controller
    的报告链路**无需改动**即可消费。
    """
    def _log(m):
        if log:
            try:
                log(m)
            except Exception:
                pass

    out_dir = Path(out_dir)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass

    tv = dict(targets or {})
    warm_err = _warmup(spec, tv, _log)
    if warm_err:
        return {"ok": False, "error": warm_err, "stages": {}}

    stages: dict = {}
    warnings: list = []
    for st in spec.collect:
        _log("阶段：%s" % (st.caption or st.id))
        try:
            if st.kind == "shot":
                rec = _run_shot_stage(st, spec, tv, out_dir, _log)
            else:
                rec = _run_command_stage(st, tv, out_dir, _log,
                                         default_timeout=max(60, int(st.duration or 60)))
        except Exception as e:                       # 单阶段异常不影响其它阶段
            rec = {"id": st.id, "caption": st.caption, "pcap": "", "packets": 0,
                   "text": "", "evidence": [], "error": "阶段异常: %s" % e}
        stages[st.id] = rec
        if rec.get("error") and not st.optional:
            warnings.append("阶段「%s」失败：%s" % (st.caption or st.id, rec["error"]))

    progressed = any((r.get("text") or r.get("evidence")) for r in stages.values())
    return {"ok": bool(progressed), "stages": stages, "warnings": warnings}
