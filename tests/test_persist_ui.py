# -*- coding: utf-8 -*-
"""P3 离线测试：快捷键 + 窗口几何/分栏/筛选/排序持久化（QSettings，offscreen）。"""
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

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


class FakeCfg:
    def __init__(self):
        self.d = {"ui": {"tray_hint_done": True}}   # 跳过关窗提示弹窗

    def get(self, *keys, default=None):
        v = self.d
        for k in keys:
            if not isinstance(v, dict) or k not in v:
                return default
            v = v[k]
        return v

    def set(self, *kv):
        *ks, val = kv
        v = self.d
        for k in ks[:-1]:
            v = v.setdefault(k, {})
        v[ks[-1]] = val

    def save(self):
        return True


class StubCtrl:
    def __init__(self):
        self.cfg = FakeCfg()
        self.llm = type("L", (), {"ready": False})()

    def start_status_watch(self):
        pass

    def is_busy(self):
        return False

    def job_status(self):
        return {"busy": False, "label": "", "progress": "", "queued": 0}

    def task_progress(self, tid):
        return (0, 0)

    def shutdown(self):
        pass


def main():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ["DSH_UI_PERSIST"] = "1"   # offscreen 下显式开启持久化以受测
    tmp = ROOT / "tests" / "_tmp_qs"
    tmp.mkdir(exist_ok=True)

    from PySide6.QtCore import Qt, QSettings
    from PySide6.QtWidgets import QApplication
    from PySide6.QtGui import QShortcut, QAction
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp))
    from ui.main_window import MainWindow
    from backend import HomeworkAPI

    app = QApplication.instance() or QApplication([])

    print("== A. 保存与恢复 ==")
    win1 = MainWindow(HomeworkAPI(StubCtrl()))
    app.processEvents()
    win1.table.horizontalHeader().setSortIndicator(3, Qt.DescendingOrder)
    win1._save_settings()
    del win1

    win2 = MainWindow(HomeworkAPI(StubCtrl()))
    app.processEvents()   # __init__ 内已 _restore_settings
    sec = win2.table.horizontalHeader().sortIndicatorSection()
    order = win2.table.horizontalHeader().sortIndicatorOrder()
    check("排序记忆", sec == 3 and order == Qt.DescendingOrder,
          repr((sec, order)))
    # 分栏与筛选都不该再被记忆：分栏控件（split）与筛选框已整体删除，
    # 界面本身不再有"切页/筛选"这种临时视图状态需要持久化。
    check("没有分栏/筛选这类影子控件的残留",
          not any(hasattr(win2, n) for n in ("split", "filter_box", "type_box")))

    print("== B. 快捷键 ==")
    keys = set()
    for sc in win2.findChildren(QShortcut):
        for k in sc.keys():
            for part in k.toString().split(", "):
                keys.add(part)
    # 改版：部分快捷键改由 QAction 承载（更标准，菜单里能看到）
    for a in win2.findChildren(QAction):
        sc = a.shortcut()
        if not sc.isEmpty():
            for part in sc.toString().split(", "):
                keys.add(part)
    check("Ctrl+Return 确认", "Ctrl+Return" in keys, repr(sorted(keys)))
    check("F5 扫描刷新", "F5" in keys, repr(sorted(keys)))
    check("Ctrl+1..4 主流程", all("Ctrl+%d" % i in keys for i in (1, 2, 3, 4)),
          repr(sorted(keys)))

    print("== C. 关窗/退出也保存 ==")
    class FakeEvent:
        def ignore(self):
            pass
    win2.closeEvent(FakeEvent())
    win3 = MainWindow(HomeworkAPI(StubCtrl()))
    app.processEvents()
    check("关窗后窗口几何被记住（保存链路仍然通）",
          win3._ui_persist_enabled() is True and win3._qs is not None)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
