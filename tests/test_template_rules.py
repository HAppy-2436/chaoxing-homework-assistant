# -*- coding: utf-8 -*-
"""报告模板规则回归：把模板挂到「课程 + 实验序号/关键词」。

锁住的是用户的实际场景与旧实现的坑：
A. 两门课各一个模板 —— 各自命中，不串；
B. 同一门课的多次作业用不同模板（按序号/关键词）；
C. 优先级：具体规则 > 课程兜底 > 全局通用；
D. 命不中时**明说**（kind=none / 规则指向的文件不存在报 warn），
   绝不静默套一份别的模板 —— 这是旧实现最坑的地方。
"""
from __future__ import annotations
import pathlib
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from plugins.lab_report.rules import (                                # noqa: E402
    _course_score, _match_score, load_rules, match_rule)

PASS, FAIL = [], []


def check(name: str, cond: bool, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)) if detail and not cond else ""))


def mk_lib(text: str = "") -> pathlib.Path:
    d = pathlib.Path(tempfile.mkdtemp(prefix="tplrules_"))
    if text:
        (d / "rules.yaml").write_text(text, encoding="utf-8")
    return d


RULES_YAML = """
rules:
  - course: 计算机网络
    match: "实验一|第一次|lab1"
    template: 计网-实验一范本.docx
  - course: 计算机网络
    match: "*"
    template: 计网-通用.docx
  - course: 计算机网络实验
    match: "*"
    template: 计网实验-通用.docx
  - owner: 通用
    template: 通用.docx
"""


def test_load():
    print("\nA. 规则文件加载")
    d = mk_lib(RULES_YAML)
    rules, errs = load_rules(str(d))
    check("四类规则都读出来", len(rules) == 4 and not errs, (len(rules), errs))
    check("缺文件不是错误", load_rules(str(mk_lib())) == ([], []))
    rules2, errs2 = load_rules(str(mk_lib("rules:\n  - course: X\n    template: ''\n"
                                          "  - template: Y.docx\n"
                                          "  - course: Z\n    template: z.docx\n")))
    check("缺 template 的条目被跳过并报错", len(rules2) == 1 and len(errs2) == 2,
          (rules2, errs2))
    rules3, errs3 = load_rules(str(mk_lib("rules: {")))
    check("结构非法如实报错", rules3 == [] and errs3, errs3)
    _, errs4 = load_rules(str(mk_lib("rules:\n  - 不是映射\n")))
    check("非映射条目被跳过", len(errs4) == 1, errs4)


def test_matching():
    print("\nB. 匹配：序号/关键词/通配")
    check("关键词命中", _match_score("实验一|第一次|lab1", "计算机网络", "实验一 抓包") > 0)
    check("关键词不命中", _match_score("实验一", "计算机网络", "第三次作业") < 0)
    check("通配符命中但分数低于具体关键词",
          _match_score("*", "计算机网络", "实验一") <
          _match_score("实验一", "计算机网络", "实验一"))
    check("序号 match 命中", _match_score({"seq": 2}, "", "第二次实验") > 0)
    check("序号 match 不命中同号", _match_score({"seq": 3}, "", "第二次实验") < 0)
    check("课程名相等分更高",
          _course_score("计算机网络", "计算机网络") >
          _course_score("计算机", "计算机网络"))
    check("课程不相关返回 -1", _course_score("物理", "计算机网络") < 0)
    check("归一化：去空格/括号", _course_score("计算机 网络", "计算机网络（2026）") == 40)


def test_priority():
    print("\nC. 优先级与不串课")
    d = mk_lib(RULES_YAML)
    rules, _ = load_rules(str(d))
    resolve = lambda ref: "/lib/" + ref          # noqa: E731

    h = match_rule(rules, "计算机网络", "第一次实验报告", resolve)
    check("具体规则胜过课程兜底",
          h["kind"] == "rule" and h["template"] == "计网-实验一范本.docx", h)
    h2 = match_rule(rules, "计算机网络", "期末大作业", resolve)
    check("无具体命中时用本课程兜底",
          h2["kind"] == "course" and h2["template"] == "计网-通用.docx", h2)
    h3 = match_rule(rules, "计算机网络实验", "第一次实验报告", resolve)
    check("课程不串：实验课用自己的模板",
          h3["template"] == "计网实验-通用.docx", h3)
    h4 = match_rule(rules, "线性代数", "作业三", resolve)
    check("都不命中时退全局通用",
          h4["kind"] == "generic" and h4["template"] == "通用.docx", h4)

    # 同课多次作业用不同模板
    d2 = mk_lib("""
rules:
  - course: 计算机网络
    match: {seq: 1}
    template: 第一次.docx
  - course: 计算机网络
    match: {seq: 2}
    template: 第二次.docx
""")
    r2, _ = load_rules(str(d2))
    check("同课第 1 次用第 1 份",
          match_rule(r2, "计算机网络", "实验一 协议层", resolve)["template"] == "第一次.docx")
    check("同课第 2 次用第 2 份",
          match_rule(r2, "计算机网络", "实验二 TCP", resolve)["template"] == "第二次.docx")


def test_no_silent_fallback():
    print("\nD. 不做静默降级")
    d = mk_lib(RULES_YAML)

    def resolve_missing(ref):
        return ""      # 模拟"规则写了但文件不在库里"

    rules, _ = load_rules(str(d))
    h = match_rule(rules, "计算机网络", "第一次实验报告", resolve_missing)
    check("规则命中但文件缺失：给出 warn", bool(h["warn"]) and h["path"] == "", h)
    check("文件缺失时不去套别的模板", h["template"] == "计网-实验一范本.docx", h)

    rules_none, _ = load_rules(str(mk_lib("rules:\n  - course: 物理\n    template: p.docx\n")))
    h2 = match_rule(rules_none, "计算机网络", "第一次", lambda r: "/x/" + r)
    check("课程都不匹配且无通用规则 → kind=none",
          h2["kind"] == "none" and h2["path"] == "", h2)


def test_controller_integration():
    print("\nE. Controller 接入：显式指定 > 课程规则")
    from kernel.config import AppConfig
    from kernel.db import Database
    from plugins.controller.service import Controller

    d = mk_lib(RULES_YAML)
    for f in ("计网-实验一范本.docx", "计网-通用.docx", "计网实验-通用.docx", "通用.docx"):
        (d / f).write_bytes(b"PK\x03\x04 fake")
    explicit = d / "手动指定.docx"
    explicit.write_bytes(b"PK\x03\x04 fake")

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="tplctl_"))
    c = Controller(app=None)
    c.cfg = AppConfig(raw={}, path=tmp / "config.yaml")
    c.db = Database(str(tmp / "app.db"))
    c._scopes_svc = None
    orig = Controller._template_lib_dir
    Controller._template_lib_dir = staticmethod(lambda: str(d))
    try:
        class T:
            task_id = "t1"
            title = "第一次实验报告"
            course_id = "C1"
            course_name = "计算机网络"
            extra = {}

        t = T()
        got = c._find_template(t)
        check("按课程规则命中具体模板",
              got.endswith("计网-实验一范本.docx"), got)
        check("命中来源可解释", "规则" in c._template_note(), c._template_note())

        class T2(T):
            title = "期末大作业"
        got2 = c._find_template(T2())
        check("无具体命中时用课程兜底",
              got2.endswith("计网-通用.docx"), got2)

        # 显式指定优先于规则
        c.scopes.set_task_value(t, ("lab_report", "template"), str(explicit))
        got3 = c._find_template(t)
        check("显式指定压过课程规则", got3 == str(explicit), got3)

        # 显式指定清掉 → 回到规则
        c.scopes.clear_task_value(t, ("lab_report", "template"))
        check("清除后回到规则", c._find_template(t).endswith("计网-实验一范本.docx"))

        # 没有可用模板时如实说明：
        # 有用户**显式配置**的 owner:通用 规则 → 用它（那是用户自己的选择，不是静默兜底）
        class T3(T):
            course_name = "线性代数"
            title = "作业三"
            task_id = "t3"
        got4 = c._find_template(T3())
        check("不匹配任何课程时用用户配的全局通用规则",
              got4.endswith("通用.docx"), got4)

        # 库里连通用规则都没有 → 返回空并说明，绝不乱套一份别的模板
        d2 = mk_lib("rules:\n  - course: 物理\n    template: p.docx\n")
        (d2 / "p.docx").write_bytes(b"PK\x03\x04 fake")
        Controller._template_lib_dir = staticmethod(lambda: str(d2))
        got5 = c._find_template(T3())
        check("连兜底规则都没有时返回空而不是乱套模板", got5 == "", got5)
        check("并给出可读说明", "未匹配到报告模板" in c._template_note(), c._template_note())
    finally:
        Controller._template_lib_dir = orig


def main():
    test_load()
    test_matching()
    test_priority()
    test_no_silent_fallback()
    test_controller_integration()

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + "、".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
