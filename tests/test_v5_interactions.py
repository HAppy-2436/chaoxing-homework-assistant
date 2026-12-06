# -*- coding: utf-8 -*-
"""v5 交互功能回归：一键完成 / 自动识别作业形式 / 类型筛选。

这些是"以作业列表为核心 + 右键分类型操作"这套设计的**逻辑**部分，
不依赖真实浏览器与超星账号，用桩替换实际动作，只验证：

A. 一键完成按类型分岔（在线题走作答→回填；上传/实验走报告→上传）；
B. `stop_before_submit` 真的会停在提交前；
C. 某一步失败时**不中断**，其余步骤继续，并如实汇报错误；
D. 自动识别作业形式：**绝不覆盖手动类型**、只处理未识别过的；
E. UI 侧右键菜单第一项是一键完成、类型筛选能正确过滤。
"""
from __future__ import annotations
import os
import sys
import pathlib
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)[:200]) if detail and not cond else ""))


def _mk_ctrl():
    """造一个 controller，并把 _run 改成同步执行（便于断言链路）。"""
    from plugins.controller.service import Controller
    ctrl = Controller()
    done = {}

    def _sync_run(fn, on_done=None, name="worker"):
        try:
            r = fn()
            if on_done:
                on_done(True, r)
        except Exception as e:
            if on_done:
                on_done(False, str(e))
    ctrl._run = _sync_run
    return ctrl, done


def main():
    from kernel.models import Task, TaskType, TaskStatus

    print("== A. 一键完成按类型分岔 ==")
    ctrl, _ = _mk_ctrl()
    try:
        calls = []
        # 在线题：应走 作答 → 回填（且回填带 submit=True）
        ctrl._sync_solve = lambda tid, **kw: (calls.append(("solve", tid)),
                                           {"ok": True})[1]
        ctrl._sync_fill = lambda tid, submit=False: (
            calls.append(("fill", tid, submit)), {"ok": True})[1]
        ctrl._sync_report = lambda tid: (calls.append(("report", tid)),
                                        {"ok": True})[1]
        ctrl._sync_upload = lambda tid: (calls.append(("upload", tid)),
                                        {"ok": True})[1]

        t = Task(task_id="A1", title="第三次作业", course_name="网络",
                 task_type=TaskType.CHOICE, status=TaskStatus.NOT_STARTED)
        ctrl.tasks = [t]
        ctrl._find_task = lambda tid: t if str(tid) == "A1" else None
        ctrl.classifier.classify_task = lambda task: TaskType.CHOICE

        box = {}
        ctrl.one_click_task("A1", on_done=lambda ok, r: box.update(ok=ok, r=r))
        names = [c[0] for c in calls]
        check("在线题：走 作答 → 回填", names == ["solve", "fill"], names)
        check("在线题：默认自动提交（fill submit=True）",
              len(calls) == 2 and calls[1][2] is True, calls)
        check("在线题：不生成报告/上传",
              "report" not in names and "upload" not in names, names)
        check("返回 ok 且带类型标签",
              box.get("ok") is True and box["r"]["type"] == "choice", box.get("r"))

        # 报告类（无论有没有实验数据）不再由本程序生成：直接拒绝。
        for extra in ({"server_output": "Interface: eth0, 捕获 12 包"}, {},
                      {"experiment_done": True}):
            calls.clear()
            ctrl.classifier.classify_task = lambda task: TaskType.LAB_REPORT
            t.extra = dict(extra)
            box2 = {}
            ctrl.one_click_task("A1", on_done=lambda ok, r: box2.update(ok=ok, r=r))
            check("报告类：不生成/不上传/不答题", calls == [], calls)
            check("报告类：ok=False（不谎报成功）",
                  box2["r"].get("ok") is False, box2["r"].get("ok"))
            check("报告类：提示改用『下载资料 → 上传报告』",
                  any("不支持一键完成" in e for e in box2["r"].get("errors", [])),
                  box2["r"].get("errors"))
        t.extra = {}

        print("== B. stop_before_submit 停在提交前 ==")
        calls.clear()
        ctrl.classifier.classify_task = lambda task: TaskType.CHOICE
        ctrl.one_click_task("A1", stop_before_submit=True,
                            on_done=lambda ok, r: box.update(ok=ok, r=r))
        check("在线题：作答后回填但**不**提交",
              len(calls) == 2 and calls[1][2] is False, calls)
        calls.clear()
        ctrl.classifier.classify_task = lambda task: TaskType.LAB_REPORT
        t.extra = {"server_output": "实验结果"}
        ctrl.one_click_task("A1", stop_before_submit=True,
                            on_done=lambda ok, r: box.update(ok=ok, r=r))
        check("报告类 stop_before_submit 也拒绝",
              calls == [] and box["r"].get("ok") is False, (calls, box.get("r")))
        t.extra = {}

        print("== C. 失败不中断 + 如实汇报 ==")
        calls.clear()
        ctrl.classifier.classify_task = lambda task: TaskType.CHOICE
        ctrl._sync_solve = lambda tid, **kw: (calls.append(("solve", tid)),
                                              {"ok": False, "error": "答案生成失败"})[1]
        ctrl._sync_fill = lambda tid, submit=False: (
            calls.append(("fill", tid, submit)), {"ok": True})[1]
        ctrl.one_click_task("A1", on_done=lambda ok, r: box.update(ok=ok, r=r))
        names = [c[0] for c in calls]
        check("前一步失败后，后续步骤仍然执行", names == ["solve", "fill"], names)
        # job 层 ok 只代表"没崩"，业务成败看结果字典（UI 也据此判断）
        check("结果字典里 ok=False（不强报成功）",
              box["r"].get("ok") is False, box["r"].get("ok"))
        check("错误信息被带上",
              any("答案生成失败" in e for e in box["r"]["errors"]),
              box["r"].get("errors"))
        check("步骤清单含失败标记",
              any(s["name"] == "自动作答" and not s["ok"] for s in box["r"]["steps"]),
              box["r"].get("steps"))

        print("== D. 自动识别：不覆盖手动类型 ==")
        t_manual = Task(task_id="M1", title="实验报告", course_name="网络",
                        task_type=TaskType.LAB_REPORT,
                        status=TaskStatus.NOT_STARTED)
        t_manual.extra = {"manual_type": "choice", "auto_type": ""}
        t_done = Task(task_id="M2", title="已识别", course_name="网络",
                      task_type=TaskType.UNKNOWN, status=TaskStatus.NOT_STARTED)
        t_done.extra = {"auto_type": "fill"}
        t_new = Task(task_id="M3", title="待识别", course_name="网络",
                     task_type=TaskType.UNKNOWN, status=TaskStatus.NOT_STARTED)
        t_new.extra = {}
        ctrl.tasks = [t_manual, t_done, t_new]
        ctrl._find_task = lambda tid: {"M1": t_manual, "M2": t_done,
                                       "M3": t_new}.get(str(tid))
        visited = []
        ctrl.ensure_browser = lambda: None
        ctrl._ensure_logged_in = lambda say=None: None
        ctrl.ensure_ssh = lambda: None
        ctrl.db.upsert_task = lambda *a, **k: None

        class _Pg:
            def goto(self, *a, **k):
                visited.append(a[0] if a else "")
        class _Br:
            page = _Pg()
        ctrl.browser = _Br()
        # 桩掉浏览器与采样
        import plugins.inspector.service as INS
        old_inspect = INS.inspect_page
        INS.inspect_page = lambda page: {"ok": True, "radio": 3}
        try:
            res = {}
            ctrl.auto_classify_tasks(on_done=lambda ok, r: res.update(ok=ok, r=r))
        finally:
            INS.inspect_page = old_inspect
        ids = [r["task_id"] for r in (res.get("r") or {}).get("results", [])]
        check("手动类型被跳过（不去打开页面）",
              "M1" not in ids, ids)
        check("已识别过的被跳过", "M2" not in ids, ids)
        check("只处理待识别的", ids == ["M3"], ids)
        check("识别结果写入 auto_type",
              str((t_new.extra or {}).get("auto_type")) == "choice",
              t_new.extra)
        check("手动类型未被改写",
              str((t_manual.extra or {}).get("auto_type")) == "", t_manual.extra)
    finally:
        try:
            ctrl.shutdown()
        except Exception:
            pass

    print("== E. UI：右键菜单 + 类型筛选 ==")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    c2, _ = _mk_ctrl()
    try:
        from ui.main_window import MainWindow
        from backend import HomeworkAPI
        import ui.main_window as MW
        win = MainWindow(HomeworkAPI(c2))
        win.show()
        for _ in range(6):
            app.processEvents()
        now = time.time()
        a = Task(task_id="U1", title="实验三 IPv4", course_name="计算机网络",
                 task_type=TaskType.LAB_REPORT, status=TaskStatus.NOT_STARTED)
        a.deadline_ts = now + 7200
        a.extra = {}
        b = Task(task_id="U2", title="高数作业", course_name="高等数学",
                 task_type=TaskType.CHOICE, status=TaskStatus.NOT_STARTED)
        b.deadline_ts = now + 86400 * 5
        b.extra = {}
        win._tasks = [a, b]
        win._reload_table()
        for _ in range(6):
            app.processEvents()

        check("类型筛选框已移除（v5.2 撤掉筛选栏；重构第 1 步删了它的空壳）",
              not hasattr(win, "type_box") and not hasattr(win, "filter_box"))
        # 替代能力：列表按列排序 + 「形式」列如实显示识别结果，一眼能分辨类型
        types = {win.table.item(r, 2).text() for r in range(win.table.rowCount())}
        check("『形式』列如实显示识别结果（不再靠下拉筛选）",
              any("实验报告" in t for t in types), types)
        check("列表仍可按列头排序", win.table.isSortingEnabled())

        # 右键菜单：第一项必须是一键完成
        held = {}

        class FakeMenu:
            def __init__(self, *a, **k):
                self.items = []
                # 只记**第一个**（根菜单）：子菜单也会构造 FakeMenu，
                # 若无条件覆盖，拿到的会是最后一个子菜单。
                held.setdefault("m", self)
            def addAction(self, text):
                x = type("A", (), {"text": lambda s, t=text: t,
                                   "setEnabled": lambda s, v: None,
                                   "setToolTip": lambda s, *a: None,
                                   "setCheckable": lambda s, v: None,
                                   "setChecked": lambda s, v: None,
                                   "isCheckable": lambda s: False})()
                self.items.append(x)
                return x
            def addMenu(self, text):
                sub = FakeMenu()
                sub.setToolTip = lambda *a, **k: None
                self.items.append(type("S", (), {"text": lambda s, t=text: t,
                                                "menu_obj": sub})())
                return sub
            def addSeparator(self):
                self.items.append(type("Sep", (), {"text": lambda s: ""})())
            def setToolTip(self, *a, **k):
                return None
            def exec(self, *a, **k):
                return None
            def actions(self):
                return list(self.items)

        old = MW.QMenu
        # v8：菜单由 ui/menu_spec 构造 → 两处都要打桩，否则会弹**真的**模态菜单
        # （离屏下 exec() 永远不返回 → 整个测试挂死，实测踩过）。
        import ui.menu_spec as _MS
        old_ms = _MS.QMenu
        MW.QMenu = FakeMenu
        _MS.QMenu = FakeMenu
        try:
            win.table.setCurrentCell(0, 0)
            for _ in range(4):
                app.processEvents()
            # 必须传**视口坐标**：indexAt 用它定位行，否则取不到任务、
            # 菜单会走"未选中任务"分支（只建一个「扫描作业」）。
            rect = win.table.visualItemRect(win.table.item(0, 0))
            win._table_menu(rect.center())
        finally:
            MW.QMenu = old
            _MS.QMenu = old_ms
        m = held.get("m")
        check("右键菜单构建成功", m is not None)
        if m is not None:
            texts = [i.text() for i in m.items]
            check("报告类右键第一项是『作业详情』",
                  texts and "作业详情" in texts[0], texts[:3])
            check("报告类右键没有一键完成/生成报告",
                  not any(("一键完成" in x or "生成报告" in x) for x in texts),
                  texts[:8])
        check("有一键完成入口（v8：_one_click_prompt）",
              hasattr(win, "_one_click_prompt"))
        check("有 _auto_classify_all 入口", hasattr(win, "_auto_classify_all"))
        check("有 _show_task_content 入口", hasattr(win, "_show_task_content"))
    finally:
        try:
            c2.shutdown()
        except Exception:
            pass

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
