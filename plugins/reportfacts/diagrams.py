# -*- coding: utf-8 -*-
"""自动绘图：手册 Turn-in 要求的「画一张图」。

手册 21 个交付物里，一半是图：
  - "Hand in your packet drawing"（包结构图）
  - "Hand in your drawing of an Ethernet frame"
  - "Draw a time sequence diagram of the three-way handshake"
  - "sketch a drawing of the network path"
  - "Hand in your sums"（校验和求和表）

这些图**必须用真实字节数画**（不能套模板），否则和抓包结果对不上。
用 PIL 渲染（项目已依赖 Pillow，`plugins/shots` 已有先例）。
"""
from __future__ import annotations

import os
from pathlib import Path

__all__ = ["BUILDERS", "build_diagram", "render_packet_structure",
           "render_eth_frame", "render_checksum_table", "render_path_diagram",
           "render_tcp_timeline", "render_arp_exchange", "render_io_graph",
           "render_tcp_segment"]

# ---- 配色（与 ui/style.py 的语义色对齐，但不依赖 Qt）----
_C = {
    "bg": "#ffffff",
    "ink": "#1a1d21",
    "sub": "#5b6470",
    "line": "#c8ced6",
    "eth": "#cfe3ff",
    "ip": "#d8f0d8",
    "tcp": "#ffe8cc",
    "udp": "#ffe0e6",
    "payload": "#f1f3f5",
    "accent": "#3b6fe0",
    "ok": "#1f9d55",
    "warn": "#b7791f",
    "danger": "#d64545",
}

_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simhei.ttf", r"C:\Windows\Fonts\simsun.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/System/Library/Fonts/PingFang.ttc",
]
_MONO_CANDIDATES = [
    r"C:\Windows\Fonts\consola.ttf", r"C:\Windows\Fonts\cour.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
]


def _font(size: int, mono: bool = False):
    from PIL import ImageFont
    for fp in (_MONO_CANDIDATES if mono else _FONT_CANDIDATES):
        try:
            if os.path.exists(fp):
                return ImageFont.truetype(fp, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size=size)
    except Exception:
        return ImageFont.load_default()


def _tw(draw, text, font) -> float:
    try:
        return draw.textlength(str(text), font=font)
    except Exception:
        return len(str(text)) * 8


def _fval(facts: dict, *keys):
    """取事实的 value；支持多个候选键（YAML 里的键名与绘图器解耦）。"""
    for k in keys:
        fr = (facts or {}).get(k)
        if isinstance(fr, dict) and not fr.get("error"):
            v = fr.get("value")
            if v not in (None, "", [], {}):
                return v
    return None


def _fdisp(facts: dict, *keys) -> str:
    for k in keys:
        fr = (facts or {}).get(k)
        if isinstance(fr, dict) and not fr.get("error") and fr.get("display"):
            return str(fr["display"])
    return ""


def _new(w: int, h: int):
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (max(320, int(w)), max(160, int(h))), _C["bg"])
    return img, ImageDraw.Draw(img)


def _save(img, out_path: str):
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(p))
    return str(p)


# ---------------------------------------------------------------------------
# 通用：分层包结构图
# ---------------------------------------------------------------------------
def _layers_from_facts(facts: dict, kind: str = "tcp") -> list:
    """从事实里取各层真实字节数 → [(名称, 字节数, 颜色, 字段明细)]。"""
    ls = (facts.get("layer_sizes") or {})
    val = ls.get("value") if isinstance(ls.get("value"), dict) else {}
    eth = val.get("ethernet") or 14
    ip = val.get("ip") or 20
    l4 = val.get("tcp") or (8 if kind == "udp" else 20)
    payload = val.get("payload") or 0
    l4name = "UDP 头" if kind == "udp" else "TCP 头"
    l4color = _C["udp"] if kind == "udp" else _C["tcp"]
    layers = [("Ethernet 头", eth, _C["eth"], _eth_fields()),
              ("IP 头", ip, _C["ip"], _ip_fields())]
    if kind == "udp":
        layers.append((l4name, l4, l4color,
                       [("源端口", 2), ("目的端口", 2), ("长度", 2), ("校验和", 2)]))
    elif kind == "tcp":
        layers.append((l4name, l4, l4color, _tcp_fields()))
    else:
        layers.append((l4name, l4, l4color, []))
    if payload:
        layers.append(("载荷（HTTP 数据）", payload, _C["payload"], []))
    return layers


def _eth_fields():
    return [("目的 MAC", 6), ("源 MAC", 6), ("类型", 2)]


def _ip_fields():
    return [("Ver+IHL", 1), ("TOS", 1), ("总长度", 2), ("标识", 2),
            ("标志+片偏移", 2), ("TTL", 1), ("协议", 1), ("校验和", 2),
            ("源 IP", 4), ("目的 IP", 4)]


def _tcp_fields():
    return [("源端口", 2), ("目的端口", 2), ("序号", 4), ("确认号", 4),
            ("头长+保留", 1), ("标志位", 1), ("窗口", 2), ("校验和", 2),
            ("紧急指针", 2)]


def _draw_layers(title: str, subtitle: str, layers: list, out_path: str,
                 scale: float = 1.0) -> str:
    """画出「长条矩形」式的分层结构图（手册要求的画法）。"""
    f_t = _font(19)
    f_s = _font(13)
    f_l = _font(14)
    f_f = _font(11)

    total = sum(b for _n, b, _c, _f in layers) or 1
    W = 1180
    bar_y = 190
    bar_h = 86
    usable = W - 120                       # 左右留白
    # 太小的层给一个最小可见宽度，避免 1 字节的头看不出
    weights = [max(b, total * 0.035) for _n, b, _c, _f in layers]
    wsum = sum(weights)
    widths = [usable * w / wsum for w in weights]

    H = bar_y + bar_h + 300
    img, d = _new(W, H)
    d.text((60, 44), title, font=f_t, fill=_C["ink"])
    if subtitle:
        d.text((60, 78), subtitle, font=f_s, fill=_C["sub"])

    x = 60
    for i, ((name, nbytes, color, fields), w) in enumerate(zip(layers, widths)):
        d.rectangle([x, bar_y, x + w, bar_y + bar_h], fill=color,
                    outline=_C["ink"], width=2)
        # 名称 + 字节数
        label = "%s\n%d 字节" % (name, nbytes)
        lines = label.split("\n")
        ty = bar_y + 14
        for ln in lines:
            tw = _tw(d, ln, f_l)
            d.text((x + max(4, (w - tw) / 2), ty), ln, font=f_l, fill=_C["ink"])
            ty += 22
        # 顶部尺寸标注线
        d.line([x, bar_y - 22, x + w, bar_y - 22], fill=_C["sub"])
        d.line([x, bar_y - 28, x, bar_y - 16], fill=_C["sub"])
        d.line([x + w, bar_y - 28, x + w, bar_y - 16], fill=_C["sub"])
        dim = "%d" % nbytes
        d.text((x + max(2, (w - _tw(d, dim, f_f)) / 2), bar_y - 44), dim,
               font=f_f, fill=_C["sub"])
        # 字段明细（下方）
        if fields:
            fy = bar_y + bar_h + 16
            actual = sum(b for _fn, b in fields)
            fx = x
            right = x + w
            for fname, fb in fields:
                fw = max(34, w * (fb / max(1, actual)))
                # 夹紧：PIL 的 rectangle 要求 x1>=x0；字段多于层宽时也不能反向
                x0 = min(fx, right)
                x1 = max(x0, min(fx + fw, right))
                if x1 > x0:
                    d.rectangle([x0, fy, x1, fy + 40],
                                outline=_C["line"], width=1)
                    d.text((x0 + 3, fy + 4), fname, font=f_f, fill=_C["sub"])
                    d.text((x0 + 3, fy + 22), "%dB" % fb, font=f_f, fill=_C["sub"])
                fx += fw
            d.text((x + 2, fy + 46), "（真实字段长度）", font=f_f, fill=_C["sub"])
        x += w

    # 底部说明
    note_y = bar_y + bar_h + 130
    d.text((60, note_y), "说明：最左侧的字段最先上线（on the wire）；"
                         "总长 %d 字节（各层头部 + 载荷）。" % total,
           font=f_s, fill=_C["sub"])
    d.text((60, note_y + 26),
           "数值来自本次真实抓包，可直接与 Wireshark 中的 Length / 字节高亮对照。",
           font=f_s, fill=_C["sub"])
    return _save(img, out_path)


def render_packet_structure(facts: dict, out_path: str, kind: str = "tcp") -> str:
    sp = (facts.get("spec") or {})
    name = sp.get("name") or "数据包"
    ls = (facts.get("layer_sizes") or {})
    sub = ""
    if isinstance(ls.get("value"), dict):
        v = ls["value"]
        sub = ("实测：Ethernet %s + IP %s + L4 %s + 载荷 %s 字节"
               % (v.get("ethernet"), v.get("ip"), v.get("tcp"), v.get("payload")))
    return _draw_layers("%s —— 包结构图" % name, sub,
                        _layers_from_facts(facts, kind), out_path)


def render_eth_frame(facts: dict, out_path: str) -> str:
    """以太网帧结构图（手册 Step 3，末尾画虚线框表示 4 字节校验和）。"""
    facts = dict(facts)
    layers = [("Ethernet 头", 14, _C["eth"], _eth_fields()),
              ("以太网载荷（IP 数据报）",
               _eth_payload_len(facts), _C["ip"], [])]
    p = _draw_layers("以太网帧结构图", "含 4 字节 FCS 校验和（Wireshark 默认不显示）",
                     layers, out_path)
    # 追加 FCS 虚线框
    try:
        from PIL import Image, ImageDraw
        img = Image.open(p)
        d = ImageDraw.Draw(img)
        W = img.size[0]
        x0, x1 = 60 + (W - 120) * 0.86, W - 60
        y0, y1 = 190, 276
        _dashed_rect(d, x0, y0, x1, y1, _C["danger"])
        f = _font(12)
        d.text((x0, y1 + 8), "FCS 4 字节\n(硬件处理，抓不到)", font=f, fill=_C["danger"])
        img.save(p)
    except Exception:
        pass
    return p


def _eth_payload_len(facts: dict) -> int:
    fr = facts.get("frame_total") or {}
    v = fr.get("value")
    try:
        n = int(v)
        if n > 18:
            return n - 14
    except Exception:
        pass
    return 46


def _dashed_rect(d, x0, y0, x1, y1, color, dash: int = 8):
    x = x0
    while x < x1:
        d.line([x, y0, min(x + dash, x1), y0], fill=color)
        d.line([x, y1, min(x + dash, x1), y1], fill=color)
        x += dash * 2
    y = y0
    while y < y1:
        d.line([x0, y, x0, min(y + dash, y1)], fill=color)
        d.line([x1, y, x1, min(y + dash, y1)], fill=color)
        y += dash * 2


def render_tcp_segment(facts: dict, out_path: str) -> str:
    seg = _fval(facts, "typical_segment", "tcp_typical_segment") or {}
    iph = 20
    tcph = 20
    try:
        iph = int(seg.get("ip_hdr") or 20)
        tcph = int(seg.get("tcp_hdr") or 20)
    except Exception:
        pass
    return _draw_layers("TCP 段结构图",
                        "Flags 与 Options 不细分（手册要求）；数值来自本次抓包",
                        [("IP 头", iph, _C["ip"], []),
                         ("TCP 头", tcph, _C["tcp"], _tcp_fields()),
                         ("TCP 载荷", _payload_len(facts), _C["payload"], [])],
                        out_path)


def _payload_len(facts: dict) -> int:
    t = _fval(facts, "typical_segment", "tcp_typical_segment") or {}
    try:
        return int(t.get("tcp_len") or 0) or 1460
    except Exception:
        return 1460


# ---------------------------------------------------------------------------
# 校验和求和表（手册 Step 5 "Hand in your sums"）
# ---------------------------------------------------------------------------
def render_checksum_table(facts: dict, out_path: str) -> str:
    ck = _fval(facts, "checksum_packet") or {}
    if not isinstance(ck, dict) or not ck.get("words"):
        return ""
    words = ck.get("words") or []
    running = ck.get("running_sums") or []
    fmap = ck.get("field_map") or []
    f_t, f_s, f_m = _font(18), _font(13), _font(14)

    rows = len(words)
    W, H = 1000, 200 + rows * 34
    img, d = _new(W, H)
    d.text((50, 34), "IPv4 头校验和验证（1s 补码求和）", font=f_t, fill=_C["ink"])
    d.text((50, 66), "把 IP 头按 16 位分组相加，折叠进位后应为 0xffff（即 1s 补码的 -0）",
           font=f_s, fill=_C["sub"])
    d.text((50, 96), "IP 头字节：%s" % (ck.get("header_hex") or ""),
           font=f_m, fill=_C["sub"])

    y = 140
    d.text((50, y), "序号", font=f_s, fill=_C["sub"])
    d.text((110, y), "16 位字", font=f_s, fill=_C["sub"])
    d.text((230, y), "对应的 IPv4 字段", font=f_s, fill=_C["sub"])
    d.text((640, y), "累加结果", font=f_s, fill=_C["sub"])
    y += 26
    d.line([50, y, W - 50, y], fill=_C["line"])
    y += 8
    for i, w in enumerate(words):
        d.text((50, y), "%2d" % (i + 1), font=f_m, fill=_C["ink"])
        d.text((110, y), str(w), font=f_m, fill=_C["accent"])
        d.text((230, y), str(fmap[i] if i < len(fmap) else ""), font=f_m, fill=_C["ink"])
        d.text((640, y), str(running[i] if i < len(running) else ""), font=f_m,
               fill=_C["sub"])
        y += 34
    d.line([50, y, W - 50, y], fill=_C["line"])
    y += 12
    d.text((110, y), "普通和 = %s" % (ck.get("plain_sum") or ""), font=f_m, fill=_C["ink"])
    y += 28
    ok = bool(ck.get("valid"))
    d.text((110, y), "折叠进位后 = %s  →  %s"
           % (ck.get("folded") or "",
              "校验和正确（0xffff）" if ok else "不为 0xffff（可能因协议卸载）"),
           font=f_m, fill=_C["ok"] if ok else _C["warn"])
    return _save(img, out_path)


# ---------------------------------------------------------------------------
# 路径图（IPv4 Step 4）
# ---------------------------------------------------------------------------
def render_path_diagram(facts: dict, out_path: str) -> str:
    hops = _fval(facts, "traceroute_hops", "path_hops")
    if not isinstance(hops, list) or not hops:
        return ""
    addrs = (facts.get("_addrs") or {})
    f_t, f_s, f_m = _font(18), _font(13), _font(12)

    shown = hops[:12]
    n = len(shown)
    W = max(900, 180 * n + 200)
    H = 420
    img, d = _new(W, H)
    d.text((50, 30), "Internet 路径图（traceroute 实测）", font=f_t, fill=_C["ink"])
    d.text((50, 60), "本机 → 各路由器（按跳数编号）→ 远端服务器；"
                     "组织名由域名后缀推断", font=f_s, fill=_C["sub"])

    y = 190
    cell_w = (W - 200) / max(1, n + 1)
    # 本机
    x = 80
    d.rounded_rectangle([x, y - 34, x + cell_w * 0.8, y + 34], radius=8,
                        fill=_C["eth"], outline=_C["ink"], width=2)
    d.text((x + 10, y - 24), "本机", font=f_m, fill=_C["ink"])
    d.text((x + 10, y + 2), str(addrs.get("my_ip") or ""), font=f_m, fill=_C["sub"])
    x += cell_w
    # 每跳
    for i, h in enumerate(shown):
        ip = str(h.get("ip") or "")
        cx = x + i * cell_w
        d.ellipse([cx, y - 26, cx + 52, y + 26], fill=_C["ip"], outline=_C["ink"], width=2)
        d.text((cx + 16, y - 12), str(h.get("hop")), font=f_m, fill=_C["ink"])
        d.text((cx - 6, y + 38), ip or "(无响应)", font=f_m, fill=_C["sub"])
        rtt = h.get("rtt_ms") or []
        if rtt:
            d.text((cx - 6, y + 58), "%.0f ms" % (sum(rtt) / len(rtt)),
                   font=f_m, fill=_C["sub"])
        if i:
            px = x + (i - 1) * cell_w + 52
            d.line([px, y, cx, y], fill=_C["line"], width=2)
    # 远端
    ex = x + (n - 1) * cell_w + 52 + cell_w * 0.2
    d.rounded_rectangle([ex, y - 34, min(ex + 150, W - 40), y + 34], radius=8,
                        fill=_C["tcp"], outline=_C["ink"], width=2)
    d.text((ex + 10, y - 24), "远端服务器", font=f_m, fill=_C["ink"])
    d.text((ex + 10, y + 2), str(addrs.get("remote_ip") or ""), font=f_m, fill=_C["sub"])
    return _save(img, out_path)


# ---------------------------------------------------------------------------
# TCP 时间序列图（握手 / 拆除）
# ---------------------------------------------------------------------------
def _timeline(title: str, subtitle: str, segs: list, out_path: str,
              left_label: str = "本机", right_label: str = "远端服务器") -> str:
    f_t, f_s, f_m = _font(18), _font(13), _font(12)
    n = max(1, len(segs))
    W, H = 1000, 260 + n * 78
    img, d = _new(W, H)
    d.text((50, 30), title, font=f_t, fill=_C["ink"])
    d.text((50, 60), subtitle, font=f_s, fill=_C["sub"])

    lx, rx = 230, 760
    top = 130
    d.line([lx, top, lx, H - 60], fill=_C["line"], width=2)
    d.line([rx, top, rx, H - 60], fill=_C["line"], width=2)
    d.text((lx - 30, top - 34), left_label, font=f_m, fill=_C["ink"])
    d.text((rx - 40, top - 34), right_label, font=f_m, fill=_C["ink"])
    d.text((60, top + 6), "时间\n↓", font=f_m, fill=_C["sub"])

    for i, s in enumerate(segs):
        y = top + 60 + i * 78
        arrow_right = bool(s.get("right"))
        x0, x1 = (lx, rx) if arrow_right else (rx, lx)
        d.line([x0, y, x1, y], fill=_C["accent"], width=2)
        # 箭头
        d.polygon([(x1, y), (x1 - (10 if arrow_right else -10), y - 5),
                   (x1 - (10 if arrow_right else -10), y + 5)], fill=_C["accent"])
        label = str(s.get("label") or "")
        tw = _tw(d, label, f_m)
        d.text(((lx + rx) / 2 - tw / 2, y - 24), label, font=f_m, fill=_C["ink"])
        note = str(s.get("note") or "")
        if note:
            d.text(((lx + rx) / 2 - _tw(d, note, f_m) / 2, y + 8), note,
                   font=f_m, fill=_C["sub"])
    return _save(img, out_path)


def render_tcp_timeline(facts: dict, out_path: str) -> str:
    # YAML 里的事实键是 handshake_seq（不是 tcp_handshake）；两者都认，避免联动改错
    hs = _fval(facts, "handshake_seq", "tcp_handshake")
    segs_raw = hs.get("segments") if isinstance(hs, dict) else None
    if not segs_raw:
        return ""
    my_ip = str(facts.get("_my_ip") or "")
    segs = []
    t0 = None
    for r in segs_raw[:4]:
        try:
            t = float(r.get("frame.time_relative") or 0)
        except Exception:
            t = 0
        if t0 is None:
            t0 = t
        dt = (t - t0) * 1000
        src = str(r.get("ip.src") or "")
        flags = str(r.get("tcp.flags.str") or "").strip("·")
        fname = ("SYN" if "S" in flags and "A" not in flags
                 else "SYN/ACK" if "S" in flags and "A" in flags
                 else "ACK" if "A" in flags else flags or "?")
        segs.append({
            "right": src == my_ip,
            "label": "%s  seq=%s ack=%s" % (fname, r.get("tcp.seq"), r.get("tcp.ack")),
            "note": "t = +%.1f ms" % dt,
        })
    rtt = hs.get("rtt_ms")
    sub = ("真实 Seq/ACK 与相对时间；由 SYN 与 SYN-ACK 的时间差估算 "
           "RTT ≈ %s ms" % rtt) if rtt is not None else "真实 Seq/ACK 与相对时间"
    return _timeline("TCP 三次握手时间序列图", sub, segs, out_path)


def render_tcp_teardown_diagram(facts: dict, out_path: str) -> str:
    td = _fval(facts, "teardown_seq", "tcp_teardown")
    if not isinstance(td, list) or not td:
        return ""
    my_ip = str(facts.get("_my_ip") or "")
    segs = []
    for r in td[:6]:
        src = str(r.get("ip.src") or "")
        fl = str(r.get("tcp.flags.str") or "").strip("·")
        kind = "FIN" if "F" in fl else ("RST" if "R" in fl else "?")
        segs.append({
            "right": src == my_ip,
            "label": "%s/ACK  seq=%s ack=%s" % (kind, r.get("tcp.seq"), r.get("tcp.ack")),
            "note": "flags=%s" % fl,
        })
    return _timeline("TCP 连接拆除序列图", "从第一个 FIN/RST 到连接结束", segs, out_path)


# ---------------------------------------------------------------------------
# ARP 交互图
# ---------------------------------------------------------------------------
def render_arp_exchange(facts: dict, out_path: str) -> str:
    ex = (facts.get("arp_exchange") or {}).get("value") or {}
    if not isinstance(ex, dict):
        return ""
    req, rep = ex.get("request") or {}, ex.get("reply") or {}
    if not req and not rep:
        return ""
    f_t, f_s, f_m = _font(18), _font(13), _font(12)
    W, H = 1050, 520
    img, d = _new(W, H)
    d.text((50, 30), "ARP 请求 / 应答交互图", font=f_t, fill=_C["ink"])
    d.text((50, 60), "圈出的目标 MAC 由应答提供——这正是 ARP 要解析的结果",
           font=f_s, fill=_C["sub"])

    lx, rx = 240, 760
    d.line([lx, 120, lx, 470], fill=_C["line"], width=2)
    d.line([rx, 120, rx, 470], fill=_C["line"], width=2)
    d.text((lx - 60, 88), "本机", font=f_m, fill=_C["ink"])
    d.text((rx - 70, 88), "默认网关 / 目标主机", font=f_m, fill=_C["ink"])

    if req:
        y = 190
        d.line([lx, y, rx, y], fill=_C["accent"], width=2)
        d.polygon([(rx, y), (rx - 10, y - 5), (rx - 10, y + 5)], fill=_C["accent"])
        d.text((300, y - 30), "① ARP 请求（广播）Who has %s？"
               % (req.get("arp.dst.proto_ipv4") or "?"), font=f_m, fill=_C["ink"])
        d.text((300, y + 8), "sender MAC=%s IP=%s ／ target MAC=%s"
               % (req.get("arp.src.hw_mac") or "?",
                  req.get("arp.src.proto_ipv4") or "?",
                  req.get("arp.dst.hw_mac") or "(未填)"), font=f_m, fill=_C["sub"])
    if rep:
        y = 320
        d.line([rx, y, lx, y], fill=_C["ok"], width=2)
        d.polygon([(lx, y), (lx + 10, y - 5), (lx + 10, y + 5)], fill=_C["ok"])
        d.text((300, y - 30), "② ARP 应答（单播）%s is at %s"
               % (rep.get("arp.src.proto_ipv4") or "?",
                  rep.get("arp.src.hw_mac") or "?"), font=f_m, fill=_C["ink"])
        d.text((300, y + 8), "sender MAC=%s IP=%s ／ target MAC=%s IP=%s"
               % (rep.get("arp.src.hw_mac") or "?",
                  rep.get("arp.src.proto_ipv4") or "?",
                  rep.get("arp.dst.hw_mac") or "?",
                  rep.get("arp.dst.proto_ipv4") or "?"), font=f_m, fill=_C["sub"])
        # 圈出所求地址
        mac = str(rep.get("arp.src.hw_mac") or "")
        if mac:
            d.ellipse([300, 356, 300 + 430, 400], outline=_C["danger"], width=3)
            d.text((740, 368), "← 所求的以太网地址", font=f_m, fill=_C["danger"])
    return _save(img, out_path)


# ---------------------------------------------------------------------------
# IO 速率图（TCP Step 5）
# ---------------------------------------------------------------------------
def render_io_graph(facts: dict, out_path: str) -> str:
    dl = _fval(facts, "download_rate", "tcp_download_rate") or {}
    ul = _fval(facts, "upload_rate", "tcp_upload_rate") or {}
    if not isinstance(dl, dict) or not dl:
        return ""
    f_t, f_s, f_m = _font(18), _font(13), _font(12)
    W, H = 1000, 460
    img, d = _new(W, H)
    d.text((50, 30), "下载 / 上传速率对比（Wireshark IO Graph 等价）", font=f_t,
           fill=_C["ink"])
    d.text((50, 60), "依据真实抓包统计；下载以数据为主，上传几乎只有 ACK",
           font=f_s, fill=_C["sub"])

    x0, y0, x1, y1 = 140, 130, W - 80, 360
    d.line([x0, y0, x0, y1], fill=_C["line"], width=2)
    d.line([x0, y1, x1, y1], fill=_C["line"], width=2)
    d.text((60, y0 - 24), "Mbit/s", font=f_m, fill=_C["sub"])
    d.text((x1 - 40, y1 + 12), "方向", font=f_m, fill=_C["sub"])

    vals = [float(dl.get("mbps") or 0), float(ul.get("mbps") or 0)]
    mx = max(vals + [0.001])
    labels = ["下载\n(服务器→本机)", "上传\n(本机→服务器)"]
    colors = [_C["accent"], _C["warn"]]
    bw = 150
    for i, (v, lb, cl) in enumerate(zip(vals, labels, colors)):
        bx = x0 + 160 + i * 300
        h = (y1 - y0) * (v / mx)
        d.rectangle([bx, y1 - h, bx + bw, y1], fill=cl, outline=_C["ink"], width=1)
        d.text((bx + 8, y1 - h - 26), "%.3f Mbit/s" % v, font=f_m, fill=_C["ink"])
        for j, ln in enumerate(lb.split("\n")):
            d.text((bx + 8, y1 + 16 + j * 20), ln, font=f_m, fill=_C["sub"])
        info = ("%s 包 / %.1f 包/秒" % (dl.get("packets"), dl.get("pps"))
                if i == 0 else "%s 包 / %.1f 包/秒" % (ul.get("packets"), ul.get("pps")))
        d.text((bx + 8, y1 - h + 6), info, font=f_m, fill=_C["ink"])
    return _save(img, out_path)


def render_topo(facts: dict, out_path: str) -> str:
    """简化拓扑图：本机 — 网关/路由器 — Internet — 远端服务器。

    用于 Ethernet / ARP 这类"说明寻址范围"的交付物（手册要求画位置图）。
    """
    f_t, f_s, f_m = _font(18), _font(13), _font(12)
    mymac = str((facts.get("my_mac") or {}).get("value") or "")
    gwmac = str((facts.get("gateway_mac") or {}).get("value") or "")
    myip = str(facts.get("_my_ip") or "")
    gwip = str((facts.get("gateway_ip") or {}).get("value") or "")
    remote = str((facts.get("_addrs") or {}).get("remote_ip") or "")

    W, H = 1060, 430
    img, d = _new(W, H)
    d.text((50, 30), "网络拓扑与寻址范围", font=f_t, fill=_C["ink"])
    d.text((50, 60), "以太网帧只在本地链路内寻址：帧里的目的 MAC 是下一跳（网关），"
                     "不是远端服务器", font=f_s, fill=_C["sub"])

    y = 220
    # 本机
    d.rounded_rectangle([60, y - 60, 300, y + 60], radius=10,
                        fill=_C["eth"], outline=_C["ink"], width=2)
    d.text((78, y - 48), "本机", font=f_m, fill=_C["ink"])
    d.text((78, y - 22), "IP  %s" % (myip or "?"), font=f_m, fill=_C["sub"])
    d.text((78, y + 4), "MAC %s" % (mymac or "?"), font=f_m, fill=_C["sub"])

    # 网关
    d.rounded_rectangle([400, y - 60, 640, y + 60], radius=10,
                        fill=_C["ip"], outline=_C["ink"], width=2)
    d.text((418, y - 48), "默认网关 / 路由器", font=f_m, fill=_C["ink"])
    d.text((418, y - 22), "IP  %s" % (gwip or "?"), font=f_m, fill=_C["sub"])
    d.text((418, y + 4), "MAC %s" % (gwmac or "?"), font=f_m, fill=_C["sub"])

    # 远端
    d.rounded_rectangle([760, y - 60, 1000, y + 60], radius=10,
                        fill=_C["tcp"], outline=_C["ink"], width=2)
    d.text((778, y - 48), "远端服务器", font=f_m, fill=_C["ink"])
    d.text((778, y - 22), "IP  %s" % (remote or "?"), font=f_m, fill=_C["sub"])
    d.text((778, y + 4), "MAC （不可见）", font=f_m, fill=_C["sub"])

    # 连线
    d.line([300, y, 400, y], fill=_C["accent"], width=3)
    d.text((305, y - 34), "以太网帧\n目的 MAC = 网关", font=f_m, fill=_C["accent"])
    d.line([640, y, 760, y], fill=_C["sub"], width=2)
    d.text((648, y - 34), "跨网段\n由 IP 路由", font=f_m, fill=_C["sub"])
    return _save(img, out_path)


# ---------------------------------------------------------------------------
# 注册表
# ---------------------------------------------------------------------------
BUILDERS = {
    "packet_structure": lambda facts, out: render_packet_structure(facts, out, "tcp"),
    "eth_frame": render_eth_frame,
    "tcp_segment": render_tcp_segment,
    "checksum_table": render_checksum_table,
    "path_diagram": render_path_diagram,
    "tcp_timeline": render_tcp_timeline,
    "tcp_teardown_diagram": render_tcp_teardown_diagram,
    "arp_exchange": render_arp_exchange,
    "io_graph": render_io_graph,
    "topo": render_topo,
}


def build_diagram(builder: str, facts: dict, out_path: str) -> str:
    """调用某个绘图器；不支持/缺数据时返回 ''（不抛异常）。"""
    if not builder:
        return ""
    fn = BUILDERS.get(builder)
    if fn is None:
        return ""
    try:
        return fn(facts, out_path) or ""
    except Exception:
        return ""
