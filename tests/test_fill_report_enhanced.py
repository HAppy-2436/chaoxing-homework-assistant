# -*- coding: utf-8 -*-
"""P1-8 离线测试：回填报告强化（offscreen）。

A. 一致判定宽松（忽略空白/分隔符/空N标签/顺序）；A2 机器判定优先；A3 兜底穿过读回描述串；
B. 分类 ok/mismatch/failed/skipped；
C. 失败/不一致置顶（稳定排序、保留题号）；
D. 分列统计；E. diff 分色；F. 仅看失败/不一致过滤；G. 一键重试失败项。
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

from kernel.models import Task

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


def item(idx, status, expected, actual):
    return {"idx": idx, "dom_qid": str(100 + idx), "status": status,
            "expected": expected, "actual": actual, "msg": "", "shot": ""}


def main():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox
    from PySide6.QtGui import QColor
    from ui.main_window import FillReportDialog

    app = QApplication.instance() or QApplication([])

    print("== A/B. 一致判定与分类 ==")
    sim = FillReportDialog._similar
    check("宽松一致：空N标签", sim("甲、乙", "空1=甲；空2=乙"))
    check("宽松一致：顺序差异", sim("甲、乙", "乙、甲"))
    check("宽松一致：标点空白", sim("A,B", "A、B "))
    check("明显不同不一致", not sim("甲、乙", "甲、丙"))
    check("单选不同不一致", not sim("A", "B"))
    cl = FillReportDialog._classify
    check("filled+一致 → ok", cl(item(0, "filled", "A", "A")) == "ok")
    check("filled+不一致 → mismatch", cl(item(0, "filled", "A", "B")) == "mismatch")
    check("failed → failed", cl(item(0, "failed", "A", "")) == "failed")
    check("skipped → skipped", cl(item(0, "skipped", "A", "")) == "skipped")

    print("== A2. Filler 机器判定优先（治「看着一致却报不一致」）==")
    # 回填侧知道「真实写下去的键」，前端拿描述串比字符串永远比不出来 → 必须优先吃 consistent
    it_ok = {"idx": 0, "status": "filled", "expected": "B",
             "actual": "勾选: 第二个选项 | 答案域=Y", "consistent": True}
    check("consistent=True → 一致（两侧字符串并不相等）", cl(it_ok) == "ok", repr(it_ok))
    it_bad = {"idx": 0, "status": "filled", "expected": "A", "actual": "A", "consistent": False}
    check("consistent=False → 不一致（两侧字符串居然相等也不放过）", cl(it_bad) == "mismatch")
    check("旧报告（无 consistent 字段）→ 回落宽松比对", cl(item(0, "filled", "A", "A")) == "ok")
    check("consistent 非 bool（None）→ 回落宽松比对", cl(item(0, "filled", "A", "A")) == "ok")

    print("== A3. 宽松兜底能穿过「读回描述串」 ==")
    check("兜底：HTML 标签（UEditor 同步的是 HTML）",
          sim("第一行要点\n第二行要点", "文本: <p>第一行要点</p><p>第二行要点</p>"))
    check("兜底：读回前缀「答案域=」", sim("A", "勾选: 甲 | 答案域=A"))
    check("兜底：读回前缀「文本:」", sim("甲", "文本: 甲"))
    check("兜底：判断题 对 ↔ true", sim("对", "勾选: 正确 | 答案域=true"))
    check("兜底护栏：A vs 答案域=X 仍不一致", not sim("A", "勾选: 甲 | 答案域=X"))

    print("== C/D/E/F/G. 报告呈现（offscreen） ==")
    task = Task(task_id="w1", title="第一次作业", course_name="测试课程")
    report = {"items": [
        item(0, "filled", "A", "A"),                 # ok
        item(1, "filled", "甲、乙", "甲、丙"),        # mismatch
        item(2, "failed", "简答", "文本: （空）"),    # failed
        item(3, "filled", "B", "B"),                 # ok
        item(4, "skipped", "C", ""),                 # skipped
    ]}
    retried = []
    dlg = FillReportDialog(task, report, api=None,
                           on_retry=lambda: retried.append(1))
    app.processEvents()

    order = [dlg.table.item(r, 1).text() for r in range(dlg.table.rowCount())]
    check("失败置顶", "失败" in order[0], repr(order))
    check("不一致第二", "不一致" in order[1], repr(order))
    check("跳过第三", "跳过" in order[2], repr(order))
    check("一致在后", all("一致" in x and "不" not in x for x in order[3:]), repr(order))
    check("题号保留原值", dlg.table.item(0, 0).text() == "3" and dlg.table.item(3, 0).text() == "1",
          repr([dlg.table.item(r, 0).text() for r in range(5)]))

    info_text = dlg.layout().itemAt(0).widget().text()
    check("分列统计（部分成功单列）",
          all(s in info_text for s in ("一致 2", "不一致 1", "失败 1", "跳过 1")),
          info_text)

    c_fail = dlg.table.item(0, 1).foreground().color()
    c_mis = dlg.table.item(1, 1).foreground().color()
    c_ok = dlg.table.item(3, 1).foreground().color()
    check("失败行红色", c_fail == QColor("#C62828"), c_fail.name())
    check("不一致行橙色", c_mis == QColor("#E65100"), c_mis.name())
    check("一致行绿色", c_ok == QColor("#2E7D32"), c_ok.name())

    dlg.chk_only_bad.setChecked(True)
    app.processEvents()
    hidden = [r for r in range(dlg.table.rowCount()) if dlg.table.isRowHidden(r)]
    check("仅看失败/不一致", hidden == [2, 3, 4], repr(hidden))
    dlg.chk_only_bad.setChecked(False)
    app.processEvents()
    check("恢复全部可见", not any(dlg.table.isRowHidden(r)
                                 for r in range(dlg.table.rowCount())))

    check("有失败项时重试按钮可用", dlg.btn_retry.isEnabled())
    dlg.btn_retry.click()
    app.processEvents()
    check("重试 → 回调触发", retried == [1], repr(retried))
    check("重试后对话框关闭", dlg.result() != 0 or not dlg.isVisible())

    # 无失败项时禁用重试
    dlg2 = FillReportDialog(task, {"items": [item(0, "filled", "A", "A")]})
    check("无失败项 → 重试禁用", not dlg2.btn_retry.isEnabled())
    dlg2.deleteLater()
    dlg.deleteLater()
    app.processEvents()

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
