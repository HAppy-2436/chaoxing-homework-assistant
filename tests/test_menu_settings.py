# -*- coding: utf-8 -*-
"""右键菜单的两个行为契约（offscreen）：

A. 手动指定类型 —— 一键生效、落库、并且**不会被下次自动识别覆盖**；
B. 步骤配置 —— 菜单里点一下就落到配置并持久化；
C. 安全底线 —— 步骤配置里**不许**出现"跳过提交确认"这类放宽不可逆操作的开关。

C 是刻意加的：`fill_task(confirm_overwrite=True)` 会同时跳过
「页面已有作答」的询问 **和**「提交确认框」。曾有人（我）差点把
"回填时直接覆盖"接到这个参数上，那等于把不可逆操作静默放宽。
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
        self.d = {"solver": {}, "humanize": {}, "reminder": {"rules": [{"notify_hours": [24]}]}}
        self.saves = 0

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
        self.saves += 1
        return True


class _FakeDb:
    """门面的 set_task_extra 走的是 `_ctrl.db.upsert_task(...)`，桩要按这个来。"""

    def __init__(self, sink):
        self.sink = sink

    def upsert_task(self, row, only=None):
        self.sink.append((str(row.get("task_id")), dict(row.get("extra") or {})))

    def kv_get(self, k, default=None):
        return default

    def kv_set(self, k, v):
        return True


class StubCtrl:
    """记得住 extra 写入的最小后端替身。

    注意替身要贴着**门面实际调用的路径**做：
      · 分类走 `_ctrl.classifier.classify_task`（不是 `_ctrl.classify_task`）
      · extra 落库走 `_ctrl.db.upsert_task`（不是 `_ctrl.set_task_extra`）
    """

    def __init__(self):
        from types import SimpleNamespace
        from plugins.classifier.service import Classifier
        self.cfg = FakeCfg()
        self.llm = SimpleNamespace(ready=False)
        self.classifier = Classifier()
        self.hz = SimpleNamespace(cfg=None, target_accuracy=1.0)
        self.writes = []
        self.db = _FakeDb(self.writes)

    def start_status_watch(self):
        pass

    def save_config(self):
        self.cfg.save()

    def is_busy(self):
        return False

    def job_status(self):
        return {"busy": False, "label": "", "progress": "", "queued": 0}

    def task_progress(self, task_id):
        return (0, 0)

    def cancel(self):
        return 0

    def load_cached_tasks(self):
        return []

    def list_materials(self, task):
        return []


def main():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from backend import HomeworkAPI
    from kernel.models import Task, TaskType, TaskStatus
    from ui.main_window import MainWindow

    stub = StubCtrl()
    win = MainWindow(HomeworkAPI(stub))
    app.processEvents()

    def mk(tid, title, tt=TaskType.UNKNOWN, extra=None):
        t = Task(task_id=tid, course_name="课", title=title, task_type=tt,
                 status=TaskStatus.NOT_STARTED)
        t.extra = dict(extra or {})
        t.stage = ""
        return t

    print("== A. 手动指定类型 ==")
    t = mk("M1", "新建作业20260921")
    win._set_task_type(t, TaskType.LAB_REPORT)
    check("任务对象类型立即变", t.task_type == TaskType.LAB_REPORT, t.task_type)
    check("落库写入 manual_type", stub.writes and stub.writes[-1][1].get("manual_type") == "lab_report",
          stub.writes[-1:])
    check("界面显示的是新类型", win._task_type(t) == TaskType.LAB_REPORT, win._task_type(t))

    # 关键：自动识别不得覆盖手动指定（classifier 把 manual_type 当最高优先级）
    from plugins.classifier.service import Classifier
    guess = Classifier().classify_task(t)
    check("自动识别不会覆盖手动指定", guess == TaskType.LAB_REPORT, guess)

    # 换成别的类型也要立刻跟随
    win._set_task_type(t, TaskType.EXAM)
    check("再次改类型也生效", win._task_type(t) == TaskType.EXAM, win._task_type(t))
    win._set_task_type(t, TaskType.UNKNOWN)
    check("能改回『未知』", win._task_type(t) == TaskType.UNKNOWN, win._task_type(t))

    print("== B. 步骤配置：点一下即改并落盘 ==")
    win._apply_step_option("skip_uncertain", False)
    check("不确定的题 → 也让 AI 答",
          stub.cfg.get("solver", "skip_on_uncertain", default=None) is False,
          stub.cfg.get("solver", "skip_on_uncertain", default=None))
    win._apply_step_option("recheck", False)
    check("复答校验 → 关",
          stub.cfg.get("solver", "recheck", default=None) is False)
    win._apply_step_option("review", False)
    check("提交前审查 → 关",
          stub.cfg.get("solver", "review_before_submit", default=None) is False)
    win._apply_step_option("fill_omit", False)
    check("填空留空 → 关",
          stub.cfg.get("humanize", "fill_allow_omit", default=None) is False)
    before = stub.cfg.saves
    win._apply_step_option("accuracy", 0.85)
    check("目标正确率 → 85%",
          abs(float(stub.cfg.get("humanize", "target_accuracy", default=0)) - 0.85) < 1e-9,
          stub.cfg.get("humanize", "target_accuracy", default=None))
    check("正确率也落盘", stub.cfg.saves > before, stub.cfg.saves)
    check("每个开关都落了盘（4 个布尔 + 1 次正确率）", stub.cfg.saves >= 5, stub.cfg.saves)

    print("== C. 安全底线：不许放宽不可逆操作 ==")
    # 把菜单里所有「步骤配置」项的文案抓出来，确认没有"跳过提交确认/直接覆盖"之类
    menu, handlers = win.build_task_context_menu(mk("S1", "选择题作业", TaskType.CHOICE))
    texts = []
    for a in menu.actions():
        if a.menu() is None:
            continue
        for sub in a.menu().actions():
            texts.append(sub.text())
            if sub.menu() is not None:
                texts += [x.text() for x in sub.menu().actions() if not x.isSeparator()]
    joined = " ".join(texts)
    check("没有『跳过提交确认』类选项",
          not any(k in joined for k in ("跳过提交确认", "不确认", "直接提交")), texts)
    check("没有『直接覆盖已有作答』类选项",
          "直接覆盖" not in joined, [x for x in texts if "覆盖" in x])
    check("回填相关只给非破坏性开关（填空留空）",
          any("填空不确定" in x for x in texts), texts)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
