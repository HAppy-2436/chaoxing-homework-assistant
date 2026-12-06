# -*- coding: utf-8 -*-
"""页面级任务类型信号采集（"点开页面就能看出来"）。

标题关键词只是一路信号；页面上的题目构成（选择/填空/简答）、
提交方式（文件上传入口）、要求文本（"撰写实践报告"）更可靠。
本模块只做 DOM 采样，判定逻辑在 classifier.classify_inspection。

## 两个踩过坑的采样点

1. **超星的单选/多选不是 `input[type=radio]`**，而是可点击的 `li`/`.option`。
   只数原生 radio 会得到 0，于是"单选题（共35题）"被判成"简答题"——
   所以这里补采 `choice_like`（自定义选项控件）。
2. **打不开的页面和"题目还没加载"长得一样**（控件都是 0）。旧实现一律报
   "信号不足"，把"无权限/需重新登录"的真原因吞掉了。现在单独识别为 `blocked`。
"""
from __future__ import annotations

_JS = """() => {
  const q = (s) => { try { return document.querySelectorAll(s).length; } catch (e) { return 0; } };
  let body = "";
  try { body = (document.body && document.body.innerText) || ""; } catch (e) {}
  let title = "";
  try {
    const el = document.querySelector("h1, .title, .mark_title, .Zy_TItle, .ZyTitle");
    title = ((el && el.innerText) || document.title || "").trim();
  } catch (e) {}
  return {
    url: location.href,
    title: title.slice(0, 300),
    body: body.slice(0, 5000),
    radio: q('input[type=radio]'),
    checkbox: q('input[type=checkbox]'),
    textarea: q('textarea'),
    text_input: q('input[type=text]'),
    file_input: q('input[type=file]'),
    select: q('select'),
    choice_like: q('li[id^=answer], .option, [class*=option], [class*=choice], .choiceTi, [data-choice]')
  };
}"""

# 页面本身就是"打不开"的信号：命中就当采样失败，而不是当成"信号不足"
_BLOCKED_HINTS = (
    "没有权限访问", "无权限访问", "请先登录", "登录后访问", "页面不存在",
    "该页面已过期", "系统繁忙", "访问受限",
)


def inspect_page(page, timeout: int = 8) -> dict:
    """采集页面信号 → dict。永不抛异常：失败返回 {"ok": False, "error": ...}。"""
    try:
        info = page.evaluate(_JS)
        if not isinstance(info, dict):
            raise ValueError("evaluate 返回非对象")
        info["ok"] = True
        info["blocked"] = detect_blocked(info)
        return info
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}


def detect_blocked(info: dict) -> str:
    """页面是不是"打不开"（无权限/未登录/过期）？返回命中的原因，没有则空串。

    为什么要单独认出来：这类页面**控件数为 0**，和"题目加载慢"长得一模一样，
    旧实现一律报"信号不足"，用户看到的就成了"识别没反应"——
    真正的原因（无权限 / 需重新登录）被吞掉了。
    """
    try:
        body = str(info.get("body") or "")[:500]
    except Exception:
        body = ""
    for hint in _BLOCKED_HINTS:
        if hint in body:
            return hint
    return ""
