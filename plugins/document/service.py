# -*- coding: utf-8 -*-
"""文档内容抽取插件：OCR + 文件提取器。

- ocr: 本地 RapidOCR 识图（离线免费）；
- extract: PPT/PPTX/DOCX/PDF/TXT/图片 抽取文本（含 .doc/.ppt 老格式三级解析），
  结果按 hash+mtime 缓存到 data/cache。

由 plugins/document/service.py 承载实现；app/services/ocr.py 与
app/services/extractor.py 均为再导出 shim。
"""
from __future__ import annotations
import json
import os
import re
import time
import hashlib
import shutil
import subprocess
import tempfile
from pathlib import Path
from dataclasses import dataclass, asdict

from kernel.paths import CACHE_DIR

# ================= OCR（RapidOCR）=================
_ocr = None
_tried = False


def _get_ocr():
    global _ocr, _tried
    if _ocr is None and not _tried:
        _tried = True
        try:
            from rapidocr_onnxruntime import RapidOCR
            _ocr = RapidOCR()
        except Exception:
            _ocr = None
    return _ocr


def ocr_available() -> bool:
    return _get_ocr() is not None


def ocr_image(path: str) -> str:
    """识别一张图片，返回按行拼接的文字。失败返回空串。"""
    eng = _get_ocr()
    if eng is None or not path or not os.path.exists(path):
        return ""
    try:
        res, _ = eng(path)
        if not res:
            return ""
        lines = []
        for item in res:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                txt = item[1]
            elif isinstance(item, dict):
                txt = item.get("text", "")
            else:
                txt = str(item)
            txt = str(txt).strip()
            if txt:
                lines.append(txt)
        return chr(10).join(lines)
    except Exception:
        return ""


def ocr_bytes(data: bytes, suffix: str = ".png") -> str:
    """识别内存里的图片字节。"""
    if not data:
        return ""
    try:
        fd, tmp = tempfile.mkstemp(suffix=suffix)
        os.close(fd)
        with open(tmp, "wb") as f:
            f.write(data)
        try:
            return ocr_image(tmp)
        finally:
            try:
                os.remove(tmp)
            except Exception:
                pass
    except Exception:
        return ""


# ================= 文件内容提取器 =================
# P2-7：解析上限（可配）
LIMITS = {"max_bytes": 80 * 1024 * 1024, "max_pages": 200, "max_seconds": 60}


def configure_limits(**kw) -> dict:
    """配置解析上限：max_bytes / max_pages / max_seconds。"""
    for k, v in kw.items():
        if k in LIMITS and isinstance(v, (int, float)) and v > 0:
            LIMITS[k] = int(v)
    return dict(LIMITS)


@dataclass
class ExtractResult:
    ok: bool = False
    kind: str = None
    text: str = None
    pages: int = 0
    images: int = 0
    error: str = None
    warnings: str = ""   # P2-7：非致命提示（编码兜底 / N 张图未识别 / 空文本）


def extract_file(path: str) -> ExtractResult:
    p = Path(path)
    if not p.exists():
        return ExtractResult(ok=False, error="文件不存在: " + str(path))
    # P2-7：体积上限
    try:
        size = p.stat().st_size
        if size > LIMITS["max_bytes"]:
            return ExtractResult(ok=False, error="文件 %.1fMB 超过解析上限 %.0fMB"
                                 % (size / 1024 / 1024, LIMITS["max_bytes"] / 1024 / 1024))
    except Exception:
        pass
    t0 = time.time()
    ext = p.suffix.lower()
    try:
        if ext == ".pptx":
            r = _extract_pptx(p)
        elif ext == ".ppt":
            r = _extract_legacy(p, "pptx")
        elif ext == ".docx":
            r = _extract_docx(p)
        elif ext == ".doc":
            r = _extract_legacy(p, "docx")
        elif ext == ".pdf":
            r = _extract_pdf(p)
        elif ext in (".txt", ".md", ".csv"):
            r = _extract_txt(p)
        elif ext in (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp"):
            r = _extract_image(p)
        else:
            return ExtractResult(ok=False, kind=ext, error="不支持的格式: " + ext)
    except Exception as e:
        return ExtractResult(ok=False, kind=ext, error=str(e))
    # P2-7：耗时上限提示（不硬杀，透出说明）
    dt = time.time() - t0
    if dt > LIMITS["max_seconds"]:
        r.warnings = (r.warnings + "；" if r.warnings else "") + \
            "解析耗时 %.0fs 超过上限 %ds" % (dt, LIMITS["max_seconds"])
    return r


# ---------- P2-7：解析缓存（文件 hash+mtime → data/cache） ----------
def _cache_key(path: Path) -> str:
    st = path.stat()
    h = hashlib.sha1()
    h.update(str(path.resolve()).encode("utf-8", "replace"))
    h.update(b"|")
    h.update(("%d|%.6f|" % (st.st_size, st.st_mtime)).encode())
    try:
        h.update(path.read_bytes()[:65536])
    except Exception:
        pass
    return h.hexdigest()[:24]


def extract_file_cached(path: str) -> ExtractResult:
    """带缓存的解析：同文件（hash+mtime）直接回放缓存结果。"""
    p = Path(path)
    if not p.exists():
        return ExtractResult(ok=False, error="文件不存在: " + str(path))
    cf = None
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cf = CACHE_DIR / ("extract_%s.json" % _cache_key(p))
        if cf.exists():
            d = json.loads(cf.read_text(encoding="utf-8"))
            return ExtractResult(**d)
    except Exception:
        cf = None   # 缓存损坏/不可写 → 直接重解析
    r = extract_file(path)
    try:
        if cf is not None:
            cf.write_text(json.dumps(asdict(r), ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return r


def extract_many(paths: list) -> str:
    parts = []
    for i, path in enumerate(paths, 1):
        r = extract_file_cached(path)   # P2-7：命中缓存
        name = Path(path).name
        body = (r.text or "").strip()
        if r.ok and body:
            head = "【附件" + str(i) + "：" + name + "】"
            if r.warnings:   # P2-7：失败/异常原因透出
                head += "(提示: " + r.warnings + ")"
            parts.append(head + chr(10) + body)
        else:
            note = r.error or (r.warnings or "无文本内容")
            parts.append("【附件" + str(i) + "：" + name + "】(解析失败: " + str(note) + ")")
    return (chr(10) + chr(10)).join(parts)


def _extract_pptx(p: Path) -> ExtractResult:
    from pptx import Presentation
    prs = Presentation(str(p))
    out = []
    images = 0
    img_miss = 0   # P2-7：未识别出文字的图
    nl = chr(10)
    for idx, slide in enumerate(prs.slides, 1):
        if idx > LIMITS["max_pages"]:   # P2-7：页数上限
            break
        texts = []
        for shape in slide.shapes:
            try:
                img = getattr(shape, "image", None)
                if img:
                    images += 1
                    try:
                        itxt = ocr_bytes(img.blob, suffix="." + str(getattr(img, "ext", "png") or "png"))
                        if itxt.strip():
                            texts.append("[图片文字] " + itxt.strip())
                        else:
                            img_miss += 1   # P2-7：M 张图未识别
                    except Exception:
                        img_miss += 1
            except Exception:
                pass
            if getattr(shape, "has_text_frame", False):
                for para in shape.text_frame.paragraphs:
                    t = "".join(run.text for run in para.runs)
                    if t.strip():
                        texts.append(t.strip())
            if getattr(shape, "has_table", False):
                for row in shape.table.rows:
                    cells = [c.text.strip() for c in row.cells]
                    texts.append(" | ".join(cells))
        try:
            if slide.has_notes_slide:
                nt = slide.notes_slide.notes_text_frame.text
                if nt.strip():
                    texts.append("(备注)" + nt.strip())
        except Exception:
            pass
        if texts:
            out.append("【第" + str(idx) + "页】" + nl + nl.join(texts))
    warn = ""
    if img_miss:   # P2-7：失败原因透出（"M 张图未识别"）
        warn = "%d 张图未识别出文字（可能没字或 OCR 引擎不可用）" % img_miss
    if len(prs.slides) > LIMITS["max_pages"]:
        warn = (warn + "；" if warn else "") + "PPT 超过 %d 页，仅解析前 %d 页" % (
            LIMITS["max_pages"], LIMITS["max_pages"])
    return ExtractResult(ok=True, kind="pptx", text=(nl + nl).join(out),
                         pages=min(len(prs.slides), LIMITS["max_pages"]),
                         images=images, warnings=warn)


def _extract_docx(p: Path) -> ExtractResult:
    from docx import Document
    doc = Document(str(p))
    nl = chr(10)
    out = []
    for para in doc.paragraphs:
        if para.text.strip():
            out.append(para.text.strip())
    for table in doc.tables:
        for row in table.rows:
            out.append(" | ".join(c.text.strip() for c in row.cells))
    return ExtractResult(ok=True, kind="docx", text=nl.join(out))


def _extract_pdf(p: Path) -> ExtractResult:
    nl = chr(10)
    errs = []
    out = []
    try:
        import pdfplumber
        with pdfplumber.open(str(p)) as pdf:
            for i, page in enumerate(pdf.pages):
                if i >= LIMITS["max_pages"]:   # P2-7：页数上限
                    break
                out.append(page.extract_text() or "")
        total = len(out)
        warn = ""
        if total >= LIMITS["max_pages"]:
            warn = "PDF 超过 %d 页，仅解析前 %d 页" % (LIMITS["max_pages"], total)
        body = nl.join(out)
        if not body.strip():
            warn = (warn + "；" if warn else "") + "PDF 无可提取文本（可能是扫描件/图片版）"
        return ExtractResult(ok=True, kind="pdf", text=body, pages=total, warnings=warn)
    except Exception as e:
        errs.append("pdfplumber: " + str(e)[:80])
    try:
        import pypdf
        reader = pypdf.PdfReader(str(p))
        out = []
        for i, pg in enumerate(reader.pages):
            if i >= LIMITS["max_pages"]:
                break
            out.append(pg.extract_text() or "")
        body = nl.join(out)
        warn = "" if body.strip() else "PDF 无可提取文本（可能是扫描件/图片版）"
        return ExtractResult(ok=True, kind="pdf", text=body, pages=len(out), warnings=warn)
    except Exception as e:
        errs.append("pypdf: " + str(e)[:80])
    # P2-7：失败原因透出
    return ExtractResult(ok=False, kind="pdf", error="PDF 解析失败（" + "；".join(errs) + "）")


def _extract_txt(p: Path) -> ExtractResult:
    # P2-7：编码链 BOM → utf-8 strict → gb18030 → 兜底（并提示可能乱码）
    data = p.read_bytes()
    if data.startswith(b"\xef\xbb\xbf"):
        return ExtractResult(ok=True, kind="txt", text=data.decode("utf-8-sig", "replace"))
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return ExtractResult(ok=True, kind="txt", text=data.decode("utf-16"))
        except Exception:
            pass
    try:
        return ExtractResult(ok=True, kind="txt", text=data.decode("utf-8"))
    except Exception:
        pass
    try:
        return ExtractResult(ok=True, kind="txt", text=data.decode("gb18030"),
                             warnings="原文为 GB18030/GBK 编码（已转换为文本）")
    except Exception:
        pass
    return ExtractResult(ok=True, kind="txt", text=data.decode("latin-1"),
                         warnings="文本编码无法确定，已兜底解码（可能乱码）")


def _extract_image(p: Path) -> ExtractResult:
    if not ocr_available():
        # P2-7：区分"引擎坏"
        return ExtractResult(ok=False, kind="image",
                             error="OCR 引擎不可用（pip install rapidocr_onnxruntime）")
    try:
        txt = ocr_image(str(p))
    except Exception as e:
        return ExtractResult(ok=False, kind="image", error="OCR 引擎出错: " + str(e)[:100])
    if not (txt or "").strip():
        # P2-7：区分"没字"
        return ExtractResult(ok=True, kind="image", text="",
                             warnings="图中未识别到文字（可能确实没字）")
    return ExtractResult(ok=True, kind="image", text=txt)


def _extract_legacy(p: Path, to_ext: str) -> ExtractResult:
    """老格式 .doc/.ppt（OLE 复合文档）三级解析：

    1) LibreOffice headless 转换（装了最好）；
    2) Windows COM（Office/WPS 注册了 Word/PowerPoint 时）转换；
    3) OLE 纯文本提取（ppt 走记录级 TextAtom；doc 走文本段扫描）——
       只保文本不保格式，尽力而为；全失败则明确提示另存。
    """
    ext = p.suffix.lower()
    # 1) LibreOffice
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if soffice:
        with tempfile.TemporaryDirectory() as td:
            try:
                subprocess.run([soffice, "--headless", "--convert-to", to_ext,
                                "--outdir", td, str(p)], capture_output=True, timeout=60)
                newf = Path(td) / (p.stem + "." + to_ext)
                if newf.exists():
                    r = extract_file(str(newf))
                    if r.ok and (r.text or "").strip():   # 转出空文本 → 继续降级
                        r.warnings = ((r.warnings + "；") if r.warnings else "") + \
                            "老格式经 LibreOffice 转换解析"
                        return r
            except Exception:
                pass
    # 2) Windows COM（Office/WPS）
    r = _com_convert(p, to_ext)
    if r is not None:
        return r
    # 3) OLE 纯文本提取（保底：文本在，格式丢）
    try:
        data = p.read_bytes()
    except Exception as e:
        return ExtractResult(ok=False, kind=ext, error="读取失败: " + str(e)[:80])
    is_ole = data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    texts = []
    if is_ole:
        stream = _ole_stream(data, "PowerPoint Document" if ext == ".ppt" else "WordDocument")
        if ext == ".ppt":
            texts = _ole_ppt_text(stream if stream is not None else data)
        else:
            texts = _ole_doc_text(stream if stream is not None else data)
    if not texts:
        texts = _readable_runs(data)   # 非 OLE / 流读取失败：全文可读段扫描
    body = "\n".join(texts).strip()
    if not body:
        return ExtractResult(ok=False, kind=ext,
            error="老版 " + ext + " 未能提取到文本，请在 Office/WPS 里另存为 ."
                  + to_ext + " 后重试")
    warn = ("老格式(.%s)为文本级提取（格式/插图丢失），建议另存为 .%s 以获得完整内容"
            % (ext.lstrip("."), to_ext))
    return ExtractResult(ok=True, kind=ext + "(legacy)", text=body, warnings=warn)


def _com_convert(p: Path, to_ext: str):
    """Windows COM 转换（Office/WPS）→ 解析产物；不可用/失败返回 None。"""
    try:
        import win32com.client  # noqa: F401
    except Exception:
        return None
    ext = p.suffix.lower()
    app = None
    try:
        import pythoncom
        pythoncom.CoInitialize()
    except Exception:
        pass
    try:
        if ext == ".doc":
            app = win32com.client.Dispatch("Word.Application")
            app.Visible = False
            doc = app.Documents.Open(str(p), ReadOnly=True)
            out = p.with_suffix("." + to_ext)
            doc.SaveAs(str(out), FileFormat=16)   # wdFormatDocumentDefault → docx
            doc.Close(False)
        else:
            app = win32com.client.Dispatch("PowerPoint.Application")
            pres = app.Presentations.Open(str(p), WithWindow=False, ReadOnly=True)
            out = p.with_suffix("." + to_ext)
            pres.SaveAs(str(out), FileFormat=24)   # ppSaveAsOpenXMLPresentation → pptx
            pres.Close()
        app.Quit()
        if out.exists():
            r = extract_file(str(out))
            if r.ok and (r.text or "").strip():   # 转出空文本 → 让调用方继续降级
                r.warnings = ((r.warnings + "；") if r.warnings else "") + \
                    "老格式经本机 Office/WPS 转换解析"
                return r
    except Exception:
        try:
            if app is not None:
                app.Quit()
        except Exception:
            pass
    return None


def _ole_stream(data: bytes, name: str):
    """从 OLE 复合文档字节里取指定流；失败返回 None。"""
    try:
        import io
        import olefile
        ole = olefile.OleFileIO(io.BytesIO(data))
        try:
            if ole.exists(name):
                return ole.openstream(name).read()
        finally:
            ole.close()
    except Exception:
        pass
    return None


def _ole_ppt_text(data: bytes) -> list:
    """PPT 文本提取：滑动扫描记录头，取 TextCharsAtom(4000)/TextBytesAtom(4008)/CString(4026)。

    滑动扫描（而非从头逐记录 walk）：OLE 文件头/未知前缀会打断 walk，
    扫描式对流内垃圾免疫，容忍少量假命中（可读性过滤兜底）。
    """
    import struct
    out = []
    i, n = 0, len(data)
    while i + 8 <= n:
        verinst, rectype, reclen = struct.unpack_from("<HHI", data, i)
        ver = verinst & 0xF
        body = i + 8
        if ver == 0xF and 0 < reclen <= n - body:
            i = body   # container：进入内容继续扫
            continue
        if rectype in (4000, 4008, 4026) and ver <= 2 and 0 <= reclen <= n - body:
            raw = data[body:body + reclen]
            if rectype in (4000, 4026):
                txt = raw.decode("utf-16-le", "replace")
            else:
                txt = raw.decode("gb18030", "replace")
            s = txt.strip()
            if s and any(c.isalpha() or "\u4e00" <= c <= "\u9fff" for c in s):
                out.append(s)
            i = body + reclen
            continue
        i += 2   # 未对齐：滑动
    return out


def _readable_runs(text, min_len: int = 6) -> list:
    """从（可能掺二进制的）文本/字节里捞连续可读段。"""
    if isinstance(text, (bytes, bytearray)):
        text = bytes(text).decode("utf-8", "replace")
    pat = re.compile(r"[\u4e00-\u9fff\u3000-\u303fA-Za-z0-9"
                     r"，。！？；：“”‘’（）【】、《》\s.,!?;:'\"()\[\]<>\-/_%+*=@#&$~^|]{"
                     + str(int(min_len)) + r",}")
    out = []
    for m in pat.finditer(text):
        s = m.group().strip()
        if len(s) >= min_len and any(c.isalpha() or "\u4e00" <= c <= "\u9fff" for c in s):
            out.append(s)
    return out


def _ole_doc_text(data: bytes) -> list:
    """WordDocument 流粗提取：UTF-16LE 与 ANSI 两路解码捞可读段（格式丢、文本在）。"""
    runs_u16 = _readable_runs(data.decode("utf-16-le", "replace"))
    runs_ansi = []
    for enc in ("gb18030", "cp1252"):
        try:
            runs_ansi = _readable_runs(data.decode(enc, "replace"))
            break
        except Exception:
            continue
    # 取覆盖文本量更多的一路（另一路多为乱码噪音）
    pick = runs_u16 if sum(len(x) for x in runs_u16) >= sum(len(x) for x in runs_ansi) else runs_ansi
    seen, out = set(), []
    for s in pick:
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out