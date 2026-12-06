# -*- coding: utf-8 -*-
"""实验报告格式回归（模板对齐专项，2026-02）：

痛点：生成报告与关联文件里的模板格式不符——标题栏不一致、标题用了蓝色字体、
字体偏大。本文件钉死修复：
A. 标题样式强制黑色 + 受控字号（Title ≤16pt，Heading 蓝色主题色必须清掉）；
B. 有模板时正文不重复出大标题（skip_title）；
C. `#### ` 小节进 Heading 3（不再掉成正文）；
D. copy_info：信息区识别（字段别名）+ 模板留空字段自动填值 + 不抄模板正文；
E. _template_sections：章节骨架从模板逐字提取；
F. _match_template_library：学科模板库按文件名匹配 + 通用兜底；
G. _looks_like_report_template / _fill_from_rows。
"""
from __future__ import annotations
import os
import sys
import json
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
    from docx import Document
    from docx.oxml.ns import qn
    from docx.shared import RGBColor
    from plugins.lab_report.writer import Writer, copy_template_info_block
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="tplfmt_"))
    w = Writer(None)

    md = tmp / "r.md"
    md.write_text(
        "# 计算机网络实践第一次实验报告\n\n"
        "## 一、实验目的\n\n理解 TCP 三次握手。\n\n"
        "### （一）小节标题\n\n小节内容。\n\n"
        "#### 四级小节\n\n四级内容。\n\n"
        "正文一段。\n",
        encoding="utf-8")

    def _color_info(style):
        rpr = style._element.get_or_add_rPr()
        c = rpr.find(qn("w:color"))
        if c is None:
            return (None, [])
        return (str(c.get(qn("w:val"))),
                [c.get(qn("w:" + a)) for a in ("themeColor", "themeTint", "themeShade")])

    print("== A. 标题黑色 + 字号受控 ==")
    ok, out, msg = w.to_docx_ex(str(md), meta={"header": "x"})
    check("docx 生成", ok, msg)
    doc = Document(out)
    for name in ("Title", "Heading 1", "Heading 2", "Heading 3"):
        st = doc.styles[name]
        val, themes = _color_info(st)
        check("%s 颜色=黑且无主题色" % name,
              st.font.color.rgb == RGBColor(0, 0, 0) and val == "000000"
              and not any(themes), (st.font.color.rgb, val, themes))
        sz = st.font.size.pt if st.font.size else 0
        check("%s 字号 ≤16pt（不再是 26pt 大字）" % name, sz <= 16, sz)
    check("Title=16pt（三号）", doc.styles["Title"].font.size.pt == 16,
          doc.styles["Title"].font.size.pt)
    _bad_runs = []
    for p in doc.paragraphs:
        if (p.style.name or "").startswith(("Heading", "Title")):
            for r in p.runs:
                if r.text.strip() and r.font.color.rgb != RGBColor(0, 0, 0):
                    _bad_runs.append((r.text[:10], r.font.color.rgb))
    check("标题 run 级颜色也是黑色", not _bad_runs, _bad_runs)

    print("== B. 有模板时正文不重复出大标题 ==")
    ok2, out2, _m2 = w.to_docx_ex(str(md), meta={"header": "x", "skip_title": True})
    doc2 = Document(out2) if ok2 else None
    t2 = [p.text for p in doc2.paragraphs] if doc2 else []
    check("大标题被跳过", ok2 and not any("第一次实验报告" in t for t in t2), t2[:5])
    check("章节标题仍在", any("一、实验目的" in t for t in t2), t2[:5])
    ok3, out3, _m3 = w.to_docx_ex(str(md), meta={"header": "x"})
    t3 = [p.text for p in Document(out3).paragraphs]
    check("不带 skip_title 时大标题保留", any("第一次实验报告" in t for t in t3), t3[:5])

    print("== C. #### 小节进 Heading 3 ==")
    lvl4 = [p for p in doc.paragraphs if p.text.strip() == "四级小节"]
    check("四级小节=Heading 3", bool(lvl4)
          and lvl4[0].style.name == "Heading 3",
          lvl4[0].style.name if lvl4 else None)

    print("== D. copy_info：别名识别 + 留空字段填值 ==")
    tpl = tmp / "大学物理实验模板.docx"
    _t = Document()
    _t.add_paragraph("XX大学大学物理实验报告")     # 顶部标题
    _t.add_paragraph("——————————————")          # 分割线
    _t.add_paragraph("课程名称：\t姓名：")         # 字段叫法：课程名称（别名）
    _t.add_paragraph("实验名称：\t学号：")
    _t.add_paragraph("实验成绩：")
    _t.add_paragraph("一、实验目的")               # 章节边界（模板正文不得抄入）
    _t.add_paragraph("这是模板正文，绝不能进报告。")
    _t.save(tpl)
    body = tmp / "body.md"
    body.write_text("# 临时大标题\n\n## 一、实验目的\n\n正文内容。\n",
                    encoding="utf-8")
    ok4, out4, _m4 = w.to_docx_ex(str(body))
    cok, cmsg = copy_template_info_block(
        str(tpl), out4,
        fill={"实验课程": "大学物理", "实验名称": "单摆测重力加速度",
              "姓名": "张三", "学号": "2024001", "实验成绩": ""})
    check("模板标题栏复制成功", cok, cmsg)
    doc4 = Document(out4)
    t4 = "\n".join(p.text for p in doc4.paragraphs)
    check("别名字段填值（课程名称：← 实验课程）",
          "课程名称：大学物理" in t4, t4[:300])
    check("已知字段填值（姓名/学号/实验名称）",
          "姓名：张三" in t4 and "学号：2024001" in t4
          and "实验名称：单摆测重力加速度" in t4, t4[:300])
    check("未知字段留空（实验成绩：不瞎填）",
          any(p.text.strip() == "实验成绩：" for p in doc4.paragraphs), t4[:300])
    check("不抄模板正文", "这是模板正文" not in t4, t4[-200:])
    check("顶部标题在信息栏之前",
          t4.find("XX大学大学物理实验报告") < t4.find("课程名称：") >= 0, t4[:200])
    check("信息区不重复", t4.count("课程名称：") == 1, t4.count("课程名称："))

    print("== E. 章节骨架从模板逐字提取 ==")
    from plugins.controller.service import Controller
    sec_tpl = tmp / "三章模板.docx"
    _t3 = Document()
    _t3.add_paragraph("实验课程：\t姓名：")
    _t3.add_paragraph("一、实验目的")
    _t3.add_paragraph("二、实验原理")
    _t3.add_paragraph("三、实验环境")
    _t3.save(sec_tpl)
    secs = Controller._template_sections(str(sec_tpl))
    check("提取模板章节（逐字）",
          secs == ["一、实验目的", "二、实验原理", "三、实验环境"], secs)
    no_sec_tpl = tmp / "无章节模板.docx"
    _t2 = Document()
    _t2.add_paragraph("实验课程：\t姓名：")
    _t2.add_paragraph("一、实验目的")
    _t2.save(no_sec_tpl)
    check("认不出章节返回空（<3 章不硬凑）",
          Controller._template_sections(str(no_sec_tpl)) == [],
          Controller._template_sections(str(no_sec_tpl)))

    print("== F. 学科模板库匹配 ==")
    lib = tmp / "lib"
    lib.mkdir(exist_ok=True)
    (lib / "计算机网络.docx").write_bytes(b"x")
    (lib / "大学物理.docx").write_bytes(b"x")
    (lib / "通用.docx").write_bytes(b"x")
    Controller._template_lib_dir = staticmethod(lambda: str(lib))
    hit = Controller._match_template_library("计算机网络实践", "第一次实验报告")
    check("按课程名命中学科模板",
          hit.replace("\\", "/").endswith("计算机网络.docx"), hit)
    hit2 = Controller._match_template_library("形势与政策课", "论文")
    check("命不中用通用模板", hit2.replace("\\", "/").endswith("通用.docx"), hit2)
    Controller._template_lib_dir = staticmethod(lambda: str(tmp / "空目录"))
    check("库为空返回空串", Controller._match_template_library("x", "y") == "")

    print("== G. 模板识别 + 信息表填值映射 ==")
    check("信息区文档=模板",
          Controller._looks_like_report_template("实验课程：\t姓名：\n一、实验目的"))
    check("普通文档≠模板",
          not Controller._looks_like_report_template("这是一份普通讲义，没有信息栏。"))
    fills = Controller._fill_from_rows([("实验课程", "计网", "年级", ""),
                                        ("实验名称", "第一次", "姓名", "张三")])
    check("_fill_from_rows 只留已知值",
          fills == {"实验课程": "计网", "实验名称": "第一次", "姓名": "张三"}, fills)

    print("== H. 软件内『报告模板』按钮（GUI 管理，不必进文件夹）==")
    import os as _os
    _os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    _app = QApplication.instance() or QApplication([])
    from ui.template_dialog import TemplateDialog
    lib2 = tmp / "lib2"
    dlg = TemplateDialog(lib_dir=str(lib2))
    src_tpl = tmp / "计算机网络实验报告模板.docx"
    Document().save(src_tpl)
    iok, imsg = dlg.import_file(str(src_tpl), "计算机网络")
    check("导入模板进库并按关键词命名",
          iok and (lib2 / "计算机网络.docx").exists(), imsg)
    check("列表能看到模板", "计算机网络.docx" in dlg.list_templates(),
          dlg.list_templates())
    rok, rmsg = dlg.rename("计算机网络.docx", "计网")
    check("改匹配关键词（重命名）",
          rok and (lib2 / "计网.docx").exists() and not (lib2 / "计算机网络.docx").exists(),
          rmsg)
    gok, gmsg = dlg.rename("计网.docx", "通用")
    check("设为通用模板", gok and (lib2 / "通用.docx").exists(), gmsg)
    vok, vmsg = dlg.remove("通用.docx")
    check("移除模板", vok and not (lib2 / "通用.docx").exists(), vmsg)
    check("非法关键词被拒", not dlg.import_file(str(src_tpl), "  ")[0])
    _src_win = (ROOT / "ui" / "main_window.py").read_text(encoding="utf-8")
    check("主窗口不再有『报告模板』入口（报告类改版）",
          "cmd:_m_templates" not in _src_win)
    check("工具栏不再有登录/扫描按钮（自动化已覆盖）",
          "self.btn_login" not in _src_win and "self.btn_scan" not in _src_win)
    check("手动入口保留（排障留通道；改版后并入『作业』菜单）",
          "登录超星（手动）" in _src_win and "扫描作业" in _src_win)

    print("== I. 真实模板行：脚本填信息栏，AI 只写正文 ==")
    tpl_u = tmp / "计网模板.docx"
    _tu = Document()
    _tu.add_paragraph("实验报告")
    _tu.add_paragraph("实验课程：计算机网络实践\t年级：\t实验成绩：")  # 预填的课程名
    _tu.add_paragraph("实验名称：\t姓名：\t")
    _tu.add_paragraph("实验编号：\t学号：\t实验日期：")
    _tu.add_paragraph("指导教师：")
    _tu.add_paragraph("组号：\t实验时间：")
    _tu.add_paragraph("一、实验目的")
    _tu.save(tpl_u)
    body_u = tmp / "body_u.md"
    body_u.write_text(
        "# 计算机网络实践第一次实验报告\n\n"          # 大标题（模板标题栏负责，应被删）
        "姓名：张三　学号：2024001\n\n"                # AI 越权信息行（应被删）
        "实验名称：第一次实验\n\n"                     # 同上
        "## 一、实验目的\n\n理解 TCP 三次握手。\n",
        encoding="utf-8")
    fields_u = {"实验课程": "计算机网络实践", "实验名称": "第一次实验",
                "姓名": "张三", "学号": "2024001", "年级": "2024级",
                "指导教师": "李老师", "实验日期": "2026-02-28"}
    ok9, out9, _m9 = w.to_docx_ex(str(body_u),
                                  meta={"header": "x", "skip_title": True,
                                        "info_fill": fields_u})
    cok9, cmsg9 = copy_template_info_block(str(tpl_u), out9, fill=fields_u)
    check("真实模板标题栏复制+填值成功", ok9 and cok9, (cok9, cmsg9))
    t9 = "\n".join(p.text for p in Document(out9).paragraphs)
    check("预填字段不动（实验课程）",
          "实验课程：计算机网络实践" in t9, t9[:300])
    check("姓名/学号/实验日期/指导教师/年级 全部脚本填上",
          all(x in t9 for x in ("姓名：张三", "学号：2024001",
                               "实验日期：2026-02-28", "指导教师：李老师",
                               "年级：2024级")), t9[:400])
    check("实验名称填上", "实验名称：第一次实验" in t9, t9[:400])
    check("无来源字段留空（实验成绩/实验编号/组号/实验时间）",
          all(x in t9 for x in ("实验成绩：", "实验编号：", "组号：", "实验时间：")),
          t9[:400])
    check("留空清单回显（待手填）",
          "留空待手填" in cmsg9 and "实验成绩" in cmsg9 and "组号" in cmsg9, cmsg9)
    check("AI 大标题不重复出", "计算机网络实践第一次实验报告" not in t9, t9[:300])
    check("AI 越权信息行被清除",
          "学号：2024001\n" not in t9 + "\n" and "实验名称：第一次实验\n\n" not in t9
          and t9.count("姓名：") == 1, t9)
    check("正文保留", "理解 TCP 三次握手。" in t9, t9[-200:])

    from plugins.controller.service import Controller as _C2
    _f2 = _C2._profile_fields("计算机网络实践", "第一次实验")
    check("_profile_fields 是信息栏唯一填值源（字段全、课程/名称来自任务）",
          _f2.get("实验课程") == "计算机网络实践"
          and _f2.get("实验名称") == "第一次实验"
          and all(k in _f2 for k in ("姓名", "学号", "年级", "指导教师",
                                    "实验日期", "实验时间", "班级", "学院")), _f2)

    print("== J. 模板结构变体：表格/空格标签/手动换行 全覆盖 ==")
    fill_j = {"实验名称": "第一次实验", "姓名": "张三", "学号": "00000000",
              "年级": "2025级", "指导教师": "章玥", "实验日期": "2026-09-28",
              "实验时间": "2026-09-28 17:44"}

    def _expect_filled(name, docx_path, values, blanks_must):
        t = "\n".join(p.text for p in Document(docx_path).paragraphs)
        for tb in Document(docx_path).tables:
            for row in tb.rows:
                t += "\n" + " | ".join(c.text for c in row.cells)
        check(name + "：字段全填上", all(v in t for v in values), t[:300])
        check(name + "：留空清单准确",
              all(b in _msg for b in blanks_must) and "姓名" not in _msg
              and "指导教师" not in _msg, _msg)

    # J1 表格网格（学校模板常见；空单元格是独立空段落——曾把填值范围截到第一行）
    tpl_j1 = tmp / "模板_表格.docx"
    _t1 = Document()
    _t1.add_paragraph("实验报告")
    _tb = _t1.add_table(rows=5, cols=3)
    _tb.rows[0].cells[0].text = "实验课程：计算机网络实践"
    _tb.rows[0].cells[1].text = "年级："
    _tb.rows[0].cells[2].text = "实验成绩："
    _tb.rows[1].cells[0].text = "实验名称："
    _tb.rows[1].cells[1].text = "姓名："
    _tb.rows[2].cells[0].text = "实验编号："
    _tb.rows[2].cells[1].text = "学号："
    _tb.rows[2].cells[2].text = "实验日期："
    _tb.rows[3].cells[0].text = "指导教师："
    _tb.rows[4].cells[0].text = "组号："
    _tb.rows[4].cells[1].text = "实验时间："
    _t1.add_paragraph("一、实验目的")
    _t1.save(tpl_j1)
    body_j1 = tmp / "body_j1.docx"
    Document().save(body_j1)
    okj1, _o1, _m1 = (True, "", "")
    from plugins.lab_report.word_ops import copy_info as _ci
    _m1 = _ci(str(tpl_j1), str(body_j1),
              json.dumps(fill_j, ensure_ascii=False))
    _msg = _m1
    _expect_filled("表格网格", body_j1,
                   ("第一次实验", "张三", "00000000", "2025级", "章玥"),
                   ("实验成绩", "实验编号", "组号"))

    # J2 标签带空格（『实 验 名 称：』式手工排版）
    tpl_j2 = tmp / "模板_空格标签.docx"
    _t2 = Document()
    _t2.add_paragraph("实验报告")
    _t2.add_paragraph("实验课程：计算机网络实践\t年 级：\t实验成绩：")
    _t2.add_paragraph("实 验 名 称：\t姓 名：\t")
    _t2.add_paragraph("实验编号：\t学 号：\t实验日期：")
    _t2.add_paragraph("指 导 教 师：")
    _t2.add_paragraph("组 号：\t实验时间：")
    _t2.add_paragraph("一、实验目的")
    _t2.save(tpl_j2)
    body_j2 = tmp / "body_j2.docx"
    Document().save(body_j2)
    _m2 = _ci(str(tpl_j2), str(body_j2),
              json.dumps(fill_j, ensure_ascii=False))
    _msg = _m2
    _expect_filled("空格标签", body_j2,
                   ("第一次实验", "张三", "00000000", "章玥"),
                   ("实验成绩", "组号"))

    # J3 手动换行合一（\x0b 分隔的单段落；值与下个字段直接粘连）
    tpl_j3 = tmp / "模板_手动换行.docx"
    _t3 = Document()
    _t3.add_paragraph("实验报告")
    _p3 = _t3.add_paragraph()
    _r3 = _p3.add_run("实验课程：计算机网络实践\t年级：\t实验成绩：")
    _r3.add_break()
    _r4 = _p3.add_run("实验名称：\t姓名：\t")
    _r4.add_break()
    _p3.add_run("组号：\t实验时间：")
    _t3.add_paragraph("一、实验目的")
    _t3.save(tpl_j3)
    body_j3 = tmp / "body_j3.docx"
    Document().save(body_j3)
    _m3 = _ci(str(tpl_j3), str(body_j3),
              json.dumps(fill_j, ensure_ascii=False))
    _msg = _m3
    _expect_filled("手动换行", body_j3,
                   ("第一次实验", "张三", "2025级", "2026-09-28"),
                   ("实验成绩", "组号"))

    print("== K. 范本模式：只换内容，排版原样；范本里的他人信息零残留 ==")
    from docx.shared import Pt
    from plugins.lab_report.writer import render_exemplar
    from plugins.controller.service import Controller as _C3
    tpl_x = tmp / "同学范本.docx"
    _x = Document()
    _pt = _x.add_paragraph("计算机网络实践第一次实验报告")
    _pt.runs[0].font.size = Pt(16)
    _pt.runs[0].bold = True
    _x.add_paragraph("实验课程：计算机网络实践\t年级：2022级\t实验成绩：95")
    _x.add_paragraph("实验名称：旧的实验名称\t姓名：李四\t")
    _x.add_paragraph("实验编号：2022001\t学号：2222001\t实验日期：2025-01-01")
    _x.add_paragraph("指导教师：王老师")
    _x.add_paragraph("组号：3\t实验时间：周四 8:00")
    _x.add_paragraph("一、实验目的")
    _c1 = _x.add_paragraph("这是同学写的实验目的内容，写得比较长一些用于规模判定。")
    _c1.paragraph_format.space_before = Pt(6)        # 特征间距：必须保住
    _c1.paragraph_format.first_line_indent = Pt(24)  # 特征缩进：必须保住
    _x.add_paragraph("二、实验原理")
    _x.add_paragraph("同学写的原理内容，同样写得比较长一些用于正文规模判定。")
    _x.add_paragraph("指导教师评语：写得很好，思路清晰！")
    _x.save(tpl_x)
    check("范本被识别为范本（带正文）", _C3._is_exemplar(str(tpl_x)), "")

    md_x = tmp / "body_x.md"
    md_x.write_text(
        "# 计算机网络实践第二次实验报告\n\n"
        "## 一、实验目的\n\n"
        "新写的实验目的第一段。\n新写的实验目的第二段。\n\n"
        "## 二、实验原理\n\n新写的原理内容。\n",
        encoding="utf-8")
    out_x = tmp / "范本输出.docx"
    fill_x = {"实验课程": "计算机网络实践", "实验名称": "第一次实验",
              "姓名": "张三", "学号": "00000000", "年级": "2025级",
              "指导教师": "章玥", "实验日期": "2026-09-28",
              "实验时间": "2026-09-28 18:00"}
    okx, msgx = render_exemplar(str(tpl_x), str(out_x), str(md_x), fill_x)
    check("范本渲染成功", okx, msgx)
    dx = Document(out_x)
    tx = "\n".join(p.text for p in dx.paragraphs)
    check("标题换成本次任务（范本字体/字号保留）",
          "计算机网络实践第二次实验报告" in tx
          and "计算机网络实践第一次实验报告" not in tx
          and dx.paragraphs[0].runs[0].font.size == Pt(16)
          and dx.paragraphs[0].runs[0].bold, tx[:120])
    check("信息栏覆盖为我的信息",
          all(v in tx for v in ("姓名：张三", "学号：00000000",
                               "年级：2025级", "指导教师：章玥")), tx[:400])
    check("范本他人信息零残留",
          all(v not in tx for v in ("李四", "2222001", "2022级", "王老师",
                                   "2022001", "旧的实验名称")), tx[:400])
    check("成绩/编号/组号等无来源字段被清空（不抄范本的）",
          "95" not in tx and "组号：3" not in tx and "实验成绩：" in tx, tx[:400])
    check("范本正文被替换（同学内容清零）",
          "同学写的" not in tx and "写得很好" not in tx, tx)
    check("新正文写入（两章）",
          all(v in tx for v in ("新写的实验目的第一段。", "新写的实验目的第二段。",
                               "新写的原理内容。")), tx)
    check("章节标题沿用范本（格式不动）",
          "一、实验目的" in tx and "二、实验原理" in tx, tx[:200])
    _cp1 = next((p for p in dx.paragraphs if "新写的实验目的第一段。" in p.text), None)
    check("正文段落间距/缩进整段复用范本（格式零损失）",
          _cp1 is not None
          and _cp1.paragraph_format.space_before == Pt(6)
          and _cp1.paragraph_format.first_line_indent == Pt(24),
          (_cp1.paragraph_format.space_before if _cp1 is not None else None))
    check("空白模板不误判为范本",
          not _C3._is_exemplar(str(tpl_j1)), "")
    tpl_manual = tmp / "计算机网络实验手册.docx"
    _mn = Document()
    _mn.add_paragraph("计算机网络实验手册")
    _mn.add_paragraph("实验课程：\t年级：\t实验成绩：")   # 空白信息区
    _mn.add_paragraph("一、实验目的")
    _mn.add_paragraph("本手册介绍计算机网络实验的完整流程与全部要求。")
    _mn.add_paragraph("二、实验内容")
    _mn.add_paragraph("本手册包含六个实验项目的详细操作步骤与说明。")
    _mn.save(tpl_manual)
    check("实验手册类材料不误判为范本（有正文但信息区是空白）",
          not _C3._is_exemplar(str(tpl_manual)), "")

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
