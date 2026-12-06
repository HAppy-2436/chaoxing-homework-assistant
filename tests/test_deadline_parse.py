"""P0-7 离线测试：截止时间解析 —— 新格式/跨年/失败可见。"""
from __future__ import annotations
import sys, os
from datetime import datetime
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from plugins.deadline.service import (parse_deadline, try_parse_deadline,
                                      describe_countdown, format_deadline)


def check(name, cond, detail=""):
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))
    return bool(cond)


def main():
    ok = True
    now = datetime(2025, 12, 28, 20, 0, 0)

    print("== A. 相对时间各写法 ==")
    cases = [
        ("剩余444小时20分钟", 444 * 3600 + 20 * 60),
        ("还有2天", 2 * 86400),
        ("剩余3天12时", 3 * 86400 + 12 * 3600),
        ("仅剩1天2小时30分钟", 86400 + 2 * 3600 + 30 * 60),
        ("剩30分钟", 30 * 60),
        ("剩余45秒", 45),
    ]
    for text, delta in cases:
        ts = parse_deadline(text, now=now)
        ok &= check(text, abs(ts - (now.timestamp() + delta)) < 2, "delta=%s got=%s" % (delta, ts - now.timestamp()))

    print("== B. 绝对时间：带年份新格式 ==")
    ts, why = try_parse_deadline("截止时间：2025-01-08 23:59:59", now=now)
    ok &= check("2025-01-08 23:59:59", ts == datetime(2025, 1, 8, 23, 59, 59).timestamp() and not why, (ts, why))
    ts, why = try_parse_deadline("2025年1月8日 23:59", now=now)
    ok &= check("2025年1月8日 23:59（年月日汉字）", ts == datetime(2025, 1, 8, 23, 59).timestamp() and not why, (ts, why))
    ts, why = try_parse_deadline("2025/01/08 23:59", now=now)
    ok &= check("2025/01/08 23:59", ts == datetime(2025, 1, 8, 23, 59).timestamp(), (ts, why))
    ts, why = try_parse_deadline("截止 2025-12-31", now=now)
    ok &= check("2025-12-31（无时间→0点）", ts == datetime(2025, 12, 31).timestamp(), (ts, why))

    print("== C. 不带年份 + 跨年 ==")
    ts, why = try_parse_deadline("截止时间：12-31 23:59", now=now)
    ok &= check("12-31 23:59（同年内）", ts == datetime(2025, 12, 31, 23, 59).timestamp(), (ts, why))
    ts, why = try_parse_deadline("截止时间：1月8日 23:59", now=now)   # 1/8 < 12/28 → 明年
    ok &= check("1月8日 → 跨年按 2026 年", ts == datetime(2026, 1, 8, 23, 59).timestamp(), (ts, why))
    ts, why = try_parse_deadline("截止时间：01-05 08:00", now=now)
    ok &= check("01-05 → 跨年按 2026 年", ts == datetime(2026, 1, 5, 8, 0).timestamp(), (ts, why))
    ts, why = try_parse_deadline("截止时间：11-30 23:59", now=now)   # 一个月前，视为明年
    ok &= check("11-30（过去 4 周）→ 按 2026 年", ts == datetime(2026, 11, 30, 23, 59).timestamp(), (ts, why))
    ts, why = try_parse_deadline("截止时间：12-25 23:59", now=now)   # 3 天前，仍在 1 周容差 → 今年
    ok &= check("12-25（3 天前）→ 仍算今年", ts == datetime(2025, 12, 25, 23, 59).timestamp(), (ts, why))

    print("== D. 明确无截止（不算解析失败） ==")
    for text in ("未设置截止时间", "长期有效", "暂无截止"):
        ts, why = try_parse_deadline(text, now=now)
        ok &= check(text + " → ts=0 且无失败原因", ts == 0 and why == "", (ts, why))

    print("== E. 失败可见（返回原因，不静默 0） ==")
    ts, why = try_parse_deadline("乱七八糟的文本", now=now)
    ok &= check("垃圾文本 → ts=0 + 原因", ts == 0 and "无法识别" in why, (ts, why))
    ts, why = try_parse_deadline("2025-13-45 99:99", now=now)
    ok &= check("非法日期 → ts=0 + 原因", ts == 0 and "非法" in why, (ts, why))
    ts, why = try_parse_deadline("", now=now)
    ok &= check("空文本 → ts=0 + 原因", ts == 0 and why != "", (ts, why))
    ok &= check("parse_deadline 兼容旧接口（失败=0）", parse_deadline("乱七八糟", now=now) == 0)

    print("== F. 倒计时描述 ==")
    ok &= check("已截止", describe_countdown(now.timestamp() - 1, now) == "已截止")
    ok &= check("未知（ts=0）", describe_countdown(0, now) == "未知")
    ok &= check("天小时", describe_countdown(now.timestamp() + 90000, now) == "1天1小时")
    ok &= check("分钟", describe_countdown(now.timestamp() + 120, now) == "2分钟")

    print("== G. 截止的具体时间（列表第 7 列文案） ==")
    ts_abs = datetime(2026, 10, 14, 23, 59, 30).timestamp()
    ok &= check("默认到分钟（省略秒）", format_deadline(ts_abs) == "2026-10-14 23:59",
                format_deadline(ts_abs))
    ok &= check("可要求带秒", format_deadline(ts_abs, "%Y-%m-%d %H:%M:%S")
                == "2026-10-14 23:59:30", format_deadline(ts_abs, "%Y-%m-%d %H:%M:%S"))
    ok &= check("未知（ts=0）", format_deadline(0) == "未知", format_deadline(0))
    ok &= check("None 也当未知（不抛）", format_deadline(None) == "未知", format_deadline(None))
    ok &= check("脏值（字符串）当未知", format_deadline("不是时间") == "未知",
                format_deadline("不是时间"))
    # 解析→展示 闭环：页面给"剩余444小时20分钟"，要能同时算出
    # 剩余时间（describe_countdown）与截止的具体时间（format_deadline）。
    ts_rel = parse_deadline("剩余444小时20分钟", now=now)
    ok &= check("相对文本解析后能显示绝对时间",
                format_deadline(ts_rel)
                == datetime.fromtimestamp(ts_rel).strftime("%Y-%m-%d %H:%M"),
                format_deadline(ts_rel))
    ok &= check("同一时间戳的两个文案互补（剩余 + 绝对）",
                describe_countdown(ts_rel, now) == "18天12小时"
                and format_deadline(ts_rel) == "2026-01-16 08:20",
                (describe_countdown(ts_rel, now), format_deadline(ts_rel)))

    print()
    print("结果：" + ("全部通过" if ok else "存在失败"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
