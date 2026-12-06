"""实验报告/文件撰写（需求5）：用 LLM 生成实验报告并落盘。"""
from __future__ import annotations
import re
import time
from pathlib import Path
from typing import Optional

from kernel.paths import GENERATED_DIR, guard_data_path

# 产物目录：生产 = data/generated；测试进程由 guard_data_path 改到临时目录
# （真实事故：测试每跑一次就往用户 data/generated 写 2 个文件，累积 780 份垃圾）。
GEN_DIR = GENERATED_DIR

# 全文统一字体（靠谱中文字体 = 宋体，西文 Times New Roman——学术报告标准组合）
EAST_FONT = "宋体"            # SimSun：Windows 必装，打印/提交最稳
WEST_FONT = "Times New Roman"


def set_font(run, size=None, bold=None, east: str = EAST_FONT,
             west: str = WEST_FONT):
    """统一 run 字体（中=宋体，西=Times New Roman）。"""
    try:
        from docx.shared import Pt
        from docx.oxml.ns import qn
        run.font.name = west
        rpr = run._element.get_or_add_rPr()
        rfonts = rpr.get_or_add_rFonts()
        rfonts.set(qn("w:eastAsia"), east)
        rfonts.set(qn("w:ascii"), west)
        rfonts.set(qn("w:hAnsi"), west)
        if size is not None:
            run.font.size = Pt(size)
        if bold is not None:
            run.bold = bold
    except Exception:
        pass


def set_black(font_or_run):
    """标题/强调文字强制**黑色**。

    背景坑：python-docx 内置标题样式自带主题色（Heading 1/2/3 = accent1 蓝、
    Title = 深蓝），只改字体名/字号不改颜色，Word 里依然是蓝色。
    仅设 rgb 也不够——w:color 上残留的 themeColor 属性会在 Word 里继续套主题色，
    所以要显式剥掉 themeColor/themeTint/themeShade。"""
    try:
        from docx.shared import RGBColor
        from docx.oxml.ns import qn
        el = getattr(font_or_run, "_element", None)
        if el is None:
            return
        if el.tag == qn("w:rPr"):
            rpr = el
        else:
            rpr = el.find(qn("w:rPr"))
            if rpr is None and hasattr(el, "get_or_add_rPr"):
                rpr = el.get_or_add_rPr()
        if rpr is None:
            return
        for c in rpr.findall(qn("w:color")):
            for a in ("themeColor", "themeTint", "themeShade"):
                k = qn("w:" + a)
                if c.get(k) is not None:
                    del c.attrib[k]
            c.set(qn("w:val"), "000000")
        try:
            font_or_run.font.color.rgb = RGBColor(0, 0, 0)
        except Exception:
            pass
    except Exception:
        pass


# 标题字号上限（磅）——报告大标题最大只到三号 16pt，正文小四 12pt。
# 模型/Word 默认 Title 26pt、pandoc 默认 24pt+ 都属于"字体偏大"事故。
HEAD_SIZES = {0: 16, 1: 14, 2: 13, 3: 12, 4: 12}


def style_heading(run_or_style, level: int):
    """标题统一：宋体加粗 + **黑色** + 受控字号。"""
    set_font(run_or_style, size=HEAD_SIZES.get(level, 12), bold=True)
    set_black(run_or_style)


def _is_info_line(text: str) -> bool:
    """AI 越权写的信息行（『姓名：』『学号：』『实验名称：』式）。

    分工原则：**信息栏归脚本**（按模板原格式填），**AI 只写正文**。
    正文里出现这类行一律删——否则要么和模板标题栏重复打架，
    要么被模型编出错误的姓名/学号/日期。"""
    t = (text or "").strip()
    if not t or len(t) > 60:
        return False
    try:
        from plugins.lab_report.word_ops import _info_labels
        if len(_info_labels(t)) >= 2:     # 一行两个字段 = 信息行无疑
            return True
    except Exception:
        pass
    import re as _re
    return bool(_re.match(
        r"^(姓名|学号|班级|学院|专业|年级|组号|指导教师|任课教师|教师|实验编号|"
        r"实验日期|实验时间|实验成绩|实验课程|课程名称|实验名称|课程编号|实验类型|"
        r"实验类别|学年|学期|日期|时间)[：:]", t))


def _llm_text(r) -> str:
    """从 LLMResult 取正文（**唯一入口**）。

    实测坑：LLMResult 的字段是 `ok/data/confidence/raw/error`，**没有 `text`**。
    以前草稿用 `raw` 兜住了，校订却只读 `getattr(p,"text","")` → 恒为空 →
    「逐章校订」这趟调用一直在空转（结果被静默丢弃）。
    这里统一取值顺序，两个调用点不会再各自漂移。
    """
    if not getattr(r, "ok", False):
        return ""
    txt = getattr(r, "text", "") or getattr(r, "raw", "") or ""
    if not txt:
        d = getattr(r, "data", None)
        txt = d if isinstance(d, str) else ""
    return str(txt or "").strip()


def append_shots_to_md(md_path: str, shots: list) -> list:
    """P3：把结果页截图以 Markdown 图片追加到报告（转 docx 时内嵌）。→ warnings"""
    warns = []
    try:
        p = Path(md_path)
        md = p.read_text(encoding="utf-8")
    except Exception as e:
        return ["截图追加失败: " + str(e)[:80]]
    ok_shots = [s for s in (shots or []) if s and Path(str(s)).exists()]
    missing = len(shots or []) - len(ok_shots)
    if missing:
        warns.append("%d 张截图文件缺失未追加" % missing)
    if not ok_shots:
        return warns
    md += "\n\n## 附：实验结果截图\n"
    for s in ok_shots:
        md += "\n![实验结果](%s)\n" % str(s).replace("\\", "/")
    try:
        p.write_text(md, encoding="utf-8")
    except Exception as e:
        warns.append("截图追加写盘失败: " + str(e)[:80])
    return warns


class Writer:
    def __init__(self, llm, out_dir: str | Path | None = None):
        self.llm = llm
        # 显式注入优先（测试可传临时目录，彻底不问护栏要路径）
        self.out_dir = Path(out_dir) if out_dir else None
        self.last_docx_msg = ""   # P2-6：to_docx 结果说明（含降级提示）

    def lab_report(self, course: str, title: str, requirements: str,
                   sections: list | None = None, style: str | None = None,
                   save: bool = True) -> dict:
        """生成实验报告，返回 {ok, content, path, error}。"""
        res = self.llm.write_lab_report(course, title, requirements,
                                        sections=sections, style=style)
        if not res.ok:
            return {"ok": False, "content": "", "path": "", "error": res.error}
        content = res.raw
        path = ""
        if save:
            path = str(self._save(title, content, ext="md"))
        return {"ok": True, "content": content, "path": path, "error": ""}

    def sectioned_report(self, course: str, title: str, requirements: str,
                         sections: list | None = None, facts: str = "",
                         style: str | None = None,
                         retry_failed: bool = True,
                         retry_wait: float = 3.0) -> dict:
        """分章写作流水线（**框架定死、AI 只填肉**）：
        每章一次**纯文本**写作 → 逐章校订（去 AI 腔 + 事实核对）；
        **并行上限 3**；对没写出来的章节做一次**串行补写**（观察→纠正）。
        章节骨架来自模板/范本 → 学科自适应。
        → {ok, content, path, error, warnings}。"""
        from concurrent.futures import ThreadPoolExecutor, as_completed
        sections = list(sections or [])
        if not sections:
            return {"ok": False, "content": "", "path": "",
                    "error": "无章节骨架", "warnings": []}
        texts, errs = {}, {}

        def one(ch):
            r = self.llm.write_lab_section(course, title, ch, requirements,
                                           facts=facts, style=style)
            draft = _llm_text(r)
            if not draft:
                raise RuntimeError(getattr(r, "error", "") or "空内容")
            polished = ""
            try:
                p = self.llm.polish_lab_section(course, title, ch, draft,
                                                facts=facts, style=style)
                polished = _llm_text(p)
            except Exception:
                polished = ""
            return ch, (polished or draft)

        # ---- 第一轮：并行 ≤3 ----
        with ThreadPoolExecutor(max_workers=3) as ex:
            futs = {ex.submit(one, ch): ch for ch in sections}
            for fu in as_completed(futs):
                ch = futs[fu]
                try:
                    _, text = fu.result()
                    texts[ch] = text
                except Exception as e:
                    texts[ch] = ""
                    errs[ch] = str(e)[:40]

        # ---- 观察 → 纠正：没写出来的章节，降并发串行补写一次 ----
        # 部分失败多半是并发/RPM 限流（实测：6 章里 1 章被瞬时限流打掉，
        # 整篇报告就留了个「此处需补充」占位），此时**降并发 + 隔几秒重来**能救回来；
        # 整篇全失败通常是断网/额度问题，再重试只是白等，直接交给整篇回退。
        failed = [ch for ch in sections if not (texts.get(ch) or "").strip()]
        recovered = []
        if failed and retry_failed and len(failed) < len(sections):
            for ch in failed:
                time.sleep(max(0.0, float(retry_wait)))
                try:
                    _, text = one(ch)
                    if (text or "").strip():
                        texts[ch] = text
                        errs.pop(ch, None)
                        recovered.append(ch)
                    else:
                        errs.setdefault(ch, "空内容")
                except Exception as e:
                    errs[ch] = str(e)[:40]

        # 警告按**最终状态**重建（补写成功的章节不该再报失败，也不重复报警）
        warns = ["章节《%s》撰写失败：%s（已占位待补）" % (ch, errs.get(ch, "空内容"))
                 for ch in sections if not (texts.get(ch) or "").strip()]
        if recovered:
            warns.append("以下章节首轮未写出，已降并发串行补写成功：" + "、".join(recovered))
        if not any(texts.values()):
            return {"ok": False, "content": "", "path": "",
                    "error": "分章写作全部失败", "warnings": warns}
        body = ["## %s\n\n%s" % (ch, texts.get(ch) or "（此处需补充：本章内容）")
                for ch in sections]
        md = "# %s\n\n%s" % (title, "\n\n".join(body))
        return {"ok": True, "content": md,
                "path": str(self._save(title, md, ext="md")),
                "error": "", "warnings": warns}

    def report(self, course: str, title: str, requirements: str, style: str | None = None) -> dict:
        res = self.llm.write_report(course, title, requirements, style=style)
        if not res.ok:
            return {"ok": False, "content": "", "path": "", "error": res.error}
        content = res.raw
        path = str(self._save(title, content, ext="md"))
        return {"ok": True, "content": content, "path": path, "error": ""}

    def _save(self, title: str, content: str, ext: str = "md") -> Path:
        # 显式注入 > 护栏解析（测试进程自动改到临时目录，不再污染用户产物目录）
        gen_dir = self.out_dir or Path(guard_data_path(GEN_DIR))
        gen_dir.mkdir(parents=True, exist_ok=True)
        safe = "".join(c for c in title if c not in '\\/:*?"<>|').strip() or "untitled"
        ts = time.strftime("%Y%m%d_%H%M%S")
        ms = int(time.time() * 1000) % 1000
        n = 0
        while True:   # P2-6：毫秒+序号唯一化，同秒两次导出不覆盖
            name = "%s_%s_%03d%s.%s" % (ts, safe, ms, ("_%d" % n) if n else "", ext)
            p = gen_dir / name
            if not p.exists():
                p.write_text(content, encoding="utf-8")
                return p
            n += 1

    def to_docx(self, md_path: str, out_path: str | None = None) -> str:
        """Markdown → docx（尽力）；失败返回 md 路径（调用方看 last_docx_msg）。

        P2-6：优先 python-docx 走模板排版（标题/列表/图片/加粗/信息区）；
        失败再用 pandoc 兜底；再失败显式记「已降级为 md」（to_docx_ex 直接返回说明）。
        """
        ok, path, _msg = self.to_docx_ex(md_path, out_path)
        return path

    def to_docx_ex(self, md_path: str, out_path: str | None = None,
                   meta: dict | None = None) -> tuple:
        """→ (ok, path, msg)。ok=False 表示已降级为 md（path=md 路径）。"""
        out = out_path or str(Path(md_path).with_suffix(".docx"))
        try:
            md = Path(md_path).read_text(encoding="utf-8")
        except Exception as e:
            self.last_docx_msg = "docx 转换失败（已降级为 md）: 读取失败 %s" % str(e)[:80]
            return (False, md_path, self.last_docx_msg)
        # 1) python-docx（模板排版：页边距/字体/行距/图注/页眉/信息区）——主路径。
        #    绝不能让 pandoc 抢在前面：pandoc 默认参考文档的标题是蓝色大字，
        #    且不带模板信息区/页眉——「蓝色字体、字体偏大、标题栏不一致」的另一来源。
        try:
            from docx import Document
            doc = Document()
            self._setup_doc_style(doc, meta)
            self._add_info_table(doc, meta)   # 模板信息表（课程/姓名/学号/教师…）
            self._md_to_docx_body(md, doc, meta)
            doc.save(out)
            self.last_docx_msg = "已按模板排版生成 Word（docx）"
            return (True, out, self.last_docx_msg)
        except Exception as e:
            first_err = str(e)[:120]
        # 2) pandoc 兜底（仅当 python-docx 路径失败；不带模板排版，提示里说明）
        try:
            import shutil
            import subprocess
            if shutil.which("pandoc"):
                r = subprocess.run(["pandoc", md_path, "-o", out],
                                   capture_output=True, timeout=60)
                if r.returncode == 0 and Path(out).exists():
                    self.last_docx_msg = "已用 pandoc 转为 docx（未套模板排版）"
                    return (True, out, self.last_docx_msg)
        except Exception:
            pass
        self.last_docx_msg = "docx 转换失败（已降级为 md）: " + first_err
        return (False, md_path, self.last_docx_msg)

    @staticmethod
    def _setup_doc_style(doc, meta: dict | None = None):
        """模板排版：A4/页边距/正文宋体小四 1.5 倍/首行缩进/页眉署名。
        全文统一：中文宋体、西文 Times New Roman（标题=宋体加粗）。"""
        from docx.shared import Pt, Cm
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.oxml.ns import qn
        sec = doc.sections[0]
        sec.top_margin = Cm(2.54)
        sec.bottom_margin = Cm(2.54)
        sec.left_margin = Cm(3.0)
        sec.right_margin = Cm(3.0)
        st = doc.styles["Normal"]
        st.font.size = Pt(12)                       # 小四
        st.font.name = WEST_FONT
        st._element.rPr.rFonts.set(qn("w:eastAsia"), EAST_FONT)
        st._element.rPr.rFonts.set(qn("w:ascii"), WEST_FONT)
        st._element.rPr.rFonts.set(qn("w:hAnsi"), WEST_FONT)
        pf = st.paragraph_format
        pf.line_spacing = 1.5
        pf.first_line_indent = Pt(24)               # 首行缩进 2 字符
        # 标题样式：宋体加粗 + 黑色 + 受控字号（Title/Heading 1-4 全覆盖）
        # 内置样式默认是主题蓝 + Title 26pt——「蓝色字体、字体偏大」的根源，必须压掉。
        for lvl, name in ((0, "Title"), (1, "Heading 1"), (2, "Heading 2"),
                          (3, "Heading 3"), (4, "Heading 4")):
            try:
                hs = doc.styles[name]
                sz = HEAD_SIZES.get(lvl, 12)
                hs.font.size = Pt(sz)
                hs.font.name = WEST_FONT
                hs.font.bold = True                 # 标题=宋体加粗（不混黑体）
                hs._element.rPr.rFonts.set(qn("w:eastAsia"), EAST_FONT)
                hs._element.rPr.rFonts.set(qn("w:ascii"), WEST_FONT)
                hs._element.rPr.rFonts.set(qn("w:hAnsi"), WEST_FONT)
                hs.paragraph_format.first_line_indent = Pt(0)   # 标题不首行缩进
                set_black(hs.font)                  # 黑色（剥掉主题色残留）
            except Exception:
                pass
        header = (meta or {}).get("header") or ""
        if header:
            try:
                hp = sec.header.paragraphs[0]
                hp.text = header
                hp.alignment = WD_ALIGN_PARAGRAPH.CENTER
                for r in hp.runs:
                    set_font(r, size=10.5)
            except Exception:
                pass

    @staticmethod
    def _add_info_table(doc, meta: dict | None = None):
        """模板信息区：普通段落行（不用表格）。
        info_rows = [(label1, value1, label2, value2), ...]；value 留空=模板待填。"""
        rows = (meta or {}).get("info_rows") or []
        if not rows:
            return
        for r in rows:
            parts = []
            for i in (0, 2):
                label = str((r[i] if i < len(r) else "") or "")
                if not label:
                    continue
                value = str((r[i + 1] if i + 1 < len(r) else "") or "")
                parts.append("%s：%s" % (label, value))
            if not parts:
                continue
            par = doc.add_paragraph()
            try:
                from docx.shared import Pt
                par.paragraph_format.first_line_indent = Pt(0)
            except Exception:
                pass
            # Tab 制表位对齐（全角空格 U+3000 在部分字体下显示成方框，绝不用）
            run = par.add_run("\t".join(parts))
            set_font(run, size=10.5)
        try:
            doc.add_paragraph()   # 信息区后空一行
        except Exception:
            pass

    @staticmethod
    def _md_to_docx_body(md: str, doc, meta: dict | None = None):
        """Markdown 子集 → docx：标题 / **加粗** / - 列表 / 图片(居中+图注) / 正文。
        表格（[表格] 块/| 行表）**一律转纯文字句子**——正文杜绝表格。"""
        import re as _re
        from docx.shared import Pt, Inches
        from docx.enum.text import WD_ALIGN_PARAGRAPH

        def no_indent(par):
            try:
                par.paragraph_format.first_line_indent = Pt(0)
            except Exception:
                pass

        def clean(t: str) -> str:
            """清理 Markdown 残留（模型违规语法）：行内代码/删除线/链接/斜体/
            引用/标题符号/任务框。"""
            t = _re.sub(r"`{1,3}([^`\n]*)`{1,3}", r"\1", t)
            t = _re.sub(r"~~([^~\n]*)~~", r"\1", t)
            t = _re.sub(r"\[([^\]\n]*)\]\([^)\n]*\)", r"\1", t)
            t = _re.sub(r"(?<![*\w])\*([^*\n]+)\*(?![*\w])", r"\1", t)
            t = _re.sub(r"^>\s*", "", t)
            t = _re.sub(r"^\s*#{1,6}\s*", "", t)     # 无空格标题残留
            t = _re.sub(r"\[[ xX]\]", "", t)         # 任务框
            return t.strip()

        def clean_plain(t: str) -> str:
            """标题/图注/表格等不许有任何标记残留。"""
            t = clean(t)
            t = t.replace("~~", "")                  # 落单的双波浪号才是残留
            t = _re.sub(r"[*`]", "", t)              # 见星/反引号就剥
            return t.strip()                         # 单个 ~ 是合法字符（版本号 6ubuntu2~24.04.1）

        def add_rich(par, text: str):
            for i, seg in enumerate(_re.split(r"\*\*(.+?)\*\*", text)):
                if not seg:
                    continue
                seg = seg.replace("~~", "")
                run = par.add_run(_re.sub(r"[*`]", "", seg))   # 不成对标记零残留
                set_font(run)
                if i % 2 == 1:
                    run.bold = True

        lines = md.splitlines()
        i = 0
        fig_n = 0
        # 信息栏由脚本填（模板复制/信息表）时，正文里的信息行一律删——AI 只负责正文
        info_guard = bool((meta or {}).get("skip_title")
                          or (meta or {}).get("info_fill")
                          or (meta or {}).get("info_rows"))
        while i < len(lines):
            line = lines[i]
            if info_guard and _is_info_line(line):
                i += 1
                continue
            m_img = _re.match(r"^!\[([^\]]*)\]\(([^)]+)\)\s*$", line.strip())
            if m_img:
                alt, img = m_img.group(1).strip(), m_img.group(2).strip()
                fig_n += 1
                try:
                    if Path(img).exists():
                        par = doc.add_paragraph()
                        par.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        no_indent(par)
                        par.add_run().add_picture(img, width=Inches(5.8))
                    else:
                        no_indent(doc.add_paragraph("[图片缺失: %s]" % img))
                except Exception:
                    no_indent(doc.add_paragraph("[图片插入失败: %s]" % img))
                try:   # 图注：居中小字（宋体，全文统一）
                    cap = doc.add_paragraph()
                    cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    no_indent(cap)
                    cr = cap.add_run("图 %d %s" % (fig_n, alt or "实验结果"))
                    set_font(cr, size=10.5)
                except Exception:
                    pass
            elif _re.match(r"^#{1,6}\s+\S", line):
                lvl = min(len(line) - len(line.lstrip("#")), 5)   # md 层级
                doc_lvl = lvl - 1                                 # → docx 标题层级
                if lvl == 1 and (meta or {}).get("skip_title"):
                    # 有模板时大标题由模板标题栏承担——再出一个 26pt 大标题就是
                    # 「标题栏格式不一致」的来源，直接跳过。
                    i += 1
                    continue
                par = doc.add_heading(
                    clean_plain(_re.sub(r"^#{1,6}\s*", "", line)), doc_lvl)
                if lvl == 1:
                    par.alignment = WD_ALIGN_PARAGRAPH.CENTER
                no_indent(par)
                for r in par.runs:
                    style_heading(r, doc_lvl)   # 宋体加粗 + 黑色 + 受控字号
            elif (line.strip() == "[表格]"
                  or (line.strip().startswith("[表格]")
                      and ("|" in line or "\t" in line))
                  or (line.strip().startswith("|") and "|" in line.strip()[1:])):
                # 表格块（[表格]…[/表格] 或 | 行表）→ **纯文字句子**：
                # 正文杜绝表格——描述图片的图已另行插入、分析类写成文字叙述。
                rows, i = _collect_table_rows(lines, i + 1, line.strip())
                for ln in _table_to_prose(rows):
                    par = doc.add_paragraph()
                    add_rich(par, ln)
                continue
            elif _re.match(r"^\s*[-*]\s+", line):
                txt = _re.sub(r"^\s*[-*]\s+", "", line)
                par = doc.add_paragraph(style="List Bullet")
                no_indent(par)
                add_rich(par, clean(txt))
            elif _re.match(r"^\s*\d+[.、)]\s+", line):
                txt = _re.sub(r"^\s*\d+[.、)]\s+", "", line)
                par = doc.add_paragraph(style="List Number")
                no_indent(par)
                add_rich(par, clean(txt))
            elif line.strip():
                par = doc.add_paragraph()
                add_rich(par, clean(line))
            i += 1


def _set_para_text(par, text: str, plain: bool = False):
    """只换文字：保留段落排版（间距/缩进/对齐）和首个 run 的字体设置。
    范本模式的格式保真就靠『整段复用』——绝不重建段落。

    plain=True：替换的是正文内容——顺手清掉加粗/斜体。背景坑：范本载体段落
    的首个 run 可能带加粗（如『**结果：**』式起手），整段复用会把加粗
    **传染给该章所有替换正文**——『位置靠后的正文整段错误加粗』的来源。"""
    runs = par.runs
    if runs:
        runs[0].text = text
        for r in runs[1:]:
            try:
                r._element.getparent().remove(r._element)
            except Exception:
                pass
        if plain:
            try:
                runs[0].bold = False
                runs[0].italic = False
            except Exception:
                pass
    else:
        r = par.add_run(text)
        if plain:
            try:
                r.bold = False
                r.italic = False
            except Exception:
                pass


def _add_picture(par, path: str) -> bool:
    """图片插进段落：居中、去首行缩进、定宽 5.8 英寸。失败返回 False（调用方写占位）。"""
    try:
        from docx.shared import Inches, Pt
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        par.alignment = WD_ALIGN_PARAGRAPH.CENTER
        try:
            par.paragraph_format.first_line_indent = Pt(0)
        except Exception:
            pass
        par.add_run().add_picture(str(path), width=Inches(5.8))
        return True
    except Exception:
        return False


def _head_key(s: str) -> str:
    """章节标题归一：去空白、去编号（一、/1./第X章）——模板与正文标题对得上。"""
    import re as _re
    t = _re.sub(r"[\s\u3000]", "", str(s or ""))
    t = _re.sub(r"^[一二三四五六七八九十0-9]{1,3}[、．.·)）]", "", t)
    t = _re.sub(r"^第[一二三四五六七八九十0-9]{1,3}[章节部分篇]", "", t)
    return t.strip("：:。．.、 ")


def _split_md_sections(md: str):
    """→ (大标题, [(章节标题, [正文行])])。
    章节**只按 `## ` 级**拆——`### `及更深的小节并入所在章节正文
    （AI 自造小节不许打乱框架；曾把 `### 2.1` 当独立章节，整章内容被甩到文末）。"""
    import re as _re
    lines = (md or "").splitlines()
    title = ""
    for ln in lines:
        m = _re.match(r"^#\s+(.+?)\s*$", ln)
        if m:
            title = m.group(1).strip()
            break

    def split_at(level_re, skip_first):
        secs, cur, head, seen = [], [], None, 0
        for ln in lines:
            if _re.match(level_re, ln):
                seen += 1
                if skip_first and seen == 1:
                    continue
                if head is not None:
                    secs.append((head, cur))
                head, cur = _re.sub(r"^#{1,6}\s*", "", ln).strip(), []
            elif head is not None:
                cur.append(ln)
        if head is not None:
            secs.append((head, cur))
        return secs

    secs = split_at(r"^##\s+", False)          # `## 章节`（`# ` 大标题不匹配）
    if not secs:
        secs = split_at(r"^#{1,6}\s+", True)   # 兜底：模型把章节写成 # 级
    return title, secs


def _clean_md_text(t: str) -> str:
    """正文/表格单元格文字清理：Markdown 记号一律剥掉（零残留）。"""
    import re as _re
    t = _re.sub(r"`{1,3}([^`\n]*)`{1,3}", r"\1", t or "")
    t = _re.sub(r"~~([^~\n]*)~~", r"\1", t)
    t = _re.sub(r"\[([^\]\n]*)\]\([^)\n]*\)", r"\1", t)
    t = _re.sub(r"\*\*(.+?)\*\*", r"\1", t)
    t = t.replace("~~", "")                      # 落单的双波浪号才是残留
    t = _re.sub(r"[*`]", "", t)                  # 单个 ~ 保留（gcc 版本号里就有）
    return t.strip()


# 表格转纯文字时的表头语义：左列是『标签』或右列是『取值』→ 逐行写成『标签：值。』
_TBL_LABEL_HEADS = {"项目", "名称", "参数", "字段", "字段名", "条目", "选项",
                    "指标", "项", "问题", "题目", "思考题", "属性", "类别",
                    "类型", "命令", "工具", "步骤", "环节", "设备", "仪器", "软件"}
_TBL_VALUE_HEADS = {"值", "数值", "数量", "内容", "说明", "数据", "结果", "大小",
                    "长度", "时间", "地址", "端口", "参数值", "备注", "答案",
                    "回答", "占比", "比例", "开销", "状态", "结论", "现象",
                    "作用", "含义", "版本", "型号"}


def _table_to_prose(rows) -> list:
    """表格 → **纯文字句子**（正文杜绝表格——表格要么是描述图片的（图由脚本
    另行插入正文，这里只留文字指代），要么是分析（写成文字叙述））。
    标签-值表（如『项目|数值』）每行『标签：值。』；记录表（如『帧号|方向|…』）
    每行『表头：值，表头：值。』。"""
    rs = []
    for r in (rows or []):
        cells = [_clean_md_text(c) for c in r]
        if any(cells):
            rs.append(cells)
    if not rs:
        return []
    head, data = (rs[0], rs[1:]) if len(rs) >= 2 else ([], rs)
    out = []
    for cells in data:
        h0 = (head[0] if head else "").replace(" ", "")
        h1 = (head[1] if len(head) > 1 else "").replace(" ", "")
        if len(cells) == 2 and all(cells) and (
                not head or h0 in _TBL_LABEL_HEADS or h1 in _TBL_VALUE_HEADS
                or not h1):
            out.append("%s：%s。" % (cells[0], cells[1]))
            continue
        parts = []
        for i, c in enumerate(cells):
            if not c:
                continue
            h = head[i] if i < len(head) else ""
            parts.append(("%s：%s" % (h, c)) if h and h != c else c)
        if parts:
            out.append("，".join(parts) + "。")
    return out


def _collect_table_rows(lines, i: int, first: str):
    """从 first 行起收集表格行（[表格]…[/表格] 块与 | 行表都认）
    → (行列表, 下一未处理行号)。非表格行即停——防止无闭合标记时吞掉正文。"""
    import re as _re
    rows = []
    if first.startswith("[表格]"):
        rest = first[len("[表格]"):].strip()
        if rest and ("|" in rest or "\t" in rest):
            rows.append([c.strip() for c in _re.split(r"[|\t]", rest)])
        while i < len(lines):
            s2 = (lines[i] or "").strip()
            if s2.startswith("[/表格]"):
                i += 1
                break
            if not s2 or set(s2) <= set("-: |"):
                i += 1
                continue
            if "|" not in s2 and "\t" not in s2:
                break                      # 块已结束（容错：忘写 [/表格]）
            rows.append([c.strip() for c in _re.split(r"[|\t]", s2)])
            i += 1
        return rows, i
    s = first
    while True:
        cells = [c.strip() for c in s.strip().strip("|").split("|")]
        if not all(set(c) <= set("-: ") for c in cells):
            rows.append(cells)
        if i < len(lines) and (lines[i] or "").strip().startswith("|"):
            s = (lines[i] or "").strip()
            i += 1
        else:
            break
    return rows, i


def _md_chunk_items(lines) -> list:
    """章节正文（md 行）→ [('t', 文本) | ('img', 路径, 图注)]。
    表格（[表格]…[/表格] 块和 | 行表）一律转**纯文字句子**——正文绝不生成
    Word 表格；其余也是纯文本段落——AI 的 Markdown 记号不许进 Word。"""
    import re as _re
    items, i = [], 0
    lines = list(lines or [])
    while i < len(lines):
        s = (lines[i] or "").strip()
        i += 1
        if not s:
            continue
        if s == "[表格]" or (s.startswith("[表格]") and ("|" in s or "\t" in s)) \
                or (s.startswith("|") and "|" in s[1:]):
            rows, i = _collect_table_rows(lines, i, s)
            items += [("t", ln) for ln in _table_to_prose(rows)]
            continue
        m = _re.match(r"^!\[([^\]]*)\]\(([^)]+)\)\s*$", s)
        if m:
            items.append(("img", m.group(2).strip(), m.group(1).strip()))
            continue
        t = _re.sub(r"^#{1,6}\s*", "", s)   # AI 自造小节标题→普通段落（不丢内容）
        t = _re.sub(r"^\s*[-*]\s+", "", t)
        t = _clean_md_text(t)
        if t.strip():
            items.append(("t", t.strip()))
    return items


def render_exemplar(sample_path: str, out_path: str, md_path: str,
                    fill: dict | None = None) -> tuple:
    """**范本模式**（格式保真最高）：拿同学的成品报告当底稿，只换内容——
      ① 标题/信息栏按本次任务覆盖填值，**无来源字段一律清空**（绝不保留
         范本里他人的姓名/学号/成绩/编号）；
      ② 各章节正文整段替换为 AI 新写的——段落排版（间距/缩进/字体）复用
         范本原有段落，不重新排版；正文**一律不加粗**（范本载体段落的加粗
         不许传染给替换正文）；
      ③ 图片（结果截图/材料原图）**真插进正文**，绝不留『[图片: …]』文字占位；
      ④ 正文**杜绝表格**：AI 稿里的表格一律转纯文字句子（图由脚本插，分析写文字）；
      ⑤ 范本自带的数据表只清数据格（保留表头与表格格式），老师评语/评分区
         随正文替换一并清除。
    → (ok, msg)。"""
    import re as _re
    import copy as _cp
    import shutil as _sh
    from docx import Document
    from docx.text.paragraph import Paragraph
    from plugins.lab_report import word_ops as W

    try:
        md = Path(md_path).read_text(encoding="utf-8")
    except Exception as e:
        return (False, "范本模式失败（读取正文）: " + str(e)[:60])
    try:
        _sh.copyfile(sample_path, out_path)
        doc = Document(out_path)
    except Exception as e:
        return (False, "范本模式失败（打开范本）: " + str(e)[:60])

    fill = fill or {}
    our_title, secs = _split_md_sections(md)

    def scrub(p):
        """信息字段覆盖填值 / 清空范本原值（标签写法与排版不动）。"""
        try:
            t = p.text or ""
            nt = t
            for lab in W._info_labels(t):
                nt = W.set_field_value(nt, lab, W.fill_for_label(lab, fill))
            if nt != t:
                _set_para_text(p, nt)
        except Exception:
            pass

    # ① 标题：只换字（范本的字体/字号/居中全保留）
    body_pars = doc.paragraphs
    title_idx = -1
    for i, p in enumerate(body_pars):
        t = (p.text or "").strip()
        if not t or len(t) > 40 or W._info_labels(t):
            continue
        if ("报告" in t or "实习" in t or "实践" in t or "总结" in t):
            title_idx = i
            if our_title:
                _set_para_text(p, our_title)
            break

    # ② 信息栏（正文/表格/页眉页脚全覆盖）：已知填值，未知清空
    for p in body_pars:
        scrub(p)
    for tb in doc.tables:
        for row in tb.rows:
            for cell in row.cells:
                for p in cell.paragraphs:
                    scrub(p)
    for sec in doc.sections:
        for part in (sec.header, sec.footer):
            try:
                for p in list(part.paragraphs):
                    scrub(p)
                for tb in part.tables:
                    for row in tb.rows:
                        for cell in row.cells:
                            for p in cell.paragraphs:
                                scrub(p)
            except Exception:
                pass

    # ③ 章节定位（正文标题段）：对得上 md 章节的优先；中文编号章节也认
    heads = []
    for i, p in enumerate(body_pars):
        t = (p.text or "").strip()
        if not t or len(t) > 30:
            continue
        hit = None
        for si, (h, _c) in enumerate(secs):
            if h and _head_key(t) == _head_key(h):
                hit = si
                break
        if hit is not None:
            heads.append((i, hit))
        elif (i > title_idx and not W._info_labels(t)
              and _re.match(r"^\s*([一二三四五六七八九十]{1,3}\s*[、．.·]|"
                            r"第[一二三四五六七八九十0-9]{1,3}\s*[章节部分篇])", t)):
            heads.append((i, None))
    if not heads:
        return (False, "范本模式失败：范本里没认出章节标题，已按普通模板处理")

    used_sec, replaced, anchor = set(), 0, None
    last_carrier = None
    for k, (hidx, sidx) in enumerate(heads):
        if sidx is not None:
            used_sec.add(sidx)
        end_idx = heads[k + 1][0] if k + 1 < len(heads) else len(body_pars)
        region = body_pars[hidx + 1:end_idx]
        items = _md_chunk_items(secs[sidx][1]) if sidx is not None else []
        carrier = next((p for p in region if (p.text or "").strip()), None)
        if carrier is not None:
            last_carrier = carrier
        src = carrier or body_pars[hidx]
        anchor = body_pars[hidx]._element
        for it in items:
            el = _cp.deepcopy(src._element)
            par = Paragraph(el, src._parent)
            if it[0] == "t":
                _set_para_text(par, it[1], plain=True)   # 正文不加粗（防范本载体加粗传染）
            else:   # 图：段落排版沿用，内容换图片（真图片，绝不留文字占位）
                _set_para_text(par, "", plain=True)
                if not _add_picture(par, it[1]):
                    _set_para_text(par, "[图片缺失: %s]" % it[1], plain=True)
            anchor.addnext(el)
            anchor = el
        if items:
            replaced += 1
        for p in region:   # 范本原内容（含他人正文/图片/评语）整段删除
            try:
                el2 = p._element
                el2.getparent().remove(el2)
            except Exception:
                pass

    # ④ md 有、范本没有的章节：文末补上（格式跟随正文段落，不跟随标题）
    extra = [(h, c) for si, (h, c) in enumerate(secs) if si not in used_sec]
    if extra and anchor is not None:
        src = last_carrier or body_pars[heads[-1][0]]
        for h, c in extra:
            el = _cp.deepcopy(src._element)
            par = Paragraph(el, src._parent)
            _set_para_text(par, h, plain=True)
            try:
                par.runs[0].bold = True     # 章节标题加粗（正文一律不加粗）
            except Exception:
                pass
            anchor.addnext(el)
            anchor = el
            for it in _md_chunk_items(c):
                el2 = _cp.deepcopy(src._element)
                par2 = Paragraph(el2, src._parent)
                if it[0] == "t":
                    _set_para_text(par2, it[1], plain=True)
                else:
                    _set_para_text(par2, "", plain=True)
                    if not _add_picture(par2, it[1]):
                        _set_para_text(par2, "[图片缺失: %s]" % it[1], plain=True)
                anchor.addnext(el2)
                anchor = el2

    # ⑤ 数据表（非信息栏）：保留表头与表格格式，清掉数据格
    #    （范本数据≠我的数据）
    cleared = 0
    for tb in doc.tables:
        cells_text = [c.text for row in tb.rows for c in row.cells]
        if sum(1 for t in cells_text if W._info_labels(t)) >= 3:
            continue   # 信息栏网格（模板标题栏）不动
        for ri, row in enumerate(tb.rows):
            if ri == 0:
                continue   # 表头保留
            for cell in row.cells:
                if (cell.text or "").strip():
                    for p in cell.paragraphs:
                        _set_para_text(p, "")
                    cleared += 1

    try:
        doc.save(out_path)
    except Exception as e:
        return (False, "范本模式失败（保存）: " + str(e)[:60])
    msg = ("已按范本原排版生成（只换内容）：替换 %d 章正文" % replaced)
    if cleared:
        msg += "，清空 %d 个范本数据格" % cleared
    return (True, msg)


def _norm_val(s) -> str:
    """比对用的归一化：去空白 + 小写（保留 ~ - . 等可见字符）。"""
    return re.sub(r"\s+", "", str(s or "")).lower()


def audit_facts(docx_path: str, facts: dict, min_ratio: float = 0.6) -> dict:
    """核对报告正文有没有把**实测数据**写进去（报告的"观察"环节）。

    只查**缺失方向**：定义里提取到的实测值，报告里是否出现。
    反向查"报告里的数字是不是编的"会大量误报（页数/日期/版本号都可能是合法数字），
    不适合做自动拦截，因此这里只把"该引用却没引用"如实报出来。

    → {total, found:[值], missing:[值], ratio, ok}
    """
    out = {"total": 0, "found": [], "missing": [], "ratio": 1.0, "ok": True}
    try:
        from docx import Document
        d = Document(str(docx_path))
        text = "\n".join(p.text for p in d.paragraphs)
        for t in d.tables:
            for row in t.rows:
                for c in row.cells:
                    text += "\n" + c.text
    except Exception as e:
        out["error"] = "读取报告失败: %s" % e
        return out
    nt = _norm_val(text)
    for key, v in (facts or {}).items():
        v = v if isinstance(v, dict) else {}
        if v.get("error"):
            continue
        val = str(v.get("display") or v.get("value") or "").strip()
        if len(val) < 2:                      # 太短的值（如 "6"）比对无意义
            continue
        out["total"] += 1
        if _norm_val(val) in nt:
            out["found"].append(val)
        else:
            out["missing"].append(val)
    if out["total"]:
        out["ratio"] = len(out["found"]) / float(out["total"])
    out["ok"] = out["ratio"] >= float(min_ratio)
    return out


def audit_docx(path: str, fill: dict | None = None) -> tuple:
    """交付前**格式体检**（纯脚本零 AI）：
      ① Markdown/表格标记残留、AI 自造小节标题（如『2.1 xxx』）；
      ② 章节空缺（标题下没有任何内容）；
      ③ 信息栏：应填字段没填上；占位符「（此处需补充」清单；
      ④ 异常字号（正文出现 >16pt）。
    → (ok, issues[])。"""
    import re as _re
    from docx import Document
    from plugins.lab_report import word_ops as W
    issues = []
    try:
        doc = Document(path)
    except Exception as e:
        return (False, ["无法打开生成结果: " + str(e)[:60]])
    texts = [(p.text or "") for p in doc.paragraphs]
    # ① 残留标记
    for i, t in enumerate(texts):
        s = t.strip()
        if not s:
            continue
        # 只认**像 Markdown 残留**的形态：反引号、**、~~、行首 #、表格残留。
        # 单个 # / * 可能是合法正文（C 代码 `#include <stdio.h>`、`a * b`）——
        # 实测踩过：AI 把源码提成"事实"进报告，旧的 `[*#`~]` 一律误报 12 处。
        if ("`" in s or "**" in s or "~~" in s
                or _re.match(r"^\s*#{1,6}\s", s)
                or s.startswith("|") or "[表格]" in s or "[/表格]" in s):
            issues.append("第%d段残留排版符号：%s" % (i + 1, s[:20]))
        if _re.match(r"^\d+\.\d+\s*\S", s):
            issues.append("第%d段疑似 AI 自造小节标题：%s" % (i + 1, s[:20]))
    # ② 空章节
    heads = [i for i, t in enumerate(texts)
             if W._is_chapter(t.strip()) and not W._info_labels(t)]
    for k, hi in enumerate(heads):
        end = heads[k + 1] if k + 1 < len(heads) else len(texts)
        if not any((texts[j] or "").strip() for j in range(hi + 1, end)):
            issues.append("章节「%s」没有内容" % texts[hi].strip()[:16])
    # ③ 信息栏 + 占位符
    merged = "\n".join(texts)
    for tb in doc.tables:
        for row in tb.rows:
            for c in row.cells:
                merged += "\n" + (c.text or "")
    if fill:
        for lab, val in (fill or {}).items():
            v = str(val or "").strip()
            if not v:
                continue
            pat = W._label_pattern(str(lab)) + r"[：:][\t \u3000]*" + _re.escape(v)
            if not _re.search(pat, merged):
                issues.append("信息栏「%s」未按资料填上" % lab)
    n_ph = merged.count("（此处需补充")
    if n_ph:
        issues.append("还有 %d 处「（此处需补充）」占位要你补实测内容" % n_ph)
    # ④ 异常字号
    for i, p in enumerate(doc.paragraphs):
        for r in p.runs:
            try:
                if r.font.size and r.font.size.pt > 16 and i > 0:
                    issues.append("第%d段字号异常（%.0fpt）：%s"
                                  % (i + 1, r.font.size.pt, (p.text or "")[:16]))
                    break
            except Exception:
                pass
    return (len(issues) == 0, issues)


def doc_header_text(path: str) -> str:
    """读 Word 文档页眉文字（.docx 走 python-docx，.doc 走 Word COM）。"""
    p = str(path or "")
    try:
        if p.lower().endswith(".docx"):
            from docx import Document
            d = Document(p)
            for sec in d.sections:
                t = "\n".join(x.text.strip() for x in sec.header.paragraphs
                              if x.text.strip())
                if t:
                    return t.strip()
            return ""
        # .doc 老格式：Word COM
        import win32com.client
        word = win32com.client.Dispatch("Word.Application")
        try:
            word.Visible = False
            word.DisplayAlerts = 0
            d = word.Documents.Open(p, ReadOnly=True)
            out = []
            for i in range(1, d.Sections.Count + 1):
                t = str(d.Sections(i).Headers(1).Range.Text or "").strip()
                if t:
                    out.append(t)
            d.Close(False)
            return (out[0] if out else "").strip()
        finally:
            word.Quit()
    except Exception:
        return ""


def copy_template_info_block(template_path: str, docx_path: str,
                             fill: dict | None = None) -> tuple:
    """模板头部（顶部标题→信息栏→分割线）原格式复制进 docx 开头。
    fill = {标签: 值}：模板留空的信息项（实验名称/姓名/学号…）按原格式填进去。
    走独立子进程（word_ops）+ 超时——Word COM 挂起不再拖死 GUI。→ (ok, msg)"""
    fill_arg = ""
    if fill:
        try:
            import json
            fill_arg = json.dumps({str(k): str(v) for k, v in fill.items()
                                  if str(v).strip()}, ensure_ascii=False)
        except Exception:
            fill_arg = ""
    return _word_op("copy_info", template_path, docx_path,
                    ok_msg="已按模板原格式复制标题+信息栏", extra=fill_arg)


def _word_op(op: str, a1: str, a2: str, ok_msg: str, extra: str = "") -> tuple:
    """子进程跑 Word COM 操作（超时 150s 强杀 → 降级）。"""
    try:
        import subprocess
        import sys
        root = str(Path(__file__).resolve().parent.parent.parent)
        argv = [sys.executable, "-m", "plugins.lab_report.word_ops", op, a1, a2]
        if extra:
            argv.append(extra)
        r = subprocess.run(argv,
                           capture_output=True, timeout=150, cwd=root,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = (r.stdout or b"").decode("utf-8", "replace").strip().splitlines()
        out = out[-1] if out else ""
        if out.startswith("OK|"):
            return (True, out[3:] or ok_msg)
        return (False, out[3:] if out.startswith("ERR|") else ("Word 操作失败: " + out[:80]))
    except Exception as e:
        return (False, "Word 操作超时/失败（已自动降级）: " + str(e)[:80])


def docx_to_pdf(docx_path: str, out_path: str | None = None) -> tuple:
    """→ (ok, pdf_path, msg)。用 Word（COM）把 docx 导出为 PDF；
    走独立子进程 + 超时；没装 Word/失败时不抛错，提示用 Word 手动另存。"""
    out = out_path or str(Path(docx_path).with_suffix(".pdf"))
    ok, msg = _word_op("topdf", str(docx_path), str(out), ok_msg="已生成 PDF")
    return (ok, out if ok else "", "已生成 PDF" if ok else msg)
