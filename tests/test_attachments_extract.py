# -*- coding: utf-8 -*-
"""P2-7 离线测试：附件与材料链路。

A. 同名附件唯一化（优先 suggested_filename）+ 后缀识别；
B. TXT 编码链 BOM→utf-8→gb18030（乱码附件能识别并提示）；
C. 解析缓存（hash+mtime → data/cache）；D. 体积/页数上限可配；
E. OCR 失败原因透出（"M 张图未识别" / 引擎坏 vs 没字）；F. PDF 空文本提示。
"""
from __future__ import annotations
import os
import sys
import json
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
    tmp = ROOT / "tests" / "_tmp_attach"
    tmp.mkdir(exist_ok=True)

    print("== A. 同名唯一化 + 后缀识别 ==")
    from plugins.materials.attachments import resolve_name
    taken = set()
    n1 = resolve_name("实验报告.docx", "实验报告", "/down/xx", taken, 1)
    n2 = resolve_name("实验报告.docx", "实验报告", "/down/xx", taken, 2)
    n3 = resolve_name("", "附件材料", "https://x.com/att/file.pdf?sign=1", taken, 3)
    n4 = resolve_name("", "无后缀附件", "https://x.com/att/get?id=9", taken, 4)
    check("优先 suggested_filename", n1 == "实验报告.docx", n1)
    check("同名唯一化加序号", n1 != n2 and n2 == "实验报告_2.docx", repr((n1, n2)))
    check("后缀从 URL 识别", n3 == "附件材料.pdf", n3)
    check("无从识别则 .bin", n4 == "无后缀附件.bin", n4)

    print("== B. TXT 编码链 ==")
    from plugins.document.service import extract_file
    f_bom = tmp / "bom.txt"
    f_bom.write_bytes(b"\xef\xbb\xbf" + "中文内容BOM".encode("utf-8"))
    r = extract_file(str(f_bom))
    check("BOM utf-8-sig 解码", r.ok and r.text == "中文内容BOM", repr(r.text))
    f_utf = tmp / "plain.txt"
    f_utf.write_bytes("纯 UTF-8 中文".encode("utf-8"))
    r = extract_file(str(f_utf))
    check("utf-8 strict 解码", r.ok and r.text == "纯 UTF-8 中文", repr(r.text))
    f_gb = tmp / "gb.txt"
    f_gb.write_bytes("GBK 编码的中文文本".encode("gb18030"))
    r = extract_file(str(f_gb))
    check("gb18030 解码不乱码", r.ok and r.text == "GBK 编码的中文文本", repr(r.text))
    check("gb18030 转换有提示", "GB18030" in (r.warnings or ""), repr(r.warnings))

    print("== C. 解析缓存（hash+mtime） ==")
    import plugins.document.service as ex
    calls = []
    orig_extract = ex.extract_file

    def counted(path):
        calls.append(path)
        return orig_extract(path)
    ex.extract_file = counted
    try:
        r1 = ex.extract_file_cached(str(f_utf))
        r2 = ex.extract_file_cached(str(f_utf))
        check("第二次命中缓存", len(calls) == 1, str(len(calls)))
        check("缓存结果一致", r1.text == r2.text and r1.ok)
        caches = list((ROOT / "data" / "cache").glob("extract_*.json"))
        check("缓存文件落盘 data/cache", len(caches) >= 1, str(caches))
    finally:
        ex.extract_file = orig_extract

    print("== D. 体积/页数上限可配 ==")
    orig_limits = dict(ex.LIMITS)
    try:
        ex.configure_limits(max_bytes=10)
        r = extract_file(str(f_utf))
        check("超体积上限被拦", (not r.ok) and "超过解析上限" in (r.error or ""), repr(r.error))
        ex.configure_limits(max_bytes=10 * 1024 * 1024, max_pages=1)
        check("configure_limits 回显", ex.LIMITS["max_pages"] == 1, repr(ex.LIMITS))
    finally:
        ex.LIMITS.clear()
        ex.LIMITS.update(orig_limits)

    print("== E. OCR 失败原因透出 ==")
    import plugins.document.service as ocrmod
    orig_avail = ocrmod.ocr_available
    ocrmod.ocr_available = lambda: False
    try:
        img = tmp / "pic.png"
        img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 20)
        r = extract_file(str(img))
        check("引擎坏 → 错误说明", (not r.ok) and "OCR 引擎不可用" in (r.error or ""),
              repr(r.error))
    finally:
        ocrmod.ocr_available = orig_avail
    # 没字 → ok + 提示
    orig_img = ocrmod.ocr_image
    ocrmod.ocr_available = lambda: True
    ocrmod.ocr_image = lambda p: ""
    try:
        r = extract_file(str(img))
        check("没字 → ok 且提示", r.ok and "未识别到文字" in (r.warnings or ""),
              repr((r.ok, r.warnings)))
    finally:
        ocrmod.ocr_image = orig_img
        ocrmod.ocr_available = orig_avail
    # PPT 内嵌图 OCR 失败 → "M 张图未识别"
    try:
        from pptx import Presentation
        from pptx.util import Inches
        from PIL import Image
        png = tmp / "embed.png"
        Image.new("RGB", (60, 40), (10, 90, 200)).save(png)
        prs = Presentation()
        s = prs.slides.add_slide(prs.slide_layouts[6])
        s.shapes.add_picture(str(png), Inches(1), Inches(1))
        pf = tmp / "deck.pptx"
        prs.save(str(pf))
        orig_bytes = ocrmod.ocr_bytes
        ocrmod.ocr_bytes = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no ocr"))
        try:
            r = extract_file(str(pf))
            check("PPT 图未识别透出", r.ok and "张图未识别" in (r.warnings or ""),
                  repr((r.ok, r.warnings)))
        finally:
            ocrmod.ocr_bytes = orig_bytes
    except ImportError:
        check("python-pptx 未安装（跳过 PPT 用例）", True)

    print("== F. PDF 空文本提示 ==")
    try:
        from pypdf import PdfWriter
        w = PdfWriter()
        w.add_blank_page(200, 200)
        pdf = tmp / "blank.pdf"
        with open(pdf, "wb") as f:
            w.write(f)
        r = extract_file(str(pdf))
        check("空 PDF 提示扫描件可能", r.ok and "扫描件" in (r.warnings or ""),
              repr((r.ok, r.text, r.warnings)))
    except ImportError:
        check("pypdf 未安装（跳过）", True)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
