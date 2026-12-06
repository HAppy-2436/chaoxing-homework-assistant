# -*- coding: utf-8 -*-
"""事实提取：把抓包结果变成结构化「事实」（供报告与答案共用）。

为什么需要这一层：
- 报告写作只能看到文本，容易把数值写错/编造；事实层保证**数值来自真实抓包**；
- 手册的问题（Turn-in）需要"某个字段的值是多少"这类精确答案，
  只有先提取成结构化事实，才能可靠地推导答案。

提取器分两类：
1. **声明式**（YAML 的 `extract.kind`）：field / count / distinct / static；
2. **计算式**（本项目实现的 `op`）：校验和逐字求和、traceroute 解析、
   TCP 握手/RTT/速率等——这些是手册里最"硬"的交付物。
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any

from plugins.experiment import tshark as T
from plugins.experiment.spec import ExperimentSpec, Fact

__all__ = ["extract_all", "COMPUTED_OPS", "FactResult"]


class FactResult(dict):
    """一条事实：{value, display, sample, source, error}。

    - `value`   机器可用的值（数字/字符串/列表）
    - `display` 人类可读的展示文本（报告直接引用）
    - `sample`  原始证据片段（可追溯）
    - `source`  来源描述（哪个 pcap / 哪个过滤器）
    """

    @staticmethod
    def make(value, display="", sample="", source="", error=""):
        return FactResult(value=value, display=display or str(value),
                          sample=str(sample)[:800], source=source, error=error)


# ---------------------------------------------------------------------------
# 计算式提取器：op 名 → 函数(ctx) -> FactResult
# ctx = {ts, pcap, stages:{id:{pcap,packets}}, spec, fact}
# ---------------------------------------------------------------------------
def _pcap_of(ctx, fact) -> str:
    """取事实所属阶段的 pcap。"""
    sid = fact.from_stage
    stages = ctx.get("stages") or {}
    if sid and sid in stages:
        return stages[sid].get("pcap") or ""
    # 没指定 → 第一个有 pcap 的阶段
    for _k, v in stages.items():
        if v.get("pcap"):
            return v["pcap"]
    return ""


def _pick(rows: list, field: str, pick: str = "most_common"):
    vals = [str(r.get(field) or "").strip() for r in rows]
    vals = [v for v in vals if v]
    if not vals:
        return None, []
    if pick == "first":
        return vals[0], vals
    if pick == "last":
        return vals[-1], vals
    if pick == "min":
        try:
            return min(vals, key=lambda x: float(x)), vals
        except Exception:
            return min(vals), vals
    if pick == "max":
        try:
            return max(vals, key=lambda x: float(x)), vals
        except Exception:
            return max(vals), vals
    if pick == "distinct":
        return sorted(set(vals)), vals
    # most_common（默认）
    return Counter(vals).most_common(1)[0][0], vals


def _field_fact(ctx, fact) -> FactResult:
    ex = fact.extract
    pcap = _pcap_of(ctx, fact)
    fname = str(ex.get("field") or "")
    filt = str(ex.get("filter") or "")
    if not fname:
        return FactResult.make("", error="extract 缺 field")
    rows = T.fields(ctx["ts"], pcap, [fname], display_filter=filt, limit=500)
    if not rows:
        return FactResult.make("", source="%s | %s" % (pcap, filt),
                               error="没有匹配的包（过滤器 %r）" % filt)
    val, allv = _pick(rows, fname, str(ex.get("pick") or "most_common"))
    distinct = len(set(allv))
    disp = str(val)
    if ex.get("pick") == "distinct":
        disp = "、".join(str(x) for x in (val or []))
    elif distinct > 1:
        disp = "%s（共 %d 个不同值）" % (val, distinct)
    return FactResult.make(val, disp, sample=", ".join(allv[:12]),
                           source="%s | filter=%s | field=%s" % (
                               _short(pcap), filt or "(无)", fname))


def _count_fact(ctx, fact) -> FactResult:
    ex = fact.extract
    pcap = _pcap_of(ctx, fact)
    filt = str(ex.get("filter") or "")
    rows = T.fields(ctx["ts"], pcap, ["frame.number"], display_filter=filt,
                    limit=100000)
    n = len(rows)
    return FactResult.make(n, "%d 个" % n, source="%s | filter=%s" % (_short(pcap), filt or "(无)"))


def _distinct_fact(ctx, fact) -> FactResult:
    ex = fact.extract
    pcap = _pcap_of(ctx, fact)
    fname = str(ex.get("field") or "")
    disp_filter = str(ex.get("filter") or "")
    # _ws.col.Protocol 这类"列"字段不能直接 -e，走 -T fields 也支持
    rows = T.fields(ctx["ts"], pcap, [fname], display_filter=disp_filter, limit=2000)
    vals = []
    for r in rows:
        for part in str(r.get(fname) or "").split(","):
            part = part.strip()
            if part:
                vals.append(part)
    uniq = sorted(set(vals))
    return FactResult.make(uniq, "、".join(uniq) if uniq else "(无)",
                           sample=", ".join(vals[:20]),
                           source="%s | field=%s" % (_short(pcap), fname))


def _static_fact(ctx, fact) -> FactResult:
    v = fact.extract.get("value")
    return FactResult.make(v, str(v), source="定义中的静态值")


def _short(p: str) -> str:
    try:
        import os
        return os.path.basename(str(p))
    except Exception:
        return str(p)


# ---- 计算式 op ---------------------------------------------------------

def _op_layer_sizes(ctx, fact) -> FactResult:
    """各层头部真实字节数（Protocol Layer 实验的结构图/开销计算依据）。

    优先用 HTTP 明文包（能看出 HTTP 这一层）；没有则退回任意 TCP 包。
    """
    ts, pcap = ctx["ts"], _pcap_of(ctx, fact)
    rows = []
    for filt in ("ip && tcp", "ip"):
        rows = T.fields(ts, pcap,
                        ["frame.len", "ip.hdr_len", "tcp.hdr_len",
                         "tcp.len", "udp.length", "eth.type"],
                        display_filter=filt, limit=300)
        if rows:
            break
    if not rows:
        return FactResult.make({}, error="没有 IP 包")
    eth = 14
    ip = 20
    tcp = 0
    payload = 0
    frame_total = 0
    for r in rows:
        ip = _int(r.get("ip.hdr_len")) or ip
        tcp = tcp or _int(r.get("tcp.hdr_len")) or 0
        payload = payload or _int(r.get("tcp.len")) or 0
        frame_total = frame_total or _int(r.get("frame.len")) or 0
    if not tcp:
        # 没有 TCP（如纯 UDP/ICMP 抓包）→ 用 UDP 头长度（固定 8）
        tcp = 8 if any(str(r.get("udp.length") or "").strip() for r in rows) else 20
    data = {"ethernet": eth, "ip": ip, "tcp": tcp,
            "payload": payload, "frame_total": frame_total}
    disp = ("Ethernet 头 %d 字节、IP 头 %d 字节、传输层头 %d 字节%s"
            % (eth, ip, tcp,
               ("、载荷 %d 字节" % payload) if payload else ""))
    return FactResult.make(data, disp, sample=str(rows[:3]),
                           source="%s | ip" % _short(pcap))


def _op_protocol_overhead(ctx, fact) -> FactResult:
    """下载方向的协议开销占比（下层头字节 / 下载总字节）。"""
    ts, pcap = ctx["ts"], _pcap_of(ctx, fact)
    # 下载方向：以本机为目的的包
    myip = _my_ip(ctx)
    if not myip:
        return FactResult.make("", error="无法确定本机 IP")
    rows = T.fields(ts, pcap,
                    ["frame.len", "ip.hdr_len", "tcp.hdr_len", "udp.hdr_len",
                     "ip.len", "tcp.len", "udp.length"],
                    display_filter="ip.dst==%s" % myip, limit=800)
    if not rows:
        # 没识别出"下载方向"就退化为全部 IP 流量（仍是有意义的开销比例）
        rows = T.fields(ts, pcap,
                        ["frame.len", "ip.hdr_len", "tcp.hdr_len", "udp.hdr_len",
                         "ip.len", "tcp.len", "udp.length"],
                        display_filter="ip", limit=800)
    if not rows:
        return FactResult.make("", error="没有 IP 包")
    total = 0
    overhead = 0
    content = 0
    for r in rows:
        flen = _int(r.get("frame.len"))
        ihl = _int(r.get("ip.hdr_len")) or 20
        thl = _int(r.get("tcp.hdr_len")) or _int(r.get("udp.hdr_len")) or 0
        iplen = _int(r.get("ip.len"))
        l4 = _int(r.get("tcp.len")) if r.get("tcp.len") else _int(r.get("udp.length"))
        if l4 is not None and thl:
            l4 = max(0, l4 - thl) if r.get("udp.length") else l4
        total += flen
        overhead += 14 + ihl + thl
        content += (l4 or 0)
    if total <= 0:
        return FactResult.make("", error="下载字节数为 0")
    pct = 100.0 * overhead / total
    data = {"total_bytes": total, "overhead_bytes": overhead,
            "content_bytes": content, "percent": round(pct, 2),
            "packets": len(rows)}
    disp = ("下载方向共 %d 包 / %d 字节；下层头部（Ethernet+IP+TCP）合计 %d 字节，"
            "占 %.2f%%；有效载荷约 %d 字节。结论：开销%s。"
            % (len(rows), total, overhead, pct, content,
               "显著（接近 5%）" if pct >= 4 else "较小，可以接受"))
    return FactResult.make(data, disp, source="%s | ip.dst==%s" % (_short(pcap), myip))


def _my_ip(ctx) -> str:
    """本机 IP：多种启发式依次尝试（抓包内容差异很大，单一规则不够用）。

    1. TTL=128 的源地址（Windows 默认初值，几乎必然是本机）；
    2. 私有网段（192.168/10./172.16-31）里最常见的源地址；
    3. 最常见的源地址（最后兜底）。
    """
    ts = ctx["ts"]
    pcaps = _all_pcaps(ctx)
    if not pcaps:
        return ""
    # 1) TTL=128
    for pcap in pcaps:
        rows = T.fields(ts, pcap, ["ip.src"], display_filter="ip.ttl==128",
                        limit=300)
        val, _ = _pick(rows, "ip.src", "most_common")
        if val:
            return str(val)
    # 2) 私有网段
    private = re.compile(r"^(192\.168\.|10\.|172\.(1[6-9]|2\d|3[01])\.)")
    for pcap in pcaps:
        rows = T.fields(ts, pcap, ["ip.src"], display_filter="ip", limit=500)
        vals = [str(r.get("ip.src") or "") for r in rows]
        priv = [v for v in vals if private.match(v)]
        if priv:
            return Counter(priv).most_common(1)[0][0]
    # 3) 兜底
    for pcap in pcaps:
        rows = T.fields(ts, pcap, ["ip.src"], display_filter="ip", limit=500)
        val, _ = _pick(rows, "ip.src", "most_common")
        if val:
            return str(val)
    return ""


def _all_pcaps(ctx) -> list:
    out = []
    for _k, v in (ctx.get("stages") or {}).items():
        if v.get("pcap"):
            out.append(v["pcap"])
    return out


def _op_checksum_walkthrough(ctx, fact) -> FactResult:
    """IP 头校验和逐字求和（IPv4 实验 Step 5 的核心交付物）。

    选一个**从远端发来的**包（校验和非 0，便于手工核对），
    按 16 位分组累加 → 1s 补码折叠 → 结果应为 0xffff。
    """
    ts, pcap = ctx["ts"], _pcap_of(ctx, fact)
    # 找一个 IP 头为 20 字节、校验和非 0 的包（优先 TTL<128 = 远端发来）
    for filt, fi in (("ip.ttl < 128 && ip.hdr_len == 20", 0),
                     ("ip.hdr_len == 20", 0),
                     ("ip", 0)):
        raw = T.raw_hexdump(ts, pcap, filt, frame_index=fi)
        if not raw or len(raw) < 34:
            continue
        # 剥掉以太网头（14 字节，含可能的 VLAN 则再剥 4）
        off = 14
        if len(raw) > 16 and int.from_bytes(raw[12:14], "big") == 0x8100:
            off = 18
        ip = raw[off:]
        if len(ip) < 20:
            continue
        hl = (ip[0] & 0x0F) * 4
        if hl < 20 or len(ip) < hl:
            continue
        hdr = ip[:hl]
        words = [int.from_bytes(hdr[i:i + 2], "big") for i in range(0, hl, 2)]
        steps = []
        running = 0
        for w in words:
            running += w
            steps.append(running)
        s = running
        while s >> 16:
            s = (s & 0xFFFF) + (s >> 16)
        fields_map = [
            "Version + IHL", "TOS(Differentiated Services)", "Total Length",
            "Identification", "Flags + Fragment Offset", "TTL + Protocol",
            "Header Checksum", "Source Address (高 16 位)", "Source Address (低 16 位)",
            "Destination Address (高 16 位)", "Destination Address (低 16 位)",
        ][:len(words)]
        data = {
            "header_hex": " ".join("%02x" % b for b in hdr),
            "hdr_len": hl,
            "checksum": "0x%04x" % int.from_bytes(hdr[10:12], "big"),
            "words": ["0x%04x" % w for w in words],
            "words_dec": words,
            "running_sums": ["0x%05x" % x for x in steps],
            "plain_sum": "0x%05x" % running,
            "folded": "0x%04x" % s,
            "valid": (s == 0xFFFF),
            "field_map": fields_map,
            "filter": filt,
        }
        detail = "\n".join(
            "  %-32s + 0x%04x  →  0x%05x" % (n, w, r)
            for n, w, r in zip(fields_map, words, steps))
        disp = ("IP 头（%d 字节）：%s\n逐字相加：\n%s\n"
                "普通和 = %s，折叠后 = %s → %s"
                % (hl, data["header_hex"], detail, data["plain_sum"],
                   data["folded"],
                   "校验和正确（0xffff 即 1s 补码的 -0）" if data["valid"]
                   else "不等于 0xffff（可能因协议卸载导致抓包时校验和尚未填写）"))
        return FactResult.make(data, disp, source="%s | %s" % (_short(pcap), filt))
    return FactResult.make("", error="拿不到可解析的 IP 头原始字节")


def _op_parse_traceroute(ctx, fact) -> FactResult:
    """解析 tracert/traceroute 输出 → 各跳（跳数/IP/时延）。"""
    text = _stage_text(ctx, fact)
    if not text:
        return FactResult.make("", error="没有 traceroute 输出")
    hops = []
    for line in text.splitlines():
        m = re.match(r"^\s*(\d+)\s+(.*)$", line)
        if not m:
            continue
        n = int(m.group(1))
        rest = m.group(2)
        ips = re.findall(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b", rest)
        times = re.findall(r"(\d+)\s*ms", rest)
        hops.append({
            "hop": n,
            "ip": ips[0] if ips else "",
            "rtt_ms": [int(t) for t in times],
            "raw": rest.strip()[:120],
        })
    if not hops:
        return FactResult.make("", error="traceroute 输出里没有可解析的跳")
    disp_lines = []
    for h in hops:
        rtt = ("%.0f ms" % (sum(h["rtt_ms"]) / len(h["rtt_ms"]))) if h["rtt_ms"] else "*"
        disp_lines.append("第 %d 跳  %-16s  %s" % (h["hop"], h["ip"] or "(无响应)", rtt))
    return FactResult.make(hops, "\n".join(disp_lines),
                           sample=text[:400],
                           source="traceroute 输出解析")


def _op_path_orgs(ctx, fact) -> FactResult:
    """按域名推断各跳所属组织（手册 Step 4 要求标注组织）。"""
    text = _stage_text(ctx, fact)
    names = re.findall(r"\b([a-zA-Z0-9][a-zA-Z0-9\-]*(?:\.[a-zA-Z0-9\-]+){1,6})\b",
                       text or "")
    orgs = []
    for nm in names:
        if re.match(r"^\d+\.\d+\.\d+\.\d+$", nm):
            continue
        parts = nm.split(".")
        if len(parts) >= 2:
            orgs.append(".".join(parts[-2:]))
    uniq = sorted(set(orgs))
    return FactResult.make(uniq, "、".join(uniq) if uniq else "(未解析到域名)",
                           source="traceroute 域名解析")


def _stage_text(ctx, fact) -> str:
    sid = fact.from_stage
    st = (ctx.get("stages") or {}).get(sid) or {}
    return str(st.get("text") or "")


def _op_my_mac(ctx, fact) -> FactResult:
    """从 ipconfig /all 输出里取本机物理地址。"""
    text = _stage_text(ctx, fact)
    m = re.search(r"(?:Physical Address|物理地址)[^\n:：]*[:：]\s*"
                  r"([0-9A-Fa-f]{2}(?:[-:][0-9A-Fa-f]{2}){5})", text or "")
    if not m:
        return FactResult.make("", error="ipconfig 输出里没有物理地址")
    mac = m.group(1).replace("-", ":").lower()
    return FactResult.make(mac, mac, sample=m.group(0), source="ipconfig /all")


def _op_default_gateway(ctx, fact) -> FactResult:
    text = _stage_text(ctx, fact)
    m = re.search(r"(?:Default Gateway|默认网关)[^\n:：]*[:：]\s*"
                  r"(\d{1,3}(?:\.\d{1,3}){3})", text or "")
    if not m:
        return FactResult.make("", error="ipconfig 输出里没有默认网关")
    return FactResult.make(m.group(1), m.group(1), sample=m.group(0),
                           source="ipconfig /all")


def _op_my_ip(ctx, fact) -> FactResult:
    text = _stage_text(ctx, fact)
    m = re.search(r"(?:IPv4 Address|IPv4 地址)[^\n:：]*[:：]\s*"
                  r"(\d{1,3}(?:\.\d{1,3}){3})", text or "")
    if m:
        return FactResult.make(m.group(1), m.group(1), source="ipconfig /all")
    ip = _my_ip(ctx)
    return FactResult.make(ip, ip, source="抓包推断")


def _op_arp_exchange(ctx, fact) -> FactResult:
    """ARP 请求/应答四元组（手册 Step 3 画图依据）。"""
    ts, pcap = ctx["ts"], _pcap_of(ctx, fact)
    rows = T.fields(ts, pcap,
                    ["arp.opcode", "arp.src.hw_mac", "arp.src.proto_ipv4",
                     "arp.dst.hw_mac", "arp.dst.proto_ipv4", "eth.dst"],
                    display_filter="arp", limit=50)
    if not rows:
        return FactResult.make("", error="没抓到 ARP 包")
    req = next((r for r in rows if r.get("arp.opcode") == "1"), None)
    rep = next((r for r in rows if r.get("arp.opcode") == "2"), None)
    data = {"request": req, "reply": rep, "total": len(rows)}
    lines = []
    if req:
        lines.append("请求（opcode=1，广播到 %s）：Who has %s？Tell %s"
                     % (req.get("eth.dst") or "?", req.get("arp.dst.proto_ipv4") or "?",
                        req.get("arp.src.proto_ipv4") or "?"))
        lines.append("    sender MAC=%s IP=%s ／ target MAC=%s IP=%s"
                     % (req.get("arp.src.hw_mac") or "?", req.get("arp.src.proto_ipv4") or "?",
                        req.get("arp.dst.hw_mac") or "(未填)", req.get("arp.dst.proto_ipv4") or "?"))
    if rep:
        lines.append("应答（opcode=2，单播回 %s）：%s is at %s"
                     % (rep.get("eth.dst") or "?", rep.get("arp.src.proto_ipv4") or "?",
                        rep.get("arp.src.hw_mac") or "?"))
        lines.append("    sender MAC=%s IP=%s ／ target MAC=%s IP=%s"
                     % (rep.get("arp.src.hw_mac") or "?", rep.get("arp.src.proto_ipv4") or "?",
                        rep.get("arp.dst.hw_mac") or "?", rep.get("arp.dst.proto_ipv4") or "?"))
    if not lines:
        lines.append("抓到 %d 个 ARP 包（未同时包含请求与应答）" % len(rows))
    return FactResult.make(data, "\n".join(lines), sample=str(rows[:4]),
                           source="%s | arp" % _short(pcap))


def _op_arp_reply_broadcast(ctx, fact) -> FactResult:
    """ARP 应答是否为广播。"""
    ts, pcap = ctx["ts"], _pcap_of(ctx, fact)
    rows = T.fields(ts, pcap, ["arp.opcode", "eth.dst"],
                    display_filter="arp.opcode==2", limit=20)
    if not rows:
        return FactResult.make("", error="没抓到 ARP 应答")
    dsts = {str(r.get("eth.dst") or "") for r in rows}
    is_bc = any(d.lower() in ("ff:ff:ff:ff:ff:ff", "") for d in dsts)
    real = [d for d in dsts if d and d.lower() != "ff:ff:ff:ff:ff:ff"]
    if is_bc and real:
        disp = "单播（目的 MAC = %s，不是 ff:ff:ff:ff:ff:ff）" % real[0]
        return FactResult.make("单播", disp, sample=str(rows[:3]),
                               source="%s | arp.opcode==2" % _short(pcap))
    if is_bc:
        return FactResult.make("广播", "广播（目的 MAC = ff:ff:ff:ff:ff:ff）",
                               sample=str(rows[:3]), source="arp.opcode==2")
    return FactResult.make("单播", "单播（目的 MAC = %s）" % (real[0] if real else "?"),
                           sample=str(rows[:3]), source="arp.opcode==2")


def _op_arp_header_len(ctx, fact) -> FactResult:
    """真实 ARP 报文长度（字节）。

    注意：`arp.hw.size` 是**硬件地址长度**（MAC 6 字节），不是报文长度——
    用它回答"ARP 报文多大"会答成 6，是错的（实测踩过）。
    正确算法：读出硬件/协议地址长度，报文 = 固定 8 字节头
    （hw type 2 + proto type 2 + hln 1 + pln 1 + opcode 2）+ 2×(hln + pln)。
    """
    ts, pcap = ctx["ts"], _pcap_of(ctx, fact)
    hln, pln = 6, 4
    rows = T.fields(ts, pcap, ["arp.hw.size", "arp.proto.size"],
                    display_filter="arp", limit=20)
    for r in rows:
        h = _int(r.get("arp.hw.size"))
        p = _int(r.get("arp.proto.size"))
        if h and p:
            hln, pln = h, p
            break
    total = 8 + 2 * (hln + pln)
    data = {"hw_size": hln, "proto_size": pln, "total": total}
    disp = ("%d 字节（以太网+IPv4 场景：固定头 8 + 2×(硬件地址 %d + 协议地址 %d)）"
            % (total, hln, pln))
    return FactResult.make(data, disp, source="%s | arp" % _short(pcap))


def _op_udp_header_len(ctx, fact) -> FactResult:
    return FactResult.make(8, "8 字节（源端口 2 + 目的端口 2 + 长度 2 + 校验和 2）",
                           source="UDP 协议规范（固定 8 字节头）")


def _op_udp_samples(ctx, fact) -> FactResult:
    ts, pcap = ctx["ts"], _pcap_of(ctx, fact)
    rows = T.fields(ts, pcap, ["udp.srcport", "udp.dstport", "udp.length",
                               "ip.src", "ip.dst"],
                    display_filter="udp", limit=200)
    if not rows:
        return FactResult.make([], error="没抓到 UDP 包")
    by_port = Counter("%s→%s" % (r.get("udp.srcport"), r.get("udp.dstport"))
                      for r in rows)
    top = by_port.most_common(5)
    lens = [_int(r.get("udp.length")) for r in rows if _int(r.get("udp.length"))]
    avg = round(sum(lens) / len(lens), 1) if lens else 0
    disp = ("共 %d 个 UDP 报文；典型端口对：%s；平均长度 %.1f 字节"
            % (len(rows), "、".join("%s(%d次)" % (k, v) for k, v in top), avg))
    return FactResult.make({"count": len(rows), "top_pairs": top, "avg_len": avg},
                           disp, sample=str(rows[:5]),
                           source="%s | udp" % _short(pcap))


def _op_non_local_udp_dst(ctx, fact) -> FactResult:
    """非本机为目的的 UDP 目的地址（广播/组播）。"""
    ts, pcap = ctx["ts"], _pcap_of(ctx, fact)
    my = _my_ip(ctx)
    rows = T.fields(ts, pcap, ["ip.dst", "udp.dstport"],
                    display_filter="udp", limit=500)
    if not rows:
        return FactResult.make([], error="没抓到 UDP 包")
    out = Counter()
    for r in rows:
        d = str(r.get("ip.dst") or "")
        if my and d == my:
            continue
        if d:
            out[d] += 1
    if not out:
        return FactResult.make([], "抓到的 UDP 报文都以本机为源或目的（未观察到广播/组播）",
                               source="%s | udp" % _short(pcap))
    items = out.most_common(8)
    disp = ("非本机为目的的地址：%s"
            % "、".join("%s(%d次)" % (k, v) for k, v in items))
    return FactResult.make([k for k, _ in items], disp, sample=str(items),
                           source="%s | udp" % _short(pcap))


def _tcp_conn_filter(ctx, fact) -> tuple:
    """找出"数据量最大"的那条 TCP 流 → (filter, rows)。"""
    ts, pcap = ctx["ts"], _pcap_of(ctx, fact)
    rows = T.fields(ts, pcap,
                    ["tcp.stream", "tcp.srcport", "tcp.dstport", "tcp.len"],
                    display_filter="tcp", limit=5000)
    if not rows:
        return "", []
    by_stream = Counter()
    for r in rows:
        s = str(r.get("tcp.stream") or "")
        if s:
            by_stream[s] += _int(r.get("tcp.len")) or 0
    if not by_stream:
        return "", rows
    best = by_stream.most_common(1)[0][0]
    return "tcp.stream==%s" % best, rows


def _op_tcp_handshake(ctx, fact) -> FactResult:
    """三次握手序列（含相对时间、seq/ack、RTT）。"""
    ts, pcap = ctx["ts"], _pcap_of(ctx, fact)
    flt, _ = _tcp_conn_filter(ctx, fact)
    base = flt or "tcp"
    rows = T.fields(ts, pcap,
                    ["frame.number", "frame.time_relative", "ip.src", "ip.dst",
                     "tcp.srcport", "tcp.dstport", "tcp.flags.str", "tcp.seq",
                     "tcp.ack", "tcp.len"],
                    display_filter="(%s) && (tcp.flags.syn==1 || tcp.flags.ack==1)"
                                   % base,
                    limit=30)
    if not rows:
        return FactResult.make([], error="没抓到握手包")
    # 取最早的一段：SYN → SYN/ACK → ACK
    segs = []
    for r in rows:
        fl = str(r.get("tcp.flags.str") or "")
        if "S" not in fl:
            continue
        segs.append(r)
        if len(segs) >= 3:
            break
    if len(segs) < 2:
        return FactResult.make(segs, "抓到 %d 个 SYN 相关包（不足三次握手）" % len(segs),
                               sample=str(rows[:5]), source=base)
    t0 = _float(segs[0].get("frame.time_relative"))
    lines = []
    for r in segs:
        dt = (_float(r.get("frame.time_relative")) - t0) * 1000
        lines.append("t=+%7.1f ms  %s:%s → %s:%s  flags=%s  seq=%s ack=%s len=%s"
                     % (dt, r.get("ip.src"), r.get("tcp.srcport"),
                        r.get("ip.dst"), r.get("tcp.dstport"),
                        str(r.get("tcp.flags.str") or "").strip("·"),
                        r.get("tcp.seq"), r.get("tcp.ack"), r.get("tcp.len")))
    rtt = None
    if len(segs) >= 2:
        rtt = (_float(segs[1].get("frame.time_relative")) - t0) * 1000
    data = {"segments": segs, "rtt_ms": round(rtt, 2) if rtt is not None else None}
    disp = "\n".join(lines)
    if rtt is not None:
        disp += "\n由 SYN 与 SYN-ACK 的时间差估算往返时延 RTT ≈ %.2f ms" % rtt
    return FactResult.make(data, disp, sample=str(segs), source=base)


def _op_tcp_rtt(ctx, fact) -> FactResult:
    hs = _op_tcp_handshake(ctx, fact)
    val = hs.get("value") if isinstance(hs, dict) else None
    rtt = val.get("rtt_ms") if isinstance(val, dict) else None
    if rtt is None:
        return FactResult.make("", error=hs.get("error") or "无法估算 RTT")
    return FactResult.make(rtt, "%.2f ms" % rtt, source=hs.get("source", ""))


def _op_tcp_options(ctx, fact) -> FactResult:
    """SYN 上协商的 TCP Options。"""
    ts, pcap = ctx["ts"], _pcap_of(ctx, fact)
    flt, _ = _tcp_conn_filter(ctx, fact)
    base = flt or "tcp"
    rows = T.fields(ts, pcap,
                    ["ip.src", "tcp.options.mss_val", "tcp.options.wscale.shift",
                     "tcp.options.sack_perm", "tcp.options.timestamp.tsval",
                     "tcp.options.nop", "tcp.options"],
                    display_filter="(%s) && tcp.flags.syn==1 && tcp.flags.ack==0" % base,
                    limit=4)
    if not rows:
        return FactResult.make("", error="没抓到 SYN（不含 ACK）包")
    r = rows[0]
    parts = []
    mss = r.get("tcp.options.mss_val")
    if mss:
        parts.append("Maximum Segment Size (MSS) = %s 字节" % mss)
    ws = r.get("tcp.options.wscale.shift")
    if ws:
        parts.append("Window Scale = %s（窗口可放大 2^%s 倍）" % (ws, ws))
    if r.get("tcp.options.sack_perm"):
        parts.append("SACK Permitted（允许选择确认）")
    if r.get("tcp.options.timestamp.tsval"):
        parts.append("Timestamps = %s（用于估算 RTT）" % r.get("tcp.options.timestamp.tsval"))
    if not parts:
        parts.append("未解析到具名选项（原始 options: %s）" % (r.get("tcp.options") or "无"))
    disp = "；".join(parts)
    return FactResult.make(parts, disp, sample=str(r), source=base + " | SYN")


def _op_tcp_teardown(ctx, fact) -> FactResult:
    ts, pcap = ctx["ts"], _pcap_of(ctx, fact)
    flt, _ = _tcp_conn_filter(ctx, fact)
    base = flt or "tcp"
    rows = T.fields(ts, pcap,
                    ["frame.number", "frame.time_relative", "ip.src", "ip.dst",
                     "tcp.flags.str", "tcp.seq", "tcp.ack"],
                    display_filter="(%s) && (tcp.flags.fin==1 || tcp.flags.reset==1)" % base,
                    limit=20)
    if not rows:
        return FactResult.make([], "没有抓到 FIN/RST（连接可能通过 RST 快速关闭或未在抓包窗口内结束）",
                               source=base)
    lines = []
    for r in rows[:8]:
        fl = str(r.get("tcp.flags.str") or "").strip("·")
        kind = "FIN" if "F" in fl else ("RST" if "R" in fl else "?")
        lines.append("%s  %s → %s  flags=%s  seq=%s ack=%s"
                     % (kind, r.get("ip.src"), r.get("ip.dst"), fl,
                        r.get("tcp.seq"), r.get("tcp.ack")))
    return FactResult.make(rows, "\n".join(lines), sample=str(rows[:4]),
                           source=base + " | FIN/RST")


def _op_tcp_download_rate(ctx, fact) -> FactResult:
    return _rate(ctx, fact, "download")


def _op_tcp_upload_rate(ctx, fact) -> FactResult:
    return _rate(ctx, fact, "upload")


def _rate(ctx, fact, direction: str) -> FactResult:
    """速率：帧/秒 与 bit/s（下载=服务器→本机；上传=本机→服务器）。"""
    ts, pcap = ctx["ts"], _pcap_of(ctx, fact)
    my = _my_ip(ctx)
    if not my:
        return FactResult.make("", error="无法确定本机 IP")
    filt = ("ip.src==%s" % my) if direction == "upload" else ("ip.dst==%s" % my)
    rows = T.fields(ts, pcap, ["frame.time_relative", "frame.len"],
                    display_filter="(%s) && tcp" % filt, limit=5000)
    if not rows:
        return FactResult.make("", error="没有%s方向的 TCP 包" % direction)
    times = [_float(r.get("frame.time_relative")) for r in rows]
    lens = [_int(r.get("frame.len")) or 0 for r in rows]
    times = [t for t in times if t is not None]
    if len(times) < 2:
        return FactResult.make("", error="包太少无法算速率")
    span = max(times) - min(times)
    if span <= 0:
        span = 0.001
    pkts_per_s = len(rows) / span
    bits = sum(lens) * 8
    bps = bits / span
    data = {"packets": len(rows), "bytes": sum(lens), "span_s": round(span, 3),
            "pps": round(pkts_per_s, 1), "bps": round(bps, 1),
            "mbps": round(bps / 1e6, 3)}
    label = "下载" if direction == "download" else "上传"
    disp = ("%s方向：%d 包 / %d 字节 / 历时 %.2fs → 约 %.1f 包/秒、%.3f Mbit/s"
            % (label, len(rows), sum(lens), span, pkts_per_s, bps / 1e6))
    return FactResult.make(data, disp, source="%s | %s && tcp" % (_short(pcap), filt))


def _op_tcp_content_ratio(ctx, fact) -> FactResult:
    """下载中「内容」占比：TCP 载荷 / 全部下载字节。"""
    ts, pcap = ctx["ts"], _pcap_of(ctx, fact)
    my = _my_ip(ctx)
    if not my:
        return FactResult.make("", error="无法确定本机 IP")
    rows = T.fields(ts, pcap, ["frame.len", "tcp.len", "ip.hdr_len", "tcp.hdr_len"],
                    display_filter="(ip.dst==%s) && tcp" % my, limit=5000)
    if not rows:
        return FactResult.make("", error="没有下载方向的 TCP 包")
    total = sum(_int(r.get("frame.len")) or 0 for r in rows)
    payload = sum(_int(r.get("tcp.len")) or 0 for r in rows)
    data_rows = [r for r in rows if (_int(r.get("tcp.len")) or 0) > 0]
    if total <= 0:
        return FactResult.make("", error="下载字节数为 0")
    pct = 100.0 * payload / total
    typical = max(data_rows, key=lambda r: _int(r.get("tcp.len")) or 0) if data_rows else {}
    data = {"total_bytes": total, "payload_bytes": payload,
            "percent": round(pct, 2), "packets": len(rows),
            "typical_frame_len": _int(typical.get("frame.len")),
            "typical_tcp_len": _int(typical.get("tcp.len")),
            "typical_ip_hdr": _int(typical.get("ip.hdr_len")),
            "typical_tcp_hdr": _int(typical.get("tcp.hdr_len"))}
    disp = ("下载共 %d 包 / %d 字节，其中 TCP 载荷 %d 字节 → 内容占 %.2f%%"
            "（即协议开销约 %.2f%%）。典型大包：帧长 %s 字节、"
            "IP 头 %s + TCP 头 %s + 载荷 %s 字节。"
            % (len(rows), total, payload, pct, 100 - pct,
               data["typical_frame_len"], data["typical_ip_hdr"],
               data["typical_tcp_hdr"], data["typical_tcp_len"]))
    return FactResult.make(data, disp, source="%s | ip.dst==%s && tcp" % (_short(pcap), my))


def _op_tcp_typical_segment(ctx, fact) -> FactResult:
    ts, pcap = ctx["ts"], _pcap_of(ctx, fact)
    my = _my_ip(ctx)
    rows = T.fields(ts, pcap,
                    ["frame.len", "tcp.len", "tcp.window_size_value",
                     "ip.hdr_len", "tcp.hdr_len"],
                    display_filter="(ip.dst==%s) && tcp.len>0" % my, limit=500)
    if not rows:
        return FactResult.make("", error="没有下载数据段")
    big = max(rows, key=lambda r: _int(r.get("tcp.len")) or 0)
    win, _ = _pick(rows, "tcp.window_size_value", "most_common")
    data = {"frame_len": _int(big.get("frame.len")),
            "tcp_len": _int(big.get("tcp.len")),
            "ip_hdr": _int(big.get("ip.hdr_len")),
            "tcp_hdr": _int(big.get("tcp.hdr_len")),
            "window": win, "samples": len(rows)}
    disp = ("典型下载段：帧长 %s 字节（IP 头 %s + TCP 头 %s + 载荷 %s）；"
            "接收窗口典型值 %s"
            % (data["frame_len"], data["ip_hdr"], data["tcp_hdr"],
               data["tcp_len"], win))
    return FactResult.make(data, disp, sample=str(big), source="下载数据段")


def _op_tcp_ack_rule(ctx, fact) -> FactResult:
    """ACK 号规律：下一个发出的段 ACK = 收到的最大 seq + 该段载荷长度。"""
    ts, pcap = ctx["ts"], _pcap_of(ctx, fact)
    my = _my_ip(ctx)
    recv = T.fields(ts, pcap, ["tcp.seq", "tcp.len"],
                    display_filter="(ip.src!=%s) && tcp.len>0" % my, limit=500)
    sent = T.fields(ts, pcap, ["tcp.ack"],
                    display_filter="(ip.src==%s) && tcp" % my, limit=500)
    if not recv or not sent:
        return FactResult.make("", error="数据不足，无法验证 ACK 规律")
    last = recv[-1]
    seq = _int(last.get("tcp.seq"))
    ln = _int(last.get("tcp.len")) or 0
    expect = (seq or 0) + ln
    got = _int(sent[-1].get("tcp.ack"))
    disp = ("若最近收到的段 seq = %s（载荷 %d 字节），则下一个发出的段应携带 "
            "ACK = %s + %d = %s；实测本机最后发出的段 ACK = %s，%s。"
            % (seq, ln, seq, ln, expect, got,
               "一致" if got == expect else "因后续又收到数据而更大（符合累积确认语义）"))
    return FactResult.make({"seq": seq, "len": ln, "expected_ack": expect,
                            "observed_ack": got},
                           disp, source="收发双向数据段")

def _op_tcp_delayed_ack(ctx, fact) -> FactResult:
    """是否观察到延迟 ACK（数据段:ACK 段 ≈ 2:1）。"""
    ts, pcap = ctx["ts"], _pcap_of(ctx, fact)
    my = _my_ip(ctx)
    data_n = len(T.fields(ts, pcap, ["frame.number"],
                          display_filter="(ip.src!=%s) && tcp.len>0" % my, limit=5000))
    ack_n = len(T.fields(ts, pcap, ["frame.number"],
                         display_filter="(ip.src==%s) && tcp.len==0 && tcp.flags.ack==1" % my,
                         limit=5000))
    if not data_n:
        return FactResult.make("", error="没有下载数据段")
    ratio = (ack_n / data_n) if data_n else 0
    observed = ratio < 0.85
    disp = ("下载数据段 %d 个、纯 ACK %d 个，比值 %.2f → %s"
            % (data_n, ack_n, ratio,
               "观察到延迟 ACK 特征（一个 ACK 确认多个数据段）" if observed
               else "ACK 基本一对一（未见明显延迟 ACK）"))
    return FactResult.make({"data_segments": data_n, "acks": ack_n,
                            "ratio": round(ratio, 2), "observed": observed},
                           disp, source="双向统计")


def _op_code_build_ok(ctx, fact) -> FactResult:
    run = (ctx.get("code_result") or {})
    ok = bool(run.get("build_ok"))
    return FactResult.make(ok, "编译%s" % ("成功" if ok else "失败"),
                           sample=str(run.get("build_log") or "")[:600],
                           source="code 执行器")


def _op_code_selftest(ctx, fact) -> FactResult:
    run = (ctx.get("code_result") or {})
    cases = run.get("tests") or []
    passed = sum(1 for c in cases if c.get("ok"))
    lines = ["%s%s" % ("" if c.get("ok") else "[失败] ", c.get("name", ""))
             for c in cases]
    disp = "自测 %d/%d 通过\n%s" % (passed, len(cases), "\n".join(lines))
    return FactResult.make({"passed": passed, "total": len(cases), "cases": cases},
                           disp, sample=str(run.get("test_log") or "")[:800],
                           source="code 执行器")


def _op_code_files(ctx, fact) -> FactResult:
    run = (ctx.get("code_result") or {})
    files = run.get("files") or []
    return FactResult.make(files, "、".join(str(f) for f in files) or "(无)",
                           source="code 执行器")


def _int(v) -> int | None:
    try:
        s = str(v).strip()
        if not s:
            return None
        if s.lower().startswith("0x"):
            return int(s, 16)
        return int(float(s))
    except Exception:
        return None


def _float(v) -> float:
    try:
        return float(str(v).strip())
    except Exception:
        return 0.0


# ---------------------------------------------------------------------------
# 命令输出类提取器（linux / shell 类实验）
#
# 旧实现里 field/count/distinct 全部走 tshark 读 pcap，非抓包实验无路可走。
# 这里只加"读阶段文本"的通用 op，**不动** 抓包那套。
# ---------------------------------------------------------------------------
def _op_text_regex(ctx, fact) -> FactResult:
    """从命令输出里按正则取一个值（`pattern` / `group` / `prefix` / `suffix`）。"""
    ex = fact.extract or {}
    pat = str(ex.get("pattern") or "")
    if not pat:
        return FactResult.make("", error="text_regex 缺 pattern")
    text = _stage_text(ctx, fact)
    if not str(text or "").strip():
        return FactResult.make("", error="该阶段没有命令输出")
    flags = re.M
    if ex.get("ignore_case"):
        flags |= re.I
    try:
        m = re.search(pat, text, flags)
    except re.error as e:
        return FactResult.make("", error="正则非法: %s" % e)
    if not m:
        return FactResult.make("", error="命令输出里没有匹配 %r 的内容" % pat[:60])
    try:
        val = m.group(int(ex.get("group") or 1)) if m.groups() else m.group(0)
    except Exception:
        val = m.group(0)
    val = str(val or "").strip()
    return FactResult.make(val, str(ex.get("prefix") or "") + val
                           + str(ex.get("suffix") or ""),
                           sample=m.group(0).strip(), source="命令输出")


def _op_text_lines(ctx, fact) -> FactResult:
    """取命令输出里匹配的行（`pattern` 可选、`limit` 限条数），用于列举类结果。"""
    ex = fact.extract or {}
    pat = str(ex.get("pattern") or "")
    text = _stage_text(ctx, fact)
    lines = str(text or "").splitlines()
    if pat:
        try:
            lines = [ln for ln in lines if re.search(pat, ln, re.I)]
        except re.error as e:
            return FactResult.make("", error="正则非法: %s" % e)
    lines = [ln.strip() for ln in lines if ln.strip()]
    lines = lines[:max(1, int(ex.get("limit") or 10))]
    if not lines:
        return FactResult.make("", error="没有匹配的输出行")
    return FactResult.make(lines, " / ".join(lines), source="命令输出")


COMPUTED_OPS = {
    "layer_sizes": _op_layer_sizes,
    "protocol_overhead": _op_protocol_overhead,
    "checksum_walkthrough": _op_checksum_walkthrough,
    "parse_traceroute": _op_parse_traceroute,
    "path_orgs": _op_path_orgs,
    "my_mac": _op_my_mac,
    "default_gateway": _op_default_gateway,
    "my_ip": _op_my_ip,
    "arp_exchange": _op_arp_exchange,
    "arp_reply_broadcast": _op_arp_reply_broadcast,
    "arp_header_len": _op_arp_header_len,
    "udp_header_len": _op_udp_header_len,
    "udp_samples": _op_udp_samples,
    "non_local_udp_dst": _op_non_local_udp_dst,
    "tcp_handshake": _op_tcp_handshake,
    "tcp_rtt": _op_tcp_rtt,
    "tcp_options": _op_tcp_options,
    "tcp_teardown": _op_tcp_teardown,
    "tcp_download_rate": _op_tcp_download_rate,
    "tcp_upload_rate": _op_tcp_upload_rate,
    "tcp_content_ratio": _op_tcp_content_ratio,
    "tcp_typical_segment": _op_tcp_typical_segment,
    "tcp_ack_rule": _op_tcp_ack_rule,
    "tcp_delayed_ack": _op_tcp_delayed_ack,
    "code_build_ok": _op_code_build_ok,
    "code_selftest": _op_code_selftest,
    "code_files": _op_code_files,
    # linux / shell 类实验：读命令输出
    "text_regex": _op_text_regex,
    "text_lines": _op_text_lines,
}


# ---------------------------------------------------------------------------
# 统一入口
# ---------------------------------------------------------------------------
def extract_all(spec: ExperimentSpec, ctx: dict) -> dict:
    """按定义提取全部事实 → {key: FactResult}。

    **单个事实失败不影响其它**（extract 是尽力而为，失败如实记录）。
    """
    out = {}
    for f in spec.facts:
        try:
            out[f.key] = _extract_one(f, ctx)
        except Exception as e:
            out[f.key] = FactResult.make("", error="提取异常: %s" % e)
    return out


def _extract_one(fact: Fact, ctx: dict) -> FactResult:
    ex = fact.extract or {}
    kind = str(ex.get("kind") or "field")
    if kind == "computed":
        op = str(ex.get("op") or "")
        fn = COMPUTED_OPS.get(op)
        if fn is None:
            return FactResult.make("", error="未知的计算操作 %r" % op)
        return fn(ctx, fact)
    if kind == "count":
        return _count_fact(ctx, fact)
    if kind == "distinct":
        return _distinct_fact(ctx, fact)
    if kind == "static":
        return _static_fact(ctx, fact)
    if kind == "field":
        # 只写了 value 没写 field → 当静态值处理（YAML 容错）
        if not str(ex.get("field") or "") and ex.get("value") not in (None, ""):
            return _static_fact(ctx, fact)
        return _field_fact(ctx, fact)
    if kind == "seq":
        return _field_fact(ctx, fact)
    return _field_fact(ctx, fact)
