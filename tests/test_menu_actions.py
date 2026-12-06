# -*- coding: utf-8 -*-
"""顶部菜单触发 + 任务选中判定 回归。

A. 菜单 action.trigger()（QAction.triggered 注入 checked bool）必须正常调到 handler
   ——回归：缺 checked 参数时静默 TypeError，表现=点击没反应；
B. _current_task：勾选复选框 = 选中（优先第一个勾选行），其次行高亮。
"""
from __future__ import annotations
import os
import sys
import pathlib
from types import SimpleNamespace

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

    def set(self, *keys_and_value):
        *keys, val = keys_and_value
        v = self.d
        for k in keys[:-1]:
            v = v.setdefault(k, {})
        v[keys[-1]] = val

    def save(self):
        return True


def main():
    from PySide6.QtWidgets import QApplication, QTableWidgetItem
    from PySide6.QtCore import Qt
    from ui.main_window import MainWindow
    from backend import HomeworkAPI
    from kernel.models import Task

    class StubCtrl:
        def __init__(self):
            self.cfg = FakeCfg()
            self.llm = SimpleNamespace(ready=False)
            self.reminder = SimpleNamespace(test_notify=lambda: True)
            self.on_status_change = None
            self.on_watch_log = None
            self.on_browser_visible = None
            self.busy = False

        def is_busy(self):
            return False

        def task_progress(self, task_id):
            return (0, 0)

        def start_status_watch(self):
            pass

        # 分类器要走门面（_task_type -> api.classify_task -> _ctrl.classifier），
        # 桩里没有它 → 所有任务都判成"未知"，右键菜单就只剩「识别」一项。
        @property
        def classifier(self):
            from plugins.classifier.service import Classifier
            if not hasattr(self, "_clf"):
                self._clf = Classifier()
            return self._clf

        # 实验清单 / 自动匹配：右键「实验」现在直接列全部实验并给 ★ 推荐，
        # 桩里没有这两个方法就拿不到清单（会退化成只有通用兜底项）。
        def experiment_catalog(self):
            return [
                {"id": "lab1", "name": "协议层抓包分析", "order": 1, "environment": "both"},
                {"id": "lab2", "name": "以太网帧分析", "order": 2, "environment": "local"},
                {"id": "lab3", "name": "IPv4 协议分析", "order": 3, "environment": "local"},
                {"id": "lab4", "name": "ARP 地址解析", "order": 4, "environment": "local"},
                {"id": "lab5", "name": "UDP 协议分析", "order": 5, "environment": "local"},
                {"id": "lab6", "name": "TCP 协议分析", "order": 6, "environment": "local"},
                {"id": "lab7", "name": "Socket 编程", "order": 7, "environment": "code"},
            ]

        def match_experiment_for(self, task_id, min_score=0):
            from types import SimpleNamespace
            return (SimpleNamespace(id="lab3"), 9.0, "标题含 IPv4")

    app = QApplication.instance() or QApplication([])
    win = MainWindow(HomeworkAPI(StubCtrl()))
    app.processEvents()

    print("== A. 菜单触发（triggered 注入 checked 不炸）==")
    calls = []
    win._m_local_exp = lambda: calls.append("local")
    win._m_guide_exp = lambda: calls.append("guide")
    win._m_edit_type = lambda: calls.append("type")
    win._on_inspect_type = lambda: calls.append("inspect")
    _keep = []
    # 按名字取菜单（改版：不再用硬编码索引，否则加菜单就断）。
    # 从 win._menu_refs 里按 title 找——那是主窗口自己持有的强引用，不会被 GC。
    _menu = win.top_menu_named        # 同 test_diagnostics：不要用 QAction.menu()

    # ---- 2026-12-06：报告类不再由本程序生成报告 ----
    # 齿轮里不再有「报告模板…」/「全部实验（按手册）…」/「查看实验清单…」。
    gear_acts = [a for a in win.top_menu().actions() if not a.isSeparator()]
    gear_txt = [a.text() for a in gear_acts]
    check("齿轮不再含报告模板", not any("报告模板" in x for x in gear_txt), gear_txt)
    check("齿轮不再含实验清单/全部实验",
          not any(("实验清单" in x or "全部实验" in x or "本机实验" in x
                   or "服务器实验" in x) for x in gear_txt), gear_txt)

    # 从右键菜单里取子菜单（见 submenu_of 的 docstring：不能用 QAction.menu()）
    from ui.main_window import submenu_of as _sub

    _probe = Task(task_id="T8", title="第三次实践报告", course_name="课", stage="")
    _probe.extra = {}
    _root_menu, _handlers = win.build_task_context_menu(_probe)

    def _texts(menu, name):
        sub = _sub(menu, name)
        return [x.text() for x in sub.actions() if not x.isSeparator()] if sub else []

    def _root_texts(menu):
        return [x.text() for x in menu.actions() if not x.isSeparator()]

    # 报告型只剩四个核心动作 + 类型
    _r_txt = _root_texts(_root_menu)
    check("报告型：作业详情存在", any("作业详情" in x for x in _r_txt), _r_txt)
    check("报告型：下载资料存在", any("下载资料" in x for x in _r_txt), _r_txt)
    check("报告型：浏览器中打开存在", any("浏览器中打开" in x for x in _r_txt), _r_txt)
    check("报告型：上传报告存在", any("上传报告" in x for x in _r_txt), _r_txt)
    check("报告型不再有一键完成/手动步骤/更多/材料/生成报告",
          not any(k in x for x in _r_txt for k in
                  ("一键完成", "手动步骤", "更多", "材料", "生成报告",
                   "做实验", "上传文档")), _r_txt)

    # 答题型：关联材料那一步不该冒出来（那是报告型的第 ① 步）
    _c0 = Task(task_id="T7", title="选择题作业", course_name="课", stage="")
    _c0.extra = {}
    _m_c, _h_c = win.build_task_context_menu(_c0)
    _c_items = _texts(_m_c, "手动步骤")
    check("答题型手动步骤仍是四步（没有关联材料/做实验）",
          len(_c_items) == 4 and not any("关联材料" in x or "做实验" in x
                                        for x in _c_items), _c_items)
    check("答题型「材料 ▸」里保留「关联本地材料…」",
          any("关联本地材料" in x for x in _texts(_m_c, "材料")),
          _texts(_m_c, "材料"))

    # 右键菜单是**绑定到某条作业**的（右键必然先选中一行），所以这里没有
    # "未选中任务"这种状态；要验的是**就地启用判定**（按这条作业的进展给灰/不给灰）。
    _steps3 = _sub(_m_c, "手动步骤")
    check("右键有「手动步骤」子菜单", _steps3 is not None)
    _items = [x for x in _steps3.actions() if not x.isSeparator()] if _steps3 else []
    solve = [x for x in _items if "自动作答" in x.text()][0]
    fill = [x for x in _items if "回填网页" in x.text()][0]
    check("未作答：『自动作答』可用", solve.isEnabled())
    check("未作答：『回填网页』置灰（先得有答案）", not fill.isEnabled(), fill.text())
    check("置灰附带原因 tooltip", bool(fill.toolTip()), fill.toolTip())

    # 选中一个任务后应可用
    win._tasks = [Task(task_id="T9", title="实验报告", course_name="课", stage="")]
    win._reload_table()
    win.table.setCurrentCell(0, 0)
    win._on_select()
    app.processEvents()
    _root_menu2, _handlers2 = win.build_task_context_menu(_probe)

    # 报告型四个核心动作各自绑到正确方法，且作用在**右键那一行**的 task_id
    _picked = []
    win._open_report_task_dialog = lambda t=None: _picked.append(
        ("detail", getattr(t, "task_id", None)))
    win._download_report_materials = lambda t=None: _picked.append(
        ("download", getattr(t, "task_id", None)))
    win._open_report_task_in_browser = lambda t=None: _picked.append(
        ("browser", getattr(t, "task_id", None)))
    win._open_report_upload_dialog = lambda t=None: _picked.append(
        ("upload", getattr(t, "task_id", None)))

    def _root_by(text):
        for _a in _root_menu2.actions():
            if not _a.isSeparator() and text in _a.text():
                return _a
        return None
    for _label in ("作业详情", "下载资料", "浏览器中打开", "上传报告"):
        _root_menu2, _handlers2 = win.build_task_context_menu(_probe)
        _act = _root_by(_label)
        _handlers2[_act]()
    check("报告型四个动作各自触发对应方法",
          [x[0] for x in _picked] == ["detail", "download", "browser", "upload"], _picked)
    check("四个动作都作用在**右键那一行**的 task_id（不是 _current_task）",
          all(x[1] == "T8" for x in _picked), _picked)

    # 「修改类型」现在只在右键菜单的「类型 ▸」里（齿轮不再重复放一份）
    _m_type = _sub(_root_menu2, "类型")
    _t_acts = [x for x in _m_type.actions() if not x.isSeparator()] if _m_type else []
    _handlers2[_t_acts[0]]()          # 「自动重新识别这条…」-> _on_inspect_type
    check("点击右键『类型』第一项有响应", "inspect" in calls or "type" in calls, calls)

    print("== A2. 菜单结构（已扁平：尽量不套子菜单）==")
    tops = [a.text() for a in win.top_menu().actions()]
    for want in ("扫描作业", "刷新列表", "存储管理", "使用流程"):
        check("顶层含 %s" % want, any(want in t for t in tops), tops)
    check("不再有分组子菜单（解题/报告/作业/工具…）",
          not any(t in ("作业", "解题", "报告", "实验", "材料", "工具", "帮助",
                        "当前任务", "资源", "材料与模板") for t in tops), tops)
    check("子菜单不超过 2 个",
          sum(1 for a in win.top_menu().actions() if a.menu() is not None) <= 2,
          [a.text() for a in win.top_menu().actions() if a.menu() is not None])
    check("不再有重复的『文件』菜单（已并入作业）", "文件" not in tops, tops)
    # 关键动作都在菜单里有唯一入口
    # 扁平化后不少动作直接挂在根菜单上、也有只在动作表里的（散装动作），
    # 三处都要算，否则"动作还在不在"的断言会漏判。
    all_items = [x.text() for x in win.top_menu().actions() if not x.isSeparator()]
    for m in getattr(win, "_menu_refs", []):
        try:
            all_items += [x.text() for x in m.actions() if not x.isSeparator()]
            for x in m.actions():
                _sub_m = x.menu()
                if _sub_m is not None:
                    all_items += [y.text() for y in _sub_m.actions() if not y.isSeparator()]
        except RuntimeError:
            pass
    all_items += [a.text() for a in win._menu_actions.values()]
    for want in ("扫描作业", "重新识别全部作业形式…", "登录超星（手动）"):
        check("菜单含『%s』" % want, any(want in t for t in all_items),
              [t for t in all_items if "扫描" in t or "登录" in t])
    # 分步动作不再进全局菜单（按作业形式给，在右键菜单里），但动作必须在
    for key in ("_on_solve", "_on_check", "_on_fill", "_on_go", "_on_report", "_on_submit"):
        a = win.action(key)
        check("分步动作 %s 仍在且带快捷键" % key,
              a is not None and not a.shortcut().isEmpty(), key)

    print("== B. 勾选 = 选中 ==")
    t1 = Task(task_id="T1", title="第一次实验报告", course_name="课")
    t2 = Task(task_id="T2", title="第二次作业", course_name="课")
    win._by_id = {"T1": t1, "T2": t2}
    win.table.setRowCount(2)
    for i, tid in enumerate(("T1", "T2")):
        it = QTableWidgetItem("x")
        it.setData(Qt.UserRole, tid)
        win.table.setItem(i, 0, it)
    win.table.setCurrentCell(-1, -1)
    check("无勾选无高亮→无选中", win._current_task() is None)
    win.table.item(1, 0).setCheckState(Qt.Checked)
    check("勾选=选中（取勾选行）", win._current_task() is t2, win._current_task())
    win.table.item(1, 0).setCheckState(Qt.Unchecked)
    win.table.setCurrentCell(0, 0)
    check("无勾选时取高亮行", win._current_task() is t1, win._current_task())
    win.table.item(1, 0).setCheckState(Qt.Checked)
    check("勾选优先于高亮", win._current_task() is t2, win._current_task())

    print("== C. 右键菜单作用于**鼠标底下那一行**，不是勾选行 ==")
    # 真实事故：用户勾选了 A（准备一键完成），又右键 B 改作业形式 →
    # 类型被悄悄写到 A 上，B 的「形式」列毫无变化，看起来像"改了没生效/不刷新"。
    win.table.item(1, 0).setCheckState(Qt.Checked)     # 勾选 T2
    win.table.setCurrentCell(0, 0)                     # 高亮 T1
    check("勾选行仍优先给 _current_task（批量操作要用它）",
          win._current_task() is t2, win._current_task())
    check("_task_at_row 按行取，不受勾选影响：行0 → T1",
          win._task_at_row(0) is t1, win._task_at_row(0))
    check("_task_at_row 行1 → T2", win._task_at_row(1) is t2, win._task_at_row(1))
    check("_task_at_row 越界/负数 → None",
          win._task_at_row(-1) is None and win._task_at_row(99) is None)
    win.table.item(1, 0).setCheckState(Qt.Unchecked)

    print("== D. 端到端：右键行≠勾选行时，菜单绑到的是右键行 ==")
    # 把 QMenu 打桩成假的，否则离屏下真菜单 exec() 永不返回 → 挂死。
    seen = {}

    class _FakeMenu:
        def __init__(self, *a, **k):
            seen["menu"] = self
            self.items = []
            seen["held"] = getattr(_FakeMenu, "_held", None)

        def addAction(self, text):
            a = SimpleNamespace(text=lambda t=text: t)
            self.items.append(a)
            return a

        def addMenu(self, text):
            sub = _FakeMenu()
            self.items.append(SimpleNamespace(text=lambda t=text: t, menu_obj=sub))
            return sub

        def addSeparator(self):
            self.items.append(SimpleNamespace(text=lambda: ""))

        def setToolTip(self, *a, **k):
            return None

        def exec(self, *a, **k):
            return None

        def actions(self):
            return list(self.items)

    import ui.main_window as _MW
    import ui.menu_spec as _MS
    old_mw, old_ms = _MW.QMenu, _MS.QMenu
    got = {}
    _orig_build = win.build_task_context_menu
    win.build_task_context_menu = lambda t: (got.setdefault("t", t), _orig_build(t))[1]
    win.table.item(1, 0).setCheckState(Qt.Checked)      # 勾选 T2
    _MW.QMenu = _FakeMenu
    _MS.QMenu = _FakeMenu
    try:
        rect = win.table.visualItemRect(win.table.item(0, 0))
        win._table_menu(rect.center())                  # 右键 T1 那一行
    finally:
        _MW.QMenu, _MS.QMenu = old_mw, old_ms
        win.build_task_context_menu = _orig_build
        win.table.item(1, 0).setCheckState(Qt.Unchecked)
    check("右键第 0 行 → 菜单绑到 T1（不是勾选的 T2）",
          got.get("t") is t1, got.get("t"))

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
