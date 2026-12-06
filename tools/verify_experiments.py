# -*- coding: utf-8 -*-
"""实验框架真机验收：逐个跑完 7 个实验，报告事实/答案/交付物覆盖度。

用法：python tools\verify_experiments.py [实验id ...]
不带参数 = 全部 7 个。
"""
from __future__ import annotations
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

# 计网手册 7 个（需 Wireshark/gcc）+ 操作系统实践 Lab1（需 WSL/ssh）
ALL = ["protocol_layer", "ethernet", "ipv4", "arp", "udp", "tcp", "socket",
       "os_lab1_linux"]


def main(argv):
    from plugins.reportfacts.runner import run_experiment
    ids = argv or ALL
    rows = []
    for eid in ids:
        print("=" * 74)
        print("实验 %s" % eid)
        print("=" * 74)
        t0 = time.time()
        res = run_experiment(eid, "verify_" + eid, log=lambda m: print("  " + str(m)))
        dt = time.time() - t0
        facts = res.get("facts") or {}
        ok_f = sum(1 for v in facts.values() if not v.get("error"))
        ans = res.get("answers") or []
        ok_a = sum(1 for a in ans if a.get("ok"))
        outs = res.get("outputs") or []
        print()
        print("  ok=%s  用时=%.0fs" % (res.get("ok"), dt))
        print("  事实 %d/%d ｜ 答案 %d/%d ｜ 交付物 %d"
              % (ok_f, len(facts), ok_a, len(ans), len(outs)))
        for o in outs:
            print("     · %s" % o.get("title"))
        for w in (res.get("warnings") or [])[:3]:
            print("     ⚠ %s" % str(w)[:150])
        if res.get("error"):
            print("     ✘ %s" % str(res["error"])[:200])
        rows.append((eid, res.get("ok"), ok_f, len(facts), ok_a, len(ans), len(outs), dt))

    print()
    print("=" * 74)
    print("%-16s %-6s %-10s %-10s %-8s %s" % ("实验", "结果", "事实", "答案", "交付物", "用时"))
    print("-" * 74)
    for eid, ok, of, tf, oa, ta, no, dt in rows:
        print("%-16s %-6s %-10s %-10s %-8s %.0fs"
              % (eid, "PASS" if ok else "FAIL", "%d/%d" % (of, tf),
                 "%d/%d" % (oa, ta), no, dt))
    okn = sum(1 for r in rows if r[1])
    print("-" * 74)
    print("通过 %d/%d" % (okn, len(rows)))
    return 0 if okn == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
