# -*- coding: utf-8 -*-
"""报告流水线测试：框架定死 + AI 只填肉。
1. 分章纯文本写作（并行≤3）+ 逐章校订 + 失败占位/回退；
2. 章节归位：### 小节并回所属章节（不再甩到文末）；
3. [表格]→纯文字句子（正文杜绝表格）；Markdown 残留不进 Word；
4. 格式体检 audit_docx。"""
from __future__ import annotations
import os
import sys
import time
import json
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
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)) if detail and not cond else ""))


class FakeLLM:
    """并发探针版假 LLM：记录同时在跑的调用数。"""

    def __init__(self, fail_chapters=(), delay=0.25):
        self.fail = set(fail_chapters)
        self.delay = delay
        self.lock = threading.Lock()
        self.cur = 0
        self.max_cur = 0
        self.calls = []

    def _enter(self, tag):
        with self.lock:
            self.cur += 1
            self.max_cur = max(self.max_cur, self.cur)
            self.calls.append(tag)

    def _exit(self):
        with self.lock:
            self.cur -= 1

    def write_lab_section(self, course, title, chapter, materials,
                          facts="", style=None):
        self._enter(("write", chapter))
        try:
            time.sleep(self.delay)
            if chapter in self.fail:
                class R:
                    ok, text, raw, error = False, "", "", "炸了"
                return R()
            class R:
                ok = True
                error = ""
                text = ("这是%s的正文第一段。\n\n这是第二段，带点具体数据 1024 字节。\n"
                        % chapter)
                raw = text
            return R()
        finally:
            self._exit()

    def polish_lab_section(self, course, title, chapter, draft,
                           facts="", style=None):
        self._enter(("polish", chapter))
        try:
            time.sleep(self.delay / 2)
            class R:
                ok = True
                error = ""
                text = "【校订】" + draft
                raw = text
            return R()
        finally:
            self._exit()


def main():
    from docx import Document
    from docx.shared import Pt
    from plugins.controller.service import Controller
    from plugins.lab_report.writer import (render_exemplar, audit_docx,
                                     _split_md_sections, _md_chunk_items)
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="pipeline_"))

    print("== A. 分章流水线（并行≤3）+ 逐章校订 + 失败兜底 ==")
    from plugins.lab_report.writer import Writer
    w = Writer(FakeLLM())
    secs = ["一、实验目的", "二、实验内容与实验步骤", "三、实验环境",
            "四、实验过程与分析", "五、实验结果总结", "六、附录"]
    out_r = w.sectioned_report("计算机网络实践", "第一次实验报告",
                               "实验要求：抓包分析", sections=secs)
    md = out_r.get("content", "")
    check("6 章全部写出且顺序正确",
          all(md.find("## %s" % s) >= 0 for s in secs)
          and md.index("## 二、") > md.index("## 一、"), md[:200])
    check("每章都过了校订（去 AI 腔）", md.count("【校订】") == 6, md[:400])
    check("并行上限 3（实测峰值）", w.llm.max_cur <= 3 and w.llm.max_cur >= 2,
          "max=%d" % w.llm.max_cur)
    check("总调用 = 6 写 + 6 校订", len(w.llm.calls) == 12, str(w.llm.calls))

    # 回归：真实的 LLMResult **没有 .text**（只有 ok/data/confidence/raw/error）。
    # 旧实现取校订结果用的是 getattr(p,"text","")，真实客户端下恒为空 →
    # 校订稿被静默丢弃；而上面那些假对象带 .text，所以坏的代码照样过测试。
    # 这里用真实类型再跑一遍，把这条钉死。
    from plugins.llm.service import LLMResult

    class RealShapeLLM:
        def write_lab_section(self, course, title, chapter, materials,
                              facts="", style=None):
            return LLMResult(ok=True, raw="【草稿】" + chapter)

        def polish_lab_section(self, course, title, chapter, draft,
                               facts="", style=None):
            return LLMResult(ok=True, raw="【校订】" + chapter)

    md_real = Writer(RealShapeLLM()).sectioned_report(
        "课", "题", "要求", sections=secs[:3]).get("content", "")
    check("真实 LLMResult（无 .text）时校订稿被采用",
          md_real.count("【校订】") == 3 and "【草稿】" not in md_real, md_real[:200])

    w2 = Writer(FakeLLM(fail_chapters=["三、实验环境"]))
    out2 = w2.sectioned_report("课", "题", "要求", sections=secs, retry_wait=0)
    check("单章失败→占位待补+警告",
          "（此处需补充：本章内容）" in out2.get("content", "")
          and any("三、实验环境" in x for x in out2.get("warnings", [])),
          str(out2.get("warnings")))

    # 回归：章级补写（观察→纠正）。首轮被瞬时限流打掉的章节，降并发串行补写
    # 应该救回来——以前它只会永久留一个「（此处需补充）」占位交上去。
    class FlakyLLM:
        def __init__(self):
            self.seen = {}

        def write_lab_section(self, course, title, chapter, materials,
                              facts="", style=None):
            self.seen[chapter] = self.seen.get(chapter, 0) + 1
            if chapter == "三、实验环境" and self.seen[chapter] == 1:
                return LLMResult(ok=False, error="触发瞬时限流（并发/RPM 超了）")
            return LLMResult(ok=True, raw="正文-" + chapter)

        def polish_lab_section(self, course, title, chapter, draft,
                               facts="", style=None):
            return LLMResult(ok=True, raw=draft)

    out_fl = Writer(FlakyLLM()).sectioned_report("课", "题", "要求",
                                                 sections=secs, retry_wait=0)
    _fl = out_fl.get("warnings") or []
    check("首轮失败的章节被串行补写救回（不再留占位）",
          "（此处需补充" not in out_fl.get("content", "")
          and any("补写成功" in w for w in _fl), str(_fl))
    check("补写成功后不再误报该章失败",
          not any(("三、实验环境" in w and "失败" in w) for w in _fl), str(_fl))

    print("== A2. 实测数据核对（audit_facts：只报缺失，不报疑似编造）==")
    from plugins.lab_report.writer import audit_facts
    probe = tmp / "facts_probe.docx"
    _dd = Document()
    _dd.add_paragraph("本次实验在 Ubuntu 24.04.4 LTS 上完成，"
                      "eth0 地址为 172.29.227.5，程序输出 Hello, World!")
    _dd.save(str(probe))
    fa = audit_facts(str(probe), {
        "os": {"value": "Ubuntu 24.04.4 LTS", "display": "Ubuntu 24.04.4 LTS", "error": ""},
        "ip": {"value": "172.29.227.5", "display": "172.29.227.5", "error": ""},
        "mac": {"value": "aa:bb:cc:dd:ee:ff", "display": "aa:bb:cc:dd:ee:ff", "error": ""},
        "bad": {"value": "", "display": "", "error": "没提取到"},
    })
    check("核对出未写进报告的实测值（提取失败的项不参与核对）",
          fa["total"] == 3 and fa["missing"] == ["aa:bb:cc:dd:ee:ff"], fa)
    check("实测值全都写进报告时 ok=True",
          audit_facts(str(probe), {
              "os": {"display": "Ubuntu 24.04.4 LTS", "value": "", "error": ""}})["ok"],
          "should be True")
    check("没有实验数据时不误报（total=0）",
          audit_facts(str(probe), {})["total"] == 0)

    # 回归：单个 ~ 是**合法字符**（gcc 版本号 13.3.0-6ubuntu2~24.04.1 里就有），
    # 曾经被当作 Markdown 残留剥掉 → 报告里版本号变成 6ubuntu224.04.1，
    # 实测数据核对因此报"未引用"。删除线标记仍要清掉。
    from plugins.lab_report.writer import _clean_md_text
    _v = _clean_md_text("gcc (Ubuntu 13.3.0-6ubuntu2~24.04.1) 13.3.0")
    check("单个 ~ 不被当成 Markdown 残留剥掉", "6ubuntu2~24.04.1" in _v, _v)
    check("~~删除线~~ 与落单 ~~ 仍被清掉",
          _clean_md_text("~~删掉~~保留") == "删掉保留"
          and _clean_md_text("落单的~~残留") == "落单的残留",
          "%r / %r" % (_clean_md_text("~~删掉~~保留"), _clean_md_text("落单的~~残留")))
    w3 = Writer(FakeLLM(fail_chapters=secs))
    out3 = w3.sectioned_report("课", "题", "要求", sections=secs)
    check("全部失败→ok=False（走整篇回退）",
          not out3.get("ok") and out3.get("warnings"), str(out3))

    from plugins.llm.service import section_hint
    check("章节写作要点按名匹配（学科自适应）",
          "分条列点" in section_hint("一、实验目的")
          and "命令" in section_hint("实验步骤")
          and section_hint("思考题") != section_hint("实验结论"), "")

    print("== B. 章节归位：### 小节不许打乱框架 ==")
    title, ss = _split_md_sections(
        "# 标题\n\n## 一、实验目的\n目的正文。\n\n"
        "## 二、实验内容与实验步骤\n\n### 2.1 实验内容\n小节正文A。\n\n"
        "### 2.2 实验步骤\n小节正文B。\n\n## 三、实验环境\n环境正文。\n")
    check("只按 ## 拆出 3 章", [h for h, _ in ss] == ["一、实验目的",
                                              "二、实验内容与实验步骤",
                                              "三、实验环境"], str(ss))
    check("### 小节并回所属章节（不再独立成章）",
          any("小节正文A。" in l for l in ss[1][1])
          and any("小节正文B。" in l for l in ss[1][1]), str(ss[1][1]))
    items = _md_chunk_items(ss[1][1])
    check("小节标题→普通段落（内容不丢）",
          any(it[0] == "t" and "2.1" in it[1] for it in items), str(items))

    print("== C. [表格] → 纯文字（正文杜绝表格）；残留符号不进 Word ==")
    tpl = tmp / "范本.docx"
    _t = Document()
    _t.add_paragraph("计算机网络实践第一次实验报告")
    _t.add_paragraph("实验课程：计算机网络实践\t年级：2022级\t实验成绩：95")
    _t.add_paragraph("实验名称：旧名称\t姓名：李四\t")
    _t.add_paragraph("实验编号：1\t学号：222\t实验日期：2025-01-01")
    _t.add_paragraph("一、实验目的")
    _c1 = _t.add_paragraph("同学的实验目的正文，写得比较长一些用于规模判定。")
    _c1.paragraph_format.space_before = Pt(6)
    _t.add_paragraph("二、实验内容与实验步骤")
    _t.add_paragraph("同学的实验步骤正文，同样写得比较长一些用于规模判定。")
    _t.add_paragraph("三、实验环境")
    _t.add_paragraph("同学的实验环境正文，同样写得比较长一些用于规模判定。")
    _t.save(tpl)
    md_c = tmp / "body.md"
    md_c.write_text(
        "# 计算机网络实践第一次实验报告\n\n"
        "## 一、实验目的\n\n新目的段落一。\n\n"
        "## 二、实验内容与实验步骤\n\n"
        "新步骤段落。\n\n"
        "[表格]\n项目 | 数值\n帧数 | 300\n字节数 | 149884\n[/表格]\n\n"
        "## 三、实验环境\n\n**加粗**残留清理：`code` 也清掉。\n",
        encoding="utf-8")
    out = tmp / "out.docx"
    ok, msg = render_exemplar(str(tpl), str(out), str(md_c),
                              {"实验课程": "计算机网络实践", "实验名称": "第一次",
                               "姓名": "张三", "学号": "00000000"})
    check("渲染成功", ok, msg)
    d = Document(out)
    t = "\n".join(p.text for p in d.paragraphs)
    for tb in d.tables:
        for row in tb.rows:
            t += "\n" + " | ".join(cc.text for cc in row.cells)
    check("内容各归其章（不再甩到文末）",
          t.index("新步骤段落。") > t.index("二、实验内容与实验步骤")
          and t.index("新步骤段落。") < t.index("三、实验环境"), t)
    check("正文零表格（[表格]转纯文字，不再生成 Word 表格）",
          len(d.tables) == 0, str([len(tb.rows) for tb in d.tables]))
    check("表格数据转成文字句（左：右。）",
          "帧数：300" in t and "字节数：149884" in t, t)
    check("Markdown 残留不进 Word（** ` 清掉）",
          "**" not in t and "`" not in t and "[表格]" not in t, t)
    check("范本他人信息零残留 + 新信息就位",
          all(x not in t for x in ("李四", "222", "2022级", "95"))
          and all(x in t for x in ("姓名：张三", "学号：00000000")), t)
    _p1 = next((p for p in d.paragraphs if "新目的段落一。" in p.text), None)
    check("正文段落间距整段复用范本", _p1 is not None
          and _p1.paragraph_format.space_before == Pt(6), "")

    print("== D. 格式体检 audit_docx ==")
    aok, issues = audit_docx(str(out),
                             fill={"实验课程": "计算机网络实践", "姓名": "张三",
                                   "学号": "00000000", "实验名称": "第一次"})
    check("干净产出→体检通过或仅提示占位",
          not any("残留" in x or "未按资料填上" in x for x in issues),
          str(issues))
    md_bad = tmp / "bad.md"
    md_bad.write_text(
        "# 标题\n\n## 一、实验目的\n\n[表格] 残留标记\n\n## 二、实验原理\n\n"
        "2.1 自造小节\n\n结果 #异常 也留着。\n\n## 三、实验环境\n\n（此处需补充：IP）\n",
        encoding="utf-8")
    out2 = tmp / "bad.docx"
    from plugins.lab_report.writer import Writer
    w = Writer(None)
    ok2, p2, _m2 = w.to_docx_ex(str(md_bad), str(out2))
    aok2, issues2 = audit_docx(p2, fill={"姓名": "张三"})
    s2 = "；".join(issues2)
    check("体检抓到残留符号", "残留排版符号" in s2, s2)
    check("体检抓到自造小节标题", "自造小节" in s2, s2)
    check("体检抓到缺填信息栏", "姓名" in s2, s2)
    check("体检抓到占位符", "占位" in s2, s2)

    # 回归：正文里的**合法** # 与 * 不该被当成 Markdown 残留。
    # 实测踩过：AI 把 C 源码提成"事实"进了报告，旧的 `[*#`~]` 一律误报 12 处。
    _code = tmp / "code_probe.docx"
    _dc = Document()
    _dc.add_paragraph("#include <stdio.h>")
    _dc.add_paragraph("int main(){ printf(\"%d\", a * b); return 0; }")
    _dc.save(str(_code))
    _ok2, _is2 = audit_docx(str(_code), fill={"姓名": "张三", "学号": "00000000"})
    check("正文里的 C 代码（#include / a * b）不误报残留符号",
          not any("残留排版符号" in x for x in _is2), _is2)

    _md = tmp / "md_probe.docx"
    _dm = Document()
    _dm.add_paragraph("这里有**加粗**残留和 `反引号` 残留")
    _dm.save(str(_md))
    _ok3, _is3 = audit_docx(str(_md), fill={"姓名": "张三", "学号": "00000000"})
    check("真正的 Markdown 残留仍被抓到",
          any("残留排版符号" in x for x in _is3), _is3)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + "、".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
