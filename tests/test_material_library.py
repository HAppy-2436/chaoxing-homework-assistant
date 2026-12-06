# -*- coding: utf-8 -*-
"""材料库回归：一个实验一份材料，提前存好自动绑定。

A. 匹配器：实验序号+关键词（中英文）匹配正确；序号冲突/同分歧义不乱绑；
B. 库管理：增/删/同名去重，kv 持久；
C. 一键绑定：每个任务绑到『自己的那一份』，匹配不上的如实报告；
D. 生成报告懒绑定：没素材时自动从材料库绑定，素材进 prompt 并给出提示。
"""
from __future__ import annotations
import sys
import threading
import pathlib
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASS, FAIL = [], []


def check(name: str, cond: bool, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)) if detail and not cond else ""))


def wait_result(fn, timeout=90):
    ev, box = threading.Event(), {}

    def done(ok, r):
        box["ok"], box["r"] = ok, r
        ev.set()
    fn(on_done=done)
    ev.wait(timeout)
    return box


class FakeDB:
    def __init__(self):
        self.d = {}

    def kv_get(self, key, default=None):
        return self.d.get(key, default)

    def kv_set(self, key, value):
        self.d[key] = value


def main():
    import os
    from plugins.materials.service import MaterialLibrary, match_score
    from kernel.models import Task
    from plugins.controller.service import Controller
    from kernel.db import Database
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="matlib_"))

    def temp_ctrl(name):
        """隔离数据库：绝不写真实 data/app.db（曾污染材料库配置）。"""
        c = Controller()
        c.db = Database(str(tmp / name))
        return c
    f1 = tmp / "实验一分层结构.txt"
    f1.write_text("分层结构实验步骤 AAA 数据", encoding="utf-8")
    f2 = tmp / "实验二HTTP抓包.txt"
    f2.write_text("HTTP 抓包实验 BBB 数据", encoding="utf-8")

    print("== A. 匹配器：序号+关键词，歧义不乱绑 ==")
    s_ours = match_score("第一次（Protocol Layer）实践报告", "计算机网络实践",
                         "实验一ProtocolLayer (1).ppt")
    s_other = match_score("第一次（Protocol Layer）实践报告", "计算机网络实践",
                          "实验二HTTP抓包.ppt")
    check("序号+关键词命中本实验", s_ours >= 5 and s_ours > s_other, (s_ours, s_other))
    check("序号冲突强降权", s_other < 5, s_other)
    lib = MaterialLibrary(FakeDB())
    # 匹配只看文件名（不读内容）：库里放两个材料（实验一/实验二）
    lib.add([str(f1), str(f2)])
    hit = lib.best_match("第一次（Protocol Layer）实践报告", "计算机网络实践")
    check("best_match 命中『实验一』那份", hit and "实验一" in os.path.basename(hit[1]), hit)
    hit2 = lib.best_match("第二次（HTTP 抓包）实践报告", "计算机网络实践")
    check("best_match 命中『实验二』那份", hit2 and "实验二" in os.path.basename(hit2[1]), hit2)
    no = lib.best_match("第三次（ARP 协议）实践报告", "计算机网络实践")
    check("库里没有对应材料 → 不乱绑", no is None, no)
    # 同分歧义（同序号同关键词的两份）→ 不绑
    f3 = tmp / "实验一HTTP.ppt"
    f3.write_bytes(b"x")
    f4 = tmp / "实验一HTTP补充.ppt"
    f4.write_bytes(b"x")
    lib2 = MaterialLibrary(FakeDB())
    lib2.add([str(f3), str(f4)])
    amb = lib2.best_match("第一次（HTTP）实践报告", "计算机网络实践")
    check("同分歧义 → 不乱绑", amb is None, amb)

    print("== B. 库管理：增/删/同名去重 ==")
    db = FakeDB()
    lib3 = MaterialLibrary(db)
    r1 = lib3.add([str(f1), str(f2), str(f1)])
    check("加入并同名去重", len(r1["added"]) == 2 and len(r1["skipped"]) == 1, r1)
    check("kv 持久（重开读得到）", len(MaterialLibrary(db).files()) == 2, db.d)
    r2 = lib3.remove([os.path.basename(str(f1))])
    check("移除生效", r2["files"] == [str(f2)], r2)

    print("== C. 一键绑定：各绑各的『那一份』 ==")
    ctrl = temp_ctrl("c.db")
    ctrl.matlib_add([str(f1), str(f2)])
    t1 = Task(task_id="ML1", title="第一次（分层结构）实践报告", course_name="计算机网络实践")
    t2 = Task(task_id="ML2", title="第二次（HTTP 抓包）实践报告", course_name="计算机网络实践")
    t3 = Task(task_id="ML3", title="调研报告（与实验无关）", course_name="计算机网络实践")
    ctrl.tasks = [t1, t2, t3]
    box = wait_result(lambda on_done: ctrl.matlib_bind_all(on_done=on_done))
    res = box.get("r") or {}
    check("绑定成功", box.get("ok") is True and res.get("ok"), box)
    pairs = set()
    for _t, note in res.get("bound", []):
        pairs.update(str(note).split("、"))
    check("两个任务各绑到自己的材料",
          pairs == {os.path.basename(str(f1)), os.path.basename(str(f2))}, res.get("bound"))
    check("T1 绑『实验一』内容", "AAA" in (t1.extra.get("materials") or "")
          and os.path.basename(str(f1)) in " ".join(t1.extra.get("material_files") or []),
          (t1.extra.get("materials", "")[:60], t1.extra.get("material_files")))
    check("T2 绑『实验二』内容", "BBB" in (t2.extra.get("materials") or ""), t2.extra)
    check("匹配不上 → 如实报告不乱绑",
          res.get("unmatched") and t3.extra.get("materials") in (None, ""), res.get("unmatched"))

    print("== D. 生成报告懒绑定（没素材时自动用材料库那一份）==")
    c5 = temp_ctrl("d.db")
    c5.matlib_add([str(f1)])
    tg = Task(task_id="ML5", title="第一次（分层结构）实践报告", course_name="计算机网络实践")
    c5.tasks = [tg]
    captured = {}
    c5.writer.sectioned_report = lambda *a, **k: {"ok": False}
    md_path = tmp / "ml5.md"

    def fake_lab(course, title, req, sections=None):
        captured["req"] = req
        md_path.write_text("# %s\n\n正文。" % title, encoding="utf-8")
        return {"ok": True, "path": str(md_path), "content": md_path.read_text(encoding="utf-8")}
    c5.writer.lab_report = fake_lab
    c5._export_doc = lambda *a, **k: {"docx": "", "pdf": "", "msg": "跳过排版"}
    box5 = wait_result(lambda on_done: c5.gen_lab_report("ML5", on_done=on_done))
    out5 = box5.get("r") or {}
    check("生成成功", box5.get("ok") is True and out5.get("ok"), box5)
    check("材料库内容进 prompt", "AAA" in (captured.get("req") or ""), (captured.get("req") or "")[-200:])
    check("任务素材已绑定入库", "AAA" in (tg.extra.get("materials") or ""), tg.extra.get("materials", "")[:60])
    check("报告提示『已自动关联材料库』",
          any("已自动关联材料库" in str(w) for w in (out5.get("warnings") or [])), out5.get("warnings"))

    print("== E. 通用材料（每次实验复用的 Word）：每个实验都带上 ==")
    from kernel.models import TaskType
    c6 = temp_ctrl("e.db")
    fw = tmp / "实验手册与报告模板.txt"
    fw.write_text("通用手册内容 ZZZ 报告模板", encoding="utf-8")
    c6.matlib_add([str(f1), str(f2)])              # 一个实验一份（txt 代替 ppt）
    c6.matlib_add([str(fw)], shared=True)         # 每次实验复用的 Word
    ta = Task(task_id="ML7", title="第一次（分层结构）实践报告",
              course_name="计算机网络实践", task_type=TaskType.LAB_REPORT)
    tb = Task(task_id="ML8", title="第九次（未命名实验）实践报告",
              course_name="计算机网络实践", task_type=TaskType.LAB_REPORT)
    c6.tasks = [ta, tb]
    box6 = wait_result(lambda on_done: c6.matlib_bind_all(on_done=on_done))
    res6 = box6.get("r") or {}
    check("绑定成功", box6.get("ok") is True and res6.get("ok"), box6)
    check("实验一：自己的材料 + 通用 Word 都绑上",
          "AAA" in (ta.extra.get("materials") or "")
          and "ZZZ" in (ta.extra.get("materials") or ""),
          (ta.extra.get("materials") or "")[:120])
    check("没对应材料的实验：也带上通用 Word",
          "ZZZ" in (tb.extra.get("materials") or "")
          and "AAA" not in (tb.extra.get("materials") or ""),
          (tb.extra.get("materials") or "")[:120])
    check("通用材料与实验材料分开管理",
          [os.path.basename(str(x)) for x in c6.matlib_shared()] == [os.path.basename(str(fw))]
          and os.path.basename(str(f1)) in [os.path.basename(str(x)) for x in c6.matlib_files()],
          (c6.matlib_files(), c6.matlib_shared()))
    before = ta.extra.get("materials", "")
    wait_result(lambda on_done: c6.matlib_bind_all(on_done=on_done))
    check("再绑一次不重复叠加（幂等）",
          (ta.extra.get("materials") or "") == before,
          (before[:40], (ta.extra.get("materials") or "")[:40]))
    # 标记切换：实验材料 ↔ 通用材料
    c6.matlib_set_shared([os.path.basename(str(f1))], shared=True)
    check("可把实验材料标成通用", os.path.basename(str(f1))
          in [os.path.basename(str(x)) for x in c6.matlib_shared()],
          c6.matlib_shared())

    print("== F. 课程资料：直接从平台『资料』栏关联/存材料库 ==")
    c7 = temp_ctrl("f.db")
    t7 = Task(task_id="ML9", title="第一次（分层结构）实践报告",
              course_name="计算机网络实践", task_type=TaskType.LAB_REPORT)
    c7.tasks = [t7]

    class FakeScanner:
        got_hrefs = {}

        def get_courses(self, log=None):
            return []

        def get_course_files(self, course, log=None):
            return [{"name": "实验一讲义.txt", "href": "u1"},
                    {"name": "实验二讲义.txt", "href": "u2"}]

        def download_course_files(self, course, names, save_dir, log=None,
                                  hrefs=None):
            FakeScanner.got_hrefs = dict(hrefs or {})
            out = []
            for n in names:
                p = tmp / ("dl_" + n)
                p.write_text("课程资料内容 CCC", encoding="utf-8")
                out.append({"name": n, "ok": True, "path": str(p)})
            return out
    c7.scanner = FakeScanner()
    c7.ensure_browser = lambda: None
    c7._ensure_logged_in = lambda *a, **k: None
    boxF = wait_result(lambda on_done: c7.course_materials("ML9", on_done=on_done))
    filesF = (boxF.get("r") or {}).get("files") or []
    check("列出课程资料文件", boxF.get("ok") is True and len(filesF) == 2, boxF)
    boxG = wait_result(lambda on_done: c7.bind_course_files("ML9", ["实验一讲义.txt"],
                                                            on_done=on_done,
                                                            hrefs={"实验一讲义.txt": "u1"}))
    check("下载并关联本任务", "CCC" in (t7.extra.get("materials") or ""), t7.extra)
    check("清单里的 href 传到了下载层（走直连，不靠点击）",
          FakeScanner.got_hrefs.get("实验一讲义.txt") == "u1",
          FakeScanner.got_hrefs)
    boxH = wait_result(lambda on_done: c7.bind_course_files("ML9", ["实验二讲义.txt"],
                                                            to_library=True, on_done=on_done))
    namesH = [os.path.basename(str(x)) for x in c7.matlib_files()]
    check("下载并存入材料库（实验）", "dl_实验二讲义.txt" in namesH, namesH)
    wait_result(lambda on_done: c7.bind_course_files("ML9", ["实验一讲义.txt"],
                                                     to_library=True, shared=True,
                                                     on_done=on_done))
    namesI = [os.path.basename(str(x)) for x in c7.matlib_shared()]
    check("下载并存入材料库（通用）", "dl_实验一讲义.txt" in namesI, namesI)
    # 轻量关联：只留文字，原文件即删（不占磁盘）
    t7.extra = {}
    boxJ = wait_result(lambda on_done: c7.bind_course_files("ML9", ["实验一讲义.txt"],
                                                            keep_files=False,
                                                            on_done=on_done))
    check("轻量关联：文字进任务", "CCC" in (t7.extra.get("materials") or ""), t7.extra)
    check("轻量关联：原文件不留存",
          not (t7.extra.get("material_files") or [])
          and not os.path.exists(tmp / "dl_实验一讲义.txt"), t7.extra)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + "、".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
