# -*- coding: utf-8 -*-
"""个人信息/课表回归（data/profile.yaml）。

A. 存取：姓名/学号/班级保存重读一致；
B. 课表解析：表头 CSV（精确列映射）；逐行启发式（教师/教室/周次/节次）；
   显式「教师：X」；无法解析的行如实报错不瞎猜；
C. 课程→教师匹配（归一化：括号/空格/包含）；
D. 署名块：有信息才出现，含姓名学号和任课教师；
E. 文件导入（csv/xlsx 降级提示）+ 合并去重。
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


def main():
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="profile_"))
    from plugins.profile.service import Profile, Course

    print("== A. 存取 ==")
    p = Profile(path=tmp / "profile.yaml")
    p.name = "张三"
    p.student_id = "20230101"
    p.college = "计算机学院"
    p.klass = "计科2301"
    check("保存成功", p.save())
    p2 = Profile(path=tmp / "profile.yaml")
    check("重读一致", p2.name == "张三" and p2.student_id == "20230101"
          and p2.klass == "计科2301", vars(p2))

    print("== B. 课表解析 ==")
    courses, errs = Profile.parse_schedule_text(
        "课程,教师,教室,周次,星期,节次\n"
        "计算机网络实践,李四,实验楼B201,1-16周,周二,3-4节\n"
        "高等数学,王强,A101,1-8周,周一,1-2节\n")
    check("表头 CSV 列映射", len(courses) == 2 and courses[0].teacher == "李四"
          and courses[0].classroom == "实验楼B201" and courses[1].name == "高等数学",
          [(c.name, c.teacher) for c in courses])
    courses2, _ = Profile.parse_schedule_text("计算机网络 李四 周二 3-4节 A101")
    check("逐行启发式：课名+教师+教室",
          courses2 and courses2[0].name == "计算机网络" and courses2[0].teacher == "李四"
          and courses2[0].classroom == "A101", vars(courses2[0]) if courses2 else "无")
    courses3, _ = Profile.parse_schedule_text("大学英语 教师：赵敏 1-16周")
    check("显式『教师：X』优先",
          courses3 and courses3[0].teacher == "赵敏" and courses3[0].name == "大学英语",
          vars(courses3[0]) if courses3 else "无")
    courses4, errs4 = Profile.parse_schedule_text("！！！这不是课表！！！")
    check("无法解析如实报错（不瞎猜）", not courses4 and errs4, (courses4, errs4))
    courses5, _ = Profile.parse_schedule_text("")
    check("空内容报错", not courses5)

    print("== B2. 校区/楼宇不误认成教师 ==")
    c6, _ = Profile.parse_schedule_text("高等数学 东校区 王强")
    check("校区在教师前：教师=王强",
          c6 and c6[0].teacher == "王强", vars(c6[0]) if c6 else "无")
    check("校区归入教室信息", c6 and "东校区" in c6[0].classroom, vars(c6[0]) if c6 else "无")
    c7, _ = Profile.parse_schedule_text("高等数学 王强 东校区 实验楼B201")
    check("校区+楼栋都进教室、教师仍=王强",
          c7 and c7[0].teacher == "王强" and "东校区" in c7[0].classroom
          and "实验楼B201" in c7[0].classroom, vars(c7[0]) if c7 else "无")
    c8, _ = Profile.parse_schedule_text("课程,教师,校区,教室\n高等数学,王强,东校区,A101\n")
    check("表头『校区』列并入教室", c8 and "东校区" in c8[0].classroom
          and "A101" in c8[0].classroom and c8[0].teacher == "王强",
          vars(c8[0]) if c8 else "无")
    c9, _ = Profile.parse_schedule_text("大学英语 线上 待定")
    check("线上/待定不当教师", c9 and c9[0].teacher == "", vars(c9[0]) if c9 else "无")

    print("== C. 课程→教师匹配 ==")
    p2.courses = courses + courses2
    check("精确匹配", p2.teacher_for("高等数学") == "王强")
    check("包含匹配（任务名更长）",
          p2.teacher_for("计算机网络实践第一次(Protocol Layer)") != "")
    check("归一化（括号/空格）", p2.teacher_for("计算机网络实践（含实验）") == "李四")
    check("无匹配返回空", p2.teacher_for("量子物理") == "")

    print("== D. 署名块 ==")
    blk = p2.identity_block("计算机网络实践")
    check("含姓名学号", "张三" in blk and "20230101" in blk, blk)
    check("含任课教师（来自课表）", "任课教师：李四" in blk, blk)
    p3 = Profile(path=tmp / "empty.yaml")
    check("无信息→署名块为空", p3.identity_block("x") == "")

    print("== E. 文件导入 + 合并去重 ==")
    f = tmp / "课表.csv"
    f.write_text("课程,教师\n线性代数,陈晨\n", encoding="utf-8")
    p2.merge_courses(courses)
    n_before = len(p2.courses)
    added = p2.merge_courses(courses)   # 同样内容再来一次
    check("合并去重（同名同教师不重复）", added == 0 and len(p2.courses) == n_before,
          (added, len(p2.courses)))
    nc, ne = p2.import_schedule_file(str(f))
    check("csv 导入", nc and nc[0].name == "线性代数" and nc[0].teacher == "陈晨", nc)
    nf, ne2 = p2.import_schedule_file(str(tmp / "不存在.csv"))
    check("不存在文件报错", not nf and ne2)
    nx, nex = p2.import_schedule_file(str(tmp / "x.xlsx"))
    (tmp / "x.xlsx").write_bytes(b"not a real xlsx")
    nx, nex = p2.import_schedule_file(str(tmp / "x.xlsx"))
    check("xlsx 坏文件给明确报错/降级提示",
          not nx and nex and any("openpyxl" in e or "csv" in e or "读取失败" in e
                                 for e in nex), (nx, nex))

    print("== F. 生成报告自动署名（含课表教师）==")
    import plugins.profile.service as prof_mod
    import threading
    orig_path = prof_mod.PROFILE_PATH
    prof_mod.PROFILE_PATH = tmp / "profile.yaml"
    p4 = Profile(path=tmp / "profile.yaml")
    p4.name = "张三"
    p4.student_id = "20230101"
    p4.courses = [Course(name="计算机网络实践", teacher="李四")]
    p4.save()

    def wait_result(ctrl, fn, timeout=30):
        box = {}
        ev = threading.Event()

        def done(ok, res):
            box["ok"], box["res"] = ok, res
            ev.set()
        fn(on_done=done)
        ev.wait(timeout)
        return box

    from plugins.controller.service import Controller
    from kernel.models import Task, TaskType
    ctrl = Controller()
    cap = {}

    def fake_lab(course, title, req, sections=None, style=None):
        cap["req"] = req
        return {"ok": True, "path": str(tmp / "r.docx")}
    ctrl.writer.lab_report = fake_lab

    def fake_sec(course, title, req, sections=None, facts="", style=None):
        cap["req"] = req
        return {"ok": True, "content": "# t\n", "path": str(tmp / "r.md"),
                "error": "", "warnings": []}
    ctrl.writer.sectioned_report = fake_sec
    ctrl.fetch_materials = lambda task, log=None: ""
    tt = Task(task_id="PR1", title="实践报告", course_name="计算机网络实践",
              task_type=TaskType.LAB_REPORT)
    ctrl.tasks = [tt]
    wait_result(ctrl, lambda on_done: ctrl.gen_lab_report("PR1", on_done=on_done))
    check("报告含署名（姓名/学号）",
          "张三" in cap.get("req", "") and "20230101" in cap.get("req", ""), cap.get("req", "")[:80])
    check("报告含任课教师（来自课表）", "任课教师：李四" in cap.get("req", ""))
    ctrl.shutdown()

    print("== G. 设置页「个人信息」tab ==")
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, str(pathlib.Path(__file__).parent))
    from test_settings_validation import FakeCfg
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from ui.settings import SettingsDialog
    from plugins.controller.service import Controller
    from backend import HomeworkAPI
    _be = HomeworkAPI(Controller())
    dlg = SettingsDialog(FakeCfg(), api=_be)
    check("tab 控件存在", hasattr(dlg, "pf_name") and hasattr(dlg, "pf_table"))
    dlg.pf_name.setText("王五")
    dlg.pf_sid.setText("20240001")
    dlg._append_course_row(Course(name="物理", teacher="孙七"))
    ok = dlg._save_profile()
    p5 = Profile(path=prof_mod.PROFILE_PATH)
    check("保存后读回（含课表）",
          ok and p5.name == "王五"
          and any(c.name == "物理" and c.teacher == "孙七" for c in p5.courses),
          (ok, [(c.name, c.teacher) for c in p5.courses]))
    dlg.pf_sched.setPlainText("线性代数,周远,一教101,1-16周,周三,1-2节")
    n0 = dlg.pf_table.rowCount()
    dlg._on_parse_schedule()
    check("粘贴解析并添加到表格", dlg.pf_table.rowCount() == n0 + 1
          and dlg.pf_table.item(n0, 0).text() == "线性代数"
          and dlg.pf_table.item(n0, 1).text() == "周远",
          (n0, dlg.pf_table.rowCount()))
    prof_mod.PROFILE_PATH = orig_path
    try:
        _be.shutdown()
    except Exception:
        pass

    print("== H. Word / 图片课表导入 ==")
    from docx import Document
    d1 = Document()
    tb = d1.add_table(rows=3, cols=3)
    rows1 = [("课程", "教师", "教室"),
             ("计算机网络实践", "李四", "实验楼B201"),
             ("高等数学", "王强", "A101")]
    for r, vals in zip(tb.rows, rows1):
        for c, v in zip(r.cells, vals):
            c.text = v
    fp1 = tmp / "课表1.docx"
    d1.save(str(fp1))
    nc1, _ = p2.import_schedule_file(str(fp1))
    check("docx 表头表格→列映射", len(nc1) == 2 and nc1[0].teacher == "李四"
          and nc1[1].classroom == "A101", [(c.name, c.teacher) for c in nc1])

    d2 = Document()
    tb2 = d2.add_table(rows=3, cols=3)
    grid = [("", "周一", "周二"),
            ("1-2节", "高等数学 王强", "大学英语 赵敏"),
            ("3-4节", "计算机网络 李四", "")]
    for r, vals in zip(tb2.rows, grid):
        for c, v in zip(r.cells, vals):
            c.text = v
    fp2 = tmp / "课表2.docx"
    d2.save(str(fp2))
    nc2, _ = p2.import_schedule_file(str(fp2))
    check("网格课表：day/period 从行列补齐",
          any(c.name == "高等数学" and c.teacher == "王强"
              and c.day == "周一" and c.period == "1-2节" for c in nc2)
          and any(c.name == "大学英语" and c.day == "周二" for c in nc2),
          [(c.name, c.teacher, c.day, c.period) for c in nc2])

    fd = tmp / "课表.doc"
    fd.write_text("课程,教师\n线性代数,陈晨\n", encoding="utf-8")
    nc3, ne3 = p2.import_schedule_file(str(fd))
    check(".doc 老格式导入", nc3 and nc3[0].name == "线性代数" and nc3[0].teacher == "陈晨",
          ([(c.name, c.teacher) for c in nc3], ne3))

    import plugins.document.service as ocr_mod
    ocr_mod.ocr_available = lambda: True
    ocr_mod.ocr_image = lambda path: "课程,教师\n编译原理,郑华\n"
    fp4 = tmp / "课表.png"
    fp4.write_bytes(b"\x89PNG fake")
    nc4, _ = p2.import_schedule_file(str(fp4))
    check("图片 OCR 导入", nc4 and nc4[0].name == "编译原理" and nc4[0].teacher == "郑华",
          [(c.name, c.teacher) for c in nc4])
    ocr_mod.ocr_available = lambda: False
    nc5, ne5 = p2.import_schedule_file(str(fp4))
    check("无 OCR 组件给明确提示", not nc5 and any("OCR" in e for e in ne5), ne5)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
