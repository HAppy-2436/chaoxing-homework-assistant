# -*- coding: utf-8 -*-
"""任务上下文丢失回归（2026-09-29 事故）：
扫描被取消/某门课扫描失败会把任务从内存列表弄丢，随后——
1. 生成报告找不到任务 → 标题变成默认『实验报告』、素材/实验输出/截图全丢、
   **一张图都没插**；
2. _mark_has_doc 用空 extra 覆盖库里 extra（截图记录被冲掉）；
3. 本机实验结果无处归属，截图/输出没入库。

修复后：
A. 任务只在库、内存里丢失 → 生成报告自动找回任务上下文（标题/素材/截图全在）；
B. 任务彻底不存在 → 显式报错（绝不裸写空壳报告）；
C. _mark_has_doc 合并 extra，不冲掉已有截图记录；
D. 部分扫描（取消/失败）不丢未扫到课程的旧任务；
E. 本机实验任务丢失时自动找回并把截图存进库。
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


def check(name: str, cond: bool, detail: str = ""):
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


def main():
    import json
    from plugins.controller.service import Controller
    from kernel.models import Task
    from kernel.db import Database
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="ctx_"))

    def temp_ctrl(name):
        """隔离数据库：不写真实 data/app.db。"""
        c = Controller()
        c.db = Database(str(tmp / name))
        return c
    png = tmp / "shot.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 20)

    print("== A. 任务只在库（内存丢失）→ 生成报告找回上下文 ==")
    ctrl = temp_ctrl("a.db")
    t = Task(task_id="CTX1", title="第一次（Protocol Layer）实践报告",
             course_name="计算机网络实践")
    t.extra = {"materials": "素材A内容：分层结构实验",
               "result_shots": [str(png)]}
    ctrl.db.upsert_task(ctrl._task_row(t))    # 只入库；内存列表不放（模拟扫描弄丢）
    captured = {}
    ctrl.writer.sectioned_report = lambda *a, **k: {"ok": False}
    md_path = tmp / "ctx.md"

    def fake_lab(course, title, req, sections=None):
        captured.update(course=course, title=title, req=req)
        md_path.write_text("# %s\n\n正文。" % title, encoding="utf-8")
        return {"ok": True, "path": str(md_path), "content": md_path.read_text(encoding="utf-8")}
    ctrl.writer.lab_report = fake_lab
    ctrl._export_doc = lambda *a, **k: {"docx": "", "pdf": "", "msg": "跳过排版"}
    box = wait_result(lambda on_done: ctrl.gen_lab_report("CTX1", on_done=on_done))
    check("生成成功（找回任务）", (box.get("ok") and (box.get("r") or {}).get("ok")), box)
    check("标题=真任务标题（不再是『实验报告』空壳）",
          captured.get("title") == "第一次（Protocol Layer）实践报告", captured.get("title"))
    check("素材进 prompt", "素材A内容" in (captured.get("req") or ""), captured.get("req", "")[:120])
    check("截图自动追加进 md（图片进得了报告）",
          "![实验结果]" in md_path.read_text(encoding="utf-8"), md_path.read_text(encoding="utf-8"))
    row = ctrl.db.get_task("CTX1")
    ex = json.loads(row.get("extra") or "{}")
    check("has_doc 合并进 extra，截图记录保留",
          ex.get("has_doc") is True and ex.get("result_shots") == [str(png)], ex)
    check("找回的任务放回内存", any(str(x.task_id) == "CTX1" for x in ctrl.tasks), "")

    print("== B. 任务彻底不存在 → 显式报错（绝不裸写）==")
    box2 = wait_result(lambda on_done: ctrl.gen_lab_report("NO_SUCH_ID", on_done=on_done))
    ok2, r2 = box2.get("ok"), box2.get("r")
    check("失败且报『任务不存在』",
          (ok2 is False or not (r2 or {}).get("ok"))
          and "任务不存在" in str(r2), str(r2)[:120])

    print("== C. _mark_has_doc 不冲掉 extra ==")
    t3 = Task(task_id="CTX3", title="x", course_name="c")
    t3.extra = {"result_shots": [str(png)], "materials": "m"}
    ctrl.db.upsert_task(ctrl._task_row(t3))
    ctrl.tasks = []                      # 内存丢失
    ctrl._mark_has_doc("CTX3", str(tmp / "a.docx"))
    ex3 = json.loads(ctrl.db.get_task("CTX3").get("extra") or "{}")
    check("extra 合并（截图/素材都在）",
          ex3.get("result_shots") == [str(png)] and ex3.get("materials") == "m"
          and ex3.get("has_doc") is True, ex3)

    print("== D. 部分扫描（取消/失败）不丢未扫到课程的旧任务 ==")
    c4 = temp_ctrl("d.db")
    C1 = type("C", (), {"course_id": "C1", "name": "课1"})()
    C2 = type("C", (), {"course_id": "C2", "name": "课2"})()
    c4.courses = [C1, C2]
    o1 = Task(task_id="T1", course_id="C1", title="课1任务")
    o2 = Task(task_id="T2", course_id="C2", title="课2任务")
    c4.tasks = [o1, o2]
    fresh = Task(task_id="T1b", course_id="C1", title="课1新任务")
    c4._merge_tasks([fresh], scanned_course_ids={"C1"})   # C2 扫描失败/被取消
    ids = {str(x.task_id) for x in c4.tasks}
    check("扫到的课→任务更新", "T1b" in ids and "T1" not in ids, ids)
    check("没扫到的课→旧任务保留", "T2" in ids, ids)
    c4._merge_tasks([fresh])           # 旧调用（不带参数）行为不变
    ids2 = {str(x.task_id) for x in c4.tasks}
    check("无参调用=旧行为（全量替换）", ids2 == {"T1b"}, ids2)

    print("== E. 本机实验：任务丢失时找回并入库截图 ==")
    import plugins.local_exp.service as le
    png2 = tmp / "s2.png"
    png2.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x01" * 20)
    le.run_protocol_experiment = lambda out_dir: {
        "ok": True, "text": "=== EXPERIMENT DONE ===\nreal data",
        "shots": [str(png2)], "pcap": str(tmp / "capture.pcap"), "error": ""}
    c5 = temp_ctrl("e.db")
    t5 = Task(task_id="CTX5", title="第一次实践报告", course_name="计算机网络实践")
    c5.db.upsert_task(c5._task_row(t5))
    c5.tasks = []                       # 内存丢失
    box5 = wait_result(lambda on_done: c5.run_local_experiment("CTX5", on_done=on_done))
    check("实验成功（找回任务）", box5.get("ok") is True, box5)
    ex5 = json.loads(c5.db.get_task("CTX5").get("extra") or "{}")
    check("截图/输出持久化入库",
          ex5.get("result_shots") == [str(png2)]
          and "real data" in (ex5.get("server_output") or ""), ex5)

    print("== F. GUI 材料检查用控制器权威对象（不再误报无材料）==")
    from ui.main_window import MainWindow
    from backend import HomeworkAPI
    c6 = Controller()
    t_real = Task(task_id="CTX6", title="第一次(Protocol Layer)实践报告")
    t_real.extra = {"materials": "素材B", "material_files": ["a.docx"]}
    c6.tasks = [t_real]
    t_stale = Task(task_id="CTX6", title="第一次(Protocol Layer)实践报告")   # GUI 快照（过期）
    mw = MainWindow.__new__(MainWindow)
    mw.api = HomeworkAPI(c6)

    class _It:
        def checkState(self):
            return 0
        def data(self, role):
            return "CTX6"

    class _Table:
        def rowCount(self):
            return 1
        def item(self, r, c):
            return _It()
        def currentRow(self):
            return 0
    mw.table = _Table()
    mw._by_id = {"CTX6": t_stale}
    got = mw._current_task()
    check("_current_task 返回权威对象（不是过期快照）", got is t_real, "")
    ex6 = getattr(got, "extra", None) or {}
    has_mat = bool(str(ex6.get("materials") or "").strip() or ex6.get("material_files"))
    check("关联材料后不再误报『没有任何素材材料』", has_mat, ex6)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + "、".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
