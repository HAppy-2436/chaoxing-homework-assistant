# -*- coding: utf-8 -*-
"""报告类「资料进出」改版测试（2026-12-06）。

覆盖：
A. kernel.submit_files 的纯校验；
B. controller 上传页解析与三态（假 page/frame，不联网）；
B2. 一键完成的截止时间护栏；
C. GUI：报告类菜单只有详情/下载资料/浏览器/上传报告；
   双击打开详情；详情四个按钮；上传面板支持拖入；主界面不再接受拖放。
"""
from __future__ import annotations
import os
import pathlib
import sys
import tempfile
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name +
          (("  -- " + str(detail)) if detail and not cond else ""))


class FakeCfg:
    def __init__(self, d=None):
        self.d = dict(d or {})

    def get(self, *keys, default=None):
        v = self.d
        for k in keys:
            if not isinstance(v, dict) or k not in v:
                return default
            v = v[k]
        return v


# =====================================================================
# A. 纯校验
# =====================================================================
def case_validate():
    print("== A. 文件校验（kernel.submit_files） ==")
    from kernel.submit_files import is_report_type, validate_submit_file
    d = tempfile.mkdtemp(prefix="submitchk_")
    ok_doc = os.path.join(d, "报告.docx")
    with open(ok_doc, "wb") as f:
        f.write(b"x" * 64)
    bad_ext = os.path.join(d, "run.exe")
    with open(bad_ext, "wb") as f:
        f.write(b"x")
    empty = os.path.join(d, "empty.pdf")
    open(empty, "wb").close()

    r = validate_submit_file(ok_doc)
    check("docx 可提交", r["ok"] and r["mb"] >= 0, r)
    check("返回绝对路径与大小", bool(r["path"]) and r["size"] == 64, r)
    check("不支持的扩展名被拒", not validate_submit_file(bad_ext)["ok"], "")
    check("空文件被拒", "空" in validate_submit_file(empty)["error"], "")
    check("不存在被拒", "不存在" in validate_submit_file(os.path.join(d, "nope.pdf"))["error"], "")
    check("文件夹被拒", "不是一个文件" in validate_submit_file(d)["error"], "")
    check("超上限被拒", not validate_submit_file(ok_doc, max_mb=0.00001)["ok"], "")
    check("报告类型判定", is_report_type("lab_report") and is_report_type("upload")
          and not is_report_type("choice"), "")


# =====================================================================
# B. 上传页解析（假 page/frame）
# =====================================================================
class FakeLocator:
    def count(self):
        return 0

    def is_visible(self):
        return False


class FakeEl:
    def __init__(self, visible=True, on_click=None):
        self.files = 0
        self.path = ""
        self._vis = visible
        self._on_click = on_click
        self.clicked = 0

    def is_visible(self):
        return self._vis

    def set_input_files(self, path):
        self.path = path
        self.files = 1
        if callable(getattr(self, "on_files", None)):
            self.on_files(path)

    def click(self, timeout=None):
        self.clicked += 1
        if self._on_click:
            self._on_click()

    def evaluate(self, js):
        if "files" in js:
            return self.files
        return None


class FakeFrame:
    def __init__(self):
        self.text = []
        self.input_el = None
        self.submit_el = None
        self.captcha = None
        self.pop = None
        self.pop_ok = None

    def query_selector_all(self, sel):
        if "input[type=file]" in sel or "input[type='file']" in sel:
            return [self.input_el] if self.input_el else []
        if sel in ("a.completeBtn", "#submitFocus a", "text=提交",
                   "button:has-text('提交')", "a:has-text('提交')",
                   "input[value*='提交']"):
            return [self.submit_el] if self.submit_el else []
        return []

    def query_selector(self, sel):
        if "verify" in sel:
            return self.captcha
        if sel == "#workpop":
            return self.pop
        if sel == "#popok":
            return self.pop_ok
        return None

    def evaluate(self, js):
        if "innerText" in js:
            return "\n".join(self.text)
        return None

    def locator(self, sel):
        return FakeLocator()


class FakePage:
    def __init__(self, frames):
        self.frames = list(frames)
        self.url = "https://mooc1.chaoxing.com/mooc-ans/mooc2/work/task?workId=9"
        self.shots = []

    def screenshot(self, path):
        self.shots.append(path)
        with open(path, "wb") as f:
            f.write(b"png")

    def goto(self, *a, **k):
        return None


def _controller_stub():
    from plugins.controller.service import Controller
    c = Controller.__new__(Controller)     # 只借用方法，不跑构造（不建库/浏览器）
    c.cfg = FakeCfg()
    return c


def case_upload_flow():
    print("== B. 上传页解析（假 page/frame） ==")
    d = tempfile.mkdtemp(prefix="submitup_")
    path = os.path.join(d, "第三次实验报告.docx")
    with open(path, "wb") as f:
        f.write(b"x" * 128)
    info = {"path": path, "name": os.path.basename(path), "mb": 0.0}

    c = _controller_stub()
    fr = FakeFrame()
    el = FakeEl()
    el.on_files = lambda p: fr.text.append(os.path.basename(p))
    fr.input_el = el
    fr.submit_el = FakeEl(on_click=lambda: fr.text.append("提交成功"))
    r = c._upload_and_submit(FakePage([fr]), info, timeout=1, confirm_timeout=1)
    check("正常提交 → submitted=True", r.get("submitted") is True, r)
    check("正常提交 → 文件真的交给 input", el.path == path, el.path)
    check("正常提交 → upload_seen", r.get("upload_seen") is True, r)

    c = _controller_stub()
    r = c._upload_and_submit(FakePage([FakeFrame()]), info, timeout=0.2, confirm_timeout=0.2)
    check("无上传入口 → 如实报错", not r.get("submitted") and
          "没找到文件上传入口" in str(r.get("msg")), r)

    c = _controller_stub()
    fr = FakeFrame()
    fr.input_el = FakeEl()
    r = c._upload_and_submit(FakePage([fr]), info, timeout=0.2, confirm_timeout=0.2)
    check("无提交按钮 → 文件已选好但明说", "没找到「提交」按钮" in str(r.get("msg")), r)

    c = _controller_stub()
    fr = FakeFrame()
    fr.input_el = FakeEl()
    fr.submit_el = FakeEl()
    fr.captcha = FakeEl(visible=True)
    r = c._upload_and_submit(FakePage([fr]), info, timeout=0.2, confirm_timeout=0.2)
    check("验证码 → need_captcha=True", r.get("need_captcha") is True, r)

    c = _controller_stub()
    fr = FakeFrame()
    fr.input_el = FakeEl()
    fr.submit_el = FakeEl()
    r = c._upload_and_submit(FakePage([fr]), info, timeout=0.2, confirm_timeout=0.2)
    check("无成功后信号 → unconfirmed=True", r.get("unconfirmed") is True, r)
    check("无成功后信号 → submitted=False", r.get("submitted") is False, r)


def case_oneclick_deadline():
    print("== B2. 一键完成的截止时间护栏 ==")
    from plugins.controller.service import Controller
    from kernel.models import Task, TaskType
    c = Controller()
    try:
        t = Task(task_id="DL1", title="概率论作业", task_type=TaskType.CHOICE,
                 deadline_ts=time.time() - 1)
        c.tasks = [t]
        res = {}
        c.one_click_task("DL1", deadline_ts=time.time() - 1,
                         on_done=lambda ok, r: res.update(ok=ok, r=r))
        deadline = time.time() + 5
        while not res and time.time() < deadline:
            time.sleep(0.1)
        r = res.get("r") or {}
        check("已过截止 → 拒绝执行", r.get("ok") is False, res)
        check("错误里写明放弃原因",
              any("放弃" in str(x) for x in (r.get("errors") or [])), r)
    finally:
        try:
            c.shutdown()
        except Exception:
            pass


# =====================================================================
# C. GUI：新详情窗 + 上传面板
# =====================================================================
class StubCtrl:
    def __init__(self):
        self.cfg = FakeCfg()
        self.llm = type("L", (), {"ready": False})()
        self.reminder = type("R", (), {"test_notify": lambda self: True})()
        self.on_status_change = None
        self.on_watch_log = None
        self.on_browser_visible = None
        self.calls = []

    def start_status_watch(self):
        pass

    def is_busy(self):
        return False

    def job_status(self):
        return {"busy": False, "label": "", "progress": "", "queued": 0}

    def task_progress(self, task_id):
        return (0, 0)

    def load_answers(self, task_id):
        return []

    def fill_task(self, task_id, answers=None, submit=False, log=None,
                  on_done=None, confirm_overwrite=False, skip_refill=False):
        self.calls.append(("fill_task", task_id))

    def submit_file(self, task_id, path, on_done=None, log=None):
        self.calls.append(("submit_file", task_id, path))

    def submit_report_file(self, task_id, path, on_done=None, log=None, source=""):
        self.calls.append(("submit_report_file", task_id, path, source))
        if on_done:
            on_done(True, {"ok": True, "submitted": True, "msg": "已提交（平台确认）"})

    def open_task_in_browser(self, url, on_done=None, keep_visible=None):
        self.calls.append(("open_task_in_browser", url, keep_visible))
        if on_done:
            on_done(True, "已打开")


def _buttons(dlg):
    from PySide6.QtWidgets import QPushButton
    return {b.text(): b for b in dlg.findChildren(QPushButton)}


def case_gui():
    print("== C. GUI：详情窗 / 上传面板 / 菜单 / 无主界面拖放 ==")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from ui.main_window import MainWindow
    from backend import HomeworkAPI
    from kernel.models import Task, TaskType, TaskStatus

    app = QApplication.instance() or QApplication([])
    ctrl = StubCtrl()
    win = MainWindow(HomeworkAPI(ctrl))
    app.processEvents()

    d = tempfile.mkdtemp(prefix="submitgui_")
    doc = os.path.join(d, "我的实验报告.docx")
    with open(doc, "wb") as f:
        f.write(b"x" * 256)
    bad = os.path.join(d, "run.exe")
    with open(bad, "wb") as f:
        f.write(b"x")

    now = time.time()
    t_report = Task(task_id="R1", title="第三次实验报告", course_name="计算机网络",
                    task_type=TaskType.LAB_REPORT, status=TaskStatus.NOT_STARTED,
                    deadline_ts=now + 86400)
    t_choice = Task(task_id="C1", title="概率论第六次作业", course_name="概率论",
                    task_type=TaskType.CHOICE, status=TaskStatus.NOT_STARTED,
                    deadline_ts=now + 3600)
    win._tasks = [t_report, t_choice]
    win._reload_table()
    app.processEvents()
    real_submit_paths = win._submit_report_paths

    # 1) 主界面不再接拖放
    check("主窗口没有拖放安装标记", not hasattr(win, "_report_drop_installed"), "")
    check("主窗口没有拖放过滤器", not hasattr(win, "_report_drop_filter"), "")

    # 2) 右键菜单：四个核心动作 + 类型
    from ui import menu_spec
    menu, handlers = menu_spec.render(win, t_report)
    texts = [a.text() for a in menu.actions() if not a.isSeparator()]
    check("报告菜单只有四个核心动作 + 类型",
          len(texts) == 5, texts)
    for k in ("作业详情", "下载资料", "浏览器中打开", "上传报告", "类型"):
        check("报告菜单含 %s" % k, any(k in x for x in texts), texts)
    check("报告菜单没有一键完成/生成报告/做实验/手动步骤/更多",
          not any(k in x for x in texts for k in
                  ("一键完成", "生成报告", "做实验", "手动步骤", "更多")), texts)
    check("报告菜单的动作都绑定到回调",
          all(a in handlers for a in menu.actions()
              if not a.isSeparator() and not a.menu()), "")

    picked = []
    win._open_report_task_dialog = lambda t=None: picked.append(("detail", t.task_id))
    win._download_report_materials = lambda t=None: picked.append(("download", t.task_id))
    win._open_report_task_in_browser = lambda t=None: picked.append(("browser", t.task_id))
    win._open_report_upload_dialog = lambda t=None: picked.append(("upload", t.task_id))
    for label in ("作业详情", "下载资料", "浏览器中打开", "上传报告"):
        menu, handlers = menu_spec.render(win, t_report)
        act = next(a for a in menu.actions()
                   if not a.isSeparator() and label in a.text())
        handlers[act]()
    check("四个菜单动作落到正确方法且绑定该行",
          [x[0] for x in picked] == ["detail", "download", "browser", "upload"]
          and all(x[1] == "R1" for x in picked), picked)

    # 3) 双击报告类 → 打开详情（不执行旧"下一步"）
    opened = []
    win._open_report_task_dialog = lambda t=None: opened.append(t.task_id)
    win._on_next_step = lambda: opened.append("next-should-not-run")
    row = next(r for r in range(win.table.rowCount())
               if win.table.item(r, 0).data(0x0100) == "R1")

    class _Item:
        def __init__(self, r):
            self._r = r

        def row(self):
            return self._r
    win._on_row_double_clicked(_Item(row))
    check("双击报告类 → 直接打开详情", opened == ["R1"], opened)

    # 4) 详情窗四个按钮
    from ui.report_task_dialog import ReportTaskDialog
    dlg = ReportTaskDialog(win, t_report)
    btns = _buttons(dlg)
    check("详情窗有四个按钮", set(btns) >= {"下载资料", "查看网页", "上传报告", "关闭"},
          sorted(btns))
    dl_calls = []
    win._m_course_files = lambda t, preselect_all=False, download_only=False: \
        dl_calls.append((t.task_id, preselect_all, download_only))
    btns["下载资料"].click()
    check("详情『下载资料』走只下载模式",
          dl_calls == [("R1", True, True)], dl_calls)
    web_calls = []
    win._open_report_task_in_browser = lambda t=None: web_calls.append(t.task_id)
    btns["查看网页"].click()
    check("详情『查看网页』打开该任务", web_calls == ["R1"], web_calls)
    dlg.close()

    # 5) 上传面板：拖入/选择/校验/提交
    from ui.report_upload import ReportUploadDialog
    up = ReportUploadDialog(win, t_report)
    check("上传面板接受拖放", up.acceptDrops() and up.drop.acceptDrops(), "")
    check("未选文件时提交按钮禁用", not up.b_submit.isEnabled(), "")
    up._on_dropped_files([doc])
    check("拖入有效文件 → 提交可用", up.b_submit.isEnabled() and up.path == doc,
          (up.path, up.b_submit.isEnabled()))
    check("面板显示文件名/大小", "我的实验报告.docx" in up.lbl_file.text(),
          up.lbl_file.text())
    up._on_dropped_files([doc, doc])
    check("拖入多个 → 拒绝并说明", (not up.b_submit.isEnabled()
                                  and "一次只能提交一个" in up.lbl_err.text()),
          up.lbl_err.text())
    up._on_dropped_files([bad])
    check("拖入不支持格式 → 拒绝", (not up.b_submit.isEnabled()
                                  and "不支持" in up.lbl_err.text()),
          up.lbl_err.text())
    up._on_dropped_files([doc])
    submitted = []
    win._submit_report_paths = lambda task, paths, confirm=True: \
        submitted.append((task.task_id, list(paths), confirm)) or True
    up._submit()
    check("上传面板提交绑定任务且不再二次确认",
          submitted == [("R1", [doc], False)], submitted)
    up.close()

    # 6) 确认路径（手动确认版仍可用）
    win._submit_report_paths = real_submit_paths      # 还原第 5 步打桩的方法
    asks = []
    win._ask_report_submit = lambda text: (asks.append(text), True)[1]
    ctrl.calls.clear()
    ok = win._submit_report_paths(t_report, [doc], confirm=True)
    check("确认路径可提交", ok and any(c[0] == "submit_report_file"
                                     for c in ctrl.calls), ctrl.calls)
    check("确认文案复述文件/课程/作业/不可撤销",
          asks and all(k in asks[0] for k in
                       ("我的实验报告.docx", "计算机网络", "第三次实验报告", "不可撤销")),
          asks[:1])

    # 7) 非报告类不再显示这些菜单项
    menu2, _h2 = menu_spec.render(win, t_choice)
    texts2 = []
    stack = [menu2] + list(getattr(menu2, "_submenus", []) or [])
    while stack:
        m = stack.pop()
        texts2 += [a.text() for a in m.actions() if not a.isSeparator()]
        stack += list(getattr(m, "_submenus", []) or [])
    check("答题类菜单里没有报告上传/资料下载入口",
          not any(("上传报告" in x or "下载资料" in x) for x in texts2), texts2)

    win.hide()


def main():
    case_validate()
    case_upload_flow()
    case_oneclick_deadline()
    case_gui()
    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
