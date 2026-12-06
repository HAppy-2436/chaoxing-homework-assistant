# -*- coding: utf-8 -*-
"""过程文件管理 + 项目可迁移（换盘/换目录照常工作）。

- usage()/clean(): 按类统计、清理过程文件（报告历史版本也可清；数据库/个人信息永不动）；
- to_rel()/to_abs(): 项目内路径一律存**相对路径** → 整个项目文件夹挪走后照常可用；
  项目外的文件（如桌面材料）保持绝对路径（原位置没动，依然有效）；
- repair_paths(): 迁移后一键修复历史绝对路径（按文件名在项目内找回）。

由 plugins/storage/service.py 承载实现；app/services/storage.py 为再导出 shim。
"""
from __future__ import annotations
import os
import shutil
from pathlib import Path

from kernel.paths import BASE_DIR, test_mode
from kernel.paths import BASE_DIR as _PROJECT_DIR   # 护栏专用：测试会改上面的 BASE_DIR

# (key, 标题, 说明)
GROUPS = (
    ("experiments", "实验过程文件", "pcap 抓包、实验截图（data/local_exp_*、server_output*.png）"),
    ("downloads", "附件/材料下载缓存", "从超星下载的附件副本（data/downloads）"),
    ("cache", "解析缓存", "材料文本提取缓存（data/cache）"),
    ("logs", "运行日志", "data/logs"),
    ("review", "核对单副本", "data/review"),
    ("reports", "生成的报告（含历史版本）", "outputs 下的 .md/.docx"),
)
_PROCESS_KEYS = ("experiments", "downloads", "cache", "logs", "review")

# 测试进程的可删除根：默认 None = 只能删真实项目里的东西（正常使用）。
# 测试会把它设成一个临时目录，于是 clean() 只可能删临时目录里的东西。
_SAFE_ROOT: Path | None = None


def set_safe_root(p) -> None:
    """测试专用：把"允许删除的范围"限制到某个临时目录。

    真实事故：`test_storage.py` 对真实项目调 `clean("reports", keep_latest=1)` /
    `clean_process_files()`，把用户 `outputs/` 下的报告、`data/review/` 的核对单、
    `data/logs/`、`data/local_exp_*` 实验文件**全删了**（unlink 不进回收站，不可恢复）。
    这个开关 + 下面的 `_may_delete()` 让同一类事故无法再发生。
    """
    global _SAFE_ROOT
    _SAFE_ROOT = Path(p).resolve() if p else None


def _may_delete(p: Path) -> bool:
    """这个路径允许被删吗？

    两道闸：
    1. 测试进程（DSH_TEST_MODE=1 或以 test_*.py 运行）**永远不许删项目内的东西**；
    2. 如果测试显式设了 `set_safe_root(tmp)`，则只允许删 tmp 底下的。
    """
    try:
        rp = Path(p).resolve()
    except Exception:
        return False
    if _SAFE_ROOT is not None:
        try:
            rp.relative_to(_SAFE_ROOT)
            return True
        except ValueError:
            return False
    if test_mode():
        try:
            rp.relative_to(Path(_PROJECT_DIR).resolve())
            return False      # 在项目里 → 测试进程不许删
        except ValueError:
            return True       # 项目外（临时目录）→ 允许
    return True


# ---------- 路径可迁移 ----------
def to_rel(p) -> str:
    """项目内路径 → 相对 BASE_DIR 存储；项目外/跨盘保持原样。"""
    if not p:
        return ""
    s = str(p)
    try:
        rel = os.path.relpath(s, str(BASE_DIR))
        if not rel.startswith("..") and not os.path.isabs(rel):
            return rel.replace("\\", "/")
    except Exception:
        pass
    return s


def to_abs(p) -> str:
    """读取时：相对路径 → 绝对路径（迁移后自动贴合新位置）。"""
    if not p:
        return ""
    s = str(p)
    return s if os.path.isabs(s) else str(BASE_DIR / s)


# ---------- 占用统计 ----------
def _dir_size(p: Path) -> tuple:
    total, n = 0, 0
    try:
        if p.is_file():
            return p.stat().st_size, 1
        for f in p.rglob("*"):
            if f.is_file():
                total += f.stat().st_size
                n += 1
    except Exception:
        pass
    return total, n


def _group_path(key: str) -> list:
    if key == "experiments":
        ps = [d for d in (BASE_DIR / "data").glob("local_exp_*") if d.is_dir()]
        ps += [f for f in (BASE_DIR / "data").glob("server_output*.png")]
        return ps
    if key == "reports":
        return [BASE_DIR / "outputs"]
    return [BASE_DIR / "data" / key]


def usage() -> list:
    out = []
    for key, title, desc in GROUPS:
        total, n = 0, 0
        for p in _group_path(key):
            s, c = _dir_size(p)
            total += s
            n += c
        out.append({"key": key, "title": title, "desc": desc,
                    "size": total, "count": n, "path": str(BASE_DIR / "data" / key)
                    if key != "reports" else str(BASE_DIR / "outputs")})
    return out


# ---------- 清理 ----------
def clean(key: str, keep_latest: int = 0) -> dict:
    """清一类过程文件。reports 可 keep_latest 保留最近 N 份。返回 {freed, files}。

    删除前逐个过 `_may_delete()`：测试进程绝不允许删真实项目里的文件。
    """
    freed, n = 0, 0
    paths = _group_path(key)
    if key == "reports":
        files = sorted([f for f in (BASE_DIR / "outputs").glob("*") if f.is_file()],
                       key=lambda f: f.stat().st_mtime, reverse=True)
        if keep_latest > 0:
            files = files[keep_latest:]
        for f in files:
            if not _may_delete(f):
                _refuse(f)
                continue
            try:
                freed += f.stat().st_size
                f.unlink()
                n += 1
            except Exception:
                pass
        return {"freed": freed, "files": n}
    for p in paths:
        if not _may_delete(p):
            _refuse(p)
            continue
        try:
            if p.is_file():
                freed += p.stat().st_size
                p.unlink()
                n += 1
            elif p.is_dir():
                s, c = _dir_size(p)
                freed += s
                n += c
                shutil.rmtree(p, ignore_errors=True)
        except Exception:
            pass
    return {"freed": freed, "files": n}


_REFUSED: set = set()


def _refuse(p) -> None:
    """只提示一次，避免刷屏。"""
    k = str(p)
    if k in _REFUSED:
        return
    _REFUSED.add(k)
    try:
        print("[storage] 拒绝删除（测试进程不得删真实项目文件）：%s" % k)
    except Exception:
        pass


def clean_process_files(keep_reports: bool = True) -> dict:
    """一键清理过程文件（实验/下载/缓存/日志/核对单）；报告默认保留。"""
    freed, n = 0, 0
    for key in _PROCESS_KEYS:
        r = clean(key)
        freed += r["freed"]
        n += r["files"]
    return {"freed": freed, "files": n}


def fmt_size(n: int) -> str:
    f = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if f < 1024 or unit == "GB":
            return "%.1f %s" % (f, unit)
        f /= 1024
    return "%.1f GB" % f


# ---------- 迁移后路径修复 ----------
_PATH_KEYS = ("doc_path", "local_pcap")
_PATH_LIST_KEYS = ("result_shots", "server_shots", "material_files")


def _find_by_name(name: str):
    for root in ("outputs", "data"):
        base = BASE_DIR / root
        if not base.exists():
            continue
        try:
            for f in base.rglob(name):
                if f.is_file():
                    return str(f)
        except Exception:
            pass
    return None


def repair_paths(db=None) -> int:
    """迁移（挪盘/挪目录）后：修任务数据里的失效绝对路径 → 相对路径。返回修复条数。"""
    if db is None:
        from kernel.db import Database
        db = Database()
    fixed = 0
    for t in db.list_tasks():
        extra = t.get("extra") or {}
        if isinstance(extra, str):
            try:
                import json as _json
                extra = _json.loads(extra) if extra.strip() else {}
            except Exception:
                continue
        if not isinstance(extra, dict):
            continue
        changed = False
        for k in _PATH_KEYS:
            v = extra.get(k)
            if v and not os.path.exists(to_abs(v)):
                found = _find_by_name(os.path.basename(str(v)))
                if found:
                    extra[k] = to_rel(found)
                    changed = True
                    fixed += 1
        for k in _PATH_LIST_KEYS:
            vals = extra.get(k) or []
            if not isinstance(vals, list):
                continue
            new = []
            for v in vals:
                if v and not os.path.exists(to_abs(v)):
                    found = _find_by_name(os.path.basename(str(v)))
                    if found:
                        new.append(to_rel(found))
                        fixed += 1
                        changed = True
                        continue
                new.append(v)
            extra[k] = new
        if changed:
            db.upsert_task({"task_id": t.get("task_id"), "extra": extra}, only=("extra",))
    return fixed