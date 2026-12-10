# -*- coding: utf-8 -*-
"""全自动化流程回归：登录 / 扫描 / 识别作业形式 都自动做，失败给可点重试。

用户要求："登录扫描这些就完全自动化吧，如果失败了就弹个弹窗我点击就重新登录或者扫描"。

本测试锁定：
A. 启动即自动跑（不需要用户点任何按钮）；
B. 扫描成功后**自动接着识别作业形式**（用户不用单独点"识别类型"）；
C. 扫描失败 → 有可点的重试入口（横幅带动作）+ 弹窗；
D. 登录失败 → 有可点的"重新登录并扫描"；
E. 界面精简：扫描/识别类型按钮不再显示；登录/大模型状态正常时不显示；
F. 状态文本仍然**如实**（隐藏 ≠ 撒谎）。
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
          + (("  -- " + str(detail)[:200]) if detail and not cond else ""))


def main():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from plugins.controller.service import Controller

    ctrl = Controller()
    try:
        from ui.main_window import MainWindow
        from backend import HomeworkAPI
        win = MainWindow(HomeworkAPI(ctrl))
        win.show()
        for _ in range(6):
            app.processEvents()

        print("== A. 启动即自动跑（无需点按钮）==")
        # 显式打开启动自动扫描（用户配置里可能被关过）
        try:
            ctrl.cfg.set("startup", "auto_scan", True)
        except Exception:
            pass
        calls = []
        ctrl.scan = lambda status_cb=None, on_done=None, log=None: (
            calls.append("scan"), on_done and on_done(True, []))[1]
        win._auto_start()
        for _ in range(4):
            app.processEvents()
        check("_auto_start 触发了扫描", "scan" in calls, calls)

        print("== B. 扫描成功后自动识别作业形式 ==")
        from kernel.models import Task, TaskType, TaskStatus
        t1 = Task(task_id="A1", title="实验报告", course_name="网络",
                  task_type=TaskType.UNKNOWN, status=TaskStatus.NOT_STARTED)
        t1.extra = {}
        t2 = Task(task_id="A2", title="已识别过的", course_name="网络",
                  task_type=TaskType.UNKNOWN, status=TaskStatus.NOT_STARTED)
        t2.extra = {"auto_type": "choice"}          # 已识别 → 不该重复处理
        t3 = Task(task_id="A3", title="手动改过的", course_name="网络",
                  task_type=TaskType.LAB_REPORT, status=TaskStatus.NOT_STARTED)
        t3.extra = {"manual_type": "upload"}        # 手动 → 绝不覆盖
        win._tasks = [t1, t2, t3]
        classified = {}

        def fake_classify(task_ids=None, only_unknown=True, with_content=False,
                          on_done=None, log=None):
            classified["ids"] = list(task_ids or [])
            classified["only_unknown"] = only_unknown
            classified["with_content"] = with_content
            if on_done:
                on_done(True, {"ok": True, "checked": len(task_ids or []),
                               "changed": 1, "failed": 0})
        ctrl.auto_classify_tasks = fake_classify
        # 测试绝不许写用户真实的 data/logs/app.log（`_diag` 是直接落盘的）：
        # 之前这里跑一次测试就往用户日志里塞一行"扫描后补齐：task=3 …"。
        old_diag = win._diag
        win._diag = lambda msg: None
        try:
            win._scan_done(True, [t1, t2, t3])
            for _ in range(4):
                app.processEvents()
        finally:
            win._diag = old_diag
        check("扫描后自动触发识别", "ids" in classified, classified)
        # 现在**全部**任务都交给后端：内容补齐要覆盖"识别过类型、但从没抓过内容"的
        # 老数据，只按 auto_type 过滤会把它们永久漏掉。真正的跳过在 controller 里
        # （见 tests/test_scan_backfill.py：已有题目 / 报告类连页面都不开）。
        check("把全部任务交给后端", classified.get("ids") == ["A1", "A2", "A3"],
              classified.get("ids"))
        check("识别时要求 only_unknown", classified.get("only_unknown") is True,
              classified.get("only_unknown"))
        check("要求顺手抓作业内容", classified.get("with_content") is True,
              classified.get("with_content"))

        print("== C. 扫描失败 → 可点重试 + 弹窗 ==")
        banners = []
        win.show_banner = lambda text, **kw: banners.append((text, kw))
        boxes = []

        class FakeBox:
            # 代码里会写 QMessageBox.AcceptRole / RejectRole，替身必须带上
            AcceptRole = 1
            RejectRole = 0
            Yes = 1
            No = 0
            def __init__(self, *a, **k):
                pass
            def setWindowTitle(self, *a):
                pass
            def setText(self, s):
                boxes.append(s)
            def addButton(self, *a, **k):
                return "R"
            def exec(self):
                return 0
            def clickedButton(self):
                return None
        import ui.main_window as MW
        old_mb = MW.QMessageBox
        old_interactive = win._interactive
        MW.QMessageBox = FakeBox
        win._interactive = lambda: True
        try:
            win._scan_retry_shown = False
            win._scan_done(False, "网络超时")
        finally:
            MW.QMessageBox = old_mb
            # 必须还原：否则后面的 set_login_state(False) 会弹真模态框，
            # 在无头测试里直接挂死（踩过）。
            win._interactive = old_interactive
        check("失败时有横幅提示", bool(banners), banners)
        if banners:
            txt, kw = banners[0]
            check("横幅说明失败原因", "网络超时" in txt, txt)
            check("横幅带可点动作", bool(kw.get("action_label")), kw)
            check("动作是重试扫描", "重试" in str(kw.get("action_label")), kw)
            check("横幅不会自动消失（autohide=0）", kw.get("autohide_ms") == 0, kw)
            check("动作回调存在且可调用", callable(kw.get("action_cb")), kw)
        check("失败时也弹了窗", bool(boxes), boxes)

        print("== D. 登录失败 → 可点的重新登录 ==")
        banners.clear()
        win._login_retry_shown = False
        win.show_banner = lambda text, **kw: banners.append((text, kw))
        # 这一段也把模态框替掉，保证无头下不阻塞
        MW.QMessageBox = FakeBox
        try:
            win.set_login_state(False)
        finally:
            MW.QMessageBox = old_mb
        check("登录失败有横幅", bool(banners), banners)
        if banners:
            txt, kw = banners[0]
            check("横幅说明没登录成功", "登录" in txt, txt)
            check("动作是重新登录", "登录" in str(kw.get("action_label")), kw)
            check("autohide=0（不会自己消失）", kw.get("autohide_ms") == 0, kw)

        print("== E. 界面精简（不该常驻的都藏了 / 影子控件已删除）==")
        # 原先这里断言两个"隐藏按钮"存在——它们是造出来给测试看的空壳。
        # 重构第 1 步已整体删除：现在断言"确实不存在"，比"藏着"更硬。
        check("扫描按钮不再有影子控件", not hasattr(win, "btn_refresh"))
        check("识别类型按钮不再有影子控件", not hasattr(win, "btn_page_action"))
        check("但扫描动作仍在动作表里（功能没丢）", win.action("_on_scan") is not None)
        win.set_login_state(True)
        for _ in range(3):
            app.processEvents()
        check("已登录时登录标签隐藏", win.lbl_login.isHidden())
        try:
            ctrl.llm = type("L", (), {"ready": True})()
        except Exception:
            pass
        win._refresh_conn_label()
        for _ in range(3):
            app.processEvents()
        check("大模型已配置时该标签隐藏", win.lbl_conn.isHidden())
        # v5.2：菜单栏撤了，齿轮**只在右下角**（"最拐角设置按钮"），
        # 且它是全部功能的唯一入口（带完整下拉）。
        check("设置齿轮常驻（右下角最拐角）", not win.btn_sb_settings.isHidden())
        _gm = win.btn_sb_settings.menu()
        check("齿轮带完整功能菜单", _gm is not None and len(_gm.actions()) > 5,
              _gm is not None and len(_gm.actions()))
        check("齿轮菜单第一项是设置",
              _gm is not None and "设置" in _gm.actions()[0].text(),
              [a.text() for a in (_gm.actions() if _gm else [])][:3])
        check("没有可见菜单栏", not win.menuBar().isVisible()
              or not win.top_menu())
        check("日志默认展开（用户要求）", not win.log.isHidden())

        print("== F. 状态文本仍然如实（隐藏 ≠ 撒谎）==")
        win.set_login_state(None)
        check("未检测 → 文本如实", win.lbl_login.text() == "登录: 未检测",
              win.lbl_login.text())
        check("未检测 → 显示出来（有问题才占位）", not win.lbl_login.isHidden())
        win.set_login_state(True)
        check("已登录 → 文本如实", win.lbl_login.text() == "登录: 已登录",
              win.lbl_login.text())
        win.set_login_state(False)
        check("未登录 → 文本如实", win.lbl_login.text() == "登录: 未登录",
              win.lbl_login.text())
        # 大模型未配置时必须显示出来
        try:
            ctrl.llm = type("L", (), {"ready": False})()
        except Exception:
            pass
        win._refresh_conn_label()
        check("大模型未配置 → 文本如实", win.lbl_conn.text() == "LLM: 未配置",
              win.lbl_conn.text())
        check("大模型未配置 → 显示出来", not win.lbl_conn.isHidden())

        print("== G. 通知角标：带在齿轮菜单项上（状态栏不再常驻按钮）==")
        # 改版（用户："没必要占位置"）：入口在齿轮菜单 + 托盘菜单，
        # 未读数作为角标带在菜单项文字上（不占常驻版面，也没有两处重复入口）。
        _na = win.action("cmd:_show_notifications")
        win._unread = 0
        win._refresh_notify_badge()
        check("无未读 → 菜单项文字不带数字", "(" not in _na.text(), _na.text())
        win._notify("标题", "内容", "")
        check("有未读 → 菜单项带数字角标", "(1)" in _na.text(), _na.text())
        check("状态栏不再有常显通知按钮", not hasattr(win, "btn_notify_center"))

        print("== H. 启动扫描返回 0 条：保留缓存 + 自动重试 ==")
        win._tasks = [t1]
        win._scan_auto = True
        win._scan_retry_count = 0
        win._scan_done(True, [])
        check("不让空结果覆盖本地任务", win._tasks == [t1], win._tasks)
        check("已安排自动重试", win._scan_retry_count == 1
              and getattr(win, "_scan_retry_timer", None) is not None,
              (win._scan_retry_count, getattr(win, "_scan_retry_timer", None)))
        win._cancel_scan_retry()

    finally:
        try:
            ctrl.shutdown()
        except Exception:
            pass

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
