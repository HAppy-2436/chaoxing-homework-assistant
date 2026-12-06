# -*- coding: utf-8 -*-
"""右键菜单的**唯一配置表** + 渲染器。

## 为什么要这张表

改之前，菜单是 `build_task_context_menu` 里 270 多行过程式代码：
每个动作"放哪一层、什么条件下出现、什么时候灰"，全都隐含在 `add()` 的调用
顺序和 `if` 分支里。结果是 ——

- 三套组织轴并存：`①②③④`（执行顺序）、`步骤配置`（作用域）、`更多`（没地方放）；
- 顶层 10 项、展开 70 行，其中 3 项在没答案时是纯灰占位；
- 同一件事两个入口（临期提醒 / 类型重新识别 / 报告模板）；
- 加一个新动作只能"找个位置塞"，README 里的分界原则没有落到数据上。

现在：**动作声明一次**（下面这张 `ACTIONS` 表），**布局由规则算出来**（`render`）。

## 两类作业（2026-10-11 定的策略）

作业只分两类，右键菜单也只按这两类组织：

| 类 | 作业形式 | 手动步骤 |
|---|---|---|
| **答题型** | `choice` `fill` `judge` `subjective` `mixed` `exam` | ① 自动作答 ② 核对答案 ③ 回填网页 ④ 回填并提交 |
| **报告型** | `lab_report` `upload` | ① 关联材料 ② 做实验（一步步指导） ③ 提供实验结果图片 ④ 生成报告 ⑤ 上传文档 |

报告型**不再有任何"自动做实验"的入口**：原先的「① 做实验（采集真实数据）…」
和 `更多 → 实验 ▸`（8 个实验定义 + 本机/服务器/自己挑/AI 规划）整块已摘掉。
执行器代码（`experiment/planner.py`、`tshark.py`、`code_exec.py`、`linux_exec.py`、
`reportfacts/runner.py`）**保留**，只是不进菜单。

`unknown` 不强行归类：先「识别这条作业的形式…」；识别出来后类型变了，菜单自动换成那一套。

## 七个槽位（= 一个动作在菜单里的"家"）

| 槽位 | 去哪 | 例子 |
|---|---|---|
| `PRIMARY` | 顶层第一块 | 一键完成 |
| `STEP` | `手动步骤` 子菜单（按**该类**的执行顺序） | 答题：① 自动作答 … ④ 回填并提交／报告：① 关联材料 … ⑤ 上传文档 |
| `TOP` | 顶层单个动作 | 浏览器中打开 |
| `BIN` | `这条作业的设置`（**只对这条作业生效**） | 正确率 / 复答校验 / 清除覆盖 |
| `META` | `类型` | 9 种类型 / 重新识别 |
| `MORE` | `更多`（通用工具与低频项） | 材料 / 实验 / 人工辅助 |
| `ROW` | 最底部行级动作（仅在需要时出现） | 清除本行告警标红 |

## 六条渲染规则

- R1 顶层 ≤ 6 项；`STEP` 一律折叠进子菜单；
- R2 主行动置顶；**不可逆动作（`danger`）不在前两位**；
- R3 `STEP` 子菜单标题带"下一步：xxx"，且把下一步那一项**提到第一项**（其余保持顺序）；
- R4 `BIN` 里的项显示当前值 + 来源（全局/课程/本作业），子菜单标题显示覆盖条数；
- R5 不适用的动作**直接不生成**（按 `types` 过滤），不靠"灰一片"；
- R6 有条件不满足 → 禁用 + tooltip 写原因；这条没有告警时 `ROW` 根本不出现。

## 怎么扩充

- 加**一个动作**：往 `ACTIONS` 里加一条，写好 `slot`/`order`/`types`；
- 加**一批动态项**（实验、模板、课程…）：给 `children` 传一个
  `(win, t, ctx) -> list[Action]` 的 provider —— 渲染器一行都不用动。
  实验清单就是这么接的（`experiment_children` 读 `experiments/*.yaml`）：
  YAML 里加一个实验，右键菜单自动多一项。
"""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtWidgets import QMenu

from kernel.models import TaskType

# ---------- 槽位 ----------
PRIMARY = "primary"
STEP = "step"
TOP = "top"
BIN = "bin"
META = "meta"
MORE = "more"
ROW = "row"

# ---------- 两类作业的"手动步骤" ----------
TYPE_STEPS = {
    # ---- 答题型：作答 → 核对 → 回填 → 提交 ----
    "choice":     ("solve", "check", "fill", "go"),
    "fill":       ("solve", "check", "fill", "go"),
    "judge":      ("solve", "check", "fill", "go"),
    "subjective": ("solve", "check", "fill", "go"),
    "mixed":      ("solve", "check", "fill", "go"),
    "exam":       ("solve", "check", "fill", "go"),
    # ---- 报告类：本程序只做资料进出（2026-12-06 改版），下一步固定是详情窗 ----
    "lab_report": ("detail",),
    "upload":     ("detail",),
    # 还没识别出形式：先识别；识别出来后类型变了，菜单自然换成那一套
    "unknown":    ("classify",),
}

_ONLINE = ("choice", "fill", "judge", "subjective", "mixed", "exam")
_REPORT = ("lab_report", "upload")

# 步骤键 → (文案**不带圈码**, 方法名, tooltip)
# 圈码由 `step_label()` 按"在该类型里的第几步"算 —— 见那里的注释。
STEP_LABELS = {
    "detail":     ("作业详情（下载资料 / 上传报告）…", "_open_report_task_dialog",
                   "查看课程/截止/资料与最近提交；下载资料或上传已完成的报告"),
    "classify":   ("识别这条作业的形式…", "_on_inspect_type",
                   "打开作业页采样，判断是实验报告/选择/填空/上传…"),
    "solve":      ("自动作答", "_on_solve", "调大模型生成答案，保存在本地"),
    "check":      ("核对答案…", "_on_check", "逐题核对/修改答案（图片题会显示原图+OCR）"),
    "fill":       ("回填网页", "_on_fill", "把答案写进超星答题页并存草稿，不提交"),
    "go":         ("回填并提交…", "_on_go", "回填后调用超星原生提交（有二次确认）"),
    "attach":     ("关联材料…", "_on_attach_materials",
                   "把老师的 PPT/Word/PDF/图片关联成报告素材（可多选）"),
    "guide":      ("做实验（一步步指导）…", "_start_experiment_guide",
                   "按老师材料整理出步骤，一步一步告诉你怎么做；最后一步统一收截图"),
    "shots":      ("提供实验结果图片…", "_m_provide_result_shots",
                   "把你做实验时截的图交给程序，生成报告时插进文末（可单独补图）"),
    "report":     ("生成报告…", "_on_report", "按模板生成报告文档"),
    "upload":     ("上传文档…", "_on_submit", "把生成的文档提交到作业"),
}

STEP_MARKS = "①②③④⑤⑥⑦⑧⑨⑩"

# 步骤键的**规范顺序**（只用来定组内排序；实际显示顺序由 `TYPE_STEPS` 决定）
_STEP_ORDER = ("detail", "attach", "classify", "guide", "shots",
               "solve", "check", "fill", "go", "report", "upload")


def _ord(key: str) -> int:
    return 10 * (_STEP_ORDER.index(key) + 1)


def step_label(key: str, tv: str) -> str:
    """步骤文案 = 圈码（按**该类型里的位置**算）+ 名称。

    圈码**不能**写死在 `STEP_LABELS` 里：同一个 `report` 在实验报告里是第 ④ 步、
    在上传文件类里是第 ② 步。写死的后果实测过——lab_report 的步骤渲染成
    「① 做实验 / ① 生成报告 / ② 上传文档」，两个"第一步"。
    """
    text = STEP_LABELS.get(key, (key,))[0]
    seq = TYPE_STEPS.get(tv, ())
    if key in seq and seq.index(key) < len(STEP_MARKS):
        return STEP_MARKS[seq.index(key)] + " " + text
    return text


# `_next_action_key()` 的键 → 步骤键
# （"上传文档（提交）"在步骤表里叫 upload；"先做实验"现在落在 guide 上）
_NEXT_ALIAS = {"submit_doc": "upload", "experiment": "guide"}

# 需要"当前这条作业"作参数的方法（渲染时包一层）
_TASK_ARG = {
    "_clear_task_overrides": lambda w, t, c: w._clear_task_overrides(t),
    "_show_effective_settings": lambda w, t, c: w._show_effective_settings(t),
    "_pick_task_template": lambda w, t, c: w._pick_task_template(t),
    "_clear_alert": lambda w, t, c: w._clear_alert(t.task_id),
    "_show_task_content": lambda w, t, c: w._show_task_content(t),
    "_fetch_content_then_show": lambda w, t, c: w._fetch_content_then_show(t),
    # 报告型的三步都要"右键那一行"的对象，不能用 _current_task()（它优先返回勾选行，
    # 会造成"勾了 A 行、右键 B 行"动作落到 A 上——这个事故已经发生过一次）
    "_on_attach_materials": lambda w, t, c: w._on_attach_materials(t),
    # 「从课程资料关联」（材料 ▸ 第二个）同样是报告型的第一步：必须落到**右键那一行**，
    # 不能退回 `_current_task()`（勾选行优先 → "勾了 A 行、右键 B 行，材料挂到 A 上"）。
    "_m_course_files": lambda w, t, c: w._m_course_files(t),
    "_start_experiment_guide": lambda w, t, c: w._start_experiment_guide(t),
    "_m_provide_result_shots": lambda w, t, c: w._m_provide_result_shots(t),
}


@dataclass
class Action:
    """一个菜单动作的声明（**唯一出处**）。

    字段故意做少：能算出来的（启用、当前值、勾选态）一律给 callable，
    不在表里写死状态。
    """
    key: str
    label: object = ""            # str | (win, t, ctx) -> str | None=纯分隔条
    slot: str = MORE
    order: int = 100              # 组内排序（越大越靠后）
    run: object = None            # 方法名字符串 | (win, t, ctx) -> None
    tip: object = ""              # str | (win, t, ctx) -> str
    types: tuple = ()             # 适用类型（空 = 全部）
    enabled: object = None        # None | bool | (win, t, ctx) -> (bool, why)
    checked: object = None        # 可勾选项的当前状态
    checkable: bool = False
    danger: bool = False          # 不可逆（提交/上传）
    sep_before: bool = False
    children: object = None       # (win, t, ctx) -> list[Action]：动态子项


# =====================================================================
# 动态子项（provider）—— 扩充菜单只往这里加，不用碰渲染器
# =====================================================================

def experiment_children(win, t, ctx) -> list:
    """`▶ 实验`：experiments/*.yaml 全量 + 自动匹配项打星置顶 + 手动兜底。

    **当前未挂进菜单**（2026-10-11 策略调整）：报告型改成"程序只指导、人工做实验"
    之后，右键菜单里不再有「实验 ▸」——自动做实验的入口整块摘掉了。
    这个 provider 与它引用的执行器**都保留**：一是随时能挂回去（在 `ACTIONS` 里
    加回一条 `more:experiments` 即可），二是 `experiments/*.yaml` 仍是
    「② 做实验（一步步指导）」整理步骤时的数据来源之一。
    """
    out = []
    try:
        exps = list(win._experiments())
    except Exception:
        exps = []
    rec_id = ""
    try:
        _spec, _score, _reason = win.api.match_experiment_for(t.task_id)
        rec_id = str(getattr(_spec, "id", "") or "")
    except Exception:
        rec_id = ""
    if rec_id:
        exps.sort(key=lambda e: 0 if str(e.get("id") or "") == rec_id else 1)
    env_label = {"local": "本机", "server": "服务器", "both": "本机+服务器",
                 "code": "编程", "linux": "Linux/WSL"}
    for e in exps:
        eid = str(e.get("id") or "")
        ename = str(e.get("name") or eid)
        out.append(Action(
            key="exp:" + eid,
            label="%s%d. %s（%s）" % ("[推荐] " if eid == rec_id else "       ",
                                    e.get("order", 0), ename,
                                    env_label.get(e.get("environment"), "")),
            tip="按「%s」的产出跑真实数据/图/答案；标[推荐]的是按任务标题自动匹配的" % ename,
            run=(lambda w, tt, c, i=eid, n=ename: w._safe_call("_run_experiment_ui", i, n)),
        ))
    generic = (("本机实验（Wireshark 抓包）…", "_m_local_exp"),
               ("服务器实验（tcpdump）…", "_m_server_exp"),
               ("实验步骤指导（向导）…", "_m_guide_exp"),
               ("让我自己挑（弹清单）…", "_m_pick_experiment"),
               ("AI 规划并执行实验（无定义也能跑）…", "_m_auto_exp"))
    for i, (label, meth) in enumerate(generic):
        out.append(Action(key="exp_generic:" + meth, label=label, run=meth,
                          sep_before=(i == 0 and bool(out))))
    return out


def material_children(win, t, ctx) -> list:
    """`材料 ▸`：除报告型的「① 关联材料」外，其余材料动作都留在这里。

    报告型已经把「关联本地材料」提到「手动步骤 ①」——同一个动作在同一个菜单里
    出现两次是纯冗余（也正是实况清单里"跨面重复入口"那一类问题），
    所以报告型这里把它去掉；答题型没有那一步，照旧保留。
    """
    items = [("关联本地材料…", "_on_attach_materials"),
             ("从课程资料关联…", "_m_course_files"),
             ("管理关联材料…", "_on_manage_materials"),
             ("材料库（自动绑定）…", "_m_material_lib"),
             ("自定义提示词…", "_on_user_prompt")]
    if "attach" in getattr(ctx, "steps", ()):        # 报告型：已提到「① 关联材料…」
        items = [x for x in items if x[1] != "_on_attach_materials"]
    return [Action(key="mat:" + meth, label=label, run=meth) for label, meth in items]


def other_settings_children(win, t, ctx) -> list:
    return [Action(key="set:" + tab, label=label,
                   run=(lambda w, tt, c, tb=tab: w._safe_call("_on_settings", tb)))
            for label, tab in (("临期提醒设置…", "watch"), ("账号与登录设置…", "account"),
                               ("大模型设置…", "llm"), ("作答与拟人化设置…", "solve"))]


def type_children(win, t, ctx) -> list:
    out = [Action(key="type:recheck_one", label="自动重新识别这条…",
                  tip="打开作业页采样，自动判断形式", run="_on_inspect_type"),
           Action(key="type:sep1", label=None)]
    for cand in TaskType:
        out.append(Action(key="type:" + cand.value, label=cand.label,
                          checkable=True,
                          checked=(lambda w, tt, c, cc=cand: w._task_type(tt) == cc),
                          run=(lambda w, tt, c, cc=cand: w._set_task_type(tt, cc))))
    out.append(Action(key="type:sep2", label=None))
    out.append(Action(key="type:recheck_all", label="全部重新识别（批量）",
                      run="_auto_classify_all"))
    return out


def accuracy_children(win, t, ctx) -> list:
    acc = float(ctx.val("humanize.target_accuracy", win.api.target_accuracy()) or 1.0)
    out = []
    for v in (1.0, 0.95, 0.9, 0.85, 0.8):
        out.append(Action(
            key="acc:%.2f" % v,
            label=("全部答对（100%）" if v == 1.0 else "%d%%" % round(v * 100)),
            checkable=True, checked=(abs(acc - v) < 1e-6),
            run=(lambda w, tt, c, vv=v: w._apply_step_option("accuracy", vv, tt))))
    out.append(Action(key="acc:custom", label="自定义…", run="_set_accuracy_prompt"))
    return out


def uncertain_children(win, t, ctx) -> list:
    skip = bool(ctx.val("solver.skip_on_uncertain", True))
    return [Action(key="uns:skip", label="跳过，留给我人工处理", checkable=True,
                   checked=skip,
                   run=(lambda w, tt, c: w._apply_step_option("skip_uncertain", True, tt))),
            Action(key="uns:ai", label="也让 AI 答（可能不准）", checkable=True,
                   checked=(not skip),
                   run=(lambda w, tt, c: w._apply_step_option("skip_uncertain", False, tt)))]


def template_children(win, t, ctx) -> list:
    cur = str(ctx.val("lab_report.template", "") or "")
    out = [Action(key="tpl:auto",
                  label="自动（按课程规则/模板库匹配）" + ctx.suffix("lab_report.template"),
                  checkable=True, checked=(not cur),
                  run=(lambda w, tt, c: w._set_task_template(tt, "")))]
    try:
        files = list(win._template_library_files())
    except Exception:
        files = []
    for f in files:
        out.append(Action(key="tpl:" + str(f), label=str(f), checkable=True,
                          checked=(cur == f),
                          run=(lambda w, tt, c, ff=f: w._set_task_template(tt, ff))))
    out.append(Action(key="tpl:sep", label=None))
    out.append(Action(key="tpl:pick", label="从文件选择…", run="_pick_task_template"))
    out.append(Action(key="tpl:manage", label="管理模板库与课程规则…", run="_on_templates"))
    return out


# =====================================================================
# 唯一配置表
# =====================================================================

ACTIONS = [
    # ---------- 主行动 ----------
    Action(key="one_click", label="一键完成…", slot=PRIMARY, order=10,
           tip="作答/做实验 → 回填或生成报告；提交与否在弹窗里选",
           run=(lambda w, t, c: w._one_click_prompt(t))),

    # ---------- 手动步骤（渲染器按"下一步"重排，见 step_actions） ----------
    # `label` 一律给 callable：圈码按"该类型里的第几步"算（见 `step_label`）
    Action(key="step:classify", label=lambda w, t, c: step_label("classify", c.tv),
           slot=STEP, order=_ord("classify"),
           run=STEP_LABELS["classify"][1], tip=STEP_LABELS["classify"][2],
           types=("unknown",)),

    # ---- 报告型 ① ② ③：全靠人工，程序只做"指导 / 收图" ----
    Action(key="step:attach", label=lambda w, t, c: step_label("attach", c.tv),
           slot=STEP, order=_ord("attach"),
           run=STEP_LABELS["attach"][1], tip=STEP_LABELS["attach"][2],
           types=_REPORT),
    Action(key="step:guide", label=lambda w, t, c: step_label("guide", c.tv),
           slot=STEP, order=_ord("guide"),
           run=STEP_LABELS["guide"][1], tip=STEP_LABELS["guide"][2],
           types=("lab_report",)),
    Action(key="step:shots", label=lambda w, t, c: step_label("shots", c.tv),
           slot=STEP, order=_ord("shots"),
           run=STEP_LABELS["shots"][1], tip=STEP_LABELS["shots"][2],
           types=("lab_report",)),

    # ---- 答题型 ①②③④ ----
    Action(key="step:solve", label=lambda w, t, c: step_label("solve", c.tv),
           slot=STEP, order=_ord("solve"),
           run=STEP_LABELS["solve"][1], tip=STEP_LABELS["solve"][2], types=_ONLINE),
    Action(key="step:check", label=lambda w, t, c: step_label("check", c.tv),
           slot=STEP, order=_ord("check"),
           run=STEP_LABELS["check"][1], tip=STEP_LABELS["check"][2], types=_ONLINE,
           enabled=(lambda w, t, c: (c.has_ans, "先运行「① 自动作答」生成答案"))),
    Action(key="step:fill", label=lambda w, t, c: step_label("fill", c.tv),
           slot=STEP, order=_ord("fill"),
           run=STEP_LABELS["fill"][1], tip=STEP_LABELS["fill"][2], types=_ONLINE,
           enabled=(lambda w, t, c: (c.has_ans, "先运行「① 自动作答」生成答案"))),
    Action(key="step:go", label=lambda w, t, c: step_label("go", c.tv),
           slot=STEP, order=_ord("go"),
           run=STEP_LABELS["go"][1], tip=STEP_LABELS["go"][2], types=_ONLINE,
           danger=True,
           enabled=(lambda w, t, c: (c.has_ans, "先运行「① 自动作答」生成答案"))),

    # ---- 报告型 ④ ⑤ ----
    Action(key="step:report", label=lambda w, t, c: step_label("report", c.tv),
           slot=STEP, order=_ord("report"),
           run=STEP_LABELS["report"][1], tip=STEP_LABELS["report"][2],
           types=_REPORT),
    Action(key="step:upload", label=lambda w, t, c: step_label("upload", c.tv),
           slot=STEP, order=_ord("upload"),
           run=STEP_LABELS["upload"][1], tip=STEP_LABELS["upload"][2],
           types=_REPORT, danger=True,
           enabled=(lambda w, t, c: (c.has_doc or c.is_upload,
                                     "先用「生成报告」生成文档（或本类型直接上传）"))),

    # ---------- 顶层单动作 ----------
    Action(key="open_web", label="浏览器中打开", slot=TOP, order=10,
           tip="在浏览器里打开这条作业的原网页（回车同效）", run="_on_view_task"),

    # ---------- 这条作业的设置（只对本作业生效） ----------
    Action(key="bin:accuracy",
           # "▸" 放在**动态后缀之前**：后缀是"　（全局）/（本作业）"这类来源标注，
           # 让它留在行尾更整齐，也避免"▸"被后缀推走看不出是子菜单。
           label=lambda w, t, c: "整卷目标正确率 ▸　当前 %d%%%s" % (
               round(float(c.val("humanize.target_accuracy",
                                 w.api.target_accuracy()) or 1.0) * 100),
               c.suffix("humanize.target_accuracy")),
           slot=BIN, order=10, children=accuracy_children, types=_ONLINE),
    Action(key="bin:uncertain", label="不确定的题 ▸", slot=BIN, order=20,
           children=uncertain_children, types=_ONLINE),
    Action(key="bin:recheck",
           label=lambda w, t, c: "对可疑答案追加复答校验" + c.suffix("solver.recheck"),
           slot=BIN, order=30, checkable=True, types=_ONLINE,
           tip="多花一次模型调用/题，换更低的误答率",
           checked=(lambda w, t, c: bool(c.val("solver.recheck", True))),
           run=(lambda w, t, c: w._apply_step_option(
               "recheck", not bool(c.val("solver.recheck", True)), t))),
    Action(key="bin:review",
           label=lambda w, t, c: "提交前弹出答案审查"
           + c.suffix("solver.review_before_submit"),
           slot=BIN, order=40, checkable=True, types=_ONLINE,
           tip="关掉后：确认提交时不再弹审查框",
           checked=(lambda w, t, c: bool(c.val("solver.review_before_submit", True))),
           run=(lambda w, t, c: w._apply_step_option(
               "review", not bool(c.val("solver.review_before_submit", True)), t))),
    Action(key="bin:fill_omit",
           label=lambda w, t, c: "填空不确定时留空（不瞎编）"
           + c.suffix("humanize.fill_allow_omit"),
           slot=BIN, order=50, checkable=True,
           tip="留着空比填错好；空题会在结果里标出来", types=_ONLINE,
           checked=(lambda w, t, c: bool(c.val("humanize.fill_allow_omit", True))),
           run=(lambda w, t, c: w._apply_step_option(
               "fill_omit", not bool(c.val("humanize.fill_allow_omit", True)), t))),
    Action(key="bin:remind",
           label=lambda w, t, c: "临期提醒节点　当前 %s%s"
           % (c.remind_hours(), c.suffix("reminder.notify_hours")),
           slot=BIN, order=60,
           run=(lambda w, t, c: w._safe_call("_on_settings", "watch"))),
    Action(key="bin:template", label="报告模板（仅这条作业）▸", slot=BIN, order=70,
           children=template_children),
    Action(key="bin:sep", label=None, slot=BIN, order=80),
    Action(key="bin:clear_overrides", label="清除这条作业的全部覆盖（恢复继承）",
           slot=BIN, order=90,
           tip="清掉本作业的覆盖；课程层与全局设置不受影响",
           enabled=(lambda w, t, c: (c.has_overrides,
                                     "这条作业没有覆盖任何设置（全部继承全局/课程）")),
           run="_clear_task_overrides"),
    Action(key="bin:effective", label="查看这条作业的生效设置…", slot=BIN, order=100,
           run="_show_effective_settings"),
    Action(key="bin:global", label="全部作业的完整设置…（改全局）", slot=BIN, order=110,
           run=(lambda w, t, c: w._safe_call("_on_settings", "solve"))),

    # ---------- 类型 ----------
    # 标题里带 ▸ 明确表示"这是要展开的"，避免用户点这一行以为改完了
    # （点父项 Qt 只展开子菜单、不执行任何动作）。
    Action(key="meta:type",
           label=lambda w, t, c: "类型　当前：%s ▸" % c.type.label,
           tip="改作业形式（选择题/实验报告/上传…）。展开后点一个即可，立即生效",
           slot=META, order=10, children=type_children),

    # ---------- 更多 ----------
    Action(key="more:content", label="查看作业内容…", slot=MORE, order=10,
           tip="只看已爬下来的题目/要求/材料，不联网（双击同效）",
           run="_show_task_content"),
    Action(key="more:content_fetch", label="抓取作业内容（不调模型）…", slot=MORE, order=20,
           tip="打开作业页抓题目/要求入库；不调大模型、不提交",
           run="_fetch_content_then_show"),
    Action(key="more:shot", label="结果页截图…", slot=MORE, order=30, run="_on_shot_page"),
    Action(key="more:manual", label="人工辅助（人工介入答题）…", slot=MORE, order=40,
           tip="卡住时手动接管：在浏览器里自己操作，程序继续跟进度", run="_on_manual"),
    Action(key="more:materials", label="材料 ▸", slot=MORE, order=50,
           children=material_children),
    # 「实验 ▸」整块已摘掉（2026-10-11）。provider 保留，随时可在上面加回一条：
    # Action(key="more:experiments", label="实验 ▸", slot=MORE, order=60,
    #        children=experiment_children),
    Action(key="more:other_settings", label="其它 ▸", slot=MORE, order=70,
           children=other_settings_children),

    # ---------- 行级 ----------
    Action(key="row:clear_alert", label="清除本行告警标红", slot=ROW, order=10,
           run="_clear_alert",
           enabled=(lambda w, t, c: (c.has_alert, "这一行没有告警"))),
]


# =====================================================================
# 渲染
# =====================================================================

class Ctx:
    """渲染一次的上下文：把这条件业的"事实"算一次，动作只读它。"""

    def __init__(self, win, t):
        self.win, self.t = win, t
        self.type = win._task_type(t)
        self.tv = str(getattr(self.type, "value", "unknown") or "unknown")
        self.stage = str(getattr(t, "stage", "") or "")
        # `extra` 必须是 dict：`or {}` 只挡 None/空，挡不住**非 dict 的脏值**
        # （历史/外部写入可能留下二次 json 编码的字符串）。这里是右键菜单的
        # **正门**——`Ctx.__init__` 一抛，`render()` 就抛，整个右键菜单打不开，
        # 用户看到的是"右键没反应"，比类型显示错更糟。
        self.extra = getattr(t, "extra", None)
        if not isinstance(self.extra, dict):
            self.extra = {}
        self.has_ans = self.stage != ""
        self.has_doc = bool(self.extra.get("doc_path") or self.extra.get("has_doc"))
        self.is_upload = self.tv == "upload"
        self.steps = TYPE_STEPS.get(self.tv, ("classify",))
        try:
            self.eff = win.api.effective_map(t) or {}
        except Exception:
            self.eff = {}
        try:
            self.has_overrides = bool(win.api.task_overrides(t))
        except Exception:
            self.has_overrides = False
        self.has_alert = str(getattr(t, "task_id", "")) in getattr(win, "_alerts", {})

    # ---- 生效值（"全局/课程/本作业"来源标注，与设置作用域同一套口径）----
    def val(self, dotted, default=None):
        r = self.eff.get(dotted)
        return default if not r or r.get("value") is None else r["value"]

    def _source(self, dotted) -> str:
        r = self.eff.get(dotted) or {}
        return (str(r.get("source") or "")
                .replace("全局配置", "全局").replace("内置默认", "默认"))

    def suffix(self, dotted) -> str:
        s = self._source(dotted)
        return "　（%s）" % s if s else ""

    def remind_hours(self) -> str:
        h = self.val("reminder.notify_hours", None)
        if not h:
            try:
                h = (self.win.api.get_setting("reminder", "rules", default=[{}])[0] or {}).get(
                    "notify_hours", []) or []
            except Exception:
                h = []
        return ", ".join("%g" % x for x in h) if h else "未设置"

    def next_step_key(self) -> str:
        """这条作业"下一步"对应的**步骤键**（对不上返回空串）。

        复用 `_next_action_key`（与双击 /「下一步」同一判定），这里只做键名
        映射，绝不另写一套判断——否则又是"说一套做一套"。
        """
        try:
            k = self.win._next_action_key(self.t)
        except Exception:
            return ""
        k = _NEXT_ALIAS.get(k, k)
        return k if k in self.steps else ""


def _resolve(v, win, t, ctx, default=""):
    try:
        return v(win, t, ctx) if callable(v) else v
    except Exception:
        return default


def _enabled(spec, win, t, ctx):
    e = spec.enabled
    if e is None:
        return True, ""
    if callable(e):
        try:
            r = e(win, t, ctx)
        except Exception:
            return True, ""
        if isinstance(r, tuple):
            return bool(r[0]), str(r[1] or "")
        return bool(r), ""
    return bool(e), ""


def _handler(target, win, t, ctx):
    if isinstance(target, str):
        if target in _TASK_ARG:
            return lambda: _TASK_ARG[target](win, t, ctx)
        return lambda: win._safe_call(target)
    return lambda: target(win, t, ctx)


def _applicable(specs, ctx) -> list:
    """R5：不适用的动作直接不生成（不是灰一片）。"""
    return [s for s in specs if not s.types or ctx.tv in s.types]


def step_actions(ctx) -> list:
    """`▶ 手动步骤` 的内容：**下一步那一项提到第一项**，其余按 ①②③④ 顺序。

    置顶项仍带着它的序号，一眼能看出它在整条链里的位置。
    """
    mine = sorted(_applicable([a for a in ACTIONS if a.slot == STEP], ctx),
                  key=lambda a: a.order)
    nxt = ctx.next_step_key()
    if not nxt:
        return mine
    head = [a for a in mine if a.key == "step:" + nxt]
    return head + [a for a in mine if a.key != "step:" + nxt]


def render_into(parent, specs, win, t, ctx, handlers, adopt):
    for spec in specs:
        if spec.label is None:                 # 纯分隔条
            parent.addSeparator()
            continue
        if spec.sep_before:
            parent.addSeparator()
        label = str(_resolve(spec.label, win, t, ctx, spec.key))
        if spec.children is not None:
            sub = adopt(parent.addMenu(label))
            tip = str(_resolve(spec.tip, win, t, ctx, "") or "")
            # 父项本身**不执行任何动作**（Qt 只会展开子菜单）。
            # 用户点父项时看起来"什么都发生了"，容易误判成"我改过了但没生效"——
            # 所以 tooltip 一律说清"要展开再选"，并在原有说明前加上这句。
            hint = "展开后选一项（点这一行本身不会生效）"
            sub.setToolTip((tip + "\n" + hint) if tip else hint)
            render_into(sub, spec.children(win, t, ctx) or [],
                        win, t, ctx, handlers, adopt)
            continue
        a = parent.addAction(label)
        en, why = _enabled(spec, win, t, ctx)
        tip = str(_resolve(spec.tip, win, t, ctx, "") or "")
        a.setEnabled(en)
        a.setToolTip(tip if en else (why or tip))
        if spec.checkable:
            a.setCheckable(True)
            a.setChecked(bool(_resolve(spec.checked, win, t, ctx, False)))
        if spec.run is not None:
            handlers[a] = _handler(spec.run, win, t, ctx)


def _render_report_menu(win, t, ctx):
    """报告/上传类作业的**精简菜单**（2026-12-06 改版）。

    这类作业在本程序里只剩：作业详情（下载资料 / 查看网页 / 上传报告）。
    不再有"一键完成 / 生成报告 / 做实验 / 关联材料 / 模板"等入口。

    保留「类型」子菜单：分类器偶尔会把报告判错，用户仍需要一个改正入口；
    它不是"完成报告"的功能，是元数据修正。
    """
    menu = QMenu(win)
    menu._submenus = []
    handlers: dict = {}

    def adopt(m):
        if not hasattr(m, "_submenus"):
            m._submenus = []
        menu._submenus.append(m)
        return m

    def item(label, cb, tip=""):
        a = menu.addAction(label)
        a.setToolTip(tip)
        handlers[a] = cb
        return a

    item("作业详情…（双击同效）",
         lambda w=win, tt=t: w._open_report_task_dialog(tt),
         "查看课程/截止/资料与最近提交；入口按钮：下载资料 / 查看网页 / 上传报告")
    item("下载资料…",
         lambda w=win, tt=t: w._download_report_materials(tt),
         "把本课程『资料』栏的文件下载到本地（保留原文件夹结构），交给 DSH 写报告")
    item("浏览器中打开",
         lambda w=win, tt=t: w._open_report_task_in_browser(tt),
         "用自动化浏览器打开作业页（已登录超星）")
    item("上传报告…",
         lambda w=win, tt=t: w._open_report_upload_dialog(tt),
         "选择或拖入一份已完成的报告，上传并提交（不可逆）")
    menu.addSeparator()

    sub = adopt(menu.addMenu("类型 ▸"))
    for spec in type_children(win, t, ctx):
        render_into(sub, [spec], win, t, ctx, handlers, adopt)
    if ctx.has_alert:
        a = menu.addAction("清除本行告警标红")
        handlers[a] = lambda w=win, tt=t: w._clear_alert(tt.task_id)
    return menu, handlers


def render(win, t):
    """构造右键菜单（**只构造不弹出**）→ (menu, {QAction: 处理函数})。

    返回契约与旧实现一致：测试可直接断言结构，不必 exec() 把离屏测试卡死。
    """
    ctx = Ctx(win, t)
    if ctx.tv in _REPORT:
        # 报告类：只有「资料进出」，不按答题型的 ACTIONS 渲染。
        return _render_report_menu(win, t, ctx)
    menu = QMenu(win)
    menu._submenus = []
    handlers: dict = {}

    def adopt(m):
        if not hasattr(m, "_submenus"):
            m._submenus = []
        menu._submenus.append(m)
        return m

    def emit(specs, parent=menu):
        render_into(parent, specs, win, t, ctx, handlers, adopt)

    # ① 主行动
    emit(_applicable([a for a in ACTIONS if a.slot == PRIMARY], ctx))
    menu.addSeparator()

    # ② 手动步骤（折叠；下一步置顶 + 标题注明）
    steps = step_actions(ctx)
    if steps:
        nxt = ctx.next_step_key()
        title = "手动步骤 ▸"
        if nxt:
            title = "手动步骤 · 下一步：%s ▸" % step_label(nxt, ctx.tv)
        sub = adopt(menu.addMenu(title))
        sub.setToolTip("单独跑某一步（不改变执行顺序）")
        emit(steps, sub)

    # ③ 顶层单动作
    tops = sorted(_applicable([a for a in ACTIONS if a.slot == TOP], ctx),
                  key=lambda a: a.order)
    if tops:
        menu.addSeparator()
        emit(tops, menu)

    # ④ 这条作业的设置
    bins = sorted(_applicable([a for a in ACTIONS if a.slot == BIN], ctx),
                  key=lambda a: a.order)
    if bins:
        n_ov = 0
        try:
            n_ov = len((win.api.task_overrides(t) or {}).get("task", {}) or {})
        except Exception:
            n_ov = 0
        title = "这条作业的设置 ▸" + ("　%d 处覆盖" % n_ov if n_ov else "")
        sub = adopt(menu.addMenu(title))
        sub.setToolTip("只影响《%s》；想改全部作业用最后一项"
                       % str(getattr(t, "title", ""))[:16])
        emit(bins, sub)

    # ⑤ 类型
    emit(_applicable([a for a in ACTIONS if a.slot == META], ctx))

    # ⑥ 更多
    mores = sorted(_applicable([a for a in ACTIONS if a.slot == MORE], ctx),
                   key=lambda a: a.order)
    if mores:
        sub = adopt(menu.addMenu("更多 ▸"))
        emit(mores, sub)

    # ⑦ 行级（只在真有告警时出现，不再留一个永远灰的占位）
    rows = [a for a in ACTIONS if a.slot == ROW]
    shown = [a for a in rows if _enabled(a, win, t, ctx)[0]]
    if shown:
        menu.addSeparator()
        emit(shown, menu)
    return menu, handlers
