# -*- coding: utf-8 -*-
"""Word COM 操作独立进程入口。

为什么要独立进程：Word COM 调用（打开文档/导出 PDF）遇到文件被占用、损坏提示、
弹出模态框时会**永久挂起**，把 GUI 的工作线程一起拖死（用户看到"正在生成报告"
转一小时）。独立子进程 + 超时强杀，主程序最多等 2 分钟自动降级。

用法：
  python -m plugins.lab_report.word_ops copy_info <模板.doc/.docx> <目标.docx> [fill_json]
  python -m plugins.lab_report.word_ops topdf <源.docx> <输出.pdf>
stdout: OK|<说明> 或 ERR|<原因>；退出码 0=成功。
"""
from __future__ import annotations
import os
import re
import json
import shutil
import sys
import tempfile

# 信息区标签：一行/一格里出现 ≥2 个「标签：」即认定为模板信息行（标题栏）。
_INFO_LABELS = (
    "实验课程", "课程名称", "课程编号", "实验名称", "实验题目", "实验项目",
    "报告名称", "实验编号", "实验序号", "实验类型", "实验类别", "姓名", "学号",
    "班级", "专业班级", "专业", "年级", "学院", "院系", "指导教师", "指导老师",
    "任课教师", "实验日期", "实验时间", "实验成绩", "实验学分", "组号", "学年",
    "学期",
)

# 填充别名：模板字段叫法各校不同（实验课程/课程名称…），按别名认领再填值。
_ALIASES = {
    "实验课程": ("实验课程", "课程名称", "课程"),
    "实验名称": ("实验名称", "实验题目", "实验项目", "报告名称", "题目"),
    "实验编号": ("实验编号", "实验序号", "编号"),
    "姓名": ("姓名", "学生姓名"),
    "学号": ("学号", "学生学号"),
    "指导教师": ("指导教师", "指导老师", "任课教师", "教师"),
    "实验日期": ("实验日期", "日期"),
    "实验时间": ("实验时间",),
    "年级": ("年级",),
    "班级": ("班级", "专业班级"),
    "学院": ("学院", "院系"),
    "学年": ("学年",),
    "学期": ("学期",),
}

_LABEL_RE = re.compile(r"(?<![\u4e00-\u9fff])(" + "|".join(_INFO_LABELS) + r")[：:]")
_CHAPTER_RE = re.compile(
    r"^\s*([一二三四五六七八九十]{1,3}\s*[、．.·]|"
    r"第[一二三四五六七八九十0-9]{1,3}\s*[章节部分篇]|\d{1,2}\s*[、．.])")
_RULE_RE = re.compile(r"[\s\-\u2014\u2500\u2013_=~=~.·*#|｜'\"<>]{2,}")


def _clean_para_text(t: str) -> str:
    # 手动换行 \x0b 保留成制表符：两行直接粘连（值→下个字段）会让
    # 『上一个值+下一个标签』连读，字段识别错位（表格/多行合一模板实测坑）
    t = (t or "").replace("\x0b", "\t")
    for ch in ("\r", "\x07", "\xa0"):
        t = t.replace(ch, "")
    return t.strip()


def _label_pattern(name: str) -> str:
    """标签各字之间允许空格/制表符（模板常见『实 验 名 称：』这种手工排版）。"""
    return r"[\t \u3000]*".join(re.escape(c) for c in (name or ""))


_LABEL_ALT = (r"(?<![\u4e00-\u9fff])(?:"
              + "|".join(_label_pattern(x) for x in _INFO_LABELS) + ")")


def _info_labels(text: str) -> set:
    """文本里出现的规范信息标签集合（容忍字间空格）。"""
    out = set()
    for lab in _INFO_LABELS:
        if re.search(r"(?<![\u4e00-\u9fff])" + _label_pattern(lab) + r"[：:]",
                     text or ""):
            out.add(lab)
    return out


def _blank_field(text: str, label: str) -> str:
    """找『label：』后为空的字段 → 返回模板里的**实际写法**（含空格/冒号，
    供原样替换，不改模板排版）；标签不存在或已有值返回 ''。"""
    t = text or ""
    for m in re.finditer(r"(?<![\u4e00-\u9fff])" + _label_pattern(label)
                         + r"[：:]", t):
        seg = t[m.end():]
        # 下一个「字段：」按已知字段词表匹配（容忍字间空格）——不能把
        # 『张三+实验编号』连读成一个字段，否则已填字段被误判为空
        m2 = re.search(_LABEL_ALT + r"[：:]", seg)
        tail = seg[:m2.start()] if m2 else seg
        if not tail.strip("\t \u3000"):
            return m.group(0)
    return ""


def _is_chapter(text: str) -> bool:
    s = (text or "").strip()
    if not s:
        return False
    return bool(_CHAPTER_RE.match(s)) or ("实验目的" in s and len(s) <= 24)


def _is_rule_line(text: str) -> bool:
    """分割线（————、____、**** 等）。"""
    s = (text or "").strip()
    return len(s) >= 2 and bool(_RULE_RE.fullmatch(s))


def fill_for_label(label: str, fill: dict) -> str:
    """按标签找填充值（支持别名：『课程名称』也能拿到『实验课程』的值）。"""
    fill = fill or {}
    v = str(fill.get(label) or "").strip()
    if v:
        return v
    for key, names in (_ALIASES or {}).items():
        if label == key or label in names:
            v = str(fill.get(key) or "").strip()
            if v:
                return v
    return ""


def set_field_value(text: str, label: str, value: str) -> str:
    """范本模式：把『label：』后的值**整体**换成 value（到下一个字段/制表符/
    行尾为止）。value='' 一律清空——范本里他人的姓名/学号/成绩绝不保留。
    只动值，标签写法与排版（空格/制表符）不改。"""
    t = text or ""
    m = re.search(r"(?<![\u4e00-\u9fff])" + _label_pattern(label) + r"[：:]", t)
    if not m:
        return t
    rest = t[m.end():]
    mb = re.search(_LABEL_ALT + r"[：:]|[\t\n]", rest)
    cut = m.end() + (mb.start() if mb else len(rest))
    return t[:m.end()] + (value or "") + t[cut:]


def _open_word():
    import win32com.client
    # DispatchEx：总是新建 Word 实例。Word.Application 是 MultiUse 服务器，
    # 普通 Dispatch 会连上残留的卡死实例（弹窗挂着），新调用跟着一起挂。
    try:
        word = win32com.client.DispatchEx("Word.Application")
    except Exception:
        word = win32com.client.Dispatch("Word.Application")
    word.Visible = False
    word.DisplayAlerts = 0
    return word


def _safe_copy(path: str) -> str:
    """复制一份再打开——被占用的原件不弹锁提示（COM 挂起头号原因）。"""
    tmp = tempfile.mkdtemp(prefix="wordops_")
    dst = os.path.join(tmp, os.path.basename(path))
    shutil.copyfile(path, dst)
    return dst


def _find_in_range(rng, find_text: str, replace: str = "") -> bool:
    """在 rng 内查找（可选替换第一个匹配）。Wrap=0 防止跑出范围。
    注意：必须**位置参数**调用 Execute——win32com 动态派发下关键字参数
    ReplaceWith/Replace 不生效（返回 True 却不替换，坑实测）。"""
    f = rng.Find
    f.ClearFormatting()
    f.Replacement.ClearFormatting()
    f.Text = find_text
    f.Forward = True
    f.Wrap = 0          # wdFindStop
    f.Format = False
    f.MatchWildcards = False
    if replace:
        # (FindText, MatchCase, MatchWholeWord, MatchWildcards, MatchSoundsLike,
        #  MatchAllWordForms, Forward, Wrap, Format, ReplaceWith, Replace)
        return bool(f.Execute(find_text, False, False, False, False, False,
                              True, 0, False, replace, 1))   # wdReplaceOne
    return bool(f.Execute())


def copy_info(template_path: str, docx_path: str, fill_json: str = "") -> str:
    """模板头部（顶部标题→信息栏→分割线）**原格式**复制进 docx 开头。

    识别策略（对各校模板宽容）：
      ① 信息区 = 含 ≥2 个「标签：」的行（表格网格/制表位都认）；
      ② 顶部标题 = 信息区上方离得最近的「××报告/实习/实践」短行；
      ③ 结束边界 = 信息区后第一个实质段落（章节标题如「一、实验目的」）之前——
         绝不把模板正文搬进报告（旧逻辑 +3000 字符会连正文一起抄）。
    fill_json = {"实验名称": "...", "姓名": "..."}：模板留空的字段按原格式填值。
    """
    try:
        fill = json.loads(fill_json) if fill_json else {}
        if not isinstance(fill, dict):
            fill = {}
    except Exception:
        fill = {}
    blanks = []      # 复制后仍留空的字段（回显用）
    filled_n = 0     # 实际填上的字段数（按替换成功计，不按有值计）
    try:
        word = _open_word()
        try:
            # 注意：不能 ReadOnly 打开——后面要往留空字段里填值（开的是临时副本，原件不动）
            tpl = word.Documents.Open(_safe_copy(template_path))
            try:
                paras = tpl.Paragraphs
                n = paras.Count
                texts = [_clean_para_text(str(paras(i).Range.Text or ""))
                         for i in range(1, n + 1)]

                # ① 信息区起止
                i0 = -1
                for i, t in enumerate(texts):
                    if len(_info_labels(t)) >= 2:
                        i0 = i
                        break
                if i0 < 0:
                    # 宽松兜底：单标签行但附近 3 段内累计 ≥3 个标签（表格分格模板）
                    for i, t in enumerate(texts):
                        if not _info_labels(t):
                            continue
                        near = set()
                        for j in range(i, min(i + 6, n)):
                            near |= _info_labels(texts[j])
                        if len(near) >= 3:
                            i0 = i
                            break
                if i0 < 0:
                    return "ERR|模板里没找到信息区（如『实验课程：』『姓名：』信息行）"

                # ② 顶部标题（信息区上方最近的「报告/实习/实践」短行）
                start_i = i0
                for j in range(i0 - 1, -1, -1):
                    s = texts[j]
                    if s and len(s) <= 40 and ("报告" in s or "实习" in s
                                              or "实践" in s or "总结" in s):
                        start_i = j
                        break

                # ③ 标题栏结束边界：从 i0 起连续吞掉「信息行 / 空段落（表格的
                #    空单元格）/ 分割线」，第一个实质非信息段落即边界。
                #    表格模板实测坑：空单元格是独立空段落，若『遇到空行就停』，
                #    填值范围会截到第一行——只剩『年级』被填。
                end_i = n
                for j in range(i0, min(i0 + 40, n)):
                    s = texts[j]
                    if not s or _is_rule_line(s) or _info_labels(s):
                        continue
                    end_i = j
                    break

                # ④ 填充模板留空字段（原格式：用模板里的**实际写法**原样替换，
                #    容忍『实 验 名 称：』这类字间空格）。
                #    必须在计算复制边界**之前**做——填值会插字，先算好的 Range
                #    位置会失效，复制边界会截在半行上（实测丢过『学号：』后半截）。
                filled_n = 0
                for label, value in (fill or {}).items():
                    value = str(value or "").strip()
                    if not value:
                        continue
                    names = _ALIASES.get(str(label).strip(),
                                         (str(label).strip(),))
                    for i in range(start_i, end_i):
                        t = texts[i]
                        hit = ""
                        for name in names:
                            if name:
                                hit = _blank_field(t, name)
                            if hit:
                                break
                        if not hit:
                            continue
                        if _find_in_range(paras(i + 1).Range, hit,
                                          hit + value):
                            texts[i] = t.replace(hit, hit + value, 1)
                            filled_n += 1
                        break   # 每个值只填第一个空位

                # 复制后仍留空的字段回显（= 没有来源、需要手填的；有来源的都已填）
                blanks = []
                for i in range(start_i, end_i):
                    for lab in sorted(_info_labels(texts[i])):
                        if _blank_field(texts[i], lab) and lab not in blanks:
                            blanks.append(lab)

                # ⑤ 复制边界（取位置：必须在填值之后）
                end_pos = (paras(end_i + 1).Range.Start if end_i < n
                           else tpl.Content.End)
                start_pos = paras(start_i + 1).Range.Start

                # 信息区在表格里时，整表进标题栏（不切半张表）
                try:
                    if paras(i0 + 1).Range.Tables.Count > 0:
                        tb = paras(i0 + 1).Range.Tables(1)
                        end_pos = max(end_pos, tb.Range.End)
                        start_pos = min(start_pos, tb.Range.Start)
                except Exception:
                    pass

                block = tpl.Range(start_pos, end_pos)
                doc = word.Documents.Open(_safe_copy(docx_path))
                try:
                    ins = doc.Range(0, 0)
                    ins.FormattedText = block.FormattedText
                    doc.Save()
                    try:
                        shutil.copyfile(doc.FullName, docx_path)   # 写回原路径
                    except Exception:
                        pass
                finally:
                    doc.Close(False)
            finally:
                tpl.Close(False)
        finally:
            word.Quit()
        msg = "OK|已按模板原格式复制标题+信息栏"
        if filled_n:
            msg += "（已自动填写 %d 项）" % filled_n
        if blanks:
            msg += "；无来源留空待手填：%s" % "、".join(blanks)
        return msg
    except Exception as e:
        return "ERR|" + str(e)[:100]


def topdf(docx_path: str, pdf_path: str) -> str:
    """docx → PDF（Word 导出）。"""
    try:
        word = _open_word()
        try:
            doc = word.Documents.Open(_safe_copy(docx_path), ReadOnly=True)
            try:
                doc.ExportAsFixedFormat(os.path.abspath(pdf_path), 17)   # wdExportFormatPDF
            finally:
                doc.Close(False)
        finally:
            word.Quit()
        if os.path.exists(pdf_path):
            return "OK|已生成 PDF"
        return "ERR|PDF 转换未产出文件（可用 Word 打开 docx 另存为 PDF）"
    except Exception as e:
        return "ERR|" + str(e)[:100]


def main():
    if len(sys.argv) < 4:
        print("ERR|参数不足")
        return 1
    op, a1, a2 = sys.argv[1], sys.argv[2], sys.argv[3]
    extra = sys.argv[4] if len(sys.argv) > 4 else ""
    out = copy_info(a1, a2, extra) if op == "copy_info" else topdf(a1, a2) \
        if op == "topdf" else "ERR|未知操作"
    print(out)
    return 0 if out.startswith("OK|") else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
