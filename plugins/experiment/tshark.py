# -*- coding: utf-8 -*-
"""tshark 封装：抓包、取字段、导出证据。

设计要点（都来自本机实测）：
1. **接口选择**：默认接口常是虚拟适配器（Local Area Connection / WSL / 蓝牙），
   在那上面抓永远是空——必须按"真实网卡优先"排序并逐个回退；
2. **触发与抓包并发**：先起抓包进程 → 等它就绪 → 再触发流量 → 等抓包结束；
3. **子进程输出走临时文件**：某些环境下管道不可用（项目历史上踩过），
   统一用文件中转再读；
4. **绝不弹终端**：所有子进程带 CREATE_NO_WINDOW；
5. **`frame.raw` 不可用**（实测 tshark 4.6.9）→ 用 `-x` hexdump 解析原始字节。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path

__all__ = [
    "find_tshark", "find_wireshark", "list_interfaces", "pick_interfaces",
    "capture", "fields", "count", "raw_hexdump", "version", "run_trigger",
]

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_WS_DIRS = [
    os.environ.get("WIRESHARK_HOME", ""),
    r"C:\Program Files\Wireshark",
    r"C:\Program Files (x86)\Wireshark",
    "/usr/bin", "/usr/local/bin", "/opt/homebrew/bin",
]

# 虚拟/无效接口关键词：在这些上面抓包永远抓不到真实流量
_BAD_IFACE = ("local area connection", "wsl", "bluetooth", "loopback",
              "etwdump", "virtual", "hyper-v", "vmware", "virtualbox",
              "npcap loopback", "adapter for loopback")
# 真实网卡优先关键词
_GOOD_IFACE = ("wi-fi", "wifi", "无线", "ethernet", "以太网", "en0", "eth0")


def find_tshark() -> str:
    """定位 tshark 可执行文件（找不到返回 ''）。"""
    for d in _WS_DIRS:
        if not d:
            continue
        for name in ("tshark.exe", "tshark"):
            p = os.path.join(d, name)
            if os.path.exists(p):
                return p
    return shutil.which("tshark") or ""


def find_wireshark() -> str:
    """定位 Wireshark GUI（用于截图证据；找不到返回 ''）。"""
    for d in _WS_DIRS:
        if not d:
            continue
        for name in ("Wireshark.exe", "wireshark"):
            p = os.path.join(d, name)
            if os.path.exists(p):
                return p
    return shutil.which("wireshark") or ""


def _run(args: list, timeout: int = 90, cwd: str = "") -> tuple:
    """跑一个命令 → (ok, stdout+stderr)。输出走临时文件（管道在部分环境不可用）。"""
    try:
        p = subprocess.run(args, capture_output=True, timeout=timeout,
                           cwd=cwd or None, creationflags=_NO_WINDOW)
        out = (p.stdout or b"").decode("utf-8", errors="replace")
        err = (p.stderr or b"").decode("utf-8", errors="replace")
        return (p.returncode == 0), (out + err)
    except subprocess.TimeoutExpired:
        return False, "[timeout after %ss]" % timeout
    except FileNotFoundError as e:
        return False, "[not found] %s" % e
    except Exception as e:
        return False, "[failed] %s" % e


def version(ts: str = "") -> str:
    ts = ts or find_tshark()
    if not ts:
        return ""
    ok, out = _run([ts, "--version"], timeout=20)
    m = re.search(r"TShark\s*\(Wireshark\)\s*([\d.]+)", out or "")
    return m.group(1) if m else ""


def list_interfaces(ts: str = "") -> list:
    """`tshark -D` → [(编号, 名称)]，顺序即 tshark 的编号。"""
    ts = ts or find_tshark()
    if not ts:
        return []
    ok, out = _run([ts, "-D"], timeout=30)
    items = []
    for line in (out or "").splitlines():
        m = re.match(r"^\s*(\d+)\.\s+\S+\s+\((.+)\)\s*$", line)
        if m:
            items.append((int(m.group(1)), m.group(2).strip()))
    return items


def pick_interfaces(ts: str = "", limit: int = 3) -> list:
    """挑真实网卡（编号字符串列表）。

    项目历史 bug：默认拿第 1 个接口，而它常是虚拟适配器 → 永远抓到 0 个包。
    这里按"真实网卡优先、虚拟网卡垫底"排序，并多返回几个供失败回退。
    """
    items = list_interfaces(ts)
    if not items:
        return ["1"]
    good, bad = [], []
    for num, name in items:
        low = name.lower()
        if any(b in low for b in _BAD_IFACE):
            bad.append((num, name))
        else:
            good.append((num, name))
    good.sort(key=lambda it: 0 if any(k in it[1].lower() for k in _GOOD_IFACE) else 1)
    picked = [str(n) for n, _ in good] or [str(n) for n, _ in bad]
    return picked[:max(1, limit)]


def resolve_host(host: str) -> str:
    """把主机名解析成 IP（抓包过滤器只接受字面 IP，不接受主机名）。

    实测教训：`-f "tcp and host old.ecnu.edu.cn"` 会被 tshark 直接拒绝
    （"unknown host"），导致抓 0 个包。这里在生成过滤器前先解析。
    """
    h = str(host or "").strip()
    if not h:
        return ""
    # 已经是 IP
    if re.match(r"^\d{1,3}(?:\.\d{1,3}){3}$", h):
        return h
    # 从 URL 里抠主机名
    m = re.match(r"^[a-zA-Z]+://([^/:]+)", h)
    if m:
        h = m.group(1)
    try:
        import socket
        return socket.gethostbyname(h)
    except Exception:
        return ""


def _fix_capture_filter(filt: str) -> str:
    """把捕获过滤器里的主机名替换成 IP（保持其余语法不动）。

    只处理 `host <name>` / `src host <name>` / `dst host <name>` 三种常见写法；
    解析失败时保持原样（让 tshark 报错，而不是悄悄抓错东西）。
    """
    if not filt:
        return filt
    out = str(filt)
    for m in reversed(list(re.finditer(
            r"\b((?:src|dst)\s+)?host\s+([A-Za-z0-9][A-Za-z0-9.\-]*\.[A-Za-z]{2,})\b",
            out))):
        name = m.group(2)
        ip = resolve_host(name)
        if ip:
            out = out[:m.start(2)] + ip + out[m.end(2):]
    return out


def run_trigger(trigger: dict, target: str = "") -> str:
    """执行触发动作（产生流量）。返回人类可读的描述。

    trigger.kind:
      - command / http : 跑一条命令
      - none           : 什么都不做（只等背景流量）
    """
    kind = str((trigger or {}).get("kind") or "none")
    if kind == "none" or not trigger:
        return "无需触发（等待背景流量）"
    cmd = str(trigger.get("cmd") or "").strip()
    if not cmd:
        return ""
    alt = str(trigger.get("alt_cmd") or "").strip()
    optional = bool(trigger.get("optional"))

    # Windows 上优先用 cmd /c 包一层，便于使用 & 等 shell 语法
    if os.name == "nt":
        args = ["cmd", "/c", cmd]
    else:
        args = ["/bin/sh", "-c", cmd]

    ok, out = _run(args, timeout=int(trigger.get("timeout") or 60))
    if not ok and alt and not optional:
        args2 = (["cmd", "/c", alt] if os.name == "nt" else ["/bin/sh", "-c", alt])
        ok2, out2 = _run(args2, timeout=int(trigger.get("timeout") or 60))
        if ok2:
            return "$ " + alt
        return "触发失败: " + (out2 or out)[:200]
    if not ok and not optional:
        return "触发失败: " + (out or "")[:200]
    return "$ " + cmd


def capture(ts: str, iface: str, out_pcap: str, *,
            capture_filter: str = "", duration: int = 20,
            packet_limit: int = 500, trigger: dict | None = None,
            wait_after: float = 1.0) -> dict:
    """抓一段包：起 tshark → 触发流量 → 等结束。

    返回 {ok, pcap, packets, iface, trigger_desc, error, stderr}
    """
    ts = ts or find_tshark()
    if not ts:
        return {"ok": False, "error": "未找到 tshark（请安装 Wireshark 并勾选 TShark）",
                "pcap": "", "packets": -1, "iface": iface}
    Path(out_pcap).parent.mkdir(parents=True, exist_ok=True)
    if os.path.exists(out_pcap):
        try:
            os.remove(out_pcap)
        except Exception:
            pass

    args = [ts, "-p", "-i", str(iface), "-w", out_pcap,
            "-a", "duration:%d" % max(1, int(duration)),
            "-c", str(max(1, int(packet_limit)))]
    if capture_filter:
        # 捕获过滤器不接受主机名 → 先解析成 IP（否则 tshark 直接拒绝）
        args += ["-f", _fix_capture_filter(capture_filter)]

    try:
        proc = subprocess.Popen(args, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, creationflags=_NO_WINDOW)
    except Exception as e:
        return {"ok": False, "error": "启动 tshark 失败: %s" % e,
                "pcap": "", "packets": -1, "iface": iface}

    time.sleep(1.8)                     # 等 tshark 进入抓包状态
    desc = run_trigger(trigger or {}, "")
    # 触发后留时间让流量跑完；但不要把 duration 占满，否则包数不足
    remain = max(2.0, float(duration) - 4.0)
    try:
        proc.wait(timeout=remain + 12)
    except Exception:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            pass

    err = b""
    try:
        err = proc.stderr.read() if proc.stderr else b""
    except Exception:
        pass
    stderr = (err or b"").decode("utf-8", errors="replace")

    if wait_after:
        time.sleep(wait_after)

    n = count(ts, out_pcap)
    if n <= 0:
        return {"ok": False, "pcap": out_pcap, "packets": n, "iface": iface,
                "trigger_desc": desc, "stderr": stderr[:400],
                "error": "抓到 0 个包（接口 %s / 过滤器 %r）。可能：接口选错、"
                         "流量被代理或防火墙拦截、触发命令未生效。"
                         % (iface, capture_filter)}
    return {"ok": True, "pcap": out_pcap, "packets": n, "iface": iface,
            "trigger_desc": desc, "stderr": stderr[:400], "error": ""}


def count(ts: str, pcap: str) -> int:
    """数 pcap 里的包数（走 -T fields 输出）。"""
    if not pcap or not os.path.exists(pcap):
        return -1
    ok, out = _run([ts, "-r", pcap, "-T", "fields", "-e", "frame.number"],
                   timeout=60)
    if not ok:
        return -1
    return sum(1 for ln in (out or "").splitlines() if ln.strip())


# 实测无效的字段名（tshark 4.6.9）：请求里只要有一个无效字段，
# **整个查询都会失败**（返回空），所以必须在发请求前剔除。
_KNOWN_BAD_FIELDS = {"frame.raw", "eth.hdr_len", "udp.hdr_len"}

# 字段有效性缓存（进程内），避免重复探测
_FIELD_OK: dict = {}
_VALIDATED: set = set()      # 已批量校验过的字段（避免每次查询都探测）


def _validate_fields(ts: str, names: list, pcap: str = "") -> None:
    """批量校验字段名，把无效的记进 `_FIELD_OK`。

    两个关键点（都来自实测）：
    1. **必须带 `-r <pcap>`**：不带 `-r` 时 tshark 会启动**实时抓包**并一直跑，
       直到超时——实测每次探测耗 30 秒，把一次实验拖到 2 分钟以上；
    2. **一次校验一批**：逐字段探测要起 N 个进程；一次全丢过去，
       tshark 会在一条消息里报出所有无效字段。
    """
    todo = [f for f in names if f not in _FIELD_OK and f not in _VALIDATED]
    if not todo or not ts:
        return
    if not pcap or not os.path.exists(pcap):
        # 没有 pcap 就无法安全探测（不带 -r 会触发实时抓包）→ 先按有效处理
        for f in todo:
            _FIELD_OK[f] = True
        _VALIDATED.update(todo)
        return
    args = [ts, "-r", pcap, "-T", "fields"]
    for f in todo:
        args += ["-e", f]
    ok, out = _run(args, timeout=60)
    text = out or ""
    if ok and "aren't valid" not in text:
        for f in todo:
            _FIELD_OK[f] = True
        _VALIDATED.update(todo)
        return
    # 输出形如："tshark: Some fields aren't valid:\n\tudp.hdr_len\n\tframe.raw"
    bad = {b for b in re.findall(r"^\s*([A-Za-z_][\w.]*)\s*$", text, re.M)
           if b in todo}
    if not bad:
        for f in todo:
            _FIELD_OK[f] = True
        _VALIDATED.update(todo)
        return
    for f in todo:
        _FIELD_OK[f] = f not in bad
    _VALIDATED.update(todo)


def _field_is_valid(ts: str, field: str, pcap: str = "") -> bool:
    if field in _KNOWN_BAD_FIELDS:
        return False
    if field not in _FIELD_OK:
        _validate_fields(ts, [field], pcap)
    return _FIELD_OK.get(field, True)


def fields(ts: str, pcap: str, field_names: list, *,
           display_filter: str = "", limit: int = 0,
           separator: str = "|") -> list:
    """取字段 → [dict]（键=字段名，缺失为空串）。

    `-E occurrence=a` 让多值字段用逗号合并，避免一行被拆成多列。
    **自动剔除无效字段**——否则一个错字段名会让整次查询返回空，
    表现为"明明有包却说没有"（实测踩过：udp.hdr_len 导致 layer_sizes 全空）。
    """
    if not pcap or not os.path.exists(pcap) or not field_names:
        return []
    names = list(field_names)
    if ts:
        _validate_fields(ts, names, pcap)
        bad = [f for f in names if _FIELD_OK.get(f, True) is False]
        if bad:
            names = [f for f in names if f not in bad]
        if not names:
            return []
    args = [ts, "-r", pcap, "-T", "fields"]
    if display_filter:
        args += ["-Y", display_filter]
    for f in names:
        args += ["-e", f]
    args += ["-E", "separator=" + separator, "-E", "occurrence=a",
             "-E", "header=n"]
    if limit:
        args += ["-c", str(int(limit))]
    ok, out = _run(args, timeout=120)
    if not ok:
        return []
    rows = []
    for line in (out or "").splitlines():
        if not line.strip():
            continue
        parts = line.split(separator)
        # 字段数可能少于请求数（尾部空值被省略）→ 补齐
        parts += [""] * (len(names) - len(parts))
        row = dict(zip(names, parts[:len(names)]))
        # 被剔除的字段补空串，保证调用方按名取值不会 KeyError
        for f in field_names:
            row.setdefault(f, "")
        rows.append(row)
    return rows


def raw_hexdump(ts: str, pcap: str, display_filter: str = "", frame_index: int = 0):
    """用 `tshark -x` 取原始字节（`frame.raw` 在 4.6.9 不可用）。

    返回第 frame_index 个匹配包的 bytes；失败返回 b""。
    """
    if not pcap or not os.path.exists(pcap):
        return b""
    args = [ts, "-r", pcap, "-x"]
    if display_filter:
        args += ["-Y", display_filter]
    ok, out = _run(args, timeout=120)
    if not ok or not out:
        return b""
    blocks = [b for b in out.split("\n\n") if b.strip()]
    if not blocks or frame_index >= len(blocks):
        return b""
    raw = bytearray()
    for line in blocks[frame_index].splitlines():
        m = re.match(r"^[0-9a-fA-F]{4}\s+((?:[0-9a-fA-F]{2}\s+)+)", line)
        if m:
            raw.extend(bytes.fromhex(m.group(1).replace(" ", "")))
    return bytes(raw)
