# -*- coding: utf-8 -*-
"""实验框架回归测试（数据驱动实验：定义/匹配/事实/答案/绘图/编排）。

A. 定义加载：7 个内置实验都能加载、字段完整、无校验问题；
B. 匹配：手册 7 个实验的标题各自命中正确的实验（不再"全都命中协议层"）；
C. 模糊标题：泛词标题得分远低于精确命中（避免被随便指派一个实验）；
D. 兼容层：旧接口 match_experiment / experiment_names / PROTO_LAYER_SCRIPT 仍可用；
E. 事实/答案（离线，用合成数据，不需要真抓包）；
F. 绘图器：用合成事实能出图且非空白；
G. 编排：未知实验/缺依赖时明确报错，不静默产出空报告。
"""
from __future__ import annotations
import os
import sys
import pathlib
import tempfile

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
          + (("  -- " + str(detail)[:200]) if detail and not cond else ""))


def main():
    from plugins.experiment.catalog import catalog
    from plugins.experiment import service as sv
    from plugins.experiment.spec import match_score, load_spec_file

    print("== A. 实验定义加载 ==")
    specs = catalog.reload()
    check("加载到 8 个内置实验（计网手册 7 个 + 操作系统实践 Lab1）",
          len(specs) == 8, [s.id for s in specs])
    check("无加载/校验问题", not catalog.problems(), catalog.problems())
    ids = {s.id for s in specs}
    check("实验 id 齐全",
          ids == {"protocol_layer", "ethernet", "ipv4", "arp", "udp", "tcp",
                  "socket", "os_lab1_linux"}, ids)
    for s in specs:
        check("%s 有名称/目的/阶段" % s.id,
              bool(s.name) and bool(s.objective) and (bool(s.collect) or bool(s.code)))
    # 每个实验都要有可作答的问题与交付物（否则交不了作业）
    for s in specs:
        check("%s 有问题且交付物非空" % s.id,
              len(s.questions) >= 3 and len(s.deliverables) >= 1,
              "q=%d d=%d" % (len(s.questions), len(s.deliverables)))

    print("== B. 按标题匹配（关键：7 个实验要能区分开）==")
    cases = [
        ("第一次（Protocol Layer）实践报告", "protocol_layer"),
        ("协议分层实验", "protocol_layer"),
        ("实验二 以太网帧格式与 MAC 地址分析", "ethernet"),
        ("IPv4 数据报格式与分片实验", "ipv4"),
        ("ARP地址解析协议实验报告", "arp"),
        ("UDP 协议分析实验", "udp"),
        ("TCP 三次握手与拥塞控制实验", "tcp"),
        ("实验七 Socket Programming 客户端服务器编程", "socket"),
        ("socket编程实验", "socket"),
        ("[操作系统实践] Lab1 Linux基本使用", "os_lab1_linux"),
    ]
    for text, want in cases:
        spec, score, why = catalog.match(text)
        got = spec.id if spec else None
        check("匹配 %-28s → %s" % (text[:28], want), got == want,
              "got=%s score=%s %s" % (got, score, why))

    print("== C. 模糊标题不应被精确命中抢占 ==")
    spec, score, why = catalog.match("计算机网络实验 抓包分析")
    check("泛词标题：无 strong 命中 → 分数在 100 档（非 1000 档）",
          score < 1000, "score=%s why=%s" % (score, why))
    s_exact, sc_exact, _ = catalog.match("ARP地址解析协议实验报告")
    check("精确标题分数显著更高", sc_exact >= 1000 and sc_exact > score,
          "exact=%s fuzzy=%s" % (sc_exact, score))
    check("空文本不匹配", catalog.match("")[0] is None)
    check("无关文本不匹配", catalog.match("高等数学第3次作业")[0] is None)

    # 跨学科不许串台：操作系统实践与网络实验必须互不抢占
    s_os, sc_os, why_os = catalog.match("操作系统实践 Lab1 Linux基本使用")
    check("操作系统 Lab1 命中的是 linux 类实验（不是抓包类）",
          s_os is not None and s_os.environment == "linux",
          "%s %s %s" % (s_os and s_os.id, sc_os, why_os))
    check("Pintos 作业不误命中 Lab1（Pintos 属于 Lab2，需单独定义）",
          catalog.match("[操作系统实践] lab 2 Pintos 的基本使用")[0] is None)

    # 回归：**老师材料里列着别次实验的名字，不该把正确的实验自己否决掉**。
    # 实测踩过：Lab1 指导书第一页写着"Lab2 PintOS环境搭建"，而 Lab1 定义里的
    # exclude:[pintos]（本意是防 Lab2 串台）把**正确的 Lab1 自己**判成 -1，
    # 系统退而匹配到了 TCP 实验。修法：排除词只看标题/课程/要求，不看材料正文。
    import types as _types
    _lab1 = _types.SimpleNamespace(
        title="[操作系统实践] Lab1 Linux基本使用", course_name="操作系统实践",
        extra={"materials": "分数细节\nLab1 基础Linux使用（15%）\n"
                            "Lab2 PintOS环境搭建（15%）\nLab3 线程管理（35%）\n"
                            "Lab4 实现系统调用（35%）\n使用ssh 连接到Ubuntu 虚拟机"})
    _sp1, _sc1, _why1 = catalog.match_task(_lab1)
    check("材料里出现别次实验名（PintOS）不否决正确的 Lab1",
          _sp1 is not None and _sp1.id == "os_lab1_linux",
          "%s %s %s" % (_sp1 and _sp1.id, _sc1, _why1))
    _lab2 = _types.SimpleNamespace(
        title="[操作系统实践] lab 2 Pintos 的基本使用", course_name="操作系统实践",
        extra={"materials": "Pintos 的基本使用：编译内核、用 qemu 运行"})
    _sp2, _sc2, _why2 = catalog.match_task(_lab2)
    check("Lab2（标题含 Pintos）仍被排除词挡住，不误命中 Lab1",
          _sp2 is None or _sp2.id != "os_lab1_linux",
          "%s %s" % (_sp2 and _sp2.id, _sc2))

    print("== D. 兼容层（旧接口不许断）==")
    hit = sv.match_experiment("计算机网络实践第一次(Protocol Layer) 实践报告")
    check("match_experiment 命中且名字含『协议层』", hit and "协议层" in hit[0], hit and hit[0])
    check("match_experiment 泛词命中（旧行为）",
          sv.match_experiment("实验二 Wireshark 抓包") is not None)
    check("match_experiment 普通作业不命中",
          sv.match_experiment("高等数学第3次作业") is None)
    check("match_experiment 空文本不命中", sv.match_experiment("") is None)
    script = str(sv.PROTO_LAYER_SCRIPT)
    check("PROTO_LAYER_SCRIPT 仍是 tcpdump 脚本",
          "tcpdump" in script and "tcp port 80" in script, len(script))
    names = sv.experiment_names()
    check("experiment_names 返回 8 个", len(names) == 8, names)
    check("EXPERIMENTS 兼容视图可用", len(sv.EXPERIMENTS) >= 1)

    print("== E. 事实提取与答案推导（离线合成数据）==")
    from plugins.reportfacts import facts as F
    from plugins.reportfacts.answers import derive_answers, render_answers_text
    # 合成一个 facts 字典（模拟真实提取结果）
    fake = {
        "unknown_mac_fill": F.FactResult.make("00:00:00:00:00:00", "00:00:00:00:00:00"),
        "arp_eth_type": F.FactResult.make("0x0806", "0x0806"),
        "arp_opcode_req": F.FactResult.make(1, "1"),
        "arp_opcode_rep": F.FactResult.make(2, "2"),
    }
    arp = catalog.get("arp")
    ans = derive_answers(arp, fake, {})
    by_id = {a["id"]: a for a in ans}
    check("ARP: 未知 MAC 填充值作答正确",
          by_id["q_unknown_mac"]["answer"] == "00:00:00:00:00:00",
          by_id["q_unknown_mac"]["answer"])
    check("ARP: 静态题（头部字节数）自动作答",
          by_id["q_header_size"]["ok"] and "28" in by_id["q_header_size"]["answer"])
    check("ARP: opcode 组合题作答",
          by_id["q_opcode"]["ok"] and "1" in by_id["q_opcode"]["answer"])
    # 缺事实时必须如实标记失败，不能编造
    ans2 = derive_answers(arp, {}, {})
    miss = [a for a in ans2 if not a["ok"]]
    check("缺事实时如实标记未得出（不编造）", len(miss) >= 1, len(miss))
    check("未得出的答案有说明文字", all(a["note"] for a in miss))
    text = render_answers_text(arp, ans)
    check("答案渲染含实验名与题号", "ARP" in text and "Q1" in text)

    print("== F. 绘图器（合成事实 → 出图且非空白）==")
    from plugins.reportfacts import diagrams as DG
    from PIL import Image
    td = tempfile.mkdtemp(prefix="expdia_")
    lf = {"layer_sizes": F.FactResult.make(
        {"ethernet": 14, "ip": 20, "tcp": 20, "payload": 1460}, "")}
    p1 = os.path.join(td, "pkt.png")
    r1 = DG.build_diagram("packet_structure", lf, p1)
    check("包结构图生成成功", bool(r1) and os.path.exists(r1))
    if r1:
        im = Image.open(r1)
        check("包结构图尺寸合理", im.size[0] > 300 and im.size[1] > 150, im.size)
        check("包结构图非纯白（真画了东西）",
              len(set(im.convert("L").getdata())) > 3)
    ck = {"checksum_packet": F.FactResult.make({
        "words": ["0x4500", "0x0034"], "running_sums": ["0x04500", "0x04534"],
        "field_map": ["Version + IHL", "TOS"], "header_hex": "45 00 00 34",
        "plain_sum": "0x04534", "folded": "0x4534", "valid": False}, "")}
    p2 = os.path.join(td, "ck.png")
    r2 = DG.build_diagram("checksum_table", ck, p2)
    check("校验和表生成成功", bool(r2) and os.path.exists(r2))
    check("数据不足时不硬造图（返回空）",
          DG.build_diagram("checksum_table", {}, os.path.join(td, "x.png")) == "")

    print("== G. 编排的失败路径 ==")
    from plugins.reportfacts.runner import run_experiment
    bad = run_experiment("no_such_experiment", "T")
    check("未知实验 → 明确报错且 ok=False",
          not bad["ok"] and "不存在" in str(bad.get("error")), bad.get("error"))
    check("未知实验列出可用实验",
          "protocol_layer" in str(bad.get("error")), bad.get("error"))
    # 依赖缺失：把 tshark 探测置空，应明确报"缺少工具"而不是跑出空结果
    import plugins.experiment.tshark as _T
    old_ts, old_find = _T.find_tshark, _T.find_tshark
    _T.find_tshark = lambda: ""
    try:
        r = run_experiment("ethernet", "T2")
        check("缺 tshark → ok=False 且提示缺工具",
              not r["ok"] and r.get("missing_tools"),
              (r.get("error"), r.get("missing_tools")))
    finally:
        _T.find_tshark = old_find

    print("== H. 定义的健壮性（坏 YAML 不静默）==")
    tmpd = pathlib.Path(tempfile.mkdtemp(prefix="expbad_"))
    bad_yaml = tmpd / "broken.yaml"
    bad_yaml.write_text("id: broken\nname: 坏实验\ncollect:\n  - {id: a\n", encoding="utf-8")
    try:
        load_spec_file(str(bad_yaml))
        check("坏 YAML 应抛错", False, "没有抛错")
    except Exception as e:
        check("坏 YAML 明确抛错", "YAML" in str(e) or "解析" in str(e), str(e)[:120])
    # 非法 id
    bad2 = tmpd / "badid.yaml"
    bad2.write_text("id: 'Bad-ID!'\nname: x\ncollect: [{id: a, command: echo hi}]\n",
                    encoding="utf-8")
    try:
        load_spec_file(str(bad2))
        check("非法 id 应抛错", False, "没有抛错")
    except Exception:
        check("非法 id 明确抛错", True)

    print("== I. 结构化实验结果 → 报告素材（跨学科报告链路）==")
    from plugins.reportfacts.runner import build_report_context
    os_spec = catalog.get("os_lab1_linux")
    ctx = build_report_context({
        "experiment_id": "os_lab1_linux",
        "experiment_name": "基础 Linux 使用",
        "experiment_run": {
            "facts": {
                "linux_ip": {"value": "172.29.227.5", "display": "172.29.227.5", "error": ""},
                "kernel": {"value": "", "display": "", "error": "命令输出里没有匹配"},
            },
            "answers": [{"id": "q", "text": "题面", "answer": "答案", "ok": True, "note": ""}],
            "warnings": ["阶段「截图」失败"],
        },
        "result_shots": ["a.png", "b.png"],
    }, spec=os_spec)
    check("实测数据进报告素材且用定义里的中文标签",
          "虚拟机 IP 地址" in ctx and "172.29.227.5" in ctx, ctx[:160])
    check("未提取到的事实如实标注（不编造）", "未能自动得出" in ctx, ctx[:200])
    check("自动作答与证据截图进报告素材",
          "答案" in ctx and "2 张" in ctx, ctx[:200])
    check("没有 experiment_run 时返回空串（不干扰普通作业）",
          build_report_context({}) == "" and build_report_context({"x": 1}) == "")

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
