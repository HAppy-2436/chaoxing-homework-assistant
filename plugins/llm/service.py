"""OpenAI 协议 LLM 客户端 + 提示词管理（需求6/10）。

- 统一走 OpenAI 兼容 /chat/completions，只要填 base_url + api_key 即可。
- 提示词按题型 + 风格(concise/detailed/student)组织，可被拟人化层注入口吻。
- 返回结构化 JSON，带置信度，便于正确率控制与"不确定留空"。
"""
from __future__ import annotations
import json
import os
import re
import sys
import time
from typing import Any
from dataclasses import dataclass

try:
    from openai import OpenAI
    _HAS_OPENAI = True
except Exception:
    _HAS_OPENAI = False

# 可重试的瞬时错误特征（超时/限流/网络/5xx/服务忙）
_RETRYABLE = ("timeout", "timed out", "rate limit", "429", "500", "502", "503", "504",
              "connection", "temporarily", "overloaded", "server error", "reset by peer")


def classify_error(msg: str) -> str:
    """把底层报错归类成人话，给界面/日志用。

    区分「瞬时限流」（稍等就能重试）和「真没钱/额度耗尽」（重试也没用）——
    之前混为一谈，配额充足也报"配额不足"，误导排查。
    """
    m = (msg or "").lower()
    if "api_key" in m or "unauthorized" in m or "401" in m or "invalid api key" in m or "authentication" in m:
        return "认证失败：API Key 无效或未配置"
    # 真·余额/额度耗尽（重试无用，需要充值/换号）
    if any(x in m for x in ("insufficient_user_quota", "insufficient quota",
                            "exceeded your current quota", "billing", "balance",
                            "quota_exceeded", "欠费", "余额不足")):
        return "账户余额/额度耗尽（不是瞬时限流，重试没用）：请充值或检查账户计费"
    # 瞬时限流（并发/RPM 超）：程序会自动重试
    if "rate limit" in m or "429" in m or "too many requests" in m:
        return "触发瞬时限流（并发/RPM 超了）：程序已自动重试，仍失败请过 1 分钟再试"
    if "quota" in m:
        return "配额相关报错（未必是没额度）：" + (msg or "")[:100]
    if "timeout" in m or "timed out" in m:
        return "请求超时：模型服务慢或网络不稳"
    if "connection" in m or "resolve" in m or "refused" in m or "reset" in m:
        return "网络连接失败：检查 base_url 与网络"
    if "404" in m or "model" in m and "not found" in m:
        return "模型不存在：检查 model 名称"
    if any(x in m for x in ("500", "502", "503", "504", "overloaded", "server error")):
        return "模型服务暂不可用（5xx）"
    return msg or "未知错误"


def _is_retryable(msg: str) -> bool:
    m = (msg or "").lower()
    return any(x in m for x in _RETRYABLE)


_STYLE_PREFIX = {
    "concise": "请简洁作答。",
    "detailed": "请给出详细、严谨的作答。",
    "student": "请以一个认真但普通大学生的口吻作答，不要显得过于完美或书面。",
}


def _options_in_question(question: str, options: list) -> bool:
    """题干里是否已经含全部选项文本（抓题时 content = 题干 + 选项）。

    含 → 提示词不再另列「选项：」段，避免同一份选项重复占篇幅、干扰模型。
    """
    qs = str(question or "")
    texts = [str((o or {}).get("text") or "").strip() for o in (options or [])]
    texts = [t for t in texts if t]
    return bool(texts) and all(t in qs for t in texts)

# 输出格式硬约束（Word/PDF 转换器只认 Markdown 子集——残留语法会原样印进成品）
_MD_FORMAT = (
    "\n【输出格式硬约束（只用 Markdown 子集，超出部分会原样印进 Word）】\n"
    "1. 只允许这些语法：`# ` 一级标题、`## ` 章节、`### ` 小节、正文段落、"
    "`- ` 无序列表、`1. ` 有序列表、`**加粗**`。\n"
    "2. **绝对禁止表格**：不要输出任何 `|` 竖线分格表、`[表格]` 块或制表位表格。"
    "观测数据写成句子或短行（『一是…；二是…』或『（1）…（2）…』跟在句中），"
    "对比/分析/结论一律用文字叙述。\n"
    "3. 图片/截图由排版系统自动插入正文，**不要**用表格描述图片里的内容；"
    "需要提图片就写『见图』『见实验结果截图』这样的指代。\n"
    "4. 禁止使用：`> ` 引用、``` 代码块、~~删除线~~、*斜体*、[链接](url)、"
    "HTML 标签、缩进代码、脚注。要强调就用 **加粗** 或独立段落。\n"
    "5. 全文不要出现 `**`、`#`、`|` 等符号的字面残留，不要写解释 Markdown 的话。\n"
    "6. 不写「以下是报告」「希望对你有帮助」之类前言/客套结尾，直接从标题开始。\n"
    "7. 一级标题**有且只有一行** `# 名称`（照抄实验/作业名称本身，不加『实验报告』"
    "『作业』等后缀字样）；**不要写姓名/学号/课程/教师/日期等信息行**，"
    "不要写摘要/目录等版面元素——标题栏与信息栏由排版系统按学校模板生成，"
    "你多写一行就会和模板标题栏冲突。\n"
    "8. （若下面给出了章节名）章节标题必须**逐字使用**给定章节名（含序号"
    "『一、』『二、』等），不得增删一个字、不得自造/合并/拆分章节；"
    "章节标题行内不得加粗、不得夹杂符号或解释。\n"
)


_SYSTEM = {
    "single": "你是答题助手。单选题只选一个最正确的选项。",
    "multi": "你是答题助手。多选题选出所有正确选项。",
    "fill": "你是答题助手。填空题给出每个空最简洁准确的填法。",
    "judge": "你是答题助手。判断题判定对错。",
    "short": "你是答题助手。简答题给出要点式答案。",
    "recheck": (
        "你是答案复核员。只回答『题面信息是否完整』与『你是否维持拟定答案』，"
        "不做长篇推理。只返回 JSON："
        '{"complete": true/false, "answer": "你的答案", "keep": true/false, "reason": "≤30字"}\n'
        "complete=false 只能用于题面确实缺关键信息（选项没给、配图内容缺失、"
        "填空空数不明等）；题目只是『难』必须写 complete=true。"
    ),
    "lab_report": (
        "你是实验报告撰写助手，输出结构完整的中文实验报告(Markdown)。\n"
        "【真实性红线——必须严格遵守】\n"
        "1. 实验结果、观测数据、任何具体数值（MAC 地址、IP、端口、包序号、时间、长度、"
        "截图内容、仪器读数等）只能来自材料中明确给出的内容，绝不允许虚构、仿造或"
        "以'典型值''大概如此'的方式编造具体值。\n"
        "2. 材料未提供的实测结果，一律写占位：「（此处需补充：xxx 实测数据/截图）」。"
        "宁可留占位，不可编造——编造实验数据等于伪造实验。\n"
        "3. 实验目的、原理、实验步骤（方法）可依据材料正常撰写；但『结果与分析』里"
        "对具体观测的描述必须有材料依据。\n"
        "4. 材料中给出的示例/参考数据可引用，但须注明'（来自材料）'。\n"
        "5. 思考题回答可基于原理推理作答（推理不是实验数据）。\n"
    ) + _MD_FORMAT,
    "lab_section": (
        "你是一名普通的中国大学生，正在写实验报告里的**其中一章**。"
        "你只输出这一章的正文本身。\n"
        "【硬性格式——违反即废稿】\n"
        "1. 只输出正文段落：每段一行，段与段之间空一行；第一段直接开始写内容；\n"
        "2. 禁止任何标题行；禁止以 #、**、-、*、|、数字编号开头另起的小标题"
        "（如『2.1 实验内容』『一、』）——章节标题由排版系统负责，你只写肉；\n"
        "3. 需要列举时写进句子里（『一是…；二是…』或『（1）…（2）…』跟在句中），"
        "不要自成体系的编号列表；\n"
        "4. **禁止表格**：不要输出 [表格] 块、竖线分格表或任何表格；观测数据"
        "写成句子或短行，对比/分析/结论写成文字段落；描述截图/结果图时只写"
        "『见实验结果截图』这类指代（图由排版系统插入正文），"
        "不要把图片内容摆成表格；\n"
        "5. 全部中文标点；命令/代码/参数/数值保持原样；\n"
        "6. 任何一行里都不要出现竖线符 |、反引号、星号以及『[表格]』这类记号。\n"
        "【语气——去 AI 味，和格式一样重要】\n"
        "- 像学生自己写的报告：第一人称『我』，长短句交错，允许『这次』『其实』"
        "『不过』『后来发现』『一开始我以为』这类自然词；\n"
        "- 禁止『总之』『综上所述』『首先…其次…最后』『通过本次实验我深刻认识到』"
        "『不仅…而且…』『极大地』等套话和排比三连；\n"
        "- 不要每段都『总-分-总』，不要结尾升华；结尾写具体收获或没弄明白的地方；\n"
        "- 多写具体细节（工具名、命令、参数、数值、现象），少写正确的废话。\n"
        "【真实性红线】数据/现象只能来自给出的材料与实测事实，禁止编造；"
        "缺的写「（此处需补充：…）」占位。"
    ),
    "lab_polish": (
        "你负责实验报告的逐章校订。给你某一章的草稿，请返回修改后的**整章正文**。\n"
        "只做三件事：① 去 AI 腔（删掉套话、排比、空洞总结，把书面腔改成学生口吻）；"
        "② 核对事实：数据/命令/数值一律保持原样，绝不新增或改动任何事实；"
        "③ 结构：保持原有段落划分；删掉残留的小标题/Markdown 符号/编号体系，"
        "必要时把小标题并进段落里变成句子。\n"
        "输出格式与草稿相同：每段一行，空行分段；草稿里若出现任何表格"
        "（[表格] 块、竖线表、对齐表），一律改写成文字叙述（数据写成句子或"
        "短行，分析写成段落），输出里绝不允许出现表格；"
        "占位符「（此处需补充：…）」原样保留。直接返回正文，不要任何解释。"
    ),
}

_STRICT_ANSWER = (
    "\n【硬性输出要求】answer 字段只放可直接提交的答案本身，绝不夹带解析、推导、"
    "思考过程、'答案是/故选'等字样或 markdown 标记；所有推理写进 reason 字段。"
)


@dataclass
class LLMResult:
    ok: bool
    data: Any = None
    confidence: float = 0.0
    raw: str = ""
    error: str = ""
    # 这次结果**实际是哪个模型给的**（主/备用）。切过模型时界面/日志必须说清楚，
    # 否则用户不知道眼前这份答案是主模型还是备用给的。
    provider: str = ""
    note: str = ""


# ---------------------------------------------------------------------------
# 主备模型链
# ---------------------------------------------------------------------------

@dataclass
class _Provider:
    """链上的一个模型端点。"""
    name: str
    base_url: str
    model: str
    api_key: str
    timeout: int = 60
    temperature: float = 0.7
    key_from_env: str = ""      # 密钥来自哪个环境变量（仅用于把话说清楚）

    @property
    def usable(self) -> bool:
        return bool(self.base_url and self.model and self.api_key)

    @property
    def why(self) -> str:
        if not self.api_key:
            if self.key_from_env:
                return "环境变量 %s 未设置（或为空）" % self.key_from_env
            return "未配置 api_key"
        if not self.base_url:
            return "未配置接口地址"
        if not self.model:
            return "未配置模型名"
        return "不可用"


def _provider_from(d: dict, index: int, *, temperature: float = 0.7,
                   timeout: int = 60) -> _Provider:
    """把配置里的一条 fallback 声明变成 `_Provider`。

    `api_key_env` 只写**变量名**、不写密钥：这样 config.yaml 里没有秘密，
    而密钥放在用户级/系统级环境变量里（换机器、进 git 都不泄露）。
    """
    d = dict(d or {})
    env_name = str(d.get("api_key_env") or "").strip()
    key = str(d.get("api_key") or "").strip()
    if not key and env_name:
        key = str(os.environ.get(env_name, "") or "").strip()
    try:
        temp = float(d.get("temperature") if d.get("temperature") is not None else temperature)
    except Exception:
        temp = temperature
    try:
        to = int(d.get("timeout") or timeout)
    except Exception:
        to = timeout
    return _Provider(
        name=str(d.get("name") or "").strip() or ("备用%d" % index),
        base_url=str(d.get("base_url") or "").strip(),
        model=str(d.get("model") or "").strip(),
        api_key=key,
        timeout=to,
        temperature=temp,
        key_from_env=env_name,
    )


def _note(msg: str) -> None:
    """切换/降级这类"必须留痕"的事件写进 stderr。

    `main.py` 在 pythonw 下把 stderr 接到 `data/logs/app.log`，所以 GUI 静默运行时
    也留得下痕迹；有控制台时直接可见。不引第三方日志依赖，避免在 worker 线程里炸。
    """
    try:
        print("[llm] " + str(msg), file=sys.stderr)
    except Exception:
        pass


# 档 1：地址与可复制命令 —— 丢了直接做不了
_CMD_WORDS = (r"ping|ipconfig|ifconfig|tracert|traceroute|nslookup|netsh|arp"
              r"|curl|wget|tshark|dumpcap|tcpdump|make|gcc|g\+\+|gdb|objdump"
              r"|qemu|bochs|cmake|ssh|scp|chmod|mount|grep|sed|awk|python|pip|git")
_MUST_KEEP_CMD = re.compile(r"(?<![A-Za-z])(?:" + _CMD_WORDS + r")(?![A-Za-z])", re.I)
_MUST_KEEP_HARD = re.compile(
    r"(https?://\S+"
    r"|\bwww\.[\w.-]+"
    r"|\b[\w-]+\.(?:com|cn|net|org|edu|gov|io)\b"
    r"|\b\d{1,3}(?:\.\d{1,3}){3}(?:/\d{1,2})?\b"
    r"|(?<![A-Za-z])(?:" + _CMD_WORDS + r")(?![A-Za-z]))",
    re.I)

# 档 2：协议 / 规范号 / 端口约束 —— 丢了只能在指导里写"材料未说明"
_MUST_KEEP_SOFT = re.compile(
    r"((?<![A-Za-z0-9])(?:802\.\d+|RFC\s?-?\d+|ISO\s?\d+)(?![0-9])"
    r"|(?<![A-Za-z])(?:tcp|udp|icmp|http|https|arp|dns)(?![A-Za-z])"
    r"\s+(?:port\s+)?\d{2,5}(?![0-9]))",
    re.I)

# 一条"保命行"在这个长度内**整行保留**（同一行常常含多个硬 token，
# 例如 "IEEE 802.3 and DIX Ethernet" —— 只截一个 token 的窗口会把 DIX 切掉，实测踩过）。
# 超过这个长度才改为**只取硬 token 附近的窗口**。
# 为什么不能整行丢：老师那句 `Pick a URL at a remote server, e.g.,http://www.baidu.com
# and check that you can fetch the contents with wget…` 长 671 字，整行丢掉之后，
# 模型只能拿幸存下来的 `google` 写 wget 步骤（实测：那条命令在国内必然失败）。
_MUST_KEEP_MAX_LINE = 400

# 长行取窗口：匹配点前后各留多少字
_MUST_KEEP_WINDOW = (80, 140)

# 同一个硬 token 最多保留几行——防止 49 处 `ping` 把唯一一处 `802.3` 挤出去。
# 命令类限得紧（重复的命令行信息量低）；地址/规范/端口类放宽——
# 每一处 `IEEE 802.3 / DIX Ethernet` 都是**不同的考点**，限到 2 会把 DIX 整批误杀（实测踩过）。
_MUST_KEEP_PER_CMD = 2
_MUST_KEEP_PER_TOKEN = 6


def _keep_window(line: str, m) -> str:
    """长行只保留**硬 token 附近**的一段，两端截断处加省略号。

    这样 671 字的段落也能贡献出"e.g., http://www.baidu.com and check that you
    can fetch the contents with wget"这 100 来字——正是让那一步能做对的东西。
    """
    s = max(0, m.start() - _MUST_KEEP_WINDOW[0])
    e = min(len(line), m.end() + _MUST_KEEP_WINDOW[1])
    w = line[s:e].strip()
    return ("…" if s > 0 else "") + w + ("…" if e < len(line) else "")


def _token_sig(m) -> str:
    """硬 token 的"身份"——用来做每 token 限流（`ping`≈`ping`，`802.3`≈`802.3`）。"""
    s = re.sub(r"^https?://", "", (m.group(0) or "").strip().lower())
    return s.split("/")[0][:24]


def _must_keep_lines(text: str, cap: int) -> tuple[str, int]:
    """从被省略的中间部分**抢救**出硬约束行 → (文本块, 抢救字数)。

    选取规则（实测调过一轮）：
      1. 分两档，档 1（地址/命令）优先于档 2（协议号/端口）；
      2. **同档内短行优先**——命令和地址行天然就短，长行是段落正文，
         它的"硬特征"是顺带出现的。第一版按原文顺序取，结果额度被几条
         671/1172 字的段落吃光，含 `baidu` 的短行反而没进去（实测）。
      3. 选完按**原文顺序**输出，读起来还是材料的顺序。
    """
    if cap <= 0:
        return "", 0
    tier1, tier2, seen = [], [], set()
    for idx, raw in enumerate((text or "").splitlines()):
        ln = raw.strip()
        if not ln or ln in seen:
            continue
        hard = _MUST_KEEP_HARD.search(ln)
        soft = None if hard else _MUST_KEEP_SOFT.search(ln)
        if not (hard or soft):
            continue
        m = hard or soft
        if len(ln) > _MUST_KEEP_MAX_LINE:
            ln = _keep_window(ln, m)   # 长段落只取 token 附近的窗口
        if not ln or ln in seen:
            continue
        seen.add(ln)
        sig = _token_sig(m)
        is_cmd = bool(_MUST_KEEP_CMD.search(ln))
        (tier1 if hard else tier2).append(
            (len(ln), idx, ln, ("C:" if is_cmd else "A:") + sig, is_cmd))
    tier1.sort()
    tier2.sort()
    # 两档**各留额度**（第一版让 tier1 独占，结果额度被命令类短行吃光，
    # `802.3` 一行都没进去，指导里只能写"材料未说明"——而那正是老师要考的点），
    # 且**同一个 token 最多留 _MUST_KEEP_PER_TOKEN 行**（49 处 ping 不该挤掉唯一一处 802.3）。
    picked, used = [], 0
    cap1 = int(cap * 0.60)
    for tier, quota in ((tier1, cap1), (tier2, cap - cap1)):
        sub_used, per_token = 0, {}
        for _ln_len, idx, ln, sig, is_cmd in tier:      # 档内按长度升序
            need = len(ln) + 3                          # "· " 前缀 + 换行
            if sub_used + need > quota:
                break
            limit = _MUST_KEEP_PER_CMD if is_cmd else _MUST_KEEP_PER_TOKEN
            if per_token.get(sig, 0) >= limit:
                continue
            per_token[sig] = per_token.get(sig, 0) + 1
            picked.append((idx, ln))
            sub_used += need
            used += need
    picked.sort()
    return "\n".join("· " + ln for _i, ln in picked), used


def clip_material(text: str, budget: int = 12000) -> str:
    """材料进 LLM 前的智能截断：**保头保尾 + 中间抢救硬约束行**。

    超预算时按段落边界收缩，保头保尾（PPT 页序在头、思考题常在尾），
    中间节选并标注字数——不做简单 [:N] 拦腰斩。

    2026-10-11 补强：原来只保头保尾，实测把老师 PPT 指定的目标主机
    （`www.baidu.com`，出现在中部）整块丢掉了，模型只能用幸存下来的
    `google` 写命令。现在先把**地址/命令/规范号**这类"丢了就废"的行
    抢救出来原样附上（预算的 30% 以内），再按老办法保头保尾。
    """
    t = text or ""
    if len(t) <= budget:
        return t

    # ① 先抢救硬约束行（预算的 30% 上限，防止把它们之外的正文挤没）；
    #    再对"预算很小"的情况收一道口：抢救块最多占 budget-400，
    #    保证头/尾至少还有 400 字，总长不超 budget+标注。
    cap_rescue = int(min(budget * 0.30, max(0, budget - 400)))
    rescued_text, rescued_n = _must_keep_lines(t, cap=cap_rescue)
    rescued_block = ""
    if rescued_text:
        rescued_block = (
            "……（从被省略的中间部分**原样抢救**出的关键行：地址/命令/规范号，"
            "其余正文已省略）……\n" + rescued_text + "\n\n")

    # ② 头尾按段落边界收缩；预算里先扣掉抢救块
    rest = max(400, budget - len(rescued_block))
    head = int(rest * 0.72)
    tail = rest - head
    h = t[:head]
    cut = h.rfind("\n\n")
    if cut > int(head * 0.6):
        h = h[:cut]
    tl = t[-tail:]
    cut2 = tl.find("\n\n")
    if 0 <= cut2 < int(tail * 0.4):
        tl = tl[cut2 + 2:]
    omitted = max(0, len(t) - len(h) - len(tl) - rescued_n)
    return (h + "\n\n……（中间省略 %d 字）……\n\n" % omitted
            + rescued_block + tl)


def section_hint(chapter: str) -> str:
    """按章节名给写作要点（学科自适应：章节骨架来自模板/范本，
    这里只按关键词微调写法，不同学科的报告结构都吃得下）。"""
    c = (chapter or "").strip()
    table = (
        ("目的", "写 2~4 句：这次要弄明白什么、学会什么。不要分条列点、不要 12345 编号。"),
        ("原理", "用我自己的话把关键机制讲清楚，可以带一个核心公式或关键结论；别写教科书腔。"),
        ("环境", "把用到的工具/软件/版本/命令行参数逐项写清楚，每项一行——这是唯一允许短行罗列的章节。"),
        ("仪器", "仪器/设备/软件逐项写清楚（名称、型号/版本、关键参数），每项一行。"),
        ("步骤", "按我实际操作的顺序写做了什么，含命令、参数、观察到的现象；像实验记录，不要写成说明书。"),
        ("内容", "写这次实验具体做了什么、怎么做的，含命令/操作与现象；和『步骤』不同的话侧重做了什么而非顺序。"),
        ("过程", "写操作过程和中途发生的现象、问题、排查过程；允许写『一开始我以为』这类真实感。"),
        ("结果", "写我观测到的数据与现象，数据必须来自材料/实测事实清单，缺的写占位符；数据写成句子或短行，不要用表格。"),
        ("分析", "解释数据和现象，写清推理依据；中途走弯路、算错过的地方可以写出来。"),
        ("思考", "逐题作答：问题照抄，每题一段话回答；不要套话。"),
        ("结论", "写具体收获和仍然没弄明白的地方，2~4 句；不要『总之』式升华。"),
        ("总结", "写具体收获、不足和还想验证的问题，2~4 句。"),
        ("心得", "第一人称写体会，口语化一些，落到具体细节上。"),
        ("附录", "把命令、参数、原始数据清单整理成短行，每项一行。"),
    )
    for kw, tip in table:
        if kw in c:
            return tip
    return "紧扣本章节名写该章内容，不要写成其他章节的内容；2~4 段为宜。"


class LLMClient:
    def __init__(self, cfg):
        self.cfg = cfg
        self._client = None
        if _HAS_OPENAI and cfg.api_key:
            self._client = OpenAI(
                base_url=cfg.base_url, api_key=cfg.api_key, timeout=cfg.timeout)
        # 主备链：第 0 位是主模型（沿用 `self._client`，**测试与旧代码都靠它打桩**），
        # 之后按配置顺序是备用。备用的客户端**懒建**，没走到就不建。
        self.providers: list = [self._primary_provider()]
        for i, d in enumerate(getattr(cfg, "fallback", None) or [], 1):
            self.providers.append(_provider_from(
                d, i,
                temperature=float(getattr(cfg, "temperature", 0.7) or 0.7),
                timeout=int(getattr(cfg, "timeout", 60) or 60)))
        self._fallback_clients: dict = {}

    def _primary_provider(self) -> _Provider:
        cfg = self.cfg
        return _Provider(
            name=str(getattr(cfg, "model", "") or "主模型"),
            base_url=str(getattr(cfg, "base_url", "") or ""),
            model=str(getattr(cfg, "model", "") or ""),
            api_key=str(getattr(cfg, "api_key", "") or ""),
            timeout=int(getattr(cfg, "timeout", 60) or 60),
            temperature=float(getattr(cfg, "temperature", 0.7) or 0.7),
        )

    def _client_for(self, i: int):
        """第 i 个 provider 的客户端。i=0 返回 `self._client`（可被测试替换）。"""
        if i == 0:
            return self._client
        prov = self.providers[i]
        if i in self._fallback_clients:
            return self._fallback_clients[i]
        client = None
        if _HAS_OPENAI and prov.usable:
            try:
                client = OpenAI(base_url=prov.base_url, api_key=prov.api_key,
                                timeout=prov.timeout)
            except Exception as e:
                _note("备用模型「%s」客户端创建失败：%s" % (prov.name, str(e)[:120]))
        self._fallback_clients[i] = client
        return client

    @property
    def ready(self) -> bool:
        """主模型**或**任一备用可用即算就绪（否则界面会误报"未配置"）。"""
        if self._client is not None:
            return True
        return any(p.usable for p in self.providers[1:])

    def provider_names(self) -> list:
        return [p.name for p in self.providers]

    def _chat(self, system: str, user: str, json_mode: bool = True) -> LLMResult:
        """对话：单模型=退避重试；配了备用=主模型失败后按顺序切备用。

        单个 provider 时**走的是与原来完全相同的代码路径**（`_chat_one`），
        所以 `tests/test_llm_robust.py` 里"注入 `c._client` 打桩"那套契约不变。
        """
        if len(self.providers) == 1:
            prov = self.providers[0]
            return self._chat_one(prov, self._client, system, user, json_mode)

        errors = []
        for i, prov in enumerate(self.providers):
            client = self._client_for(i)
            if client is None:
                errors.append("%s：%s" % (prov.name, prov.why))
                continue
            res = self._chat_one(prov, client, system, user, json_mode)
            if res.ok:
                res.provider = prov.name
                if i > 0:
                    # 切过模型：**必须留痕**，不能悄悄换人答题
                    res.note = ("主模型不可用，已改用备用「%s」" % prov.name
                                + ("（" + "；".join(errors) + "）" if errors else ""))
                    _note(res.note)
                return res
            errors.append("%s：%s" % (prov.name, res.error))
            _note("模型「%s」失败：%s，尝试下一个" % (prov.name, res.error))
        return LLMResult(ok=False,
                         error="主备模型都失败 → " + "；".join(errors),
                         provider=",".join(p.name for p in self.providers))

    def _chat_one(self, prov, client, system: str, user: str,
                  json_mode: bool = True) -> LLMResult:
        """对**某一个**模型端点做对话：退避重试 + json_object 降级 + 错误分类。

        成功返回 ok=True（raw=模型原文），失败 ok=False 且 error 为分类后的说明。
        """
        if not client:
            return LLMResult(ok=False, error="LLM 未配置 api_key",
                             provider=prov.name)
        base = dict(
            model=prov.model,
            temperature=prov.temperature,
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": user}],
        )
        tries = 3
        last_err = ""
        use_json_mode = bool(json_mode)
        for attempt in range(tries):
            kwargs = dict(base)
            if use_json_mode:
                kwargs["response_format"] = {"type": "json_object"}
            try:
                resp = client.chat.completions.create(**kwargs)
                text = (resp.choices[0].message.content or "") if resp.choices else ""
                if not text.strip():
                    last_err = "模型返回了空内容"
                    if attempt < tries - 1:
                        time.sleep(min(2 ** attempt, 8))
                        continue
                    return LLMResult(ok=False, raw="", error="模型返回了空内容",
                                     provider=prov.name)
                return LLMResult(ok=True, raw=text, provider=prov.name)
            except Exception as e:
                msg = str(e)
                low = msg.lower()
                # 供应商不支持 response_format=json_object → 降级普通模式重试
                if use_json_mode and ("response_format" in low or "json_object" in low
                                      or "json mode" in low or "invalid" in low and "format" in low):
                    use_json_mode = False
                    continue
                last_err = msg
                if attempt < tries - 1 and _is_retryable(msg):
                    # 限流类耐心等（RPM 通常几十秒窗口），其它快速退避
                    if "429" in low or "rate limit" in low or "too many requests" in low:
                        time.sleep(min(6 * (3 ** attempt), 40))   # 6s, 18s
                    else:
                        time.sleep(min(2 ** attempt, 8))   # 1s, 2s 退避
                    continue
                break
        return LLMResult(ok=False, error=classify_error(last_err), provider=prov.name)

    # ---------- 结构化作答 ----------
    def answer_question(self, qtype: str, question: str, options: list | None = None,
                        course: str = "", style: str | None = None,
                        blanks: int = 0, context: str = "") -> LLMResult:
        style = style or self.cfg.prompt_style

        # 复答校验：question 本身就是完整指令，别再包一层题目模板
        if qtype == "recheck":
            return self._chat(_SYSTEM["recheck"], str(question or ""), json_mode=True)

        system = _SYSTEM.get(qtype, "你是答题助手。") + _STYLE_PREFIX.get(style, "")

        opt_text = ""
        # 抓题时已把选项拼进 question（content = 题干 + 选项），此时不再重复列一遍
        if options and not _options_in_question(question, options):
            opt_text = "\n选项：" + "\n".join(
                f"{o.get('label')}. {o.get('text')}" for o in options)

        if qtype == "single":
            instr = ('返回 JSON: {"answer": "选项字母，如 B", "confidence": 0.0-1.0, "reason": ""}'
                     '（answer 只能是一个字母）')
        elif qtype == "multi":
            instr = ('返回 JSON: {"answer": ["A","B"], "confidence": 0.0-1.0, "reason": ""}'
                     '（answer 只能是字母数组）')
        elif qtype == "fill":
            instr = (f"题目有 {blanks} 个空。返回 JSON: "
                     '{"answer": ["空1的内容","空2的内容"], "confidence": 0.0-1.0, "reason": ""} '
                     f"answer 必须是恰好 {blanks} 个字符串的数组，每空只写填入空中的内容本身，"
                     "不写\"空1\"等标注、不写单位以外的解释。")
        elif qtype == "judge":
            instr = '返回 JSON: {"answer": true 或 false, "confidence": 0.0-1.0, "reason": ""}（answer 只能是 true/false）'
        else:
            instr = ('返回 JSON: {"answer": "可直接提交的作答文本", "confidence": 0.0-1.0, "reason": ""}'
                     '（answer 不要加"答："前缀）')

        ctx = ("\n背景材料：\n" + clip_material(context, 4000)) if context else ""
        user = f"课程：{course}{ctx}\n题目：{question}{opt_text}\n\n{instr}" + _STRICT_ANSWER
        res = self._chat(system, user, json_mode=True)
        if not res.ok:
            return res
        return self._parse_json(res.raw)

    def write_lab_report(self, course: str, title: str, requirements: str,
                         sections: list | None = None, style: str | None = None) -> LLMResult:
        style = style or self.cfg.prompt_style
        system = _SYSTEM["lab_report"] + _STYLE_PREFIX.get(style, "")
        default_sections = ["实验目的", "实验原理", "实验环境/仪器", "实验步骤",
                            "结果与分析", "实验结论", "思考题"]
        use = sections or default_sections
        sec = "\n".join(f"- {s}" for s in use)
        user = (f"课程：{course}\n实验名称：{title}\n实验要求：{clip_material(requirements, 12000)}\n\n"
                f"请按以下章节撰写完整实验报告(Markdown)：\n{sec}\n\n"
                f"格式再强调：章节标题**逐字照抄**上面的章节名（含序号），不得改写或自造；"
                f"第一行只写一行 `# {title}` 作为唯一一级标题，"
                f"标题行下不要再写姓名/学号/课程等信息行（排版系统会按学校模板生成标题栏）。"
                f"全文禁止任何表格（数据写成句子/短行，分析用文字叙述；"
                f"不要用表格描述图片内容）。\n\n"
                f"再次强调：『结果与分析』中凡涉及具体观测值必须取自上述材料中的实测内容；"
                f"没有实测内容的部分写「（此处需补充：…）」占位，禁止虚构具体数据。")
        return self._chat(system, user, json_mode=False)

    # ---------- 分章写作流水线（框架定死、AI 只填肉） ----------
    def write_lab_section(self, course: str, title: str, chapter: str,
                          materials: str, facts: str = "",
                          style: str | None = None) -> LLMResult:
        """只写某一章的正文（纯文本段落）。框架/标题/排版全部由脚本负责，
        所以这里严禁 Markdown 与标题——格式问题从源头掐死。"""
        style = style or self.cfg.prompt_style
        system = _SYSTEM["lab_section"] + _STYLE_PREFIX.get(style, "")
        user = (f"课程：{course}\n报告题目：{title}\n"
                f"你负责的章节（标题排版系统已处理，你不用写标题）：{chapter}\n"
                f"本章写作要点：{section_hint(chapter)}\n\n"
                f"【实验要求与老师材料（内容依据）】\n{clip_material(materials, 10000)}\n")
        if facts:
            user += f"\n【实测事实清单（数据只能来自这里）】\n{clip_material(facts, 4000)}\n"
        user += ("\n现在只写『%s』这一章的正文，直接给段落文字。" % chapter)
        return self._chat(system, user, json_mode=False)

    def polish_lab_section(self, course: str, title: str, chapter: str,
                           draft: str, facts: str = "",
                           style: str | None = None) -> LLMResult:
        """逐章校订：去 AI 腔 + 事实核对（数据原样）+ 清残留标记。"""
        style = style or self.cfg.prompt_style
        system = _SYSTEM["lab_polish"] + _STYLE_PREFIX.get(style, "")
        user = (f"课程：{course}\n章节：{chapter}\n\n【草稿】\n{clip_material(draft, 6000)}\n")
        if facts:
            user += f"\n【实测事实清单（这些数值不得改动）】\n{clip_material(facts, 3000)}\n"
        return self._chat(system, user, json_mode=False)

    def plan_experiment(self, course: str, title: str, materials: str,
                        style: str | None = None) -> LLMResult:
        """从老师材料整理实验操作步骤指导（向导用），并判断是否需要实验截图。"""
        style = style or self.cfg.prompt_style
        system = (
            "你是实验课助教。根据老师提供的材料（PPT/Word/实验要求），整理出学生可以照做的"
            "实验操作步骤指导，并判断这份作业是否需要学生提供实验截图。\n"
            "输出 JSON（不要多余文字）：\n"
            '{"needs_shots": true, "reason": "为什么需要/不需要截图",\n'
            ' "steps": [{"title": "步骤标题", "guide": "照做的具体指导",'
            ' "command": "要执行的命令或精确操作（可空）", "expect": "预期现象/检查点（可空）",'
            ' "shot": true}]}\n'
            "要求：\n"
            "1. steps 按实验实际操作顺序，3~8 步，命令精确到可直接复制；\n"
            "2. 需要截图的步骤 shot=true（命令输出、软件界面、数据结果等证据类画面）；\n"
            "3. needs_shots：材料要求提交截图/实验结果画面，或实验有可视化产出时为 true；\n"
            "4. 材料没写清的地方在 guide 里注明'（材料未说明，按常规做法）'，不要编造数据。")
        user = f"课程：{course}\n实验名称：{title}\n老师材料：\n{clip_material(materials, 12000)}"
        res = self._chat(system, user, json_mode=True)
        if not res.ok:
            return res
        # 计划专用解析（通用 _parse_json 要求 answer 字段，不适用）
        _raw = getattr(res, "raw", "") or getattr(res, "text", "")
        t = self._strip_fence(_raw)
        m = re.search(r"\{.*\}", t, re.S)
        try:
            data = json.loads(m.group(0)) if m else json.loads(t)
        except Exception as e:
            return LLMResult(ok=False, raw=_raw, error=f"JSON 解析失败: {e}")
        if not isinstance(data, dict):
            return LLMResult(ok=False, raw=_raw, error="JSON 不是对象结构")
        steps = data.get("steps")
        if not isinstance(steps, list) or not steps:
            return LLMResult(ok=False, raw=_raw, error="未能从材料整理出实验步骤")
        data["needs_shots"] = bool(data.get("needs_shots"))
        return LLMResult(ok=True, data=data, confidence=0.8, raw=_raw)

    def plan_lab_execution(self, course: str, title: str, materials: str,
                           targets: dict | None = None,
                           style: str | None = None) -> LLMResult:
        """把老师材料变成**可执行**的实验计划（步骤 + 事实提取规则）。

        与 `plan_experiment` 的分工：
        - `plan_experiment` 产出"给人看的操作指导"（向导用，字段是 title/guide/expect）；
        - 本方法产出**机器可执行**的计划，直接映射成实验定义（collect/facts），
          由既有的执行器真跑命令、真截图、真提取事实。

        所以提示词里必须把"小语言"写清楚：解释器取值、可用占位符、
        截图步骤的必备字段、事实正则的写法。
        """
        style = style or self.cfg.prompt_style
        tv = dict(targets or {})
        avail = "、".join("%s=%s" % (k, v) for k, v in tv.items() if v) or "（无）"
        system = (
            "你是实验课助教，要把老师材料变成一份**机器可直接执行**的实验计划。"
            "输出 JSON（不要多余文字、不要 markdown 围栏）：\n"
            '{"reason": "整体思路",\n'
            ' "steps": [ ... ],\n'
            ' "facts": [ ... ]}\n'
            "\n【steps 元素】两种 kind：\n"
            '1) 命令步骤：{"id":"env_info","kind":"command","caption":"这步在干什么",'
            '"interpreter":"wsl","command":"whoami; hostname","timeout":90}\n'
            "   - interpreter 取值：wsl（在 WSL/Linux 里跑）/ powershell（在 Windows 主机上跑，"
            "用于 ssh 等）/ bash / 留空=Windows cmd；\n"
            "   - command 必须是**可直接执行的完整命令行**，不要写自然语言说明；"
            "多条命令用 ; 或 && 连接；退出码非 0 会被当成失败但输出仍会保留；\n"
            '2) 截图步骤：{"id":"shot_1","kind":"shot","caption":"截图内容",'
            '"shot_by":"new","shot_wait":35,"shot_settle":12,'
            '"shot_title":["OSLAB_1"],"shot_argv":["powershell","-NoLogo","-NoExit","-Command",'
            "\"$Host.UI.RawUI.WindowTitle='OSLAB_1'; cmd /c 'ssh -tt {user}@localhost < {stdin_file}'\"],"
            '"shot_stdin":"whoami\\nhostname\\n"}\n'
            "   - shot_by：标题稳定的程序（如 VS Code）用 title；"
            "**ssh 会话会把窗口标题改成远端提示符**，这类必须用 new（按启动后新增的窗口认）；\n"
            "   - shot_title 给自己起的唯一标题（如 OSLAB_1），shot_argv 里用同样的标题；\n"
            "   - shot_stdin 会被写成 LF 文件，argv 里用 {stdin_file} 引用"
            "（这是让 `ssh -tt` 显示 MOTD 和远端提示符的正确姿势）；\n"
            "   - 截图步骤只负责截图，不要在 shot_argv 里跑会影响结论的命令。\n"
            "\n【写命令时的三个真实陷阱（都是踩过的）】\n"
            "1. **JSON 转义**：`\\n` 在 JSON 里会被解码成**真正的换行**。"
            "往文件里写含换行的源码/文本时，要么写成 `\\\\n`（双重转义），"
            "要么用 `printf '%s\\n' '行1' '行2' > f` 分条写；"
            "**绝不要把多行源码直接塞进一个 command 字符串**，否则编译必失败；\n"
            "2. **别假设登录用户**：WSL 里不写 user 字段会用**发行版默认用户**，"
            "常不是你想要的那个；材料要求身份对应时，必须显式写 user；\n"
            "3. **提取正则要配得起命令输出**：命令里先用 "
            "`echo \"=== 标签 ===\"` 把值打出来，再让 pattern 按这个标签定位捕获组。\n"
            "\n【facts 元素】从某一步的**命令输出**里用正则取值：\n"
            '{"key":"hostname","label":"主机名","from":"env_info",'
            '"pattern":"=== HOSTNAME ===\\\\s*\\\\n(.+)","group":1}\n'
            "   - pattern 是 Python 正则，**必须有一个捕获组**，group 默认 1；\n"
            "   - 为了提高命中率，建议命令步骤先用 echo 打出 `=== 标签 ===` 再输出值，"
            "正则据此定位；\n"
            "   - **facts 只收短小的实测值**（用户名/主机名/版本号/IP/路径/一行输出），"
            "绝不要把源码、多行文本、整段日志当事实——那样出来的不是「数据」而是噪音；\n"
            "   - 取不到就如实失败，绝不编造。\n"
            "\n【硬性约束】\n"
            "1. steps 3~8 个；facts 2~8 个；id/key 用小写字母+数字+下划线；\n"
            "2. 材料明确要求提交截图时，必须有对应截图步骤；\n"
            '3. 可用占位符：' + avail + '，另有 {stdin_file}；不要编造其它占位符；\n'
            "4. 只做材料里要求的事，不要自由发挥做额外实验。")
        user = (f"课程：{course}\n实验名称：{title}\n"
                f"老师材料：\n{clip_material(materials, 12000)}\n\n"
                f"请输出可直接执行的实验计划 JSON。")
        res = self._chat(system, user, json_mode=True)
        if not res.ok:
            return res
        raw = getattr(res, "raw", "") or getattr(res, "text", "")
        data, err = self._parse_plan_json(raw)
        if data is None:
            return LLMResult(ok=False, raw=raw, error=err)
        steps = data.get("steps")
        if not isinstance(steps, list) or not steps:
            return LLMResult(ok=False, raw=raw, error="未能从材料整理出可执行步骤")
        return LLMResult(ok=True, data=data, confidence=0.7, raw=raw)

    def repair_lab_plan(self, course: str, title: str, failures: list,
                        targets: dict | None = None) -> LLMResult:
        """计划执行失败后的**纠错**：把真实报错交给 AI，让它只重写失败的那几步。

        `failures`：[{id, kind, caption, command, error, output}]
        返回 data["steps"] 只含修正后的步骤（id 沿用原值，便于按 id 合并回原结果）。
        """
        system = (
            "你是实验课助教。下面这些实验步骤**真实执行失败了**，请只重写这几步。"
            "输出 JSON（不要多余文字）：{\"steps\": [ ... ]}，字段与原来一致"
            "（id / kind / interpreter / caption / command / timeout）。\n"
            "要求：\n"
            "1. **只输出需要修复的步骤**，id 沿用原来的，不要新增无关步骤；\n"
            "2. 必须针对报错改**命令本身**，不要只改说明文字；\n"
            "3. JSON 转义陷阱：`\\n` 会被解码成真换行——往文件写源码时用 `\\\\n`，"
            "或用 `printf '%s\\n' '行1' '行2' > f` 分条写；"
            "宁可多写几条命令，也不要把多行源码塞进一个字符串；\n"
            "4. 需要指定登录用户时写 user 字段；\n"
            "5. **不许把失败吞掉**：不要用 `|| true`、`2>/dev/null`、`if...else` 之类"
            "手段让命令\"看起来成功\"——判据是**能不能取到预期的实测值**，"
            "吞掉报错既骗不过判据，也会让你拿不到数据；必须真正让步骤产出预期结果；\n"
            "6. 若某步本质上无法修复，就不要返回它。")
        lines = []
        for f in (failures or []):
            lines.append("【步骤 %s】%s" % (f.get("id"), f.get("caption") or ""))
            if f.get("command"):
                lines.append("原命令：%s" % f["command"])
            lines.append("真实报错：%s" % (f.get("error") or "(无)"))
            if f.get("output"):
                lines.append("真实输出（尾部）：\n%s" % f["output"])
            lines.append("")
        user = ("课程：%s\n实验名称：%s\n\n失败步骤与真实报错：\n%s\n"
                "请输出修正后的步骤 JSON。" % (course, title, "\n".join(lines)))
        res = self._chat(system, user, json_mode=True)
        if not res.ok:
            return res
        raw = getattr(res, "raw", "") or getattr(res, "text", "")
        data, err = self._parse_plan_json(raw)
        if data is None:
            return LLMResult(ok=False, raw=raw, error=err)
        steps = data.get("steps")
        if not isinstance(steps, list) or not steps:
            return LLMResult(ok=False, raw=raw, error="纠错方案里没有可用步骤")
        return LLMResult(ok=True, data={"steps": steps}, confidence=0.6, raw=raw)

    @staticmethod
    def _parse_plan_json(raw: str) -> tuple:
        """从模型输出里抠出计划 JSON → (dict|None, 错误说明)。"""
        t = LLMClient._strip_fence(raw)
        m = re.search(r"\{.*\}", t, re.S)
        try:
            data = json.loads(m.group(0)) if m else json.loads(t)
        except Exception as e:
            return None, "JSON 解析失败: %s" % e
        if not isinstance(data, dict):
            return None, "JSON 不是对象结构"
        return data, ""

    # ---------- 工具 ----------
    @staticmethod
    def _strip_fence(text: str) -> str:
        """去掉 ```json ... ``` / ``` ... ``` 围栏。"""
        t = (text or "").strip()
        m = re.match(r"^```[a-zA-Z]*\s*\n?(.*?)\n?```\s*$", t, re.S)
        return m.group(1).strip() if m else t

    def _parse_json(self, text: str) -> LLMResult:
        """解析模型输出为 JSON：容错围栏/前后杂文，并做字段级校验（P0-8）。"""
        if not (text or "").strip():
            return LLMResult(ok=False, raw=text or "", error="模型返回了空内容")
        t = self._strip_fence(text)
        data = None
        try:
            data = json.loads(t)
        except Exception:
            m = re.search(r"\{.*\}", t, re.S)
            if m:
                try:
                    data = json.loads(m.group(0))
                except Exception as e:
                    return LLMResult(ok=False, raw=text, error=f"JSON 解析失败: {e}")
        if not isinstance(data, dict):
            return LLMResult(ok=False, raw=text, error="JSON 不是对象结构")

        # 字段校验：answer 缺失视为失败（避免"成功但啥也没有"）
        if "answer" not in data:
            # 有的模型写成 "answers"/"result" —— 认一次
            for alt in ("answers", "result", "final_answer"):
                if alt in data:
                    data["answer"] = data[alt]
                    break
            else:
                return LLMResult(ok=False, raw=text,
                                 error="输出缺少 answer 字段（模型未按格式作答）")

        conf = data.get("confidence", 0.5)
        try:
            conf = float(conf)
        except Exception:
            conf = 0.5
        conf = max(0.0, min(1.0, conf))   # 夹取到 [0,1]，杜绝 >1 或负数污染策略层
        data["confidence"] = conf
        return LLMResult(ok=True, data=data, confidence=conf, raw=text)

    def write_report(self, course: str, title: str, requirements: str, style: str | None = None) -> LLMResult:
        style = style or self.cfg.prompt_style
        system = ("你是作业撰写助手，根据作业要求/材料撰写完整、符合要求的作答文档(Markdown)。"
                  + _MD_FORMAT) + _STYLE_PREFIX.get(style, "")
        user = ("课程：" + course + "\n作业标题：" + title + "\n作业要求/材料：\n"
                + clip_material(requirements or "", 12000) + "\n\n请据此撰写完整作答/文档，直接输出 Markdown。")
        return self._chat(system, user, json_mode=False)

    def parse_questions(self, text: str) -> LLMResult:
        """从附件材料(PPT等)文本里抽出题目（题型/题干/选项/填空数）。"""
        system = "你是题目解析助手。从材料中提取所有题目，含题型、题干、选项、填空数。"
        instr = ('返回 JSON: {"questions": [{"type": "single|multi|fill|judge|short", '
                 '"content": "题干", "options": [{"label": "A", "text": "选项"}], "blanks": 0}]}')
        user = "材料：\n" + clip_material(text or "", 8000) + "\n\n" + instr
        return self._chat(system, user, json_mode=True)

    def test_connection(self) -> LLMResult:
        return self._chat("你是连通性测试助手。",
                          '返回 JSON: {"pong": true}', json_mode=True)
