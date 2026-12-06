# -*- coding: utf-8 -*-
"""行字段形态容错：老库/手工写入的行里，JSON 列可能是**字符串**而没被解析。

真实事故（务必保留这段注释）：`questions.raw` / `questions.options` 等 JSON 列在
部分历史行里仍是 JSON **字符串**，读取方直接 `raw.get(...)` 就抛
`AttributeError: 'str' object has no attribute 'get'`——表现为「核对出错」。
所以凡是从库里/外部读进来的 JSON 列，一律经这里归一化再用。
"""
from __future__ import annotations
import ast
import json
from typing import Any


def _safe_literal(s: str):
    """把 Python repr 字符串解析回对象（如 "[{'label': 'A', 'text': '甲'}]"）。

    老库/老版本写过 `str(list)` 形态的"JSON"列（单引号 + True/None），
    严格 JSON 解析会全丢；`ast.literal_eval` 只认字面量、不执行代码，安全。
    过大字符串直接放弃（防病态输入拖慢）。
    """
    t = s.strip()
    if not t or len(t) > 2_000_000:
        return None
    if t[0] not in "[{(" or t[-1] not in "]})":
        return None
    try:
        return ast.literal_eval(t)
    except Exception:
        return None


def load_json_dict(v: Any) -> dict:
    """JSON 列 → dict。已是 dict 原样返回；字符串再解析一次（JSON 或 Python repr）；其它 → {}。"""
    if isinstance(v, dict):
        return v
    if isinstance(v, (bytes, bytearray)):
        try:
            v = v.decode("utf-8", "replace")
        except Exception:
            return {}
    if isinstance(v, str):
        t = v.strip()
        if not t:
            return {}
        try:
            d = json.loads(t)
        except Exception:
            d = _safe_literal(t)
        if isinstance(d, dict):
            return d
        if isinstance(d, str):          # 极端：双重编码
            try:
                d2 = json.loads(d)
                return d2 if isinstance(d2, dict) else {}
            except Exception:
                return {}
    return {}


def load_json_list(v: Any) -> list:
    """JSON 列 → list。已是 list 原样返回；字符串再解析一次（JSON 或 Python repr）；其它 → []。"""
    if isinstance(v, list):
        return v
    if isinstance(v, (bytes, bytearray)):
        try:
            v = v.decode("utf-8", "replace")
        except Exception:
            return []
    if isinstance(v, str):
        t = v.strip()
        if not t:
            return []
        try:
            d = json.loads(t)
        except Exception:
            d = _safe_literal(t)
        if isinstance(d, list):
            return d
        if isinstance(d, str):          # 极端：双重编码
            try:
                d2 = json.loads(d)
                return d2 if isinstance(d2, list) else []
            except Exception:
                return []
    return []


def as_dict(v: Any) -> dict:
    """已经是 dict 就用它，字符串就解析，否则 {}（不抛异常）。"""
    return load_json_dict(v)


def as_list(v: Any) -> list:
    """已经是 list 就用它，字符串就解析，否则 []（不抛异常）。"""
    return load_json_list(v)
