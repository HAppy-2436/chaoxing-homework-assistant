# -*- coding: utf-8 -*-
"""P3 报告截图归档 + docx 内嵌图片 离线测试。

A. append_shots_to_md：截图追加为 Markdown 图片块，缺失文件给警告；
B. writer.to_docx_ex：带图 md → docx 内嵌图片（inline_shapes >= 1）；
C. 图片缺失/损坏时 docx 降级为占位文本不崩。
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
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


def make_png(p: pathlib.Path):
    """最小合法 PNG（1x1 透明）。"""
    import base64
    data = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
    p.write_bytes(data)
    return p


def main():
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="shot_"))
    from plugins.lab_report.writer import Writer, append_shots_to_md

    print("== A. append_shots_to_md ==")
    png1 = make_png(tmp / "s1.png")
    png2 = make_png(tmp / "s2.png")
    md = tmp / "r.md"
    md.write_text("# 报告\n\n正文。", encoding="utf-8")
    warns = append_shots_to_md(str(md), [str(png1), str(png2), str(tmp / "no.png")])
    txt = md.read_text(encoding="utf-8")
    check("追加截图章节", "## 附：实验结果截图" in txt)
    check("两图均引用", txt.count("![实验结果]") == 2, txt)
    check("缺失截图警告", any("缺失" in w for w in warns), warns)
    warns2 = append_shots_to_md(str(tmp / "不存在.md"), [str(png1)])
    check("md 不存在时警告不崩", any("截图追加失败" in w for w in warns2), warns2)

    print("== B. docx 内嵌图片 ==")
    w = Writer(None)
    ok, out, msg = w.to_docx_ex(str(md))
    check("docx 转换成功", ok, msg)
    if ok:
        from docx import Document
        doc = Document(out)
        check("inline_shapes >= 2", len(doc.inline_shapes) >= 2, len(doc.inline_shapes))
        check("含章节标题", any("实验结果截图" in p.text for p in doc.paragraphs))

    print("== C. 图片缺失降级占位 ==")
    md2 = tmp / "r2.md"
    md2.write_text("# 报告\n\n![图](%s)\n" % str(tmp / "gone.png").replace("\\", "/"),
                   encoding="utf-8")
    ok2, out2, msg2 = w.to_docx_ex(str(md2))
    check("缺图 docx 仍转换成功", ok2, msg2)
    if ok2:
        from docx import Document
        doc2 = Document(out2)
        check("缺图有占位文本", any("图片缺失" in p.text for p in doc2.paragraphs),
              [p.text for p in doc2.paragraphs])
        check("缺图不误嵌", len(doc2.inline_shapes) == 0, len(doc2.inline_shapes))

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
