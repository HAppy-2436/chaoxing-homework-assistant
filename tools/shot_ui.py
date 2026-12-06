# -*- coding: utf-8 -*-
"""离屏渲染主窗口截图（供人工/AI 审阅界面）。

为什么要这个脚本：
  · `QT_QPA_PLATFORM=offscreen` 下 Qt 找不到字体目录，中文全渲染成 □□，
    截图"看得见布局、读不出文字"，对审界面几乎没用。
  · 解决：`QT_QPA_FONTDIR` 指向系统字体目录，并**显式加载 msyh.ttc**
    （Qt 自带的字体库解析 .ttc 会失败，得用 addApplicationFont 手动加载），
    这样中文能正常渲染，截图可用于审阅。

用法：
    python tools/shot_ui.py [输出目录]
默认输出到 data/ui_preview/。
"""
from __future__ import annotations
import os
import sys
import pathlib
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

OUT = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "ui_preview"
OUT.mkdir(parents=True, exist_ok=True)


def _load_cjk_fonts():
    """显式加载微软雅黑（.ttc 需手动加载，Qt 自动扫描会失败）。"""
    from PySide6.QtGui import QFontDatabase
    got = []
    for name in ("msyh.ttc", "msyhbd.ttc", "msyhl.ttc", "simhei.ttf", "simsun.ttc"):
        p = pathlib.Path("C:/Windows/Fonts") / name
        if not p.exists():
            continue
        i = QFontDatabase.addApplicationFont(str(p))
        if i >= 0:
            got += QFontDatabase.applicationFontFamilies(i)
    return sorted(set(got))


def _sample_tasks(now):
    from kernel.models import Task, TaskType, TaskStatus
    rows = [
        ("实验三 IPv4 数据报格式与分片", "计算机网络", TaskType.LAB_REPORT, 3,
         {"experiment_name": "IPv4 协议分析",
          "experiment_run": {"facts": {str(i): 1 for i in range(10)},
                             "answers": [1] * 9},
          "result_shots": ["a.png", "b.png", "c.png"]}, TaskStatus.SUBMITTED),
        ("实验四 ARP 地址解析协议", "计算机网络", TaskType.LAB_REPORT, 26,
         {"experiment_name": "ARP 地址解析"}, TaskStatus.NOT_STARTED),
        ("第三次作业（TCP 拥塞控制）", "计算机网络", TaskType.SUBJECTIVE, 50,
         {"materials": "材料" * 40}, TaskStatus.IN_PROGRESS),
        ("高等数学第3次作业", "高等数学", TaskType.CHOICE, 120, {},
         TaskStatus.NOT_STARTED),
        ("大学英语单元测试二", "大学英语", TaskType.EXAM, 7, {},
         TaskStatus.NOT_STARTED),
        ("计算机组成原理 实验报告", "计算机组成原理", TaskType.LAB_REPORT, 200,
         {}, TaskStatus.NOT_STARTED),
        ("数据结构第5次作业", "数据结构", TaskType.UPLOAD, 400, {},
         TaskStatus.NOT_STARTED),
    ]
    out = []
    for i, (ti, co, ty, hrs, ex, st) in enumerate(rows):
        t = Task(task_id="P%d" % i, title=ti, course_name=co, task_type=ty,
                 status=st)
        t.deadline_ts = now + hrs * 3600
        t.extra = ex
        out.append(t)
    return out


def _shot_report_material_dialogs(app, win, out):
    """报告/上传类的两个材料入口对话框截图（2026-10-24 新增）。

    1. 「查看作业内容」：底部直接有『课程资料（下载材料）…』按钮；
    2. 课程『资料』清单：默认全勾 + 「只下载到文件夹」/「打开下载文件夹」。
    """
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QDialog
    from kernel.models import Task, TaskType, TaskStatus

    t = Task(task_id="PV-LAB", title="第七次(Socket编程)实践报告",
             course_id="PV", course_name="计算机网络实验",
             task_type=TaskType.LAB_REPORT, status=TaskStatus.NOT_STARTED)
    t.deadline_ts = time.time() + 72 * 3600
    t.extra = {}

    def _grab_then_close(name):
        def probe():
            for w in reversed(list(app.topLevelWidgets())):
                if isinstance(w, QDialog) and w.isVisible():
                    app.processEvents()
                    w.grab().save(str(out / name))
                    print("  ->", out / name)
                    w.accept()
                    return
        QTimer.singleShot(220, probe)

    _grab_then_close("v9_task_content_lab.png")
    win._show_task_content(t)

    # 原文件夹结构（2026-10-24：清单按原结构分组显示，folder 为空=根目录）
    files = [
        {"name": "实验一 Protocol layer实验指导(1).pptx", "href": "u1",
         "folder": "计算机网络实践1班课件"},
        {"name": "实验二 Ethernet实验指导(2).pptx", "href": "u2",
         "folder": "计算机网络实践1班课件"},
        {"name": "simplex-talk.c", "href": "u3", "folder": "Socket编程示例代码"},
        {"name": "Socket编程评分标准.xlsx", "href": "u4", "folder": ""},
        {"name": "计算机网络实验手册（含实验报告模板）.doc",
         "data_id": "1355760970", "folder": ""}]
    _grab_then_close("v9_course_files.png")
    win._open_course_files_dialog(t, files, preselect_all=True)


def main():
    from PySide6.QtWidgets import QApplication
    app = QApplication([])
    fams = _load_cjk_fonts()
    print("已加载 CJK 字体:", fams[:6])
    # **必须装主题**（与 main.py 启动时同一套）：否则 accent 按钮、卡片、分隔线
    # 全是 Qt 默认样式，截出来的图只能看布局、不能当视觉验收依据（2026-10-24 补）。
    try:
        from PySide6.QtGui import QFont
        from ui.style import install_theme
        install_theme(app)
        app.setFont(QFont("Microsoft YaHei", 10))
    except Exception as e:
        print("  (主题安装失败，截图不带主题:", e, ")")

    from plugins.controller.service import Controller
    ctrl = Controller()
    try:
        from ui.main_window import MainWindow
        from backend import HomeworkAPI
        win = MainWindow(HomeworkAPI(ctrl))   # 前端只认门面
        win.resize(1100, 720)
        win.show()
        for _ in range(15):
            app.processEvents()
        win._tasks = _sample_tasks(time.time())
        win._reload_table()
        for _ in range(12):
            app.processEvents()
        win.resize(1100, 720)
        for _ in range(12):
            app.processEvents()

        def shot(name):
            p = OUT / name
            win.grab().save(str(p))
            print("  ->", p)

        print("截图中：")
        shot("v52_tasks.png")

        # 日志展开
        win._toggle_log()
        for _ in range(10):
            app.processEvents()
        shot("v52_log.png")
        win._toggle_log()
        for _ in range(8):
            app.processEvents()

        # 齿轮菜单（菜单是独立窗口，单独抓）
        gm = win.btn_sb_settings.menu()
        if gm is not None:
            gm.popup(win.btn_sb_settings.mapToGlobal(
                win.btn_sb_settings.rect().topLeft()))
            for _ in range(12):
                app.processEvents()
            gm.grab().save(str(OUT / "v52_gear.png"))
            print("  ->", OUT / "v52_gear.png")
            gm.close()

        # 右键菜单
        # 注意：`_table_menu()` 内部会 `menu.exec()`（模态，会一直阻塞），
        # 所以这里**不能**直接调它。改为自己建一个同样结构的菜单并 grab。
        # 这里用一个"不 exec"的替身拿结构：**必须同时替换 ui.menu_spec.QMenu**
        # （菜单在 `menu_spec.render` 里构造，只换 ui.main_window.QMenu 拦不住，
        #  真菜单的 exec() 会把截图脚本永远卡在模态循环里——2026-10-24 实测）。
        try:
            from PySide6.QtWidgets import QMenu
            import ui.main_window as MW
            import ui.menu_spec as MS
            held = {}

            class _NoExecMenu(QMenu):
                def exec(self, *a, **k):
                    held["m"] = self
                    return None
            old, old_ms = MW.QMenu, MS.QMenu
            MW.QMenu = MS.QMenu = _NoExecMenu
            try:
                win.table.setCurrentCell(0, 0)
                for _ in range(6):
                    app.processEvents()
                rect = win.table.visualItemRect(win.table.item(0, 0))
                win._table_menu(rect.center())
            finally:
                MW.QMenu, MS.QMenu = old, old_ms
            m = held.get("m")
            if m is not None:
                m.popup(win.table.mapToGlobal(rect.center()))
                for _ in range(10):
                    app.processEvents()
                m.grab().save(str(OUT / "v52_context.png"))
                print("  ->", OUT / "v52_context.png")
                m.close()
        except Exception as e:
            print("  (右键菜单截图跳过:", e, ")")

        # 报告/上传类：材料下载入口（「查看作业内容」+ 课程资料清单）
        try:
            _shot_report_material_dialogs(app, win, OUT)
        except Exception as e:
            print("  (材料入口截图跳过:", e, ")")
    finally:
        try:
            ctrl.shutdown()
        except Exception:
            pass


if __name__ == "__main__":
    main()
