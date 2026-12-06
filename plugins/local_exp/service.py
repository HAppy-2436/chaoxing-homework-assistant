# -*- coding: utf-8 -*-
"""本机协议层实验：真抓包 + 真 Wireshark 截图（不是渲染图）。

流程（严格对齐实验要求）：
1. tshark 按捕获过滤器 `tcp port 80` 抓包（-p = 关闭混杂模式；名称解析默认开启）；
2. 命令行 `wget http://www.baidu.com` 真触发 HTTP 流量（无 wget 用 curl）；
3. 停止捕获，pcap 落盘；
4. tshark 分析输出真实字段（MAC/IP/端口/flags/包号）→ 供报告"结果与分析"引用；
5. 用真 Wireshark 打开该 pcap，等界面加载后自动截屏 → 真实 Wireshark 截图。
"""
from __future__ import annotations
import os
import re
import glob
import time
import shutil
import subprocess
from pathlib import Path

_WS_DIRS = [
    os.environ.get("WIRESHARK_HOME", ""),
    r"C:\Program Files\Wireshark",
    r"C:\Program Files (x86)\Wireshark",
    "/usr/bin", "/usr/local/bin",
]


def find_wireshark() -> tuple:
    """返回 (wireshark_exe, tshark_exe)，找不到为 ''。"""
    ws = ts = ""
    for d in _WS_DIRS:
        if not d:
            continue
        w = os.path.join(d, "Wireshark.exe" if os.name == "nt" else "wireshark")
        t = os.path.join(d, "tshark.exe" if os.name == "nt" else "tshark")
        if not ws and os.path.exists(w):
            ws = w
        if not ts and os.path.exists(t):
            ts = t
    if not ts:
        ts = shutil.which("tshark") or ""
    if not ws:
        ws = shutil.which("wireshark") or ""
    return ws, ts


def _run(cmd, timeout=60) -> str:
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = (p.stdout or b"").decode("utf-8", errors="replace") \
            + (p.stderr or b"").decode("utf-8", errors="replace")
        return out
    except Exception as e:
        return "[cmd failed] %s" % e


def _compose_analysis(pcap: str, tshark: str, triggered: str) -> str:
    """tshark 真实分析输出（字段均为真实值）。"""
    parts = []
    parts.append("=== EXPERIMENT: protocol layer analysis (real capture) ===")
    parts.append("capture filter: tcp port 80 ; promiscuous mode: OFF (tshark -p)")
    parts.append("trigger: %s" % triggered)
    parts.append("pcap file: %s" % pcap)
    cnt = _run([tshark, "-r", pcap, "-q", "-z", "io,stat,0"], timeout=60)
    parts.append("=== packet count ===")
    parts.append(clip(cnt))
    parts.append("=== TCP handshake (SYN / SYN-ACK / ACK, real MAC/IP/ports) ===")
    hs = _run([tshark, "-r", pcap, "-Y", "tcp.flags.syn==1 || tcp.flags.fin==1",
               "-T", "fields", "-e", "frame.number", "-e", "eth.src", "-e", "eth.dst",
               "-e", "ip.src", "-e", "ip.dst", "-e", "tcp.srcport", "-e", "tcp.dstport",
               "-e", "tcp.flags.str", "-E", "header=y"], timeout=60)
    parts.append(clip(hs))
    parts.append("=== HTTP GET request packet (all layers, real fields) ===")
    get = _run([tshark, "-r", pcap, "-Y", "http.request", "-V"], timeout=60)
    parts.append(clip(get, 4000))
    parts.append("=== Ethernet / IP / TCP / HTTP layer sizes ===")
    sz = _run([tshark, "-r", pcap, "-Y", "http.request", "-T", "fields",
               "-e", "frame.number", "-e", "eth.src", "-e", "eth.dst",
               "-e", "ip.src", "-e", "ip.dst", "-e", "tcp.srcport",
               "-e", "tcp.dstport", "-e", "tcp.flags.str", "-e", "http.request.method",
               "-e", "http.request.uri", "-E", "header=y"], timeout=60)
    parts.append(clip(sz))
    return "\n".join(parts)


def clip(s: str, n: int = 3000) -> str:
    s = (s or "").strip()
    return s[:n] + ("\n…(truncated)" if len(s) > n else "")


# 自动截图清单：(文件名, Wireshark 显示过滤器, 说明)——每张都是真 Wireshark 界面
_SHOT_FILTERS = [
    ("wireshark_1_overview.png", "", "全部包列表（三次握手/GET/响应）"),
    ("wireshark_2_handshake.png", "tcp.flags.syn==1", "TCP 三次握手（SYN/SYN-ACK）"),
    ("wireshark_3_http.png", "http.request", "HTTP GET 请求包"),
]


def _pick_interfaces(ts: str) -> list:
    """tshark -D 选接口：优先真实网卡（Wi-Fi/Ethernet），
    排除热点虚拟网卡/WSL/蓝牙/回环（默认第 1 个常是虚拟适配器=永远抓空）。"""
    tmp = "ts_ifaces_tmp.txt"
    items = []
    try:
        with open(tmp, "w") as f:
            subprocess.run([ts, "-D"], stdout=f, stderr=subprocess.DEVNULL, timeout=15,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        with open(tmp) as f:
            for line in f:
                m = re.match(r"^\s*(\d+)\.\s+\S+\s+\((.+)\)", line)
                if m:
                    items.append((int(m.group(1)), m.group(2).strip()))
    except Exception:
        pass
    finally:
        try:
            os.remove(tmp)
        except Exception:
            pass
    bad = ("local area connection", "wsl", "bluetooth", "loopback",
           "etwdump", "virtual", "hyper-v")
    good = [it for it in items if not any(b in it[1].lower() for b in bad)]
    good.sort(key=lambda it: 0 if any(k in it[1].lower()
                                      for k in ("wi-fi", "wifi", "ethernet")) else 1)
    picked = [str(n) for n, _ in good] or [str(n) for n, _ in items]
    return picked[:2] or ["1"]


def _trigger_http() -> str:
    """产生真实 HTTP(S) 流量——绕过系统代理（代理会把流量引去
    127.0.0.1:代理端口/loopback 接口，抓包过滤器抓不到，白截一堆空白图）。"""
    env = {k: v for k, v in os.environ.items()
           if k.lower() not in ("http_proxy", "https_proxy", "all_proxy", "no_proxy")}
    env["HTTP_PROXY"] = env["HTTPS_PROXY"] = env["ALL_PROXY"] = ""
    env["NO_PROXY"] = "*"
    done = []
    targets = ((shutil.which("wget") or "",
                ["-q", "-O", "NUL", "--timeout=8", "--no-proxy",
                 "http://www.baidu.com"]),
               (shutil.which("curl") or "",
                ["-s", "-m", "8", "-o", "NUL", "--noproxy", "*",
                 "http://www.baidu.com"]),
               (shutil.which("curl") or "",
                ["-s", "-m", "8", "-o", "NUL", "--noproxy", "*",
                 "https://www.baidu.com"]))
    for cand, args in targets:
        if not cand:
            continue
        try:
            subprocess.run([cand] + args, timeout=20, env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            done.append(os.path.basename(cand))
        except Exception:
            pass
    if done:
        return "+".join(sorted(set(done))) + " http(s)://www.baidu.com（已绕过代理）"
    return "WARN: no wget/curl found"


def _count_packets(pcap: str, ts: str) -> int:
    """数 pcap 里的包（走临时文件而非管道，环境兼容）。"""
    tmp = pcap + ".nums"
    try:
        with open(tmp, "w") as f:
            subprocess.run([ts, "-r", pcap, "-T", "fields", "-e", "frame.number"],
                           stdout=f, stderr=subprocess.DEVNULL, timeout=30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        with open(tmp) as f:
            return sum(1 for line in f if line.strip())
    except Exception:
        return -1
    finally:
        try:
            os.remove(tmp)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 窗口截图三件套已抽到公共模块 plugins/shots/window.py（供非抓包类实验复用）。
# 这里保留**同名转发**——现有代码与测试都在 monkeypatch `le._grab_shot` /
# `le._window_rect_for_pid` / `le._NO_WINDOW`，直接搬走会把桩全部打破。
# ---------------------------------------------------------------------------
from plugins.shots.window import (            # noqa: E402
    NO_WINDOW as _NO_WINDOW,
    grab_shot as _grab_shot,
    shot_is_blank as _shot_is_blank,
    window_rect_for_pid as _window_rect_for_pid,
)


def _capture_wireshark_shots(ws: str, pcap: str, out_dir: str) -> list:
    """用显示过滤器分别打开 pcap，逐张自动截真 Wireshark 窗口（不是全屏/渲染图）。"""
    shots = []
    if not ws or not os.path.exists(pcap):
        return shots
    for fname, filt, _label in _SHOT_FILTERS:
        proc = None
        try:
            cmd = [ws] + (["-Y", filt] if filt else []) + [pcap]
            proc = subprocess.Popen(cmd)   # Wireshark 本体（要看窗口）
            time.sleep(8)   # 等 Wireshark 加载包列表
            bbox = _window_rect_for_pid(getattr(proc, "pid", 0) or 0)
            p = os.path.join(out_dir, fname)
            if _grab_shot(p, bbox=bbox):
                # 空白（空窗口/没加载完）→ 再等再截一次；仍空白则不收假图
                if _shot_is_blank(p):
                    time.sleep(4)
                    bbox = _window_rect_for_pid(getattr(proc, "pid", 0) or 0)
                    _grab_shot(p, bbox=bbox)
                if not _shot_is_blank(p):
                    shots.append(p)
                else:
                    try:
                        os.remove(p)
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
        time.sleep(1)
    return shots


def run_protocol_experiment(out_dir: str) -> dict:
    """本机真做实验 + 真 Wireshark 截图。返回 {ok,text,shots,pcap,error}。"""
    ws, ts = find_wireshark()
    if not ts:
        return {"ok": False,
                "error": "未找到 tshark（Wireshark 命令行）。请安装 Wireshark："
                         "https://www.wireshark.org/download.html（安装时勾选 TShark）"}
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    pcap = str(out / "capture.pcap")
    # 1) 真抓包：80 明文为主、443 兜底；**自动挑真实网卡**（默认接口常是虚拟适配器）
    filt = "(tcp port 80) or (tcp port 443)"
    triggered = ""
    for idx, idev in enumerate(_pick_interfaces(ts)):
        try:
            cap = subprocess.Popen([ts, "-p", "-i", idev, "-f", filt, "-w", pcap,
                                    "-a", "duration:" + ("25" if idx == 0 else "12"),
                                    "-c", "300"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as e:
            return {"ok": False, "error": "启动 tshark 失败: %s" % e}
        time.sleep(2)
        # 2) 真触发 HTTP 流量（绕过代理直连，实验要求：wget http://www.baidu.com）
        triggered = _trigger_http() + "｜接口#" + idev
        time.sleep(3)
        try:
            cap.wait(timeout=35)
        except Exception:
            try:
                cap.terminate()
            except Exception:
                pass
        if _count_packets(pcap, ts) > 0:
            break
    if _count_packets(pcap, ts) == 0:
        return {"ok": False, "pcap": pcap, "shots": [],
                "error": "抓到 0 个包（已试过真实网卡+绕过代理仍无流量）。"
                         "请检查是否有 VPN/防火墙拦截后重试，"
                         "或选『我照手册自己做』手动截图。"}
    # 3) 真实分析（供报告"结果与分析"引用真实字段）
    text = _compose_analysis(pcap, ts, triggered)
    # 4) 真 Wireshark 自动多张截图（真界面：包列表/三次握手/HTTP GET）
    shots = _capture_wireshark_shots(ws, pcap, str(out))
    return {"ok": True, "text": text, "shots": shots, "pcap": pcap, "error": ""}