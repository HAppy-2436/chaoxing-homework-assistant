"""截止时间解析与展示（需求2）：把"剩余444小时20分钟"等文本转为时间戳，
再把时间戳格式化成界面上要显示的**剩余时间**（describe_countdown）与
**截止的具体时间**（format_deadline）两段文案。

P0-7 补全：
- 相对时间支持 天/小时/时/分钟/分/秒 各种写法（"还有2天"、"剩余3天12时"）；
- 绝对时间支持 年-月-日、月-日（跨年：解析出的日期已过去超过 1 周 → 按明年算）、
  "12月31日 23:59"、"2025年1月8日" 等新格式；
- "未设置截止时间/长期有效/暂无截止" → 明确无截止（0）；
- 解析失败不再装作"未知就好"：try_parse_deadline 返回失败原因，供界面/日志如实展示。
"""
from __future__ import annotations
import re
from datetime import datetime, timedelta

# 明确表示"没有截止时间"的文案
_NO_DEADLINE_TEXTS = ("未设置截止时间", "未设置截止", "长期有效", "暂无截止", "无截止",
                      "永久有效", "不限时间")

_UNITS = {
    "天": "days", "日": "days",
    "小时": "hours", "时": "hours",
    "分钟": "minutes", "分": "minutes",
    "秒": "seconds",
}


def _cross_year_fix(dt: datetime, now: datetime) -> datetime:
    """只有月日没有年份时：若解析结果比"现在"早超过 1 周，视为明年的日期
    （12月看"1月8日"按明年算，而不是已过去的今年 1 月）。"""
    if dt < now - timedelta(days=7):
        try:
            return dt.replace(year=dt.year + 1)
        except Exception:
            return dt
    return dt


def try_parse_deadline(text: str, now: datetime | None = None) -> tuple:
    """→ (ts, reason)。成功时 ts>0, reason=''；无截止 ts=0, reason=''；
    失败 ts=0, reason=失败原因（供如实展示）。"""
    if not text:
        return 0.0, "截止时间文本为空"
    now = now or datetime.now()
    t = text.strip()
    if any(k in t for k in _NO_DEADLINE_TEXTS):
        return 0.0, ""

    # ---- 相对时间：剩余/还有/仅剩 + 数字单位（可多段） ----
    if any(k in t for k in ("剩余", "还有", "仅剩", "剩")):
        total = timedelta()
        got = False
        for m in re.finditer(r"(\d+)\s*(小时|分钟|天|日|时|分|秒)", t):
            total += timedelta(**{_UNITS[m.group(2)]: int(m.group(1))})
            got = True
        if got:
            return (now + total).timestamp(), ""

    # ---- 绝对时间 ----
    # 带年份
    m = re.search(r"(\d{4})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})日?"
                  r"(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?", t)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hh, mm, ss = (int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0))
        try:
            dt = datetime(y, mo, d, hh, mm, ss)
        except ValueError as e:
            return 0.0, "日期非法（%s）" % str(e)
        return dt.timestamp(), ""

    # 不带年份：MM-DD HH:MM / MM月DD日 HH:MM
    m = re.search(r"(\d{1,2})\s*[-/月]\s*(\d{1,2})日?"
                  r"(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?", t)
    if m:
        mo, d = int(m.group(1)), int(m.group(2))
        hh, mm, ss = (int(m.group(3) or 0), int(m.group(4) or 0), int(m.group(5) or 0))
        try:
            dt = datetime(now.year, mo, d, hh, mm, ss)
        except ValueError as e:
            return 0.0, "日期非法（%s）" % str(e)
        return _cross_year_fix(dt, now).timestamp(), ""

    return 0.0, "无法识别的截止时间格式：%r" % t[:40]


def parse_deadline(text: str, now: datetime | None = None) -> float:
    """返回截止时间戳；解析失败返回 0（如需失败原因用 try_parse_deadline）。"""
    ts, _why = try_parse_deadline(text, now)
    return ts


def describe_countdown(ts: float, now: datetime | None = None) -> str:
    if not ts:
        return "未知"
    now = now or datetime.now()
    delta = ts - now.timestamp()
    if delta <= 0:
        return "已截止"
    days = int(delta // 86400)
    hours = int((delta % 86400) // 3600)
    minutes = int((delta % 3600) // 60)
    if days > 0:
        return f"{days}天{hours}小时"
    if hours > 0:
        return f"{hours}小时{minutes}分钟"
    return f"{minutes}分钟"


def format_deadline(ts: float, fmt: str = "%Y-%m-%d %H:%M") -> str:
    """截止时间戳 → "2026-10-14 23:59" 式的**绝对时间**文案（列表/状态栏用）。

    与 `describe_countdown`（"还有 3 小时"式**相对**时间）互补：两者要同屏出现，
    用户才能既看"还剩多久"、又看"到底几点截止"（相对时间看不出具体哪天）。

    - `ts` 为 0/None/非法 → "未知"（与 describe_countdown 的未知文案一致）；
    - 默认格式到**分钟**（截止时间不需要秒）；需要秒时传 `fmt="%Y-%m-%d %H:%M:%S"`。
    """
    try:
        ts = float(ts or 0)
    except (TypeError, ValueError):
        return "未知"
    if ts <= 0:
        return "未知"
    try:
        return datetime.fromtimestamp(ts).strftime(fmt)
    except (OverflowError, OSError, ValueError):
        return "未知"
