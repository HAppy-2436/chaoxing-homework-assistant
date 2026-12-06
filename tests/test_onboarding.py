# -*- coding: utf-8 -*-
"""首启体验与空状态（offscreen）。

## 改版说明（前端重构：主界面简化）

原先是"三步引导条"（登录/大模型/提醒 三个勾选框常驻窗口）。用户要求
「核心只展示列表和日志、状态」「尽量简化美化」，引导条已整条删除——
它说的三件事，**状态栏本来就会在出问题时自己冒出来**（未登录 / 大模型未配置），
正常时反而一直占着 46px。

所以本测试的契约从"引导勾选"改成**真正对用户可见的三件事**：

A. 空列表时给出"怎么开始"的文案（按 F5 扫描 / 右键 / 双击 / 手动改类型）；
B. 状态栏只在**出问题时**才显示未登录 / 大模型未配置，正常时隐藏；
C. 有任务后空状态隐藏；无任务时显示；
D. 未配置账号且未登录 → 不具备"启动后自动扫描"的条件（C10）；
E. 帮助入口与设置入口可达（不再有引导按钮，但入口没少）。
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

from types import SimpleNamespace

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


class FakeCfg:
    def __init__(self):
        self.d = {"reminder": {"enable": False}, "startup": {"auto_scan": True}}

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


class StubCtrl:
    def __init__(self):
        self.cfg = FakeCfg()
        self.llm = SimpleNamespace(ready=False)
        self.reminder = SimpleNamespace(test_notify=lambda: True)

    def start_status_watch(self):
        pass

    def is_busy(self):
        return False

    def job_status(self):
        return {"busy": False, "label": "", "progress": "", "queued": 0}

    def task_progress(self, task_id):
        return (0, 0)


def main():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from ui.main_window import MainWindow
    from backend import HomeworkAPI

    app = QApplication.instance() or QApplication([])
    ctrl = StubCtrl()
    win = MainWindow(HomeworkAPI(ctrl))
    app.processEvents()

    print("== A. 空列表：给出怎么开始 ==")
    ph = win.empty_hint.text()
    check("空状态显示", not win.empty_hint.isHidden())
    check("文案告诉怎么拉取（F5 / 扫描）", "F5" in ph and "扫描" in ph, ph[:60])
    check("文案告诉双击看内容", "双击" in ph, ph[:80])
    check("文案告诉右键看动作", "右键" in ph, ph[:80])
    check("文案告诉类型可手动改", "类型" in ph, ph[:120])
    check("引导条已删除（不再常驻占版面）",
          not any(hasattr(win, n) for n in ("guide", "step_login", "step_llm", "step_remind")))

    print("== B. 状态栏：只在出问题时才提示 ==")
    win._refresh_conn_label()
    app.processEvents()
    check("大模型未配置 → 状态栏提示可见", not win.lbl_conn.isHidden(),
          win.lbl_conn.text())
    check("提示文案如实", "未配置" in win.lbl_conn.text(), win.lbl_conn.text())
    ctrl.llm.ready = True
    win._refresh_conn_label()
    app.processEvents()
    check("配置好后自动隐藏（不常驻骚扰）", win.lbl_conn.isHidden(), win.lbl_conn.text())

    win.set_login_state(True)
    app.processEvents()
    check("已登录 → 登录标签隐藏", win.lbl_login.isHidden())
    win.set_login_state(False)
    app.processEvents()
    check("未登录 → 登录标签出现", not win.lbl_login.isHidden(), win.lbl_login.text())
    win.set_login_state(None)
    app.processEvents()
    check("检测不到 → 如实说『未检测』", win.lbl_login.text() == "登录: 未检测",
          win.lbl_login.text())

    print("== C. 有任务后空状态隐藏 ==")
    from kernel.models import Task
    win._tasks = [Task(task_id="T1", title="作业", course_name="课")]
    win._reload_table()
    app.processEvents()
    check("有任务 → 空状态隐藏", win.empty_hint.isHidden())
    check("状态栏统计如实", "共 1 条" in win.lbl_stat.text(), win.lbl_stat.text())
    win._tasks = []
    win._reload_table()
    app.processEvents()
    check("没任务 → 空状态回来", not win.empty_hint.isHidden())
    check("没任务 → 状态栏不谎报条数", "尚未扫描" in win.lbl_stat.text(), win.lbl_stat.text())

    print("== D. C10：未配置不自动扫描 ==")
    win2 = MainWindow(HomeworkAPI(StubCtrl()))
    app.processEvents()
    check("未配置账号/未登录 → 不具备自动扫描条件", not win2._can_auto_start())
    win2.set_login_state(True)
    app.processEvents()
    check("登录后具备自动扫描条件", win2._can_auto_start())

    print("== E. 入口没少（引导删了，功能不能跟着没） ==")
    acts = [a.text() for a in win2.top_menu().actions()]
    # 扁平化后帮助项直接平铺（不再有「帮助」子菜单）
    check("帮助项已平铺（使用流程/打开日志目录/关于）",
          all(any(x in t for t in acts) for x in ("使用流程", "打开日志目录", "关于")),
          repr(acts))
    check("设置入口在（状态栏齿轮）", hasattr(win2, "btn_sb_settings")
          and win2.btn_sb_settings.menu() is not None)
    gear = [a.text() for a in win2.btn_sb_settings.menu().actions()]
    check("齿轮菜单含设置", any("设置" in g for g in gear), gear[:4])

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
