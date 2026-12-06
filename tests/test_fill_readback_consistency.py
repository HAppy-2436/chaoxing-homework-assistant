# -*- coding: utf-8 -*-
"""离线测试：回填「一致判定」的机器口径（不联网、不起浏览器）。

用户症状：回填报告几乎每题都写「不一致」，但看截图/浏览器里的答案是对的。

根因：
  ① 报告前端拿 `actual`（人读描述串：`勾选: … | 答案域=Y`、`文本: <p>…</p>`、
     `空1=…；空2=…`）去和 `expected`（纯值）整串比 → 必然不一致；
  ② 选项乱序时「期望答案」是显示字母（B）、页面存的是 data 键（Y），
     字符串比对永远判不出；
  ③ choice 读回用 `document.querySelectorAll` 全局找高亮 → 每题读回整页勾选。

修法：回填侧（Filler）用「真正写下去的键 / 值」和读回数据做机器判定，
报告侧优先吃 `item["consistent"]`，旧报告才回落宽松串比对。

本文件覆盖不依赖浏览器的部分（HTML 归一、各题型判定、格式化、前端分类）；
真实 DOM 路径见 `tests/test_filler_offline.py` 与
`tools/repro/_verify_fill_readback_consistency.py`。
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

from plugins.filler.service import (          # noqa: E402
    Filler, _landed, _plain_text, _tight,
)

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


def main() -> int:
    f = Filler(None, None, {})

    print("== 1. HTML 归一（UEditor 往隐藏域同步的是 HTML）==")
    check("剥标签", _plain_text("<p>牛顿</p>") == " 牛顿 " or _plain_text("<p>牛顿</p>").strip() == "牛顿",
          repr(_plain_text("<p>牛顿</p>")))
    check("紧致归一：标签+空白都不算差异", _tight("<p>第一行</p><p>第二行</p>") == "第一行第二行",
          repr(_tight("<p>第一行</p><p>第二行</p>")))
    check("解实体 &nbsp;", _tight("甲&nbsp;乙") == "甲乙", repr(_tight("甲&nbsp;乙")))
    check("期望内容确实落在页面读回里", _landed("牛顿", "<p>牛顿</p>"))
    check("页面缺内容 → 不落地", not _landed("牛顿", "<p>莱布尼茨</p>"))
    check("空期望不算落地", not _landed("", "<p>x</p>"))

    print("== 2. 选择题：显示字母 ↔ data 键乱序也能判对 ==")
    # 期望答案 B（显示字母），_fill_choice 真正写下去的是 data 键 Y
    check("键一致 → True", f._judge_consistent("choice", "B", "Y", {"field": "Y"}) is True)
    check("多选顺序被页面重排 → True（按字符集）",
          f._judge_consistent("choice", ["A", "C"], "PR", {"field": "RP"}) is True)
    check("判断 true → True", f._judge_consistent("choice", True, "true", {"field": "true"}) is True)
    check("页面域为空 → False", f._judge_consistent("choice", "B", "Y", {"field": ""}) is False)
    check("页面域是别的键 → False", f._judge_consistent("choice", "B", "Y", {"field": "X"}) is False)
    check("拿不到写入键 → None（交给前端兜底）",
          f._judge_consistent("choice", "B", None, {"field": "Y"}) is None)
    check("没有读回数据 → None", f._judge_consistent("choice", "B", "Y", {}) is None)

    print("== 3. 填空/简答：HTML 与换行差异不算不一致 ==")
    data_bl = {"blanks": ["<p>牛顿</p>", "莱布尼茨"]}
    check("两空都落地 → True", f._judge_consistent("blanks", ["牛顿", "莱布尼茨"], None, data_bl) is True)
    check("只落一空 → False", f._judge_consistent("blanks", ["牛顿", "图灵"], None, data_bl) is False)
    check("空答案 → None", f._judge_consistent("blanks", ["", ""], None, data_bl) is None)
    check("简答 HTML 字段 → True",
          f._judge_consistent("editor", "第一行要点\n第二行要点", None,
                             {"field": "<p>第一行要点</p><p>第二行要点</p>"}) is True)
    check("简答只写进去一半 → False",
          f._judge_consistent("editor", "第一行要点\n第二行要点", None,
                              {"field": "<p>第一行要点</p>"}) is False)

    print("== 4. 「页面实际」描述串格式（前端兜底比对要穿过它）==")
    check("choice 描述带前缀",
          Filler._format_actual({"field": "Y", "checked": ["B 第二个选项"]}, "choice")
          == "勾选: B 第二个选项 | 答案域=Y")
    check("choice 无高亮也如实说",
          Filler._format_actual({"field": "Y", "checked": []}, "choice")
          == "勾选: （无高亮） | 答案域=Y")
    check("editor 描述带「文本:」前缀",
          Filler._format_actual({"field": "答案"}, "editor") == "文本: 答案")

    print("== 5. 前端分类：机器判定优先、旧报告回落 ==")
    from PySide6.QtWidgets import QApplication
    from ui.fill_report import FillReportDialog
    app = QApplication.instance() or QApplication([])   # noqa: F841

    cl, sim = FillReportDialog._classify, FillReportDialog._similar
    check("consumes consistent=True",
          cl({"status": "filled", "expected": "B", "actual": "勾选: x | 答案域=Y",
              "consistent": True}) == "ok")
    check("consumes consistent=False",
          cl({"status": "filled", "expected": "A", "actual": "A", "consistent": False}) == "mismatch")
    check("旧报告（无 consistent）仍宽松判一致", cl({"status": "filled", "expected": "A", "actual": "答案域=A"}) == "ok")
    check("failed/skipped 不受影响",
          cl({"status": "failed", "expected": "A", "actual": ""}) == "failed"
          and cl({"status": "skipped", "expected": "A", "actual": ""}) == "skipped")
    check("真不一致仍然是 mismatch", cl({"status": "filled", "expected": "A", "actual": "答案域=X"}) == "mismatch")
    check("兜底穿过 HTML", sim("甲\n乙", "文本: <p>甲</p><p>乙</p>"))

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
