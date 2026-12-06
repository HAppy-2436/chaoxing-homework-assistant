# -*- coding: utf-8 -*-
"""附件下载器：在超星作业页找到附件(PPT/PDF/Word等)并下载到本地。

配合 extractor 读懂"作业内容在附件里"的作业。选择器可在 GUI 调整。

P2-7：同名附件唯一化（优先 suggested_filename）；每轮重新 query 元素
（DOM 失效不丢附件）；失败重试一次；后缀识别（suggested/文本/URL）。
"""
from __future__ import annotations
import re
from pathlib import Path
from urllib.parse import urlparse, unquote

DOWNLOAD_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "downloads"

FILE_EXTS = (".pptx", ".ppt", ".pdf", ".docx", ".doc", ".xlsx", ".xls", ".txt", ".md", ".zip", ".rar")

# 附件链接候选选择器（可在 GUI 覆盖）
ATTACH_SEL = ("a[href*='download'], a[href*='downLoad'], a[onclick*='down'], "
              "a[name*='ttach'], .downUrl, .influence a, a[download]")


def _is_file_link(href: str, text: str) -> bool:
    h = (href or "").lower()
    t = (text or "").lower()
    return any(e in h for e in FILE_EXTS) or any(e in t for e in FILE_EXTS)


def _sanitize(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", str(name or "")).strip()
    return name.strip(".") or ""


def _infer_suffix(*candidates) -> str:
    # P2-7：后缀识别（suggested → 文本 → URL 路径）
    for c in candidates:
        s = str(c or "")
        m = re.search(r"(\.[A-Za-z0-9]{1,6})(?:$|[?#\s])", s)
        if m and m.group(1).lower() in FILE_EXTS + (".bin",):
            return m.group(1).lower()
    return ""


def resolve_name(suggested: str, text: str, href: str, taken: set, index: int = 1) -> str:
    """P2-7：解析落盘文件名——优先 suggested_filename；同名加序号唯一化。"""
    base = _sanitize(suggested) or _sanitize(text) or ("附件%d" % index)
    if not Path(base).suffix:
        suf = _infer_suffix(text, href, unquote(urlparse(str(href or "")).path))
        base += suf or ".bin"
    name = base
    n = 1
    while name in taken or name == "":
        n += 1
        stem, dot, ext = base.rpartition(".")
        name = "%s_%d.%s" % (stem or base, n, ext) if dot else "%s_%d" % (base, n)
    taken.add(name)
    return name


def find_attachments(page, log=None, selector: str = "") -> list:
    """返回候选附件元素列表。"""
    infos = find_attachment_infos(page, log=log, selector=selector)
    els = []
    for info in infos:
        el = _refind(page, info, selector)
        if el is not None:
            els.append(el)
    return els


def find_attachment_infos(page, log=None, selector: str = "") -> list:
    """P2-7：只记录描述（href/text/onclick），不长期持有 DOM 句柄。"""
    def say(m):
        if log:
            try:
                log(m)
            except Exception:
                pass
    sels = [s for s in [selector, ATTACH_SEL] if s]
    found = []
    seen = set()
    for s in sels:
        try:
            for el in page.query_selector_all(s):
                href = el.get_attribute("href") or el.get_attribute("data") or ""
                text = (el.inner_text() or "").strip()
                onclick = el.get_attribute("onclick") or ""
                if _is_file_link(href, text) or "down" in onclick.lower():
                    key = href + "|" + text
                    if key not in seen:
                        seen.add(key)
                        found.append({"href": href, "text": text, "onclick": onclick})
        except Exception:
            continue
    say("[附件] 发现 " + str(len(found)) + " 个候选附件")
    return found


def _refind(page, info: dict, selector: str = ""):
    """P2-7：按描述重新 query 新鲜元素（DOM 重绘后旧句柄失效）。"""
    sels = [s for s in [selector, ATTACH_SEL] if s]
    for s in sels:
        try:
            for el in page.query_selector_all(s):
                href = el.get_attribute("href") or el.get_attribute("data") or ""
                text = (el.inner_text() or "").strip()
                if href == info.get("href") and text == info.get("text"):
                    return el
        except Exception:
            continue
    return None


def download_attachments(page, save_dir=None, log=None, selector: str = "") -> list:
    """点击附件并捕获下载，返回保存的本地路径列表（P2-7 增强）。"""
    save_dir = Path(save_dir or DOWNLOAD_DIR)
    save_dir.mkdir(parents=True, exist_ok=True)

    def say(m):
        if log:
            try:
                log(m)
            except Exception:
                pass

    paths = []
    taken = set()
    infos = find_attachment_infos(page, log=log, selector=selector)
    for i, info in enumerate(infos, 1):
        last_err = ""
        for attempt in (1, 2):   # P2-7：失败重试一次
            try:
                el = _refind(page, info, selector)   # P2-7：每轮重新 query
                if el is None:
                    raise RuntimeError("元素已失效（DOM 变更）")
                with page.expect_download(timeout=20000) as dl:
                    el.click()
                d = dl.value
                name = resolve_name(getattr(d, "suggested_filename", "") or "",
                                    info.get("text", ""), info.get("href", ""),
                                    taken, index=i)
                dest = save_dir / name
                d.save_as(str(dest))
                paths.append(str(dest))
                say("[附件] 已下载: " + name)
                last_err = ""
                break
            except Exception as e:
                last_err = str(e)[:60]
                if attempt == 1:
                    say("[附件] 下载失败重试(" + (info.get("text") or "附件%d" % i) + "): " + last_err)
        if last_err:
            say("[附件] 下载失败(" + (info.get("text") or "附件%d" % i) + "): " + last_err)
    return paths
