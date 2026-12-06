# -*- coding: utf-8 -*-
"""实验报告三问题回归（用户反馈）：
1. 图片插入失败——范本模式文末补章节（附：实验结果截图/材料原图）时
   图片必须**真插进 Word**，绝不留『[图片: …]』文字占位；
2. 正文杜绝表格——[表格] 块/| 行表一律转纯文字句子（描述图片的图直接插图，
   分析类写成文字），生成的正文里不允许出现任何 Word 表格；
3. 位置靠后的正文错误加粗——范本载体段落的加粗不许传染给替换正文
   （正文 run 一律非加粗；章节标题加粗属正常）。
"""
from __future__ import annotations
import sys
import pathlib
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)) if detail and not cond else ""))


def make_png(p: pathlib.Path):
    """最小合法 PNG（1x1）。"""
    import base64
    data = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
    p.write_bytes(data)
    return p


def build_sample(path: pathlib.Path):
    """范本：后段（二、实验结果总结）载体段落首个 run **带加粗**——
    旧版整段复用会把加粗传染给该章及文末所有替换正文。"""
    from docx import Document
    from docx.shared import Pt
    d = Document()
    pt = d.add_paragraph("计算机网络实践第一次实验报告")
    pt.runs[0].bold = True
    pt.runs[0].font.size = Pt(16)
    d.add_paragraph("实验课程：计算机网络实践\t年级：2022级\t实验成绩：95")
    d.add_paragraph("实验名称：旧名称\t姓名：李四\t")
    d.add_paragraph("实验编号：1\t学号：222\t实验日期：2025-01-01")
    d.add_paragraph("一、实验目的").runs[0].bold = True
    d.add_paragraph("同学写的实验目的正文，写得比较长一些用于规模判定。")
    d.add_paragraph("二、实验结果总结").runs[0].bold = True
    p = d.add_paragraph()
    r = p.add_run("结果记录：")          # 加粗起手（传染源）
    r.bold = True
    p.add_run("同学写的正文内容，写得比较长一些用于规模判定。")
    d.save(path)


def main():
    from docx import Document
    from plugins.lab_report.writer import render_exemplar, _md_chunk_items
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="repfix_"))
    png1 = make_png(tmp / "s1.png")
    png2 = make_png(tmp / "s2.png")
    tpl = tmp / "范本.docx"
    build_sample(tpl)

    md = tmp / "body.md"
    md.write_text(
        "# 计算机网络实践第一次实验报告\n\n"
        "## 一、实验目的\n\n新目的段落。\n\n"
        "## 二、实验结果总结\n\n"
        "我观测到的第一段结果。\n\n"
        "第二段分析也是正文。\n\n"
        "[表格]\n项目 | 数值\n帧数 | 300\n字节数 | 149884\n[/表格]\n\n"
        "| 帧号 | 方向 |\n|---|---|\n| 14 | 本机到服务器 |\n\n"
        "## 附：实验结果截图\n\n"
        "![实验结果](%s)\n\n![实验结果](%s)\n" % (png1.as_posix(), png2.as_posix()),
        encoding="utf-8")
    out = tmp / "out.docx"
    ok, msg = render_exemplar(str(tpl), str(out), str(md),
                              {"实验课程": "计算机网络实践", "实验名称": "第一次",
                               "姓名": "张三", "学号": "00000000"})
    check("渲染成功", ok, msg)
    d = Document(out)
    text = "\n".join(p.text for p in d.paragraphs)

    print("== 1. 图片真插（文末补章节也不许留文字占位）==")
    check("两张截图都内嵌", len(d.inline_shapes) >= 2, len(d.inline_shapes))
    check("无『[图片: …]』文字占位", "[图片" not in text, text)
    check("无『[图片缺失/失败』占位", "图片缺失" not in text and "图片插入失败" not in text,
          text)

    print("== 2. 正文杜绝表格（转纯文字）==")
    check("正文零 Word 表格（范本也不带表）", len(d.tables) == 0,
          [len(tb.rows) for tb in d.tables])
    check("[表格] 块转文字句", "帧数：300" in text and "字节数：149884" in text, text)
    check("| 行表转文字句（首行不丢）", "帧号：14" in text and "方向：本机到服务器" in text,
          text)
    check("无 [表格] 记号/竖线残留", "[表格]" not in text and "|" not in text, text)

    print("== 3. 正文不错误加粗（载体加粗不传染）==")

    def _bold_body(t):
        out = []
        for p in d.paragraphs:
            s = (p.text or "").strip()
            if s and t in s:
                out.append([r.bold for r in p.runs])
        return out
    for frag in ("我观测到的第一段结果。", "第二段分析也是正文。",
                 "帧数：300。", "方向：本机到服务器。"):
        bs = _bold_body(frag)
        check("「%s」不加粗" % frag[:12], bs and all(b is not True for b in bs[0]), bs)
    check("章节标题保留加粗（正常）",
          any(r.bold for p in d.paragraphs if "二、实验结果总结" in p.text
              for r in p.runs), "")
    check("补出的章节标题加粗（正常）",
          any(r.bold for p in d.paragraphs if "附：实验结果截图" in p.text
              for r in p.runs), "")

    print("== 附：图片缺失时给『[图片缺失]』占位且不崩 ==")
    md2 = tmp / "body2.md"
    md2.write_text(
        "# 计算机网络实践第一次实验报告\n\n"
        "## 一、实验目的\n\n新目的段落。\n\n"
        "## 二、实验结果总结\n\n正文。\n\n"
        "## 附：实验结果截图\n\n![实验结果](%s)\n" % (tmp / "gone.png").as_posix(),
        encoding="utf-8")
    out2 = tmp / "out2.docx"
    ok2, msg2 = render_exemplar(str(tpl), str(out2), str(md2),
                                {"姓名": "张三", "学号": "00000000"})
    check("缺图不崩", ok2, msg2)
    if ok2:
        t2 = "\n".join(p.text for p in Document(out2).paragraphs)
        check("缺图给『[图片缺失]』占位", "图片缺失" in t2, t2)

    print("== 附：_md_chunk_items 不再产出表格项 ==")
    items = _md_chunk_items(
        ["[表格]", "项目 | 数值", "帧数 | 300", "[/表格]", "",
         "| A | B |", "|---|---|", "| 1 | 2 |"])
    check("只出纯文本/图片项", all(it[0] in ("t", "img") for it in items), str(items))
    check("首行不丢（旧版 | 表首行被吞）",
          any("A：1" in it[1] for it in items if it[0] == "t"), str(items))

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + "、".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
