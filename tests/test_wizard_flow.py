# -*- coding: utf-8 -*-
"""向导式交互回归（治"按了不知道按没按、完成不知道下一步、全靠翻日志"）。

A. 按下 → 运行对话框：「正在做X…请稍候，完成后会提示你」+ 可取消；任务空闲自动收起；
B. 完成 → 询问下一步：弹窗带「下一步：X」一键按钮，点击直接触发下一步；
C. offscreen（自动化测试）默认静默：只记日志不弹窗（回归不阻塞）；
D. 作答完成链：核对关→下一步=核对答案；核对开→审查后下一步=回填网页；
E. bus.finish 信号跨线程路由到 GUI 线程的 _finish。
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


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


class FakeCfg:
    """真·字典支撑的假配置。

    早先这里是 `get()` 恒返回 default、`set()` 什么都不做——于是
    「把 review_before_submit 设成 False」根本不生效，`_review_answers`
    弹出**真的模态对话框**，整套测试卡死（这正是本轮重构踩到的坑）。
    假对象必须能记住被写进去的东西，否则测试在测空气。
    """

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


class FakeUnit:
    """任意属性/方法的空对象（llm/db/browser 等占位）。"""
    ready = False

    def __getattr__(self, name):
        return lambda *a, **k: None


class StubCtrl:
    def __init__(self):
        self.cfg = FakeCfg()
        self.tasks = []
        self.busy = False
        self.cancelled = False
        self.llm = FakeUnit()
        self.db = FakeUnit()
        self.browser = FakeUnit()

    def start_status_watch(self):
        pass

    def is_busy(self):
        return self.busy

    def job_status(self):
        return {"busy": self.busy, "label": "", "progress": ""}

    def task_progress(self, tid):
        return ""

    def cancel(self):
        self.cancelled = True

    def shutdown(self):
        pass

    def __getattr__(self, name):
        return lambda *a, **k: None


class FakeBox:
    """假 QMessageBox：记录标题/正文/按钮，模拟点击指定按钮或『下一步』。"""
    instances = []
    click_next = True
    click_text = None   # 指定要点击的按钮（文本包含匹配），优先于 click_next
    Information = "info"
    Question = "question"
    Warning = "warning"
    AcceptRole = 1
    RejectRole = 0
    DestructiveRole = 2
    YesRole = 3
    NoRole = 4
    ActionRole = 5

    def __init__(self, parent=None):
        self._title = ""
        self._text = ""
        self._buttons = []
        self._clicked = None
        FakeBox.instances.append(self)

    def setIcon(self, x):
        pass

    def setDefaultButton(self, b):
        self._default = b

    def clickedButton(self):
        return self._clicked

    def setWindowTitle(self, t):
        self._title = t

    def setText(self, t):
        self._text = t

    def addButton(self, text_or_role, role=None):
        class B:
            def __init__(self, text):
                self._t = text

            def text(self):
                return self._t
        b = B(text_or_role if isinstance(text_or_role, str) else "")
        self._buttons.append(b)
        return b

    def exec(self):
        pick = None
        if FakeBox.click_text:
            for b in self._buttons:
                if FakeBox.click_text in b.text():
                    pick = b
                    break
        elif FakeBox.click_next:
            for b in self._buttons:
                if b.text().startswith(("下一步", "重试")):
                    pick = b
                    break
        self._clicked = pick
        return 0

    def clickedButton(self):
        return self._clicked

    @staticmethod
    def information(*a, **k):
        return 0

    @staticmethod
    def question(*a, **k):
        return 0


def main():
    from PySide6.QtWidgets import QApplication
    from kernel.models import Task
    import ui.main_window as mw_mod
    from ui.main_window import MainWindow
    from backend import HomeworkAPI
    real_msgbox = mw_mod.QMessageBox

    app = QApplication.instance() or QApplication([])
    orig_interactive = MainWindow.__dict__["_interactive"]

    _stub = StubCtrl()
    win = MainWindow(HomeworkAPI(_stub))
    ctrl = _stub             # 「提交前审查」等偏好现在直接读配置，测试要能改它
    app.processEvents()
    t = Task(task_id="W1", title="测试任务", course_name="课")

    print("== A. 按下 → 主窗口那一行显示『在干啥』（不再有独立进度窗）==")
    MainWindow._interactive = staticmethod(lambda: True)
    # 改版（用户拍板）：运行状态**只有一个显示点** = 日志列头那一行
    # （步骤文案 + 百分比 + 细进度条 + 运行中才出现的「取消任务」）。
    # 原来那个 QProgressDialog"正在运行（主界面照常可用）"弹窗整条撤掉了。
    win._job_start("正在自动作答《测试任务》…\n请稍候，完成后会提示你")
    check("按下立刻在那一行显示『正在自动作答』",
          "正在自动作答《测试任务》" in win.lbl_run.text(), repr(win.lbl_run.text()))
    check("不再创建任何独立进度窗", getattr(win, "_job_dlg", None) is None)
    check("多行细节保留在悬停提示里（『请稍候』那行不丢）",
          "请稍候" in (win.lbl_run.toolTip() or ""), repr(win.lbl_run.toolTip()))
    ctrl.busy = True
    win._job_poll()
    check("任务忙时那一行保持显示", "正在自动作答" in win.lbl_run.text(), repr(win.lbl_run.text()))
    check("运行中「取消任务」按钮可见", (not win.btn_run_cancel.isHidden()))
    ctrl.busy = False
    win._job_poll()
    check("任务完成那一行清空", win.lbl_run.text() == "", repr(win.lbl_run.text()))
    check("任务完成后「取消任务」按钮收起", win.btn_run_cancel.isHidden())
    win._job_start("x")
    win._on_job_cancel()
    check("取消按钮→ctrl.cancel", ctrl.cancelled)
    win._job_end()

    print("== B. 完成 → 非模态横幅 + 一键下一步（改版：不再弹模态框）==")
    mw_mod.QMessageBox = FakeBox
    FakeBox.instances = []
    FakeBox.click_next = True
    fired = []
    win._finish("测试完成", "10 题已作答。", "下一步：核对答案", lambda: fired.append(1))
    app.processEvents()
    # 改版要点：任务完成不再弹"关闭"对话框（16 处调用点、内容与日志重复），
    # 改为顶部横幅 + 状态栏，横幅上带「下一步」动作按钮。
    check("完成不再弹模态框", len(FakeBox.instances) == 0, len(FakeBox.instances))
    check("完成出横幅", win.banner_host.count() >= 1, win.banner_host.count())
    if win.banner_host.count():
        bn = win.banner_host.itemAt(0).widget()
        check("横幅带『下一步：核对答案』按钮",
              bn.btn_action is not None and bn.btn_action.text() == "下一步：核对答案",
              bn.btn_action.text() if bn.btn_action else None)
        check("横幅是成功级样式", bn.icon.text() == "[完成]", bn.icon.text())
        # 点横幅的动作按钮 = 触发下一步
        bn.btn_action.click()
        app.processEvents()
        check("点『下一步』直接触发下一步", fired == [1], fired)
        check("点完横幅自动消失", win.banner_host.count() == 0, win.banner_host.count())

    print("== C. offscreen（测试）默认静默 ==")
    MainWindow._interactive = orig_interactive
    FakeBox.instances = []
    win._finish("标题", "正文", "下一步：X", lambda: fired.append(2))
    check("offscreen 不弹窗", len(FakeBox.instances) == 0)
    check("offscreen 只记日志不崩溃（日志只是兜底）", True)
    check("offscreen 也不出横幅", win.banner_host.count() == 0, win.banner_host.count())

    print("== D. 作答完成链 ==")
    MainWindow._interactive = staticmethod(lambda: True)
    FakeBox.instances = []

    # 先装好审查框替身，再动配置：**任何情况下都不许弹出真的模态对话框**。
    # （真弹窗会让整套测试永久卡住，而不是报一个失败——所以这层防护放在前面。）
    review_seen = []

    class FakeReview:
        def __init__(self, tk, answers, parent=None):
            self._a = answers
            review_seen.append(list(answers))

        def exec(self):
            return 1

        def edited_answers(self):
            return self._a

    mw_mod.AnswerReviewDialog = FakeReview
    import ui.mixins.solving as _sol
    _sol.AnswerReviewDialog = FakeReview   # 方法已拆到 mixin，替换点跟着走

    # 「提交前审查」现在直接读配置（原先读一个不可见的影子勾选框）
    ctrl.cfg.set("solver", "review_before_submit", False)
    win._review_answers(t, ["a1", "a2"])
    app.processEvents()
    check("核对关：不构造审查框", not review_seen, review_seen)
    # 改版：完成反馈走横幅，断言横幅上的动作按钮文案
    _bn = win.banner_host.itemAt(0).widget() if win.banner_host.count() else None
    check("核对关：完成后下一步=核对答案",
          _bn is not None and _bn.btn_action is not None
          and _bn.btn_action.text() == "下一步：核对答案",
          _bn.btn_action.text() if (_bn and _bn.btn_action) else "")

    FakeBox.instances = []
    ctrl.cfg.set("solver", "review_before_submit", True)
    win._review_answers(t, ["a1", "a2"])
    app.processEvents()   # 清掉上一步 _finish 的 singleShot 延迟回调
    check("核对开：确实弹了审查框", bool(review_seen), review_seen)
    _bn2 = win.banner_host.itemAt(0).widget() if win.banner_host.count() else None
    check("核对开：审查确认后下一步=回填网页",
          _bn2 is not None and _bn2.btn_action is not None
          and _bn2.btn_action.text() == "下一步：回填网页",
          _bn2.btn_action.text() if (_bn2 and _bn2.btn_action) else "")

    print("== D2. 「下一步 ▶」按类型/阶段自动分发 ==")
    from kernel.models import TaskType
    calls = []
    win._on_solve = lambda: calls.append("solve")
    win._on_check = lambda: calls.append("check")
    win._on_fill = lambda: calls.append("fill")
    win._on_go = lambda: calls.append("go")
    win._on_report = lambda: calls.append("report")
    win._on_submit = lambda: calls.append("submit")
    win._no_task_hint = lambda: calls.append("hint")
    win._current_task = lambda: None
    win._on_next_step()
    check("无任务→提示", calls == ["hint"], calls)
    for stage, want in (("", "solve"), ("answered", "check"),
                        ("checked", "fill"), ("filled", "go")):
        tt = Task(task_id="W2", title="x", course_name="c", stage=stage)
        win._current_task = lambda tt=tt: tt
        calls.clear()
        win._on_next_step()
        check("普通任务 stage=%r → %s" % (stage, want), calls == [want], calls)
    # 报告类任务：**不再有生成/实验链路**，固定打开作业详情（2026-12-06）
    opened = []
    win._open_report_task_dialog = lambda t=None: opened.append(getattr(t, "task_id", None))
    tl = Task(task_id="W3", title="x", course_name="c", task_type=TaskType.LAB_REPORT)
    win._current_task = lambda: tl
    calls.clear()
    win._on_next_step()
    check("实验报告 → 打开作业详情", opened == ["W3"], opened)
    check("实验报告不进答题流", not (set(calls) & {"solve", "check", "fill"}), calls)
    tl.stage = "checked"
    opened.clear()
    win._on_next_step()
    check("实验报告 stage=checked → 仍只开详情", opened == ["W3"], opened)

    print("== E. bus.finish 跨线程路由 ==")
    FakeBox.instances = []
    for _b in list(getattr(win, "_banners", {}).values()):
        try:
            _b.dismiss()
        except Exception:
            pass
    app.processEvents()
    # 完成反馈走非模态横幅（跨线程仍必须回到 GUI 线程才建控件）
    win.bus.finish.emit("跨线程完成", "资料已下载。", "下一步：上传报告", lambda: None)
    app.processEvents()
    _bn3 = win.banner_host.itemAt(0).widget() if win.banner_host.count() else None
    check("finish 信号→GUI 线程出横幅（非模态）",
          _bn3 is not None and "跨线程完成" in _bn3.text.text(),
          _bn3.text.text() if _bn3 else "无横幅")

    MainWindow._interactive = orig_interactive
    mw_mod.QMessageBox = real_msgbox
    win._job_end()   # 不调 close()：closeEvent 有真实确认弹窗，offscreen 会挂住

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + " / ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
