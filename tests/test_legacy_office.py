# -*- coding: utf-8 -*-
"""老格式 .doc/.ppt 直接解析回归（OLE 复合文档）。

A. PPT 记录级提取：TextCharsAtom(UTF-16LE)/TextBytesAtom(GBK)/容器递归；
B. WordDocument 流粗提取：UTF-16LE/ANSI 双路捞可读段、去重；
C. _extract_legacy 降级链：非 OLE 改名文件可提取；垃圾文件明确提示"另存为"；
D. extract_file 路由 .doc/.ppt 不再"不支持"；
E. 缓存兼容（asdict 回放不炸）。
"""
from __future__ import annotations
import os
import sys
import struct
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


def ppt_atom(rectype: int, payload: bytes) -> bytes:
    return struct.pack("<HHI", 0, rectype, len(payload)) + payload


def ppt_container(rectype: int, inner: bytes) -> bytes:
    return struct.pack("<HHI", 0xF, rectype, len(inner)) + inner


def main():
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="legacy_"))
    from plugins.document.service import (_ole_ppt_text, _ole_doc_text, _readable_runs,
                                        extract_file, _extract_legacy, extract_file_cached)

    print("== A. PPT 记录级提取 ==")
    recs = b"".join([
        ppt_container(1000,   # 幻灯片容器（嵌套）
            ppt_atom(4000, "Protocol Layer 分层结构".encode("utf-16-le"))
            + ppt_atom(4008, "实验步骤：抓包分析".encode("gb18030"))),
        ppt_atom(4026, "思考题".encode("utf-16-le")),
    ])
    texts = _ole_ppt_text(recs)
    check("TextCharsAtom(UTF-16LE)", any("Protocol Layer" in t for t in texts), texts)
    check("TextBytesAtom(GBK)", any("抓包分析" in t for t in texts), texts)
    check("容器递归", any("分层结构" in t for t in texts))
    check("CString", any("思考题" in t for t in texts), texts)

    print("== B. WordDocument 流粗提取 ==")
    noise = b"\x00\x01\x02\x03\xff\xfe" * 20
    u16 = "计算机网络实践报告 正文段落".encode("utf-16-le")
    doc_stream = noise + u16 + noise
    runs = _ole_doc_text(doc_stream)
    check("UTF-16LE 中文段可提取", any("计算机网络实践报告" in t for t in runs), runs)
    check("无噪音段混入", all(len(t.strip()) >= 6 for t in runs))
    runs2 = _ole_doc_text(("老格式文本内容测试".encode("gb18030") + noise))
    check("ANSI(GBK) 段可提取", any("老格式文本内容测试" in t for t in runs2), runs2)
    check("_readable_runs 过滤纯二进制", _readable_runs("\x01\x02\x03" * 50) == [])

    print("== C. 降级链 ==")
    fake_doc = tmp / "改名.doc"
    fake_doc.write_text("这是改名的纯文本作业要求：撰写实践报告。", encoding="utf-8")
    r = _extract_legacy(fake_doc, "docx")
    check("非 OLE 改名文件能提取文本", r.ok and "撰写实践报告" in r.text, r)
    garbage = tmp / "垃圾.doc"
    garbage.write_bytes(b"\x00\x01\x02" * 30)
    r2 = _extract_legacy(garbage, "docx")
    check("垃圾文件明确提示另存", not r2.ok and "另存" in (r2.error or ""), r2.error)
    real_ole = tmp / "模拟.ppt"
    real_ole.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 200
                         + ppt_atom(4000, "OLE幻灯片标题".encode("utf-16-le")))
    r3 = _extract_legacy(real_ole, "pptx")
    check("OLE 标记文件走记录提取", r3.ok and "OLE幻灯片标题" in r3.text, r3)
    check("老格式有格式提示", r3.ok and "另存" in (r3.warnings or ""), r3.warnings)

    print("== D. extract_file 路由 ==")
    r4 = extract_file(str(fake_doc))
    check(".doc 路由可解析（不再报不支持）", r4.ok and "实践报告" in r4.text, r4)
    r5 = extract_file(str(real_ole))
    check(".ppt 路由可解析", r5.ok and "OLE幻灯片标题" in r5.text, r5)

    print("== E. 缓存兼容 ==")
    c1 = extract_file_cached(str(fake_doc))
    c2 = extract_file_cached(str(fake_doc))
    check("缓存回放一致", c1.ok == c2.ok and c1.text == c2.text)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
