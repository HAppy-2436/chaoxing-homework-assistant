# -*- coding: utf-8 -*-
"""实验报告素材链路回归（治"只按标题生成空泛报告"）。

A. 无素材：prompt 要求「（此处需补充）」占位不编造 + 结果警告内容可能空泛；
B. 有素材（关联材料/附件）：素材全文进 prompt，报告必须据此撰写；
C. server_output 仍并入（服务器实验数据）。
"""
from __future__ import annotations
import os
import sys
import threading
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


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


def wait_result(ctrl, fn, timeout=30):
    box = {}
    ev = threading.Event()

    def done(ok, res):
        box["ok"], box["res"] = ok, res
        ev.set()
    fn(on_done=done)
    ev.wait(timeout)
    return box


def main():
    from plugins.controller.service import Controller
    from kernel.models import Task, TaskType
    ctrl = Controller()
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="repmat_"))
    captured = {}

    def fake_lab(course, title, req, sections=None, style=None):
        captured["req"] = req
        captured["sections"] = sections
        return {"ok": True, "path": str(tmp / "r.docx")}
    ctrl.writer.lab_report = fake_lab

    def fake_sec(course, title, req, sections=None, facts="", style=None):
        captured["req"] = req
        captured["sections"] = sections
        return {"ok": True, "content": "# t\n\n## 一、实验目的\n\nx\n",
                "path": str(tmp / "r.md"), "error": "", "warnings": []}
    ctrl.writer.sectioned_report = fake_sec
    fetch_calls = []
    ctrl.fetch_materials = lambda task, log=None: fetch_calls.append(1) or ""

    t = Task(task_id="R1", title="计算机网络实践第一次(Protocol Layer) 实践报告",
             course_name="计算机网络实践", task_type=TaskType.LAB_REPORT)
    ctrl.tasks = [t]

    print("== A. 无素材：不编造、给警告 ==")
    box = wait_result(ctrl, lambda on_done: ctrl.gen_lab_report("R1", on_done=on_done))
    res = box.get("res") if box.get("ok") else {}
    check("无素材→prompt 要求占位不编造",
          "（此处需补充" in captured.get("req", ""), captured.get("req", "")[:80])
    check("无素材→警告内容可能空泛",
          any("空泛" in str(w) for w in (res.get("warnings") or [])), res.get("warnings"))
    check("无素材→兜底抓在线附件", fetch_calls == [1], fetch_calls)

    print("== B. 有素材：素材进 prompt ==")
    t.extra = {"materials": "实验步骤：1.配置交换机 VLAN；2.Wireshark 抓包分析 ARP。"}
    fetch_calls.clear()
    box2 = wait_result(ctrl, lambda on_done: ctrl.gen_lab_report("R1", on_done=on_done))
    res2 = box2.get("res") if box2.get("ok") else {}
    check("素材全文进 prompt", "配置交换机 VLAN" in captured.get("req", ""))
    check("prompt 要求据素材撰写且禁虚构",
          "据此撰写" in captured.get("req", "") and "禁止虚构" in captured.get("req", ""))
    check("有素材→不再抓附件、无空泛警告",
          fetch_calls == [] and not any("空泛" in str(w) for w in (res2.get("warnings") or [])),
          (fetch_calls, res2.get("warnings")))

    print("== C. 服务器实验数据并入 ==")
    t.extra = {"materials": "素材A", "server_output": "ping 结果：53ms"}
    box3 = wait_result(ctrl, lambda on_done: ctrl.gen_lab_report("R1", on_done=on_done))
    check("server_output 进 prompt", "ping 结果：53ms" in captured.get("req", ""))

    print("== E. 实验报告真实性红线（禁止编造实测数据）==")
    from plugins.llm.service import LLMClient

    class LCfg:
        prompt_style = "student"
        api_key = "x"
        base_url = "http://x"
        model = "m"
        temperature = 0.7
        timeout = 30
    lc = LLMClient.__new__(LLMClient)
    lc.cfg = LCfg()
    cap2 = {}

    class R:
        text = "x"
        ok = True
        error = ""
    lc._chat = lambda system, user, json_mode=True: cap2.update(system=system, user=user) or R()
    lc.write_lab_report("计算机网络实践", "协议层分析", "要求")
    check("system 含『绝不允许虚构』红线",
          "绝不允许虚构" in cap2.get("system", ""), cap2.get("system", "")[:80])
    check("system 含占位要求", "（此处需补充" in cap2.get("system", ""))
    check("system 明确伪造实验红线", "伪造实验" in cap2.get("system", ""))
    check("system 区分：原理/步骤可写、结果须有据",
          "结果与分析" in cap2.get("system", "") and "原理" in cap2.get("system", ""))
    check("user 结尾再次强调禁止虚构", "禁止虚构具体数据" in cap2.get("user", ""))
    check("生成结果恒附『请核对实测数据』提示",
          any("请核对" in str(w) for w in (res.get("warnings") or [])), res.get("warnings"))
    check("无素材警告仍在",
          any("空泛" in str(w) for w in (res.get("warnings") or [])), res.get("warnings"))

    print("== D. 关联材料：追加合并（补关联不覆盖）+ 部分失败有清单 ==")
    from plugins.document.service import extract_file_cached  # noqa: F401 (ensure import ok)
    fa = tmp / "a.txt"; fa.write_text("材料A内容：分层结构实验", encoding="utf-8")
    fb = tmp / "b.txt"; fb.write_text("材料B内容：抓包步骤", encoding="utf-8")
    fc = tmp / "c.xyz"; fc.write_bytes(b"\x00garbage")
    t.extra = {}
    box4 = wait_result(ctrl, lambda on_done: ctrl.attach_local_materials(
        "R1", [str(fa)], on_done=on_done))
    r4 = box4.get("res") or {}
    check("首次关联成功", r4.get("ok") and "材料A内容" in (t.extra.get("materials") or ""), r4.get("note"))
    box5 = wait_result(ctrl, lambda on_done: ctrl.attach_local_materials(
        "R1", [str(fb), str(fc)], on_done=on_done))
    r5 = box5.get("res") or {}
    mats = t.extra.get("materials") or ""
    check("补关联后旧材料保留（A+B）", "材料A内容" in mats and "材料B内容" in mats, mats[:80])
    check("失败文件有明确原因", any(not d.get("ok") and d.get("error")
                                  for d in r5.get("details", [])), r5.get("details"))
    check("失败文件不进 material_files",
          str(fb) in (t.extra.get("material_files") or [])
          and str(fc) not in (t.extra.get("material_files") or []),
          t.extra.get("material_files"))
    check("note 含累计与合并说明", "累计" in str(r5.get("note", "")), r5.get("note"))
    box6 = wait_result(ctrl, lambda on_done: ctrl.attach_local_materials(
        "R1", [str(fa)], on_done=on_done))
    r6 = box6.get("res") or {}
    check("重试同名已成功文件→跳过不重复",
          mats.count("材料A内容") == (t.extra.get("materials") or "").count("材料A内容")
          and any("跳过" in str(d.get("warn", "")) for d in r6.get("details", [])),
          r6.get("details"))

    # 注意：这里**不能** shutdown 完接着用 ctrl —— `Controller.shutdown()` 现在会
    # 停机并 join 浏览器任务队列（修"退出时闪退"），停机后 `_run` 不再执行任何任务。
    # 原先这行放在这里，G/H/I 段的任务因此全部静默不执行（改到 main() 末尾收尾）。
    print("== G. 自定义提示词 + 输出格式硬约束 ==")
    t.extra = {"materials": "素材A", "user_prompt": "数据用文字叙述不要表格，全文3000字以上"}
    box3 = wait_result(ctrl, lambda on_done: ctrl.gen_lab_report("R1", on_done=on_done))
    req3 = captured.get("req", "")
    check("用户特别要求注入（最高优先级）",
          "我的特别要求" in req3 and "文字叙述" in req3 and "3000" in req3, req3[-200:])
    check("输出格式硬约束进 system（含禁表格）",
          all(x in __import__("plugins.llm.service", fromlist=["x"])._SYSTEM["lab_report"]
              for x in ("Markdown 子集", "绝对禁止表格", "禁止使用")))
    t.extra = {"materials": "素材A"}

    print("== H. 关联材料可修改（移除/清空）==")
    t.extra = {
        "materials": "【材料：a.txt】\n文本A内容\n\n【材料：b.txt】\n文本B内容\n\n【材料：c.txt】\n文本C内容",
        "material_files": ["a.txt", "b.txt", "c.txt"],
    }
    wait_result(ctrl, lambda on_done: ctrl.remove_materials("R1", ["b.txt"], on_done=on_done))
    m4 = (t.extra.get("materials") or "")
    check("文本段剥掉 b.txt",
          "文本B内容" not in m4 and "文本A内容" in m4 and "文本C内容" in m4, m4)
    check("文件记录同步删",
          [os.path.basename(x) for x in (t.extra.get("material_files") or [])] == ["a.txt", "c.txt"],
          t.extra.get("material_files"))
    check("清单正确", [x["file"] for x in ctrl.list_materials(t)] == ["a.txt", "c.txt"],
          ctrl.list_materials(t))
    wait_result(ctrl, lambda on_done: ctrl.remove_materials("R1", [], on_done=on_done))
    check("空列表=全部清空",
          not (t.extra.get("materials") or "") and not (t.extra.get("material_files") or []),
          t.extra)
    t.extra = {"materials": "素材A"}

    print("== I. 模板化（页眉/章节照实验报告模板）==")
    wait_result(ctrl, lambda on_done: ctrl.gen_lab_report("R1", on_done=on_done))
    secs = captured.get("sections") or []
    check("章节=模板六章",
          any("实验目的" in s for s in secs) and any("实验内容与实验步骤" in s for s in secs)
          and any("实验过程与分析" in s for s in secs) and len(secs) == 6, secs)
    hdr = ctrl._header_line("计算机网络实践", t)
    check("页眉自动判断（照模板/线索，不硬编码）",
          "姓名" not in hdr and isinstance(hdr, str), hdr)
    check("判断不出→不写页眉", ctrl._header_line("x", None) == "",
          repr(ctrl._header_line("x", None)))
    t_hdr = Task(task_id="H1", title="x", course_name="c")
    t_hdr.extra = {"materials": "前言\n示例大学实验报告\n一、实验目的"}
    check("材料里的页眉式行→自动判断出",
          ctrl._header_line("c", t_hdr) == "示例大学实验报告",
          ctrl._header_line("c", t_hdr))
    rows = ctrl._info_rows("计算机网络实践", "第一次实验")
    labels = [r[0] for r in rows] + [r[2] for r in rows]
    check("信息表含模板字段",
          all(x in labels for x in ("实验课程", "实验名称", "姓名", "学号", "指导教师")), labels)

    # 收尾：停机（会 join 浏览器任务队列）。位置必须在**所有**用到 ctrl 的检查之后。
    ctrl.shutdown()

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
