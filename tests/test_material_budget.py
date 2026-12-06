# -*- coding: utf-8 -*-
"""P2 材料智能截断 clip_material 离线测试。

A. 短文原样；长文保头保尾 + 中间节选标注；
B. 按段落边界收缩（不拦腰截断单词/句子）；
C. 写作/解析/答题 prompt 统一走 clip_material（预算 12000/12000/8000/4000）。
"""
from __future__ import annotations
import sys
import pathlib

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


def main():
    from plugins.llm.service import clip_material, LLMClient, LLMResult

    print("== A. 基本行为 ==")
    check("空串原样", clip_material("", 100) == "")
    short = "Protocol Layer 实验材料"
    check("短文原样", clip_material(short, 100) == short)
    paras = ["【第%d页】段落内容 %s" % (i, "x" * 120) for i in range(1, 101)]
    long_t = "\n\n".join(paras)
    budget = 4000
    out = clip_material(long_t, budget)
    check("长文不超过预算太多", len(out) < budget + 200, len(out))
    check("保留头部（第 1 页）", "【第1页】" in out)
    check("保留尾部（第 100 页）", "【第100页】" in out, out[-200:])
    check("中间节选有标注", "中间省略" in out)
    import re as _re
    m = _re.search(r"中间省略 (\d+) 字", out)
    check("省略字数标注合理", bool(m) and 0 < int(m.group(1)) < len(long_t), out[:80])
    check("头尾保留 + 标注自洽",
          out.index("【第1页】") == 0 and out.rstrip().endswith("【第100页】段落内容 " + "x" * 120),
          out[-80:])

    print("== B. 段落边界 ==")
    out2 = clip_material(long_t, budget)
    lines = out2.splitlines()
    check("头部在段落边界结束", any("……（中间省略" in ln for ln in lines))
    check("不残留半个页标记", not any(ln.startswith("页】") for ln in lines), out2[:100])

    print("== D. 中间抢救硬约束行（2026-10-11 补强）==")
    # 背景（实测）：老师 PPT 指定的目标主机 `www.baidu.com`（出现在材料中部）
    # 连同万字手册一起被"保头保尾"掐掉，模型只能用幸存下来的 `google` 写命令。
    # 下面用合成材料把这条契约锁住（不依赖 data/app.db，任何机器都能跑）。
    # 头段要够长（把中间的 baidu 行顶出"头部窗口"，才真能验证是**抢救**来的）；
    # 尾段要够短（保头保尾本来就只留最后那一截预算，尾段太长会把页标记切掉）。
    head = "【第1页】" + "\n".join("页头正文 %d %s" % (i, "h" * 72) for i in range(25))
    tail = "【第99页】" + "\n".join("页尾正文 %d %s" % (i, "t" * 90) for i in range(4))
    middle = "\n".join([
        "普通中间段落 " + "m" * 200,
        # 长行（>400）：只该贡献 token 附近的窗口，不该整行丢
        ("Pick a URL at a remote server, e.g.,http://www.baidu.com and check that you "
         "can fetch the contents with wget or curl. " + "z" * 600),
        # 命令洪水：40 行 ping，不该把唯一那行 802.3 挤掉
        "\n".join("ping 192.168.1.%d 确认连通" % i for i in range(40)),
        "There are two kinds of Ethernet, IEEE 802.3 and DIX Ethernet. " + "y" * 300,
        "How does the receiving computer know whether the frame is DIX Ethernet or IEEE 802.3?",
        "普通中间段落二 " + "n" * 300,
    ])
    mat = head + "\n\n" + middle + "\n\n" + tail
    out3 = clip_material(mat, 3000)
    check("长材料中间的硬地址被救回（baidu）", "baidu.com" in out3)
    check("协议/规范号也进得来（802.3 + DIX）",
          "802.3" in out3 and "DIX" in out3)
    check("命令洪水不挤掉唯一的协议号",
          "802.3" in out3 and out3.count("ping 192.168.1.") <= 4,
          out3.count("ping 192.168.1."))
    check("长行只取窗口（带省略号，不是整行）",
          "…" in out3 and "z" * 600 not in out3)
    check("抢救块有明确标注（不假装是原文连续）", "原样抢救" in out3)
    check("抢救后仍不超预算太多", len(out3) < 3000 + 200, len(out3))
    check("头尾仍在（抢救没有把保头保尾挤掉）",
          "【第1页】" in out3 and "【第99页】" in out3, out3[:60])

    # 没有硬 token 的长文：行为必须与旧版一致（纯保头保尾）
    plain = "\n\n".join("普通段落 %d %s" % (i, "q" * 100) for i in range(60))
    out4 = clip_material(plain, 2000)
    check("无硬 token 时不插入抢救块", "原样抢救" not in out4)
    check("无硬 token 时仍是保头保尾 + 中间省略",
          "中间省略" in out4 and out4.index("普通段落 0") == 0)

    print("== C. prompt 统一走 clip_material ==")

    class FakeCfg:
        prompt_style = "student"
        api_key = ""
        base_url = ""
        model = "m"
        temperature = 0.7
        timeout = 30
    captured = {}

    def fake_chat(self, system, user, json_mode=False):
        captured["user"] = user
        return LLMResult(ok=True, raw='{"answer": "A", "confidence": 0.9}', data={"answer": "A"})
    LLMClient._chat = fake_chat
    c = LLMClient(FakeCfg())
    huge = "\n\n".join("第%d节 内容%s" % (i, "y" * 200) for i in range(200))
    c.write_report("课", "标题", huge)
    check("write_report 截到 ~12000", len(captured["user"]) < 14000, len(captured["user"]))
    check("write_report 有节选标注", "中间省略" in captured["user"])
    c.write_lab_report("课", "实验", huge)
    check("write_lab_report 截到 ~12000", len(captured["user"]) < 14000, len(captured["user"]))
    c.parse_questions(huge)
    check("parse_questions 截到 ~8000", len(captured["user"]) < 10000, len(captured["user"]))
    c.answer_question("single", "题目", options=[], context=huge)
    check("答题上下文截到 ~4000", len(captured["user"]) < 8000, len(captured["user"]))

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
