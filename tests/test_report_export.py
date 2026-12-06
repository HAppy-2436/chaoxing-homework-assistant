# -*- coding: utf-8 -*-
"""报告交付格式回归：md → 模板排版 Word → 尽力 PDF。

A. 排版 docx：标题/正文/图片内嵌/图注/页眉署名；
B. 图缺失/坏图容错（不出坏文件）；
C. docx_to_pdf 无 Word 不炸（明确提示手动另存）；
D. controller._export_doc 串联（docx 主交付 + pdf 尽力）。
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


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


def main():
    from plugins.lab_report.writer import Writer, docx_to_pdf
    from PIL import Image
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="repexp_"))
    img = tmp / "shot.png"
    im = Image.new("RGB", (400, 240), (240, 240, 240))
    for x in range(0, 400, 8):
        for y in range(0, 240, 8):
            im.putpixel((x, y), (x % 255, y % 255, (x + y) % 255))
    im.save(img)

    w = Writer(None)
    md = tmp / "r.md"
    md.write_text(
        "# 计算机网络实践第一次实验报告\n\n"
        "## 一、实验目的\n\n"
        "理解 TCP 三次握手过程，掌握 Wireshark 抓包分析方法。\n\n"
        "## 二、实验步骤\n\n"
        "1. 安装 Wireshark\n2. 过滤器 tcp port 80\n\n"
        "![三次握手](%s)\n\n"
        "## 三、结果与分析\n\n"
        "见图 1，握手过程完整。\n" % img.as_posix(),
        encoding="utf-8")

    print("== A. 模板排版 docx ==")
    ok, out, msg = w.to_docx_ex(str(md), meta={"header": "张三　学号：2024001　计算机网络实践"})
    check("docx 生成成功", ok and out.endswith(".docx") and os.path.exists(out), (ok, out, msg))
    from docx import Document
    doc = Document(out)
    texts = [p.text for p in doc.paragraphs]
    check("标题在文档里", any("实验报告" in t for t in texts), texts[:3])
    check("正文排版（首行缩进）",
          doc.styles["Normal"].paragraph_format.first_line_indent is not None)
    check("图片内嵌", len(doc.inline_shapes) >= 1, len(doc.inline_shapes))
    check("图注『图 1 …』", any(t.strip().startswith("图 1") for t in texts), texts)
    check("页眉署名", "张三" in (doc.sections[0].header.paragraphs[0].text or ""),
          doc.sections[0].header.paragraphs[0].text)
    check("提示语=按模板排版", "排版" in msg, msg)

    print("== B. 坏图容错 ==")
    md2 = tmp / "r2.md"
    md2.write_text("# t\n\n![x](%s)\n\n正文\n" % (tmp / "no.png").as_posix(), encoding="utf-8")
    ok2, out2, msg2 = w.to_docx_ex(str(md2))
    check("图缺失仍出 docx", ok2 and os.path.exists(out2), (ok2, msg2))
    doc2 = Document(out2)
    check("缺失图有占位说明", any("图片缺失" in p.text for p in doc2.paragraphs))

    print("== C. PDF 容错 ==")
    pok, pp, pmsg = docx_to_pdf(str(tmp / "不存在.docx"))
    check("PDF 失败不炸且给提示", not pok and bool(pmsg), (pok, pmsg))

    print("== D. controller._export_doc 串联 ==")
    from plugins.controller.service import Controller
    ctrl = Controller()
    exp = ctrl._export_doc(str(md), meta={"header": "张三"})
    check("串联产出 docx", bool(exp.get("docx")) and os.path.exists(exp["docx"]), exp)
    check("串联尽量产出 pdf 或说明", exp.get("pdf") or "PDF" in exp.get("msg", ""), exp)
    check("docx 含图片", len(Document(exp["docx"]).inline_shapes) >= 1)
    ctrl.shutdown()

    print("== E. 材料原图进报告（不只 OCR 文字）==")
    from kernel.models import Task
    task = Task(task_id="E1", title="x", course_name="c")
    task.extra = {"material_files": [str(img), str(tmp / "notes.txt")]}
    (tmp / "notes.txt").write_text("纯文字材料", encoding="utf-8")
    warns = ctrl._append_material_images(task, str(md))
    mdt = md.read_text(encoding="utf-8")
    check("材料原图插入 md（含路径）",
          "材料原图" in mdt and img.name in mdt, mdt[-200:])
    check("非图片材料不插", "notes.txt" not in mdt.split("附：材料原图")[-1])
    check("无警告", warns == [], warns)
    ok3, out3, _m3 = ctrl.writer.to_docx_ex(str(md), meta={"header": "张三"})
    if not ok3:
        print("    (to_docx 降级原因：", _m3, ")")
    check("docx 里原图内嵌（≥2 图：结果+材料）",
          ok3 and len(Document(out3).inline_shapes) >= 2,
          len(Document(out3).inline_shapes) if ok3 else out3)

    print("== F. 表格转纯文字（正文杜绝表格） + Markdown 残留清理 ==")
    md3 = tmp / "r3.md"
    md3.write_text(
        "# t\n\n> 这是引用残留\n\n"
        "正文里有 `行内代码`、~~删除线~~、*斜体*、[链接](http://x)\n\n"
        "| 项目 | 数值 |\n|---|---|\n| **包数** | 162 |\n| 时长 | 22.5s |\n",
        encoding="utf-8")
    ok4, out4, _m4 = w.to_docx_ex(str(md3))
    doc4 = Document(out4)
    alltext = "\n".join(p.text for p in doc4.paragraphs)
    check("残留清理（内容在、符号不在）",
          "行内代码" in alltext and "删除线" in alltext and "斜体" in alltext
          and "链接" in alltext and "~~" not in alltext and "`" not in alltext
          and "*" not in alltext and "]" not in alltext.replace("图 1", ""), alltext)
    check("引用行转正文", "这是引用残留" in alltext and ">" not in alltext, alltext)
    check("表格转纯文字（正文零表格）", len(doc4.tables) == 0,
          [len(tb.rows) for tb in doc4.tables])
    check("表格数据进正文（左：右。句式、加粗剥掉）",
          "包数：162" in alltext and "时长：22.5s" in alltext, alltext)
    check("表格无竖线/表头残留", "|" not in alltext and "项目：数值" not in alltext,
          alltext)

    print("== G. 模板页眉抽取 + 信息表 ==")
    from plugins.lab_report.writer import doc_header_text
    hdr_src = tmp / "模板.docx"
    _d0 = Document()
    _d0.sections[0].header.paragraphs[0].text = "实验报告"
    _d0.save(hdr_src)
    check("docx 页眉抽取", doc_header_text(str(hdr_src)) == "实验报告",
          doc_header_text(str(hdr_src)))
    ok5, out5, _m5 = w.to_docx_ex(str(md), meta={
        "header": "实验报告",
        "info_rows": [("实验课程", "计算机网络实践", "年级", ""),
                      ("实验名称", "第一次实验", "姓名", "张三")]})
    check("信息块 docx 生成", ok5, _m5)
    doc5 = Document(out5) if ok5 else None
    _paras5 = "\n".join(p.text for p in doc5.paragraphs) if doc5 else ""
    check("信息块=普通段落（不是表格）",
          doc5 is not None and all("实验课程" not in (t.rows[0].cells[0].text or "")
                                   for t in doc5.tables), _m5)
    check("信息块字段齐（label：value 文本行）",
          "实验课程：计算机网络实践" in _paras5 and "姓名：张三" in _paras5
          and "年级：" in _paras5, _paras5[:200])
    check("无全角空格（U+3000 字体下方框）",
          "\u3000" not in _paras5, repr([c for c in _paras5 if c == "\u3000"][:3]))

    print("== H. 图片去重（同图不重复插）==")
    import shutil
    from kernel.models import Task as _T2
    dup1 = tmp / "dup_a.png"
    dup2 = tmp / "dup_b.png"
    shutil.copy(img, dup1)
    shutil.copy(img, dup2)   # 同内容 3 份、不同文件名
    task2 = _T2(task_id="H2", title="x", course_name="c")
    task2.extra = {"result_shots": [str(img), str(dup1), str(dup2)],
                   "material_files": [str(img)]}
    md4 = tmp / "r4.md"
    md4.write_text("# t\n\n正文\n", encoding="utf-8")
    ctrl._append_shots(task2, str(md4))
    ctrl._append_material_images(task2, str(md4))
    txt4 = md4.read_text(encoding="utf-8")
    check("同内容三份只插一张", txt4.count("![") == 1, txt4)
    im2 = tmp / "other.png"
    Image.new("RGB", (200, 120), (10, 200, 30)).save(im2)
    task2.extra["result_shots"] = [str(img), str(im2)]
    md5 = tmp / "r5.md"
    md5.write_text("# t\n\n正文\n", encoding="utf-8")
    ctrl._append_shots(task2, str(md5))
    ctrl._append_material_images(task2, str(md5))
    txt5 = md5.read_text(encoding="utf-8")
    check("不同图都插（2 张）", txt5.count("![") == 2, txt5)

    print("== I. 全文统一字体（宋体 + Times New Roman）==")
    from docx.oxml.ns import qn as _Q

    def _east(style_or_run):
        try:
            return style_or_run._element.rPr.rFonts.get(_Q("w:eastAsia"))
        except Exception:
            return None
    ok6, out6, _m6 = w.to_docx_ex(str(md), meta={"header": "x"})
    doc6 = Document(out6)
    check("正文=宋体", _east(doc6.styles["Normal"]) == "宋体",
          _east(doc6.styles["Normal"]))
    check("标题=宋体（不混黑体）", _east(doc6.styles["Heading 1"]) == "宋体",
          _east(doc6.styles["Heading 1"]))
    _easts = set()
    for _p in doc6.paragraphs:
        for _r in _p.runs:
            if _r.text.strip():
                _easts.add(_east(_r))
    check("所有正文 run 统一宋体", _easts <= {"宋体"}, _easts)
    _tab_easts = set()
    for _t in doc6.tables:
        for _row in _t.rows:
            for _c in _row.cells:
                for _p in _c.paragraphs:
                    for _r in _p.runs:
                        if _r.text.strip():
                            _tab_easts.add(_east(_r))
    check("表格 run 统一宋体", _tab_easts <= {"宋体"}, _tab_easts)

    print("== J. 模板信息区原格式复制 ==")
    from plugins.lab_report.writer import copy_template_info_block
    tpl = tmp / "实验报告模板.docx"
    _tpl_doc = Document()
    _tpl_doc.add_paragraph("实验报告")   # 顶部标题
    _tpl_doc.add_paragraph("——————————————")               # 分割线
    _tpl_doc.add_paragraph("实验课程：\t年级：\t实验成绩：")
    _tpl_doc.add_paragraph("实验名称：\t姓名：")
    _tpl_doc.add_paragraph("实验编号：\t学号：\t实验日期：")
    _tpl_doc.add_paragraph("一、实验目的")
    _tpl_doc.save(tpl)
    ok7, out7, _m7 = w.to_docx_ex(str(md), meta={"header": "x"})   # 不带自造信息块
    cok, cmsg = copy_template_info_block(str(tpl), out7)
    check("模板头部复制成功（Word 原格式）", cok, cmsg)
    doc7 = Document(out7) if cok else None
    t7 = "\n".join(p.text for p in doc7.paragraphs) if doc7 else ""
    check("信息区原格式进 docx",
          "实验课程：" in t7 and "实验成绩：" in t7 and "学号：" in t7, t7[:200])
    check("顶部标题也拷进来（在信息栏之前）",
          "实验报告" in t7
          and t7.find("实验报告") < t7.find("实验课程："), t7[:200])
    check("分割线一并拷进来", "————" in t7, t7[:200])
    check("信息区不重复", t7.count("实验课程：") == 1, t7.count("实验课程："))
    from kernel.models import Task as _T3
    t3 = _T3(task_id="T3", title="x", course_name="c")
    t3.extra = {"material_files": [str(tpl)]}
    found = ctrl._find_template(t3)
    check("_find_template 从材料认出模板",
          found.replace("\\", "/").endswith("实验报告模板.docx"), found)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
