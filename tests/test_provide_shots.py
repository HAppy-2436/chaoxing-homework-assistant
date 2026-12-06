# -*- coding: utf-8 -*-
"""「③ 提供实验结果图片…」回归（报告型第 3 步）。

背景（2026-10-11 策略调整）：报告型作业改成"程序只指导、人工做实验"，
第 3 步是**向用户索要实验结果图片**。这条链路允许随时补图——做实验时漏截一张、
过两天才想起来、实验在别的机器上做的——所以它必须和向导最后一步**共用同一落库口径**，
两条路可以任意穿插而不互相覆盖。

本文件锁的就是这个口径与几个"不能说谎"的行为：

A. 新图在前、旧图保留、其它 extra 键不动（与向导的合并语义一致）；
B. 重复图去重且保序（同一张选两次不能进报告两次）；
C. 落库用**传入的那条作业**的 task_id（不是 _current_task——防"勾了 A 行、图挂到 A 上"）；
D. **不写 `experiment_done`**：这条路只加图，不替用户宣告"实验做完了"；
E. 取消选择 = 什么都不写；
F. 项目内绝对路径存成相对路径（可迁移）；
G. 写库失败：如实报错，且**内存里不留假数据**（不能出现"界面有图、库里没有"）。
"""
from __future__ import annotations
import os
import sys
import pathlib
import shutil
import tempfile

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
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)) if detail and not cond else ""))


def main():
    from PySide6.QtWidgets import QApplication, QFileDialog
    app = QApplication.instance() or QApplication([])

    from backend import HomeworkAPI
    from plugins.controller.service import Controller
    from ui.main_window import MainWindow
    from kernel.models import Task, TaskStatus

    ctrl = Controller()
    api = HomeworkAPI(ctrl)
    win = MainWindow(api)

    # 记录落库调用；`set_task_extra` 里再走真实实现（要保证真的能存）
    written = []
    real_set = api.set_task_extra

    def spy_set(tid, extra, **kw):
        written.append((str(tid), dict(extra)))
        return real_set(tid, extra, **kw)
    api.set_task_extra = spy_set

    done_sig, finish_sig = [], []
    win.bus.done.connect(lambda ok, msg: done_sig.append((ok, str(msg))))
    win.bus.finish.connect(lambda *a: finish_sig.append(a))

    def mk(extra=None):
        t = Task(task_id="SHOT1", title="第三次(Ethernet)实践报告",
                 course_name="计算机网络实践", status=TaskStatus.NOT_STARTED)
        t.extra = dict(extra or {})
        t.stage = ""
        return t

    old_fd = QFileDialog.getOpenFileNames
    picks = {"v": ["a.png", "b.png"]}
    QFileDialog.getOpenFileNames = staticmethod(lambda *a, **k: (list(picks["v"]), ""))

    try:
        print("== A. 合并语义：新图在前、旧图保留、其它键不动 ==")
        t = mk({"result_shots": ["old.png"], "keep_me": 1, "materials": "素材"})
        win._m_provide_result_shots(t)
        check("新图在前 + 旧图保留",
              (t.extra or {}).get("result_shots") == ["a.png", "b.png", "old.png"],
              t.extra.get("result_shots"))
        check("其它 extra 键不丢", t.extra.get("keep_me") == 1
              and t.extra.get("materials") == "素材", t.extra)
        check("落库用的是传入作业的 task_id",
              written and written[-1][0] == "SHOT1", written[-1:])
        check("落库内容与内存一致",
              written and written[-1][1].get("result_shots")
              == ["a.png", "b.png", "old.png"], written[-1:])
        check("提示里给了下一步（生成报告）",
              finish_sig and "生成报告" in str(finish_sig[-1]), finish_sig[-1:])

        print("== B. 重复图去重且保序 ==")
        t2 = mk({"result_shots": ["b.png", "old.png"]})
        win._m_provide_result_shots(t2)
        check("同一张图不重复入库",
              (t2.extra or {}).get("result_shots") == ["a.png", "b.png", "old.png"],
              t2.extra.get("result_shots"))

        print("== D. 不写 experiment_done（只加图，不宣告实验做完）==")
        check("没有 experiment_done", "experiment_done" not in (t.extra or {}), t.extra)
        check("也没有 experiment_skipped",
              "experiment_skipped" not in (t.extra or {}), t.extra)

        print("== C. 未传作业时退回当前选中行（齿轮/旧入口兼容）==")
        win._tasks = [mk()]
        win._reload_table()
        win.table.setCurrentCell(0, 0)
        win._on_select()
        app.processEvents()
        n_before = len(written)
        win._m_provide_result_shots()           # 不传 t
        check("不传 t 也能落到当前行", len(written) == n_before + 1, len(written) - n_before)

        print("== E. 取消选择 = 什么都不写 ==")
        picks["v"] = []
        t3 = mk({"result_shots": ["keep.png"]})
        n1 = len(written)
        win._m_provide_result_shots(t3)
        check("没有落库调用", len(written) == n1, len(written) - n1)
        check("内存也没变", (t3.extra or {}).get("result_shots") == ["keep.png"],
              t3.extra.get("result_shots"))

        print("== F. 项目内绝对路径 → 存相对路径（可迁移）==")
        tmp_dir = pathlib.Path(tempfile.mkdtemp(prefix="shots_", dir=str(ROOT / "data")))
        try:
            p = tmp_dir / "shot_inside.png"
            p.write_bytes(b"x")
            picks["v"] = [str(p)]
            t4 = mk()
            win._m_provide_result_shots(t4)
            got = (t4.extra or {}).get("result_shots") or []
            check("存的是相对 BASE_DIR 的路径（不含盘符/绝对前缀）",
                  got and not os.path.isabs(got[0]) and got[0].startswith("data/"), got)
            from plugins.storage.service import to_abs
            check("读回来能还原成原文件", bool(got) and os.path.exists(to_abs(got[0])),
                  to_abs(got[0]) if got else "")
        finally:
            shutil.rmtree(str(tmp_dir), ignore_errors=True)

        print("== G. 写库失败：如实报错，且内存不留假数据 ==")
        def boom(tid, extra, **kw):
            raise RuntimeError("磁盘满了")
        api.set_task_extra = boom
        picks["v"] = ["new.png"]
        t5 = mk({"result_shots": ["old.png"]})
        done_sig.clear()
        win._m_provide_result_shots(t5)
        check("明确报失败（不静默）",
              done_sig and done_sig[-1][0] is False
              and "失败" in done_sig[-1][1], done_sig[-1:])
        check("内存里没有留下假数据（仍是旧值）",
              (t5.extra or {}).get("result_shots") == ["old.png"],
              t5.extra.get("result_shots"))
        api.set_task_extra = spy_set
    finally:
        QFileDialog.getOpenFileNames = old_fd

    try:
        ctrl.shutdown()
    except Exception:
        pass

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + " / ".join(FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
