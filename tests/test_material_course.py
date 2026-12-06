# -*- coding: utf-8 -*-
"""材料库三档归属回归：实验材料 / 课程材料 / 通用材料。

用户场景：两门课各有一套课程资料，每门课又有多次作业。
旧库只有"一份实验材料"和"全体通用材料"两档，课程级的复用无处安放。
锁住：课程材料只进本课程的作业、与通用材料一起自动带上、三档之间可互转。
"""
from __future__ import annotations
import pathlib
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from kernel.db import Database                                       # noqa: E402
from plugins.materials.service import MaterialLibrary                # noqa: E402

PASS, FAIL = [], []


def check(name: str, cond: bool, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)) if detail and not cond else ""))


def mk():
    d = pathlib.Path(tempfile.mkdtemp(prefix="matcourse_"))
    files = {}
    for n in ("c1_导论.pdf", "c1_实验手册.docx", "c2_导论.pdf", "通用模板.docx",
              "实验一.pptx"):
        p = d / n
        p.write_text("x", encoding="utf-8")
        files[n] = str(p)
    db = Database(str(d / "app.db"))
    return d, files, db, MaterialLibrary(db)


def names(paths):
    return sorted(pathlib.Path(str(p)).name for p in paths)


def test_three_tiers():
    print("\nA. 三档归属互不串")
    d, f, db, lib = mk()
    lib.add([f["实验一.pptx"]])
    lib.add([f["通用模板.docx"]], shared=True)
    lib.add([f["c1_导论.pdf"], f["c1_实验手册.docx"]], course_id="C1")
    lib.add([f["c2_导论.pdf"]], course_id="C2")

    check("实验材料档独立", names(lib.files()) == ["实验一.pptx"], names(lib.files()))
    check("通用材料档独立", names(lib.shared()) == ["通用模板.docx"], names(lib.shared()))
    check("课程材料按课程分", names(lib.course_files("C1")) ==
          sorted(["c1_导论.pdf", "c1_实验手册.docx"]), names(lib.course_files("C1")))
    check("两门课的课程材料不串",
          names(lib.course_files("C2")) == ["c2_导论.pdf"], names(lib.course_files("C2")))
    check("课程清单可枚举", lib.course_ids() == ["C1", "C2"], lib.course_ids())

    print("\nB. 某任务实际会带的公共材料 = 课程 + 通用（去重）")
    check("C1 任务带 C1 课程材料 + 通用",
          names(lib.shared_for("C1")) ==
          sorted(["c1_导论.pdf", "c1_实验手册.docx", "通用模板.docx"]),
          names(lib.shared_for("C1")))
    check("C2 任务带 C2 课程材料 + 通用",
          names(lib.shared_for("C2")) == ["c2_导论.pdf", "通用模板.docx"],
          names(lib.shared_for("C2")))
    check("没选课程时只带通用",
          names(lib.shared_for("")) == ["通用模板.docx"], names(lib.shared_for("")))

    print("\nC. 同名去重：课程材料与通用同名时只带一份")
    lib.add([f["通用模板.docx"]], course_id="C1")   # 同名已在通用 → 跳过
    check("同名不重复入库", names(lib.course_files("C1")) ==
          sorted(["c1_导论.pdf", "c1_实验手册.docx"]), names(lib.course_files("C1")))
    check("合并也不重复", len(lib.shared_for("C1")) == 3, lib.shared_for("C1"))


def test_move_between_tiers():
    print("\nD. 三档之间互转")
    d, f, db, lib = mk()
    lib.add([f["实验一.pptx"]])
    lib.set_shared(["实验一.pptx"], course_id="C1")
    check("实验 → 课程", names(lib.course_files("C1")) == ["实验一.pptx"]
          and lib.files() == [], (lib.files(), lib.course_files("C1")))
    lib.set_shared(["实验一.pptx"], shared=True)
    check("课程 → 通用", names(lib.shared()) == ["实验一.pptx"]
          and lib.course_files("C1") == [], (lib.shared(), lib.course_files("C1")))
    lib.set_shared(["实验一.pptx"], shared=False)
    check("通用 → 实验", names(lib.files()) == ["实验一.pptx"] and lib.shared() == [],
          (lib.files(), lib.shared()))

    print("\nE. 删除覆盖三档")
    d, f, db, lib = mk()
    lib.add([f["实验一.pptx"]])
    lib.add([f["通用模板.docx"]], shared=True)
    lib.add([f["c1_导论.pdf"]], course_id="C1")
    lib.remove([f["c1_导论.pdf"]])
    check("课程档被清空", lib.course_files("C1") == [], lib.course_files("C1"))
    lib.remove([f["实验一.pptx"], f["通用模板.docx"]])
    check("实验/通用档一并清空", lib.files() == [] and lib.shared() == [],
          (lib.files(), lib.shared()))

    print("\nF. 持久化：重开库后课程材料还在")
    d, f, db, lib = mk()
    lib.add([f["c1_导论.pdf"]], course_id="C1")
    db2 = Database(str(d / "app.db"))
    lib2 = MaterialLibrary(db2)
    check("课程材料跨重启保留", names(lib2.course_files("C1")) == ["c1_导论.pdf"],
          names(lib2.course_files("C1")))


def test_auto_bind_uses_course_tier():
    print("\nG. 自动绑定：课程材料只进本课程的作业")
    from kernel.config import AppConfig
    from plugins.controller.service import Controller

    d, f, db, lib = mk()
    lib.add([f["通用模板.docx"]], shared=True)
    lib.add([f["c1_实验手册.docx"]], course_id="C1")
    lib.add([f["c2_导论.pdf"]], course_id="C2")

    c = Controller(app=None)
    c.cfg = AppConfig(raw={}, path=d / "config.yaml")
    c.db = db
    c._scopes_svc = None

    bound = {}

    def fake_attach(task_id, paths):
        bound[task_id] = names(paths)
        return {"ok": True}

    c._attach_materials_work = fake_attach

    class T:
        def __init__(self, tid, cid, cname, ttype="lab_report"):
            self.task_id = tid
            self.title = "实验一"
            self.course_id = cid
            self.course_name = cname
            self.extra = {}
            from kernel.models import TaskType
            self.task_type = TaskType.LAB_REPORT if ttype == "lab_report" else TaskType.CHOICE

    c.get_task = lambda tid: None
    t1 = T("t1", "C1", "计算机网络")
    c._matlib_auto_bind(t1)
    check("C1 的作业只带 C1 的课程材料 + 通用",
          bound.get("t1") == ["c1_实验手册.docx", "通用模板.docx"], bound.get("t1"))
    t2 = T("t2", "C2", "计算机网络实验")
    c._matlib_auto_bind(t2)
    check("C2 的作业带 C2 的材料，不串到 C1",
          bound.get("t2") == ["c2_导论.pdf", "通用模板.docx"], bound.get("t2"))


def main():
    test_three_tiers()
    test_move_between_tiers()
    test_auto_bind_uses_course_tier()

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + "、".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
