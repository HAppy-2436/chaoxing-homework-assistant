# -*- coding: utf-8 -*-
"""P2-6 离线测试：产物与导出质量。

A. 核对单图片压缩（最长边 1200px / JPEG）；B. 文件名毫秒+序号唯一化（同秒两次不覆盖）；
C. 超阈值提示（>5MB）；D. 写盘失败统一 (ok, path, error, warnings)；
E. to_docx 支持列表/表格/加粗；F. docx 失败显式"已降级为 md"。
"""
from __future__ import annotations
import os
import sys
import io
import time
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
    tmp = ROOT / "tests" / "_tmp_export"
    tmp.mkdir(exist_ok=True)

    print("== A. 图片压缩（最长边 1200 / JPEG） ==")
    from PIL import Image
    import base64
    from plugins.review.service import image_data_uri
    big = tmp / "big.png"
    # 噪声图：PNG 原图较大，压缩收益真实可比
    Image.frombytes("RGB", (1600, 1200), os.urandom(1600 * 1200 * 3)).save(big)
    raw_size = big.stat().st_size
    uri = image_data_uri(str(big))
    check("生成 data URI", uri.startswith("data:image/jpeg;base64,"), uri[:40])
    data = base64.b64decode(uri.split(",", 1)[1])
    im = Image.open(io.BytesIO(data))
    check("最长边 ≤ 1200", max(im.size) <= 1200, str(im.size))
    check("压缩后更小", len(data) < raw_size // 2, "%d vs %d" % (len(data), raw_size))

    print("== B. 文件名唯一化（同秒两次不覆盖） ==")
    from plugins.review.service import save_review_sheet_ex, save_fill_report_ex
    from kernel.models import Task
    task = Task(task_id="T1", course_name="高数", title="作业X")
    a1 = [{"qid": "q1", "answer": "A"}]
    ok1, p1, e1, _w1 = save_review_sheet_ex(task, [], a1)
    ok2, p2, e2, _w2 = save_review_sheet_ex(task, [], a1)
    check("两次导出均成功", ok1 and ok2, repr((e1, e2)))
    check("同秒两次不覆盖", p1 != p2 and pathlib.Path(p1).exists()
          and pathlib.Path(p2).exists(), repr((p1, p2)))
    ok3, p3, e3, _w3 = save_fill_report_ex(task, {"items": []})
    ok4, p4, e4, _w4 = save_fill_report_ex(task, {"items": []})
    check("回填核对单也唯一", p3 != p4 and pathlib.Path(p3).exists(), repr((p3, p4)))

    print("== C. 超阈值提示（>阈值，逻辑用小阈值验证） ==")
    import plugins.review.service as rs_mod
    orig_warn = rs_mod._WARN_BYTES
    rs_mod._WARN_BYTES = 1024   # 1KB 阈值验证提示逻辑
    try:
        ok, p, err, warns = save_review_sheet_ex(task, [], a1)
        check("超过阈值仍生成", ok and pathlib.Path(p).exists(), err)
        check("超阈值有提示", any("5MB" in str(w) for w in warns), repr(warns))
    finally:
        rs_mod._WARN_BYTES = orig_warn

    print("== D. 写盘失败统一 (ok, path, error) ==")
    import plugins.review.service as rs
    orig_dir = rs.REVIEW_DIR
    blocker = tmp / "blocker_file"
    blocker.write_text("x", encoding="utf-8")
    rs.REVIEW_DIR = blocker   # 目录位置被同名文件占住 → 写盘必失败
    try:
        ok, p, err, warns = save_review_sheet_ex(task, [], a1)
        check("失败返回 ok=False", not ok)
        check("失败带错误信息", bool(err), repr(err))
        check("失败时 path 为空", p == "", repr(p))
    finally:
        rs.REVIEW_DIR = orig_dir

    print("== E/F. docx 转换（列表/加粗 + 表格转纯文字 + 降级提示） ==")
    from plugins.lab_report.writer import Writer
    w = Writer(None)
    try:
        import docx  # noqa: F401
        md = tmp / "rep.md"
        md.write_text("# 标题\n\n正文 **加粗** 词\n\n- 列表一\n- 列表二\n\n"
                      "| 列A | 列B |\n| --- | --- |\n| 1 | 2 |\n", encoding="utf-8")
        ok, out, msg = w.to_docx_ex(str(md))
        check("docx 生成成功", ok and pathlib.Path(out).exists(), msg)
        check("to_docx 返回 docx 路径", w.to_docx(str(md)) == str(md.with_suffix(".docx"))
              or pathlib.Path(w.to_docx(str(md))).exists())
        from docx import Document
        doc = Document(out)
        texts = [p.text for p in doc.paragraphs]
        check("标题/列表/加粗正文", "标题" in texts and "列表一" in texts
              and any("加粗" in t for t in texts), repr(texts))
        bold = any(r.bold for p in doc.paragraphs for r in p.runs if "加粗" in r.text)
        check("加粗 run 标记", bold)
        check("表格转纯文字（正文零表格）", len(doc.tables) == 0,
              [len(tb.rows) for tb in doc.tables])
        check("表格数据进正文", any("列A：1" in t for t in texts), repr(texts))
    except ImportError:
        check("python-docx 未安装 → 降级路径可用", True)
    ok, path, msg = w.to_docx_ex(str(tmp / "missing.md"))
    check("失败显式降级提示", (not ok) and "降级为 md" in msg, msg)
    check("降级返回 md 路径", path == str(tmp / "missing.md"), path)

    print("== 报告文件名唯一（writer） ==")
    p1 = w._save("同一标题", "a", ext="md")
    p2 = w._save("同一标题", "b", ext="md")
    check("报告同秒两次不覆盖", p1 != p2 and p1.exists() and p2.exists(),
          repr((p1, p2)))

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
