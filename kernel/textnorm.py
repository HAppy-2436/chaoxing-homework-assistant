# -*- coding: utf-8 -*-
"""页面文本规范化（唯一出处）。

为什么需要它：超星答题页的 `innerText` 带着**大量 HTML 缩进制表符**，例如

    '1.\\n\\t\\t\\t\\t\\t(单选题)\\n\\t\\t\\t\\t\\t________ are used ...'

直接拿去显示，就是"题号重复 + 一行被顶到屏幕右边 + 下一行又弹回左边"的参差效果
（用户原话："爬取结果的格式稍微有点混乱""条目的宽度不太一样"）。
存库的原文保持不变（模型/检索用得到），只在**显示**这一层折叠空白。
"""
from __future__ import annotations

import re

# 所有空白：普通空格、制表、换行、不换行空格、全角空格、零宽字符
_WS = re.compile(r"[\s\u00a0\u1680\u2000-\u200b\u2028\u2029\u202f\u205f\u3000\ufeff]+")

# 页面自带的题号前缀："1. " / "2、" / "3）" / "(4) " —— **必须带分隔符后的空白**，
# 否则 "1.5 米" 会被误当题号砍成 "5 米"。
_PAGE_NO = re.compile(r"^\s*[\(\（]?\d{1,3}[\)\）]?\s*[.、,，:：]\s+")

# 页面自带的题型标记："(单选题)" "（多选题）"
_TYPE_TAG = re.compile(r"^\s*[\(\（]\s*(单选题|多选题|判断题|填空题|简答题|论述题|"
                       r"单选|多选|判断|填空|简答|论述)\s*[\)\）]\s*")


def clean_inline(text) -> str:
    """多行/带缩进的页面文本 → 单行规范文本（空白折叠成一个空格，去首尾）。

    `None`/非字符串安全（一律 str 化），永不抛异常——它会被显示路径直接调用。
    """
    try:
        return _WS.sub(" ", str(text if text is not None else "")).strip()
    except Exception:
        return ""


def split_type_tag(text) -> tuple:
    """把开头的题型标记拆出来 → (标记, 余下正文)。

    页面上"(单选题)"常单独占一行；拆出来才能排版成 "1. 单选题 题干…"。
    没有标记时返回 ("", 原文)。
    """
    s = clean_inline(text)
    m = _TYPE_TAG.match(s)
    if not m:
        return "", s
    return "(" + m.group(1) + ")", s[m.end():].strip()


def strip_page_number(text) -> str:
    """去掉页面自带的题号前缀（我们显示时会自己编号，不去掉就变成"1. 1. …"）。"""
    s = clean_inline(text)
    return _PAGE_NO.sub("", s, count=1).strip()
