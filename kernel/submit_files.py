# -*- coding: utf-8 -*-
"""「提交一个已完成的文件」的统一校验（界面与后端共用同一条口径）。

为什么放在 kernel：拖入提交有两个入口（GUI 拖放 / 右键菜单选文件），
后端还有一层真正的上传。如果三处各写一套扩展名/大小规则，必然出现
"界面让拖、后端拒收"或反过来的分叉。这里只做**纯函数**，不碰 Qt、不碰网络。
"""
from __future__ import annotations

import os
from pathlib import Path

# 超星作业附件常见可提交格式。故意不收 .exe/.bat 之类：
# 一是平台本来也不收，二是"拖进来就上传"的路径不该给可执行文件开口子。
ALLOWED_EXTS = (".docx", ".doc", ".pdf", ".zip", ".rar", ".7z",
                ".png", ".jpg", ".jpeg")

# 本地预检上限（MB）。平台自己的上限可能更小；本地只拦明显不合理的文件。
MAX_MB_DEFAULT = 50

# 报告型作业（允许"交成品文件"的类型）
REPORT_TYPES = ("lab_report", "upload")


def is_report_type(task_type) -> bool:
    """实验报告 / 上传文件类 = 以「交一份文件」为主的作业。"""
    v = getattr(task_type, "value", task_type)
    return str(v or "").strip().lower() in REPORT_TYPES


def ext_of(path) -> str:
    try:
        return os.path.splitext(str(path))[1].lower()
    except Exception:
        return ""


def validate_submit_file(path, max_mb: float | int | None = MAX_MB_DEFAULT) -> dict:
    """校验待提交文件。返回 dict（永不抛）：

        {"ok": True, "path": 绝对路径, "name": 文件名, "size": 字节,
         "mb": 大小MB, "ext": 扩展名}

    失败时 `ok=False` 且 `error` 是可以直接展示给用户的一句话。
    """
    out = {"ok": False, "error": "", "path": "", "name": "",
           "size": 0, "mb": 0.0, "ext": ""}
    raw = str(path or "").strip().strip('"')
    if not raw:
        out["error"] = "没有选择文件"
        return out
    try:
        p = Path(raw).expanduser()
        if not p.is_absolute():
            p = Path(os.getcwd()) / p
        p = p.resolve()
    except Exception as e:
        out["error"] = "路径无法解析：%s" % str(e)[:80]
        return out
    out["path"] = str(p)
    out["name"] = p.name
    out["ext"] = ext_of(p)
    if not p.exists():
        out["error"] = "文件不存在：%s" % p
        return out
    if not p.is_file():
        out["error"] = "这不是一个文件（拖进来的是文件夹？）：%s" % p.name
        return out
    try:
        size = int(p.stat().st_size)
    except Exception as e:
        out["error"] = "读不到文件大小：%s" % str(e)[:60]
        return out
    out["size"] = size
    out["mb"] = round(size / 1048576.0, 2)
    if size <= 0:
        out["error"] = "文件是空的（0 字节），提交上去也没有内容：%s" % p.name
        return out
    if out["ext"] not in ALLOWED_EXTS:
        out["error"] = ("不支持的文件类型 %s（支持：%s）"
                        % (out["ext"] or "无扩展名", "、".join(ALLOWED_EXTS)))
        return out
    try:
        limit = float(max_mb if max_mb is not None else MAX_MB_DEFAULT)
    except Exception:
        limit = float(MAX_MB_DEFAULT)
    if limit > 0 and size > limit * 1048576.0:
        out["error"] = ("文件 %.1f MB 超过本地上限 %.0f MB（可在 config.yaml 的 "
                        "submit.max_file_mb 调整）" % (out["mb"], limit))
        return out
    out["ok"] = True
    return out
