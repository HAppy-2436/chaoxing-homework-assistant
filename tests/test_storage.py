# -*- coding: utf-8 -*-
"""存储管理回归（过程文件清理 + 项目换磁盘可迁移）。

A. to_rel/to_abs：项目内存相对（迁移不失效），项目外保持绝对；
B. usage() 分组统计；C. clean/一键清理（报告可保留最近 N 份，个人信息永不动）；
D. repair_paths：迁移后失效绝对路径按文件名找回、改相对（持久）；
E. 向导「上一步」：首页隐藏、可回看、进度不丢。
"""
from __future__ import annotations
import os
import sys
import time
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
    from plugins.storage import service as storage
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="stgtest_"))

    # ⚠️ 关键：清理类测试**绝不能指向真实项目目录**。
    # 真实事故：本测试直接对真实项目调 clean("reports", keep_latest=1) /
    # clean_process_files()，把用户 outputs/ 下的报告、data/review 的核对单、
    # data/logs、data/local_exp_* 实验文件全删了（unlink 不进回收站，不可恢复）。
    # 现在两层保护：
    #   1. 这里把"要清哪些路径"整体重定向到临时目录；
    #   2. service._may_delete() 在测试进程里根本不允许删项目内文件（兜底）。
    safe = tmp / "safe"
    real_base = storage.BASE_DIR          # 真实项目根（后面要还原 + 给护栏断言用）
    real_group = storage._group_path
    (safe / "data").mkdir(parents=True, exist_ok=True)
    (safe / "outputs").mkdir(parents=True, exist_ok=True)
    storage.set_safe_root(safe)
    # 把"要清哪些路径"整体重定向到临时目录（形状与生产一致，只是根换成 safe）
    storage._group_path = lambda key: (
        [d for d in (safe / "data").glob("local_exp_*")]
        + [f for f in (safe / "data").glob("server_output*.png")]
        if key == "experiments"
        else ([safe / "outputs"] if key == "reports" else [safe / "data" / key]))
    # clean 的 reports 分支直接拼 BASE_DIR/outputs，所以把模块常量也指到临时目录
    storage.BASE_DIR = safe

    print("== A. 路径可迁移 ==")
    inner = str(storage.BASE_DIR / "data" / "x.png")
    rel = storage.to_rel(inner)
    check("项目内→相对", (not os.path.isabs(rel)) and storage.to_abs(rel) == inner
          or os.path.normcase(storage.to_abs(rel)) == os.path.normcase(inner),
          (rel, storage.to_abs(rel)))
    outer = str(tmp / "outside.png")
    check("项目外→保持绝对", os.path.isabs(storage.to_rel(outer)), storage.to_rel(outer))
    check("空值安全", storage.to_rel("") == "" and storage.to_abs("") == "")

    print("== B. 占用统计 ==")
    u = storage.usage()
    keys = [x["key"] for x in u]
    check("六类齐全", keys == ["experiments", "downloads", "cache", "logs", "review", "reports"], keys)
    check("含 size/count", all("size" in x and "count" in x for x in u))

    print("== C. 清理 ==")
    expd = storage.BASE_DIR / "data" / "local_exp_TST"
    expd.mkdir(parents=True, exist_ok=True)
    (expd / "capture.pcap").write_bytes(b"x" * 100)
    rep = storage.BASE_DIR / "outputs"
    rep.mkdir(exist_ok=True)
    olds = []
    for i in range(3):
        f = rep / ("_tst_report_%d.md" % i)
        f.write_text("r", encoding="utf-8")
        time.sleep(0.01)
        olds.append(f)
    r = storage.clean("experiments")
    check("清实验过程文件", r["files"] >= 1 and not expd.exists(), r)
    r2 = storage.clean("reports", keep_latest=1)
    left = [f for f in olds if f.exists()]
    check("报告保留最近 1 份", r2["files"] == 2 and len(left) == 1, (r2, left))
    (rep / "_tst_report_keep.md").write_text("k", encoding="utf-8")
    r3 = storage.clean_process_files()
    check("一键清理不动报告", (rep / "_tst_report_keep.md").exists(), r3)
    check("fmt_size 可读", storage.fmt_size(1536).endswith("KB"), storage.fmt_size(1536))
    for f in rep.glob("_tst_report_*"):
        f.unlink()

    print("== D. 迁移后修复路径 ==")
    from kernel.db import Database
    dbp = tmp / "t.db"
    db = Database(dbp)
    real = rep / "_tst_doc.docx"
    real.write_bytes(b"d")
    fake_abs = "Z:\\old_disk\\项目\\outputs\\_tst_doc.docx"   # 迁移前旧盘路径
    fake_shot = "Z:\\old_disk\\项目\\data\\_tst_shot.png"
    (storage.BASE_DIR / "data" / "_tst_shot.png").write_bytes(b"s")
    db.upsert_task({"task_id": "M1", "extra": {
        "doc_path": fake_abs, "result_shots": [fake_shot]}})
    n = storage.repair_paths(db)
    row = db.get_task("M1")
    import json
    ex = json.loads(row["extra"])
    check("doc_path 找回并转相对", n >= 2 and not os.path.isabs(ex["doc_path"])
          and os.path.exists(storage.to_abs(ex["doc_path"])), ex)
    check("截图列表一并修复", not os.path.isabs(ex["result_shots"][0])
          and os.path.exists(storage.to_abs(ex["result_shots"][0])), ex)
    check("项目外文件不动", storage.repair_paths(db) == 0)
    real.unlink()
    (storage.BASE_DIR / "data" / "_tst_shot.png").unlink()
    db.close()

    print("== E. 向导「上一步」==")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from ui.experiment_wizard import ExperimentWizardDialog
    PLAN = {"needs_shots": True, "steps": [
        {"title": "第一步", "guide": "g1", "command": "", "expect": "", "shot": False},
        {"title": "第二步", "guide": "g2", "command": "", "expect": "", "shot": True},
    ]}
    dlg = ExperimentWizardDialog(PLAN, "t")
    check("首页无上一步", dlg.btn_prev.isHidden())
    dlg._on_next()
    check("前进后出现上一步", not dlg.btn_prev.isHidden())
    dlg._on_next()
    dlg._on_prev()
    check("上一步回看（标题/进度正确）",
          "第二步" in dlg.lbl_title.text() and "2 / 3" in dlg.lbl_progress.text(),
          dlg.lbl_title.text())
    dlg._on_prev()
    check("回到首页（上一步再隐藏）",
          "第一步" in dlg.lbl_title.text() and dlg.btn_prev.isHidden(),
          dlg.lbl_title.text())

    print("== F. 护栏：测试进程绝不许删真实项目文件 ==")
    # F1 直接问护栏（撤掉本测试的重定向，恢复真实根）
    storage.set_safe_root(None)
    storage._group_path = real_group
    storage.BASE_DIR = real_base
    check("拒绝删真实 outputs 下的东西",
          storage._may_delete(real_base / "outputs") is False
          and storage._may_delete(real_base / "outputs" / "x.md") is False)
    check("拒绝删真实 data/logs 下的东西",
          storage._may_delete(real_base / "data" / "logs") is False)
    check("拒绝删真实 data/review 下的东西",
          storage._may_delete(real_base / "data" / "review") is False)
    check("项目外的临时文件仍可删", storage._may_delete(tmp / "whatever.txt") is True)

    # F2 集成：clean() 真的走了护栏（零风险——目标全在临时目录里）
    other = tmp / "other"
    other.mkdir(parents=True, exist_ok=True)
    victim = other / "keep.txt"
    victim.write_text("x", encoding="utf-8")
    storage.set_safe_root(safe)                   # 只允许删 safe 底下
    storage._group_path = lambda key: [victim]    # 目标在 safe 之外
    r = storage.clean("logs")
    check("越界目标被拒（clean 确实过护栏）",
          r["files"] == 0 and victim.exists(), (r, victim.exists()))
    inside = safe / "logs_ok.txt"
    inside.write_text("y", encoding="utf-8")
    storage._group_path = lambda key: [inside]    # 目标在允许范围内
    r2 = storage.clean("logs")
    check("允许范围内照常清理（护栏不是一刀切）",
          r2["files"] == 1 and not inside.exists(), r2)

    # 归还模块状态（同进程里还可能跑别的用例）
    storage.set_safe_root(None)
    storage._group_path = real_group
    storage.BASE_DIR = real_base

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
