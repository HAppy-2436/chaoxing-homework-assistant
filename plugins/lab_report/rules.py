# -*- coding: utf-8 -*-
"""报告模板的**显式规则**：把模板挂到「课程 + 实验序号/关键词」。

## 为什么要有规则

旧的模板选择是"文件名与『课程名+标题』的最长公共子串 ≥2 字，命不中退通用"。
于是用户的实际场景（两门课各要一个报告模板，每门课还有多次作业）没法表达：

- 两门课各一个模板 → 文件名必须互相避开，稍一改名就串；
- 同一门课的第一次/第二次作业用不同模板 → 完全无法表达；
- 命不中时静默套「通用」→ 用户拿到的是错模板，还不知道为什么。

规则文件 `config/templates/rules.yaml`：

```yaml
rules:
  - course: 计算机网络            # 也支持 course_id
    match: "实验一|第一次|lab1"    # 或 {seq: 1}；"*" = 这门课的兜底
    template: 计算机网络实践范本.docx
  - course: 计算机网络
    match: "*"
    template: 计算机网络-通用.docx
  - owner: 通用                   # 全局兜底
    template: 通用.docx
```

匹配顺序：**具体规则 > 课程兜底 > 全局通用**；都命不中时返回 `none`
（调用方据此提示用户指定，而不是静默拿一份错的模板去套）。
"""
from __future__ import annotations

import os
import re
from typing import Callable, Optional

RULES_NAME = "rules.yaml"


def _norm(s: str) -> str:
    """课程名归一化：去空白/括号内容、小写（与 profile / kernel.scopes 同口径）。"""
    s = re.sub(r"[\s\u3000]+", "", str(s or ""))
    s = re.sub(r"[（(][^）)]*[）)]", "", s)
    return s.lower()


def _exp_no(s) -> Optional[int]:
    """作业序号（实验一 / 第2次 / lab3）。复用材料库同一实现，避免两套口径。"""
    try:
        from plugins.materials.service import _exp_no as f
        return f(s)
    except Exception:
        return None


def load_rules(lib_dir: str) -> tuple:
    """读规则文件 → (rules, errors)。文件不存在返回 ([], [])（不是错误）。"""
    path = os.path.join(str(lib_dir or ""), RULES_NAME)
    if not lib_dir or not os.path.exists(path):
        return [], []
    try:
        import yaml
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except Exception as e:
        return [], ["规则文件解析失败（%s）：%s" % (RULES_NAME, str(e)[:80])]
    if not isinstance(data, dict):
        return [], ["%s 顶层应为映射" % RULES_NAME]
    rules = data.get("rules")
    if rules is None:
        return [], []
    if not isinstance(rules, list):
        return [], ["%s 的 rules 应为列表" % RULES_NAME]
    out, errs = [], []
    for i, r in enumerate(rules):
        if not isinstance(r, dict):
            errs.append("第 %d 条规则不是映射，已跳过" % (i + 1))
            continue
        tpl = str(r.get("template") or "").strip()
        if not tpl:
            errs.append("第 %d 条规则缺 template，已跳过" % (i + 1))
            continue
        course = str(r.get("course") or r.get("course_id") or "").strip()
        owner = str(r.get("owner") or "").strip()
        if not course and not owner:
            errs.append("第 %d 条规则既没有 course 也没有 owner，已跳过" % (i + 1))
            continue
        out.append({"course": course, "owner": owner, "template": tpl,
                    "match": r.get("match"), "raw": r})
    return out, errs


def _course_score(rule_course: str, course: str) -> int:
    """规则里的课程与任务课程名的匹配度：相等 40 / 包含 20 / 不匹配 -1。"""
    a, b = _norm(rule_course), _norm(course)
    if not a or not b:
        return -1
    if a == b:
        return 40
    if a in b or b in a:
        return 20
    return -1


def _match_score(match, course: str, title: str) -> int:
    """规则里 match 的命中分：具体关键词 100+长度 / "*" 10 / 未命中 -1。"""
    text = "%s %s" % (course or "", title or "")
    if match is None or match == "":
        return -1
    if isinstance(match, dict):
        # {"seq": 1} —— 按实验/作业序号
        if "seq" in match:
            try:
                want = int(match["seq"])
            except Exception:
                return -1
            got = _exp_no(text)
            return 100 if (got is not None and got == want) else -1
        if "kw" in match:
            match = match["kw"]
        else:
            return -1
    m = str(match).strip()
    if m in ("*", "any", "全部", "任意"):
        return 10
    try:
        if re.search(m, text, re.I):
            return 100 + min(len(m), 40)
    except re.error:
        if m in text:
            return 100 + min(len(m), 40)
    return -1


def match_rule(rules: list, course: str, title: str,
               resolve: Callable[[str], str] | None = None) -> dict:
    """按规则挑模板。→ {kind, template, path, rule, why, warn}

    kind: "rule"=具体规则 / "course"=课程兜底 / "generic"=全局通用 / "none"=没命中。
    `path` 为解析后的真实文件（resolve 回调负责把引用解析成路径）；解析不到时
    `path` 为空且 `warn` 说明原因——**绝不静默降级到别的模板**。
    """
    best = None
    for r in (rules or []):
        owner = str(r.get("owner") or "")
        rcourse = str(r.get("course") or "")
        if owner and not rcourse:
            continue                     # 全局通用单独处理，不参与具体匹配
        if not rcourse:
            continue
        cs = _course_score(rcourse, course)
        if cs < 0:
            continue
        ms = _match_score(r.get("match"), course, title)
        if ms < 0:
            continue
        score = cs * 1000 + ms
        if best is None or score > best[0]:
            best = (score, r)

    def _resolved(ref):
        if resolve is None:
            return ""
        try:
            return str(resolve(ref) or "")
        except Exception:
            return ""

    if best is not None:
        r = best[1]
        kind = "course" if _match_score(r.get("match"), course, title) == 10 else "rule"
        p = _resolved(r["template"])
        return {"kind": kind, "template": r["template"], "path": p, "rule": r,
                "why": "课程规则：%s" % (r.get("course") or ""),
                "warn": "" if p else "规则指向的模板没找到：%s" % r["template"]}

    # 全局通用（owner: 通用）
    for r in (rules or []):
        if str(r.get("owner") or "") and not str(r.get("course") or ""):
            p = _resolved(r["template"])
            return {"kind": "generic", "template": r["template"], "path": p, "rule": r,
                    "why": "规则里的全局通用模板",
                    "warn": "" if p else "通用模板没找到：%s" % r["template"]}
    return {"kind": "none", "template": "", "path": "", "rule": None,
            "why": "没有匹配的规则", "warn": ""}
