# -*- coding: utf-8 -*-
"""报告/上传类作业：「查看作业内容」底部的『课程资料（下载材料）』快捷入口。

背景（用户原话）：
    「这类作业没有在线题目 —— 作业内容在附件/材料里……
     遇到这种作业能不能底下直接加个按钮就是打开那个课程材料页，
     然后我可以下载材料这个样子，省得我打开网页了」

以前想看材料只有一条路：右键 → 材料 → 从课程资料关联（藏在子菜单里）。
现在「查看作业内容」对话框底部直接给按钮：点一下 → 程序去课程『资料』栏
把清单拉下来（含子文件夹）→ 清单**默认全勾** → 「只下载到文件夹」一键落地
→ 横幅上直接给「打开下载文件夹」。

本文件锁定这条链（全部离线，不联网）：
A. 报告型（lab_report / upload）对话框有该按钮，点它调 `_m_course_files(本任务,
   preselect_all=True)`；答题型没有该按钮（避免误点）；报告型已抓过在线题目时仍在。
B. `_m_course_files(t)` 必须用**传进来的那条作业**，不能退回 `_current_task()`
   （勾选行会串台：看的是 B、材料挂到 A）——传参口径 + 预选开关原样下传。
C. 清单一栏：默认全勾 + 提示口径；点「只下载到文件夹」/「下载并关联本任务」
   会**先关清单**（模态不能挡住横幅动作）、走 `download_only=True`（不解析不关联），
   完成后横幅动作是「打开下载文件夹」；**全失败/接口异常必须报失败**（不许绿条
   「处理完成」），并给「重试」；非「只下载」档不在横幅里罗列绝对路径。
D. 资源管理器打开本地目录 `data/course_files`；没下载过时只提示、不建空目录。
E. 右键菜单「从课程资料关联…」把**右键那一行**传下去（`menu_spec._TASK_ARG`）。
F. 后端契约：`download_only=True` 只落地文件——不解析（extra 无 materials）、
   不关联、不删原文件。
"""
from __future__ import annotations
import os
import sys
import pathlib
import tempfile
import threading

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
          + (("  -- " + str(detail)[:300]) if detail and not cond else ""))


def _events(app, n=12):
    for _ in range(n):
        app.processEvents()


def main():
    from PySide6.QtWidgets import (
        QApplication, QDialog, QLabel, QMessageBox, QPlainTextEdit,
        QPushButton, QTreeWidget,
    )
    from PySide6.QtCore import Qt, QTimer

    app = QApplication.instance() or QApplication([])

    from plugins.controller.service import Controller
    from kernel.models import Task, TaskType, TaskStatus
    from ui.main_window import MainWindow, submenu_of
    from backend import HomeworkAPI

    ctrl = Controller()
    win = MainWindow(HomeworkAPI(ctrl))
    win.show()
    _events(app, 8)

    def task(tid="T1", tt=TaskType.LAB_REPORT, title="第七次(Socket编程)实践报告"):
        t = Task(task_id=tid, title=title, course_id="c2", course_name="计算机网络实验",
                 url="https://example.invalid/w", status=TaskStatus.NOT_STARTED)
        t.task_type = tt
        t.extra = {}
        return t

    # ------------------------------------------------------------------
    # A. 报告详情窗：下载资料 / 查看网页 / 上传报告 / 关闭
    # ------------------------------------------------------------------
    print("== A. 报告类详情窗四个按钮；下载资料走只下载模式 ==")
    from ui.report_task_dialog import ReportTaskDialog

    ta = task("A-LAB", TaskType.LAB_REPORT)
    win._show_task_content(ta)
    _events(app)
    dlg = next((w for w in app.topLevelWidgets()
                if isinstance(w, ReportTaskDialog) and w.isVisible()), None)
    check("报告类查看内容 → 打开详情窗", dlg is not None)
    if dlg is not None:
        texts = [b.text() for b in dlg.findChildren(QPushButton)]
        check("详情窗有四个按钮",
              all(k in texts for k in ("下载资料", "查看网页", "上传报告", "关闭")),
              texts)
        called = []
        orig_mcf = win._m_course_files
        win._m_course_files = lambda t=None, preselect_all=False, download_only=False: \
            called.append((getattr(t, "task_id", None), preselect_all, download_only))
        btn = next(b for b in dlg.findChildren(QPushButton) if b.text() == "下载资料")
        try:
            btn.click()
        finally:
            win._m_course_files = orig_mcf
        check("详情『下载资料』→ _m_course_files(本任务, 全选, 只下载)",
              called == [("A-LAB", True, True)], called)
        dlg.close()
        _events(app)

    # 答题型仍走原来的「查看作业内容」（含抓取按钮）
    tc = task("A-CHOICE", TaskType.CHOICE, "第三章 选择题作业（自测）")
    gotc = {}

    def probe_choice():
        for w in reversed(list(app.topLevelWidgets())):
            if isinstance(w, QDialog) and w.isVisible() and w.windowTitle().startswith("作业内容"):
                gotc["buttons"] = [b.text() for b in w.findChildren(QPushButton)]
                w.accept()
                return
    QTimer.singleShot(120, probe_choice)
    win._show_task_content(tc)
    _events(app)
    check("答题型：仍保留「现在抓取作业内容」按钮",
          any("抓取作业内容" in b for b in gotc.get("buttons") or []),
          gotc.get("buttons"))

    # ------------------------------------------------------------------
    # B. 用『传进来的那条作业』；download_only 原样下传
    # ------------------------------------------------------------------
    print("== B. 用传进来的任务；download_only/预选开关原样下传 ==")
    ta = task("B-CURRENT", TaskType.LAB_REPORT, "当前选中")
    tb = task("B-RIGHT", TaskType.LAB_REPORT, "右键/查看的那条")
    win._tasks = [ta, tb]
    _orig_current = win._current_task
    win._current_task = lambda: ta          # 勾选行 = A（串台就露馅）
    api_calls = []
    win.api.course_materials = lambda tid, on_done=None: (
        api_calls.append(tid),
        on_done(True, {"ok": True, "files": [{"name": "讲义.pptx", "href": "u1"}]}))[0]
    dlg_calls = []
    orig_dialog = win._open_course_files_dialog
    win._open_course_files_dialog = (
        lambda t, files, preselect_all=False, download_only=False:
        dlg_calls.append((getattr(t, "task_id", None), preselect_all,
                          download_only, len(files))))
    try:
        win._m_course_files(tb, preselect_all=True, download_only=True)
        _events(app)
        win._m_course_files(tb)             # 旧入口：不预选、非只下载
        _events(app)
    finally:
        win._open_course_files_dialog = orig_dialog
        win._current_task = _orig_current
    check("课程资料接口收到的是传进来的任务（不是勾选行）",
          api_calls == ["B-RIGHT", "B-RIGHT"], api_calls)
    check("预选开关 + download_only 原样下传",
          dlg_calls == [("B-RIGHT", True, True, 1), ("B-RIGHT", False, False, 1)],
          dlg_calls)

    # ------------------------------------------------------------------
    # C. 课程资料清单：默认全勾 → 只下载到文件夹 → 横幅可开文件夹
    # ------------------------------------------------------------------
    print("== C. 清单按原结构分组；『只下载到文件夹』不解析不关联 ==")
    win._interactive = staticmethod(lambda: True)     # offscreen 下也要出横幅
    # 原结构：文件夹A（含子文件夹 嵌套）+ 根目录文件；`folder` 由扫描层带回
    files = [{"name": "实验一.pptx", "href": "u1", "data_id": "",
              "folder": "文件夹A"},
             {"name": "实验二.pptx", "data_id": "77", "type": "doc",
              "folder": "文件夹A/嵌套"},
             {"name": "根目录说明.docx", "href": "u2", "folder": ""}]
    bind_calls = {}
    banner_actions = []
    bind_mode = {"kind": "ok"}

    def fake_bind(task_id, names, to_library=False, shared=False, keep_files=True,
                  on_done=None, hrefs=None, download_only=False):
        bind_calls.update(task_id=task_id, names=list(names), to_library=to_library,
                          keep_files=keep_files, download_only=download_only,
                          hrefs=dict(hrefs or {}))
        if bind_mode["kind"] == "api_error":
            on_done(False, "后端调用失败：TimeoutError 等待超时")   # res 是错误文本
            return
        if bind_mode["kind"] == "all_fail":
            on_done(True, {"ok": False, "paths": [], "dir": r"D:\fake\course_files",
                           "results": [{"name": n, "ok": False,
                                        "error": "该资料没有可直接下载的链接"}
                                       for n in names]})
            return
        p = str(pathlib.Path(tempfile.mkdtemp(prefix="cf_")) / "实验一.pptx")
        on_done(True, {"ok": True, "results": [
            {"name": n, "ok": True, "path": p} for n in names],
            "dir": str(pathlib.Path(p).parent), "paths": [p]})

    win.api.bind_course_files = fake_bind
    _orig_open_dir = win._open_course_files_dir
    win._open_course_files_dir = lambda: (banner_actions.append("open"), True)[1]

    def banners():
        out = []
        for i in range(win.banner_host.count()):
            w = win.banner_host.itemAt(i).widget()
            if w is not None:
                out.append(w)
        return out

    def _tree_files(tree):
        """树里的文件叶子（文件夹节点有子节点，文件没有）。"""
        out = []

        def walk(node):
            for i in range(node.childCount()):
                ch = node.child(i)
                if ch.childCount() == 0:
                    out.append(ch)
                else:
                    walk(ch)
        walk(tree.invisibleRootItem())
        return out

    def drive_list(preselect_all, click=None):
        built = {}

        def probe():
            for w in reversed(list(app.topLevelWidgets())):
                if (isinstance(w, QDialog) and w.isVisible()
                        and "课程资料" in w.windowTitle()):
                    tree = w.findChild(QTreeWidget)
                    leaves = _tree_files(tree)
                    built["count"] = len(leaves)
                    built["checked"] = [it.checkState(0) == Qt.Checked
                                        for it in leaves]
                    built["names"] = [it.text(0) for it in leaves]
                    built["folders"] = [
                        tree.topLevelItem(i).text(0)
                        for i in range(tree.topLevelItemCount())
                        if tree.topLevelItem(i).childCount() > 0]
                    built["top"] = [tree.topLevelItem(i).text(0)
                                    for i in range(tree.topLevelItemCount())]
                    built["buttons"] = [b.text() for b in w.findChildren(QPushButton)]
                    built["tip"] = "\n".join(x.text() for x in w.findChildren(QLabel))
                    built["accent_dl"] = any(
                        b.property("accent") is True and "只下载" in b.text()
                        for b in w.findChildren(QPushButton))
                    # 勾文件夹 = 勾其中全部文件（文件夹节点可点）
                    if preselect_all:
                        for i in range(tree.topLevelItemCount()):
                            node = tree.topLevelItem(i)
                            if node.childCount() and node.text(0) == "文件夹A":
                                node.setCheckState(0, Qt.Unchecked)
                                built["folder_uncheck"] = [
                                    it.checkState(0) == Qt.Checked
                                    for it in _tree_files(tree)]
                                node.setCheckState(0, Qt.Checked)
                                built["folder_recheck"] = [
                                    it.checkState(0) == Qt.Checked
                                    for it in _tree_files(tree)]
                    if click:
                        for b in w.findChildren(QPushButton):
                            if click in b.text():
                                b.click()
                                built["clicked"] = b.text()
                    built["still_open"] = w.isVisible()   # 下载开始应自动关清单
                    if w.isVisible():
                        w.accept()                        # 「打开下载文件夹」这类不关窗
                    return

        QTimer.singleShot(120, probe)
        win._open_course_files_dialog(task("C-1"), files,
                                      preselect_all=preselect_all)
        _events(app)
        return built

    b = drive_list(True)
    check("清单按原结构分组：文件夹节点在前、根目录文件在后",
          b.get("folders") == ["文件夹A"]
          and (b.get("top") or [])[-1] == "根目录说明.docx", (b.get("folders"), b.get("top")))
    check("默认全部勾选（3 个文件叶子都勾上）",
          b.get("count") == 3 and b.get("checked") == [True, True, True], b)
    check("勾/取消整个文件夹 → 其中文件跟着变（根目录文件不受影响）",
          b.get("folder_uncheck") == [False, False, True]
          and b.get("folder_recheck") == [True, True, True],
          (b.get("folder_uncheck"), b.get("folder_recheck")))
    check("提示写清『已默认全部勾选』+ 下载先看材料",
          "已默认全部勾选" in (b.get("tip") or ""), (b.get("tip") or "")[:200])
    check("『只下载到文件夹』是强调按钮（预选入口）",
          b.get("accent_dl") is True, b.get("buttons"))
    check("清单一栏有『只下载到文件夹』和『打开下载文件夹』",
          any("只下载到文件夹" in x for x in (b.get("buttons") or []))
          and any("打开下载文件夹" in x for x in (b.get("buttons") or [])),
          b.get("buttons"))

    b0 = drive_list(False)
    check("非预选入口（右键/生成报告）保持全不勾",
          b0.get("checked") == [False, False, False], b0)

    # 清单里的「打开下载文件夹」当场可用
    banner_actions.clear()
    bo = drive_list(True, click="打开下载文件夹")
    check("清单里点『打开下载文件夹』→ 真的去打开",
          bo.get("clicked") == "打开下载文件夹" and banner_actions == ["open"],
          (bo.get("clicked"), banner_actions))

    # ---- 成功档：只下载到文件夹 ----
    banner_actions.clear()
    bind_mode["kind"] = "ok"
    b2 = drive_list(True, click="只下载到文件夹")
    check("点了『只下载到文件夹』", b2.get("clicked") == "只下载到文件夹", b2)
    check("下载开始就关掉清单（模态框不能挡住横幅动作）",
          b2.get("still_open") is False, b2.get("still_open"))
    check("下载走 download_only=True（不解析、不关联）",
          bind_calls.get("download_only") is True
          and bind_calls.get("to_library") is False,
          bind_calls)
    check("下载的是全部勾选文件", bind_calls.get("names") ==
          ["实验一.pptx", "实验二.pptx", "根目录说明.docx"],
          bind_calls.get("names"))
    check("清单里的行信息（href/data_id）带到下载层",
          bind_calls.get("hrefs", {}).get("实验一.pptx", {}).get("href") == "u1"
          and bind_calls.get("hrefs", {}).get("实验二.pptx", {}).get("data_id") == "77",
          bind_calls.get("hrefs"))
    check("原文件夹结构也带到下载层（落盘要还原结构）",
          bind_calls.get("hrefs", {}).get("实验二.pptx", {}).get("folder")
          == "文件夹A/嵌套"
          and bind_calls.get("hrefs", {}).get("根目录说明.docx", {}).get("folder") == "",
          bind_calls.get("hrefs"))
    # 下载完成横幅：动作必须是「打开下载文件夹」（下一步是看材料，不是生成报告）
    bs = banners()
    act = [x for x in bs if getattr(x, "btn_action", None) is not None]
    check("下载完成出横幅", bool(bs), len(bs))
    check("横幅动作是『打开下载文件夹』",
          bool(act) and act[-1].btn_action.text() == "打开下载文件夹",
          [x.btn_action.text() for x in act])
    check("成功横幅是绿色系/无『失败』字样",
          "失败" not in bs[-1].text.text(), bs[-1].text.text()[:120])
    if act:
        act[-1].btn_action.click()
        _events(app)
    check("点横幅动作真的去打开文件夹", banner_actions == ["open"], banner_actions)

    # ---- 全部失败档：不能显示成"处理完成" ----
    bind_mode["kind"] = "all_fail"
    b3 = drive_list(True, click="只下载到文件夹")
    check("全失败：仍走 download_only 调用", b3.get("clicked") == "只下载到文件夹")
    bs = banners()
    body = bs[-1].text.text() if bs else ""
    act3 = [x for x in bs if getattr(x, "btn_action", None) is not None]
    check("全失败：横幅标题写明失败（不再绿条报『处理完成』）",
          "失败" in body and "处理完成" not in body.splitlines()[0], body[:160])
    check("全失败：给出逐文件原因",
          "没有可直接下载的链接" in body, body[:200])
    check("全失败：动作是「重试」而不是打开（空）文件夹",
          bool(act3) and act3[-1].btn_action.text() == "重试…",
          [x.btn_action.text() for x in act3])
    if act3:
        reopen_calls = []
        orig_reopen = win._open_course_files_dialog
        win._open_course_files_dialog = (
            lambda t, files, preselect_all=False, download_only=False:
            reopen_calls.append((preselect_all, download_only, len(files))))
        try:
            act3[-1].btn_action.click()          # 重试 → 重新打开清单
            _events(app)
        finally:
            win._open_course_files_dialog = orig_reopen
        check("点『重试』重新打开清单（保持只下载模式）",
              reopen_calls == [(True, True, 3)], reopen_calls)

    # ---- 接口级失败（res 是错误文本）：不能吞掉原因 ----
    bind_mode["kind"] = "api_error"
    drive_list(True, click="只下载到文件夹")
    bs = banners()
    body = bs[-1].text.text() if bs else ""
    check("接口级失败：横幅带出后端错误原文",
          "后端调用失败" in body and "TimeoutError" in body, body[:200])

    # ---- 非「只下载」档：不列绝对路径（否则常驻横幅被撑高） ----
    bind_mode["kind"] = "ok"
    # 注意用 preselect_all=True：不勾就点「下载并关联」会弹"先勾选"模态框（真机行为）
    d_bind = drive_list(True, click="下载并关联本任务")
    check("『下载并关联本任务』同样先关清单", d_bind.get("still_open") is False, d_bind)
    check("别的档不列路径清单（只有『只下载』需要）",
          "实验一.pptx" not in (banners()[-1].text.text() if banners() else ""),
          (banners()[-1].text.text()[:160] if banners() else ""))

    # ------------------------------------------------------------------
    # D. 打开 data/course_files（没下过只提示，不建空目录）
    # ------------------------------------------------------------------
    print("== D. 「打开下载文件夹」指向 data/course_files ==")
    win._open_course_files_dir = _orig_open_dir      # C 段只验证了"会调它"，这里测真实现
    # 真机在目录不存在时会弹提示框（in-dialog 反馈）；离屏测试必须关掉，
    # 否则模态框会把测试挂死。
    _orig_interactive = win._interactive
    win._interactive = staticmethod(lambda: False)
    import kernel.paths as _kp
    tmpd = pathlib.Path(tempfile.mkdtemp(prefix="cfdir_"))
    dl = tmpd / "course_files"
    dl.mkdir()
    (dl / "讲义.pptx").write_text("x", encoding="utf-8")
    old_data_dir = _kp.DATA_DIR
    old_startfile = getattr(os, "startfile", None)
    opened = []
    try:
        _kp.DATA_DIR = tmpd
        if os.name == "nt":
            os.startfile = lambda p: opened.append(str(p))       # noqa: S606
        ok = win._open_course_files_dir()
    finally:
        _kp.DATA_DIR = old_data_dir
        if old_startfile is not None:
            os.startfile = old_startfile
        elif hasattr(os, "startfile"):
            del os.startfile
    if os.name == "nt":
        check("本地目录存在 → 打开它（比 横幅/日志 更直接）",
              ok is True and opened == [str(dl)], (ok, opened))
    else:
        check("非 Windows 也不崩", isinstance(ok, bool), ok)

    logs = []
    old_log = win._append_log
    win._append_log = lambda msg, *a, **k: logs.append(str(msg))
    try:
        _kp.DATA_DIR = tmpd / "不存在"
        try:
            ok2 = win._open_course_files_dir()
        finally:
            _kp.DATA_DIR = old_data_dir
    finally:
        win._append_log = old_log
    check("还没下载过 → 返回 False 且提示原因（不建空目录）",
          ok2 is False and any("还没有下载过" in m for m in logs), (ok2, logs))
    check("不会顺手创建空目录", not (tmpd / "不存在").exists())
    win._interactive = _orig_interactive      # 还原（C 段靠它出横幅）

    # ------------------------------------------------------------------
    # E. 右键菜单把「右键那一行」传下去
    # ------------------------------------------------------------------
    print("== E. 报告菜单『下载资料…』落到右键那一行 ==")
    row_a = task("E-A", TaskType.LAB_REPORT, "勾选的那行")
    row_b = task("E-B", TaskType.LAB_REPORT, "右键的那行")
    win._tasks = [row_a, row_b]
    win._current_task = lambda: row_a          # 勾选行优先 → 串台就在这暴露
    got_task = []
    orig = win._download_report_materials
    win._download_report_materials = lambda t=None: got_task.append(
        getattr(t, "task_id", None))
    try:
        root_menu, handlers = win.build_task_context_menu(row_b)
        acts = [a for a in root_menu.actions()
                if not a.isSeparator() and "下载资料" in a.text()]
        check("报告菜单里有『下载资料…』", len(acts) == 1, len(acts))
        if acts:
            handlers[acts[0]]()
        _events(app, 4)
    finally:
        win._download_report_materials = orig
        win._current_task = _orig_current
    check("下载资料作用于右键那一行（不是勾选行）",
          got_task == ["E-B"], got_task)

    # ------------------------------------------------------------------
    # F. 后端契约：download_only 只落地文件（不解析 / 不关联 / 不删）
    # ------------------------------------------------------------------
    print("== F. 后端 download_only：只下载，不做别的 ==")
    tc = task("F-DL", TaskType.LAB_REPORT, "第六次实践报告")
    c8 = Controller()
    c8.tasks = [tc]
    saved = {}

    class FakeScanner:
        def get_courses(self, log=None):
            return []

        def get_course_files(self, course, log=None):
            return [{"name": "讲义.pptx", "href": "u1"}]

        def download_course_files(self, course, names, save_dir, log=None, hrefs=None):
            d = pathlib.Path(tempfile.mkdtemp(prefix="fdl_"))
            out = []
            for n in names:
                p = d / n
                p.write_text("PK\x03\x04fake", encoding="utf-8")
                saved[n] = p
                out.append({"name": n, "ok": True, "path": str(p)})
            return out

    c8.scanner = FakeScanner()
    c8.ensure_browser = lambda *a, **k: None
    c8._ensure_logged_in = lambda *a, **k: None
    ev2, box2 = threading.Event(), {}

    def on_done2(ok, res):
        box2["ok"], box2["res"] = ok, res
        ev2.set()

    c8.bind_course_files("F-DL", ["讲义.pptx"], download_only=True, on_done=on_done2)
    ev2.wait(30)
    r2 = box2.get("res") or {}
    check("后端只下载成功并回报 download_only", box2.get("ok") is True
          and r2.get("download_only") is True and len(r2.get("paths") or []) == 1,
          (box2.get("ok"), r2.get("download_only"), r2.get("paths")))
    check("只下载不解析：task.extra 里没有 materials / material_files",
          not (tc.extra or {}).get("materials")
          and not (tc.extra or {}).get("material_files"), tc.extra)
    check("只下载不关联：文件还在（没被轻量模式删掉）",
          saved["讲义.pptx"].exists(), saved)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + " / ".join(FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
