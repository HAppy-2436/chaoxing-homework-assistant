# -*- coding: utf-8 -*-
"""类型解析一致性回归（offscreen）。

用户报的三个问题里有两条同源：**"手动改类型"与"实际执行"读的是不同的东西**。

真实病灶（本文件锁死它不再复发）：
  `t.task_type` 只是数据库那一列，扫描时多为 `unknown`；
  用户在右键菜单里手动指定的类型写在 `extra["manual_type"]`
  （分类器把它当**最高优先级**）。

UI 侧有若干处**直接读 `t.task_type`**，于是"把作业改成实验报告"之后：
  - 菜单里类型勾选对了、卡片/一键完成链路也对了，
  - 但『下一步』仍说"自动作答"、▶ 仍走作答+提交链路 → 用户看到
    "改了类型不生效"，以及"选了实验报告却给我个提交页面"。

判据：`_task_type(t)` 是**界面判定类型的唯一入口**，所有地方都必须走它；
且 `_next_action_key` / `_next_step` / `menu_spec.Ctx.next_step_key`
三者对同一条作业必须给出**互相自洽**的结论（文案与动作同源）。
"""
from __future__ import annotations

import os
import sys
import pathlib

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
          + (("  -- " + str(detail)) if detail and not cond else ""))


class FakeCfg:
    def __init__(self):
        self.d = {}

    def get(self, *keys, default=None):
        v = self.d
        for k in keys:
            if not isinstance(v, dict) or k not in v:
                return default
            v = v[k]
        return v

    def set(self, *keys, **kw):
        v = self.d
        for k in keys[:-1]:
            v = v.setdefault(k, {})
        v[keys[-1]] = kw.get("value")


class _FakeDb:
    """记下门面 `set_task_extra` 落库时真实写进去的列（桩控没有真库）。"""

    def __init__(self, calls):
        self._calls = calls

    def upsert_task(self, row, only=None):
        self._calls.append(("upsert", dict(row), tuple(only or ())))
        return True


class Ct:
    """带**真分类器**的控制器：这样 manual_type > auto_type 的优先级才真的生效。"""

    def __init__(self):
        from plugins.classifier.service import Classifier
        self.cfg = FakeCfg()
        self.classifier = Classifier()
        self.llm = type("L", (), {"ready": False})()
        self.calls = []
        self.store = type("S", (), {"db": None})()
        self.db = _FakeDb(self.calls)
        self.busy = False

    def is_busy(self):
        return False

    def task_progress(self, task_id):
        return (0, 0)

    def start_status_watch(self):
        pass

    def load_cached_tasks(self):
        return []

    def set_task_extra(self, tid, extra, task_type=None):
        self.calls.append(("set_task_extra", tid, extra, task_type))
        return True

    def set_stage(self, *a, **k):
        return True

    def list_materials(self, task):
        return []

    def task_overrides(self, task):
        return {}

    def effective_map(self, task):
        return {}

    def get_setting(self, *a, **k):
        return k.get("default")

    def on_task_changed(self, *a, **k):
        pass

    def on_watch(self, *a, **k):
        pass

    def on_browser_visible(self, *a, **k):
        pass

    def on_log(self, *a, **k):
        pass

    def on_status(self, *a, **k):
        pass


def main():
    from PySide6.QtWidgets import QApplication
    from backend import HomeworkAPI
    from kernel.models import Task, TaskType
    from ui.main_window import MainWindow
    from ui.mixins.solving import NEXT_STEP_LABELS

    QApplication.instance() or QApplication([])
    api = HomeworkAPI(Ct())
    win = MainWindow(api)

    def mk(**extra):
        t = Task(task_id="T", course_name="c", title="实验报告", stage="",
                 deadline_ts=0)
        t.extra = dict(extra)
        return t

    print("== A. 手动指定的类型必须压过数据库列（unknown）==")
    t = mk(manual_type="lab_report")
    t.task_type = TaskType.UNKNOWN          # 真实库里就是这样
    check("_task_type 认手动指定", win._task_type(t) == TaskType.LAB_REPORT,
          win._task_type(t))

    print("\n== B. 「下一步」不能再读原始列（问题1/3 的正源）==")
    k = win._next_action_key(t)
    check("实验报告：下一步落在实验报告链路里（不是 solve）", k != "solve", k)
    check("实验报告 → 打开作业详情", k == "detail", k)
    check("文案与判定同源", win._next_step(t) == NEXT_STEP_LABELS[k],
          (win._next_step(t), k))

    print("\n== C. 普通在线题不受影响 ==")
    for tv, want in (("fill", "solve"), ("choice", "solve")):
        t2 = mk(manual_type=tv)
        t2.task_type = TaskType.UNKNOWN
        check("%s → %s" % (tv, want), win._next_action_key(t2) == want,
              win._next_action_key(t2))

    print("\n== D. 报告类无论有没有实验数据，都只打开详情 ==")
    for tag, ex in (("server_output", {"server_output": {"a": 1}}),
                    ("experiment_done", {"experiment_done": True}),
                    ("experiment_skipped", {"experiment_skipped": True})):
        t3 = mk(manual_type="lab_report", **ex)
        t3.task_type = TaskType.UNKNOWN
        got = win._next_action_key(t3)
        check("%s → detail" % tag, got == "detail", got)

    print("\n== E. 菜单与「下一步」必须自洽（曾经菜单说 lab_report、下一步说 solve）==")
    from ui import menu_spec
    t4 = mk(manual_type="lab_report")
    t4.task_type = TaskType.UNKNOWN
    ctx = menu_spec.Ctx(win, t4)
    check("Ctx.tv = lab_report", ctx.tv == "lab_report", ctx.tv)
    check("Ctx.steps 只有作业详情一步",
          ctx.steps == ("detail",), ctx.steps)
    check("Ctx.next_step_key 落在 steps 内（不再为空）",
          ctx.next_step_key() in ctx.steps, ctx.next_step_key())
    # 键名映射是**有意**的：`_next_action_key` 说"先做实验"（experiment），
    # 步骤表里那一步叫 guide；说"提交文档"（submit_doc），步骤表里叫 upload。
    # 两边必须落在同一个步骤上——否则菜单置顶项与双击动作会不一致。
    _raw = win._next_action_key(t4)
    check("Ctx.next_step_key 与 _next_action_key 指向同一步（经别名映射）",
          ctx.next_step_key() == menu_spec._NEXT_ALIAS.get(_raw, _raw),
          (ctx.next_step_key(), _raw))
    check("步骤文案按类型算圈码（报告型第 ① 步是作业详情）",
          menu_spec.step_label("detail", "lab_report").startswith("① 作业详情"),
          (menu_spec.step_label("guide", "lab_report"),
           menu_spec.step_label("report", "lab_report"),
           menu_spec.step_label("report", "upload")))

    print("\n== F. 报告类不再进入一键完成链路 ==")
    opened = []
    win._open_report_task_dialog = lambda t=None: opened.append(
        getattr(t, "task_id", None))
    win._one_click_prompt(t4)
    check("一键完成入口把报告类引导到详情窗",
          opened == [t4.task_id], opened)

    print("\n== G. 分类器给不出结论时退回任务自带类型 ==")
    t5 = mk()                                # 没有 manual_type
    t5.task_type = TaskType.LAB_REPORT       # 只有数据库列
    check("退回 DB 列", win._task_type(t5) == TaskType.LAB_REPORT,
          win._task_type(t5))

    print("\n== H. 每种类型的下一步都必须有可执行入口（不得掉进『已提交』兜底）==")
    import inspect
    src = inspect.getsource(MainWindow._on_next_step)
    for key in ("experiment", "report", "submit_doc", "solve", "check", "fill", "go"):
        check("dispatch 里有 %s" % key, '"%s"' % key in src)

    print("\n== I. 改形式时 extra 和 db 列必须一起写（否则两处分叉→显示打回旧值）==")
    t6 = mk(manual_type="lab_report")
    t6.task_type = TaskType.LAB_REPORT
    ctrl6 = win.api._ctrl
    ctrl6.calls.clear()
    win._set_task_type(t6, TaskType.CHOICE)
    call = next((c for c in ctrl6.calls if c[0] == "upsert"), None)
    check("真的落了一次库", call is not None, ctrl6.calls)
    check("写了 extra 列", call is not None and "extra" in call[2], call)
    check("写入的 extra 带 manual_type=choice",
          call is not None and call[1]["extra"].get("manual_type") == "choice", call)
    check("同时写了 task_type 列（不得只写 extra）",
          call is not None and "task_type" in call[2], call)
    check("task_type 列的值是 choice",
          call is not None and call[1].get("task_type") == "choice", call)
    check("不碰 status/stage/deadline（只动这两列）",
          call is not None and not ({"status", "stage", "deadline"} & set(call[2])), call)
    check("内存对象也跟着变", t6.task_type == TaskType.CHOICE and
          win._task_type(t6) == TaskType.CHOICE, win._task_type(t6))

    print("\n== J. 历史数据自愈：extra 与列分叉时把列拉齐 ==")
    # 真实库里就留着这样一行（旧版只写 extra 不写列）：manual=choice、列=lab_report。
    t7 = mk(manual_type="choice")
    t7.task_type = TaskType.LAB_REPORT
    ctrl7 = win.api._ctrl
    win.api.task_by_id = lambda tid, _t=t7: _t if str(tid) == str(_t.task_id) else None
    ctrl7.calls.clear()
    win._set_tasks([t7])
    healed = [c for c in ctrl7.calls if c[0] == "upsert" and "task_type" in c[2]]
    check("自愈写回了 task_type 列", bool(healed), ctrl7.calls)
    check("写回的值 = manual_type（choice）",
          bool(healed) and healed[0][1].get("task_type") == "choice", healed)
    check("内存对象也拉齐", t7.task_type == TaskType.CHOICE, t7.task_type)

    ctrl7.calls.clear()
    win._set_tasks([t7])                      # 再跑一次：已一致 → 不该重复写
    check("已一致时不重复写库（幂等）",
          not [c for c in ctrl7.calls if c[0] == "upsert"], ctrl7.calls)

    print("\n== K. 非法 manual_type 不得写进 task_type 列（否则整条作业会消失）==")
    # `TaskType(脏值)` 抛错 → controller 读行时 except:continue → **作业被静默丢弃**。
    # 所以自愈前必须先校验值域。
    t8 = mk(manual_type="lab")               # 非法值（手工改库/旧版本留下）
    t8.task_type = TaskType.LAB_REPORT       # 列本来是对的
    win.api.task_by_id = lambda tid, _t=t8: _t if str(tid) == str(_t.task_id) else None
    ctrl8 = win.api._ctrl
    ctrl8.calls.clear()
    win._set_tasks([t8])
    check("非法值不写库", not [c for c in ctrl8.calls if c[0] == "upsert"], ctrl8.calls)
    check("列保持原样（没被 'lab' 覆盖）", t8.task_type == TaskType.LAB_REPORT,
          t8.task_type)

    print("\n== L. 脏列值不得让整条作业从列表消失 ==")
    from plugins.controller.service import _type_safe
    check("脏值回退 UNKNOWN 而不是抛异常",
          _type_safe("lab") == TaskType.UNKNOWN, _type_safe("lab"))
    check("空值回退 UNKNOWN", _type_safe("") == TaskType.UNKNOWN, _type_safe(""))
    check("None 回退 UNKNOWN", _type_safe(None) == TaskType.UNKNOWN, _type_safe(None))
    check("合法值正常解析", _type_safe("choice") == TaskType.CHOICE, _type_safe("choice"))
    # 光有 _type_safe 没用：**读行的那个调用点**必须真的用它。
    # （曾经这里写死 `TaskType(r["task_type"] or "unknown")`，脏值 → ValueError
    #   → load_cached_tasks 的 except:continue → 整条作业静默消失。）
    import inspect
    from plugins.controller.service import Controller
    src = inspect.getsource(Controller._task_from_row)
    check("读行时走 _type_safe（不得裸构造 TaskType）",
          "_type_safe(" in src and 'TaskType(r["task_type"]' not in src, src[:0])
    # 端到端：脏列值必须还能构造出对象，而不是抛异常
    from kernel.db import Database
    import tempfile
    _tmpdb = pathlib.Path(tempfile.mkdtemp(prefix="typsafe_")) / "t.db"
    d = Database(str(_tmpdb))
    d.upsert_task({"task_id": "DIRTY", "title": "脏值作业", "task_type": "lab",
                   "status": "not_started"}, only=None)
    row = d.get_task("DIRTY")
    check("脏列值能被安全读成 UNKNOWN",
          _type_safe(row["task_type"]) == TaskType.UNKNOWN, row["task_type"])

    print("\n== M. 控制器换过对象之后，右键改类型必须**立刻**反映到表格 ==")
    # 真实病灶（用户报"右键指定作业类型后列表中作业类型未发生变化"）：
    #   `Controller.load_cached_tasks()` 里 `self.tasks = out` 把整张表换成
    #   **一批全新 Task 对象**（扫描/识别/刷新都会走到），而界面 `_tasks`
    #   还指向旧对象。`_task_at_row()` 又**故意**返回控制器的权威对象，
    #   于是 `_set_task_type` 原地改的是权威对象、`_reload_table()` 渲染的
    #   却是旧对象 —— 库写对了、状态栏也对了，唯独列表那一列纹丝不动。
    # 这里用一个"会换对象的控制器"精确重现那个窗口。
    from PySide6.QtCore import Qt as _Qt

    class SwapCt(Ct):
        """`load_cached_tasks()` 每次都返回**全新对象**（同 id、不同实例）。

        `task_by_id` 刻意**不**定义：基类没有，`HomeworkAPI.task_by_id` 会退回
        扫 `self._ctrl.tasks`（与真机完全一致），这样"控制器换过对象之后
        `_tasks` 与权威对象不同源"的窗口才真实存在。
        """

        def __init__(self):
            super().__init__()
            self.tasks = []
            self._n = 0

        def load_cached_tasks(self):
            self._n += 1
            out = []
            for old in self.tasks:
                fresh = Task(task_id=old.task_id, course_name=old.course_name,
                             title=old.title, stage=getattr(old, "stage", ""),
                             deadline_ts=0)
                fresh.task_type = old.task_type
                fresh.extra = dict(old.extra or {})
                out.append(fresh)
            self.tasks = out
            return list(out)

        def set_task_extra(self, tid, extra, task_type=None):
            """真库是共享的：写库**不影响**界面 `_tasks` 里的那个旧对象。

            真 `Controller.set_task_extra` 只写数据库（`db.upsert_task`），
            内存里的对象是**调用方自己**改的 —— 这里如实模拟：只记账，
            不改任何内存对象，分叉才和真机一样真实。
            """
            self.calls.append(("set_task_extra", tid, extra, task_type))
            return True

    swap = SwapCt()
    api_m = HomeworkAPI(swap)
    win_m = MainWindow(api_m)

    tm = Task(task_id="M1", course_name="课", title="第一章自测题", stage="",
              deadline_ts=0)
    tm.task_type = TaskType.UNKNOWN
    tm.extra = {"auto_type": "choice"}       # 库里常见的形态：列 unknown、靠 auto 认
    swap.tasks = [tm]
    win_m._set_tasks(list(api_m.load_cached_tasks() or []))
    QApplication.instance().processEvents()

    def cell():
        for r in range(win_m.table.rowCount()):
            it = win_m.table.item(r, 0)
            if it and str(it.data(_Qt.UserRole)) == "M1":
                return win_m.table.item(r, 2).text()
        return "<无此行>"

    check("起点：表格显示识别出的「选择题」", cell() == TaskType.CHOICE.label, cell())

    # ★ 制造那个窗口：控制器整表换新对象，界面还拿着旧的
    gui_obj = next(x for x in win_m._tasks if str(x.task_id) == "M1")
    old_authoritative = api_m.task_by_id("M1")
    swap.load_cached_tasks()                  # ← 换对象（_reload_from_db / 扫描都走这）
    # 关键：此刻控制器手里已经是**另一个对象**（同 id），界面 `_tasks` 还是旧的。
    check("分叉窗口已形成（控制器换了新对象）",
          api_m.task_by_id("M1") is not old_authoritative
          and api_m.task_by_id("M1") is not gui_obj,
          (id(api_m.task_by_id("M1")), id(gui_obj)))

    # 用户此刻右键改类型。**故意传界面持有的旧对象**（模拟"改动落在旧对象上"）
    win_m._set_task_type(gui_obj, TaskType.LAB_REPORT)
    QApplication.instance().processEvents()
    check("★ 表格立刻变成「实验报告」（本次报障的核心）",
          cell() == TaskType.LAB_REPORT.label, cell())
    check("控制器权威对象也认「实验报告」",
          api_m.classify_task(api_m.task_by_id("M1")) == TaskType.LAB_REPORT,
          api_m.classify_task(api_m.task_by_id("M1")))
    check("界面渲染源与控制器已同源（不再一个改、一个渲染）",
          any(x is api_m.task_by_id("M1") for x in win_m._tasks))

    print("\n== N. 状态栏的类型口径必须与表格一致 ==")
    # `_on_select` 原先读 `t.type_label`（= DB 列），表格读 `_task_type(t)`：
    # 列 unknown 而 auto_type=choice 的行，同一屏状态栏说"未知"、表格说"选择题"。
    tn = Task(task_id="N1", course_name="课", title="第二章自测题", stage="",
              deadline_ts=0)
    tn.task_type = TaskType.UNKNOWN          # 列是 unknown
    tn.extra = {"auto_type": "subjective"}
    win_m._set_tasks([tn])
    QApplication.instance().processEvents()
    win_m.table.setCurrentCell(0, 0)
    win_m._on_select()
    msg = win_m.lbl_msg.text()
    check("状态栏不再显示 DB 列的「未知」", "类型:未知" not in msg, msg[:90])
    check("状态栏与表格同为「简答/论述」", "类型:简答/论述" in msg, msg[:90])

    print("\n== O. `_set_tasks` 不得把调用方的 list 拿来就地改写 ==")
    # `_adopt_authoritative` 会就地写 `self._tasks`；若 `self._tasks` 就是
    # 调用方的 list（例如 `ctrl.tasks`），就会**悄悄改掉控制器内部的表**。
    caller = [Task(task_id="O1", course_name="c", title="t", stage="",
                   deadline_ts=0)]
    caller[0].task_type = TaskType.CHOICE
    caller[0].extra = {"manual_type": "choice"}
    swap.tasks = list(caller)
    win_o = MainWindow(HomeworkAPI(swap))
    snapshot = list(caller)
    win_o._set_tasks(caller)
    check("_tasks 是拷贝（不是同一个 list 对象）", win_o._tasks is not caller)
    check("调用方的 list 内容未被就地改写", caller == snapshot, caller)

    print("\n== P. 改类型时表格里的行跟着一起变（不能只改内存） ==")
    tp = Task(task_id="P1", course_name="c", title="第三章作业", stage="",
              deadline_ts=0)
    tp.task_type = TaskType.UNKNOWN
    tp.extra = {}
    swap.tasks = [tp]
    win_p = MainWindow(HomeworkAPI(swap))
    win_p._set_tasks(list(swap.load_cached_tasks()))
    QApplication.instance().processEvents()
    win_p._set_task_type(win_p._tasks[0], TaskType.EXAM)
    QApplication.instance().processEvents()
    got_p = None
    for r in range(win_p.table.rowCount()):
        it = win_p.table.item(r, 0)
        if it and str(it.data(_Qt.UserRole)) == "P1":
            got_p = win_p.table.item(r, 2).text()
    check("表格变成「考试」", got_p == TaskType.EXAM.label, got_p)

    print("\n== Q. 脏 extra（非 dict）不得让『改类型』整条链路崩掉 ==")
    # 库里可能留下非 dict 的 extra（二次 json 编码 → 字符串；旧版本/外部脚本
    # 写入 → 列表/int）。`(t.extra or {}).get(...)` 只挡 None/空，拿到字符串
    # 就 AttributeError —— 而它出现在 `_set_task_type → _reload_table →
    # _card_title/_stage_text` 和 `menu_spec.Ctx.__init__` 这些**必经之路**上，
    # 一抛就是"右键改类型"整条链路断掉、改动完全不落地（=用户报的"没反应"）。
    from kernel.models import Task as _Task
    for raw, tag in (('{"has_doc": true}', "二次编码的字符串"),
                     ("[1, 2, 3]", "列表"), ("5", "整数"), ("null", "null")):
        probe = _Task(task_id="Q1", title="脏 extra 作业", stage="", deadline_ts=0)
        probe.task_type = TaskType.UNKNOWN
        probe.extra = raw
        # 直接构造一个只持有这条脏任务的窗口，走完整的改类型链路
        swap.tasks = [probe]
        win_q = MainWindow(HomeworkAPI(swap))
        win_q._set_tasks([probe])
        QApplication.instance().processEvents()
        err = None
        try:
            win_q._set_task_type(probe, TaskType.LAB_REPORT)
            QApplication.instance().processEvents()
        except Exception as e:
            err = e
        cell_q = None
        for r in range(win_q.table.rowCount()):
            it = win_q.table.item(r, 0)
            if it and str(it.data(_Qt.UserRole)) == "Q1":
                cell_q = win_q.table.item(r, 2).text()
        check("%s：改类型不抛异常" % tag, err is None, err)
        check("%s：表格变成「实验报告」" % tag, cell_q == TaskType.LAB_REPORT.label,
              cell_q)

    print("\n== R. 右键菜单在脏 extra 下必须打得开 ==")
    # `Ctx.__init__` 是菜单正门：它抛 → render 抛 → **整个右键菜单打不开**。
    from ui import menu_spec
    for raw, tag in (('{"a": 1}', "字符串"), ("[1,2]", "列表")):
        probe = _Task(task_id="R1", title="脏 extra", stage="", deadline_ts=0)
        probe.task_type = TaskType.CHOICE
        probe.extra = raw
        win_r = MainWindow(HomeworkAPI(swap))
        err = None
        try:
            _m, _h = win_r.build_task_context_menu(probe)
        except Exception as e:
            err = e
        check("%s：菜单能构建" % tag, err is None, err)

    print("\n== S. `Task.safe_extra` / `merge_extra` 本身要对脏值免疫 ==")
    from kernel.models import Task as _T2

    def _mk_dirty(raw):
        x = _T2(task_id="S1", title="t")
        x.extra = raw
        return x

    for raw, tag in (('{"a": 1}', "字符串"), ("[1]", "列表"), (None, "None"),
                     ({"a": 1}, "dict"), ("{坏", "非法 JSON")):
        y = _mk_dirty(raw)
        try:
            got_se = y.safe_extra()
            check("safe_extra(%s) 给 dict" % tag, isinstance(got_se, dict), got_se)
        except Exception as e:
            check("safe_extra(%s) 给 dict" % tag, False, e)
        y2 = _mk_dirty(raw)
        try:
            merged = y2.merge_extra({"k": "v"})
            ok = isinstance(merged, dict) and merged.get("k") == "v" \
                and isinstance(y2.extra, dict)
        except Exception as e:
            ok, merged = False, e
        check("merge_extra(%s) 合并不抛且落成 dict" % tag, ok, merged)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
