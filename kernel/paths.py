# -*- coding: utf-8 -*-
"""项目路径常量 + **数据库路径的唯一解析与护栏**。

所有目录口径都从这里取，避免各处自己拼路径。

## 为什么这里有一个"测试不得写生产库"的护栏

真实事故（用户报的）：作业列表里冒出一批**不属于任何课程**的作业，标题是
`PT1 / EX1 / MAT1 / SR1 / RPT1` 之类。查下来是测试用 `Controller()` 构造后端，
而 `Controller()` 读真实 `config.yaml` → 打开真实 `data/app.db`，
把夹具任务写进了用户的数据里，而且因为没有课程信息，界面上就显示成
"有作业、没课程"。

所以护栏放在**唯一入口**上：
- `resolve_db_path()` —— 调用方解析库路径时走它；
- `guard_db_path()` —— `kernel.db.Database` 打开库前再走一次（真正的收口点，
  即使有人绕过前者直接 `Database(生产路径)` 也拦得住）。

判定"是不是测试进程"：`DSH_TEST_MODE=1`（run_all_tests.py 会设），
或者直接以 `tests/test_*.py` 形态运行（保证"单独跑一个测试文件"同样安全）。
命中生产库就**自动改用进程级临时库并告警**——不静默污染用户数据，
也不让测试因为护栏而跑不起来。
"""
from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

# 项目根：kernel/ 的上一级
BASE_DIR = Path(__file__).resolve().parent.parent

CONFIG_PATH = BASE_DIR / "config.yaml"
PLUGINS_DIR = BASE_DIR / "plugins"
DATA_DIR = BASE_DIR / "data"
LOGS_DIR = DATA_DIR / "logs"
CACHE_DIR = DATA_DIR / "cache"
GENERATED_DIR = DATA_DIR / "generated"
REVIEW_DIR = DATA_DIR / "review"
BACKUP_DIR = DATA_DIR / "backups"
RESOURCES_DIR = BASE_DIR / "resources"

# 生产数据库：用户真实数据所在，测试绝不允许写
PROD_DB = DATA_DIR / "app.db"

ENV_TEST_MODE = "DSH_TEST_MODE"

_test_db: str | None = None


def ensure_data_dirs() -> None:
    """启动时把数据目录骨架建好（幂等）。"""
    for d in (DATA_DIR, LOGS_DIR, CACHE_DIR, GENERATED_DIR, REVIEW_DIR, BACKUP_DIR,
              DATA_DIR / "submit"):
        try:
            d.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass


def test_mode() -> bool:
    """当前进程是不是测试进程。"""
    if str(os.environ.get(ENV_TEST_MODE, "")).strip() == "1":
        return True
    try:
        name = os.path.basename(sys.argv[0] or "")
    except Exception:
        return False
    return name.startswith("test_") and name.endswith(".py")


def _test_db_path() -> str:
    """本进程专用的临时库（同一个进程内保持一致，测试内读写能对上）。"""
    global _test_db
    if _test_db is None:
        d = tempfile.mkdtemp(prefix="dsh_test_db_")
        _test_db = str(Path(d) / "app.db")
        atexit.register(lambda: shutil.rmtree(d, ignore_errors=True))
    return _test_db


def guard_db_path(path: str | Path) -> str:
    """测试进程想打开生产库 → 改用临时库并告警。返回最终要用的绝对路径。"""
    try:
        p = Path(str(path)).resolve()
    except Exception:
        return str(path)
    try:
        is_prod = p == PROD_DB.resolve()
    except Exception:
        is_prod = False
    if is_prod and test_mode():
        alt = _test_db_path()
        try:
            # 走 stderr：stdout 必须留给 `backend tasks --json` 这类机器可读输出
            # （护栏提示打到 stdout 会把 JSON 变成"前一行是中文提示" → 解析失败）
            print("[paths] 测试进程拒绝使用生产库 data/app.db，已改用临时库：%s" % alt,
                  file=sys.stderr)
        except Exception:
            pass
        return alt
    return str(p)


def resolve_db_path(configured: str | Path | None) -> str:
    """把配置里的 `storage.db_path` 解析成绝对路径（相对项目根）。"""
    raw = str(configured or "data/app.db")
    p = Path(raw)
    if not p.is_absolute():
        p = Path(BASE_DIR) / p
    return guard_db_path(p)


# ---------------------------------------------------------------------------
# 日志路径护栏（与数据库护栏同一套判据）
# ---------------------------------------------------------------------------

_test_log: str | None = None


def _test_log_path() -> str:
    """本进程专用的临时日志（同一个进程内保持一致）。"""
    global _test_log
    if _test_log is None:
        d = tempfile.mkdtemp(prefix="dsh_test_logs_")
        _test_log = str(Path(d) / "app.log")
        atexit.register(lambda: shutil.rmtree(d, ignore_errors=True))
    return _test_log


def guard_log_path(path: str | Path) -> str:
    """测试进程写**用户真实日志目录** → 改到临时目录并告警。

    真实事故：测试跑 `_scan_done` → `_auto_classify_after_scan` → `_diag()`，
    往用户 `data/logs/app.log` 里塞了一行「扫描后补齐：task=3 checked=3 …」，
    事后排查时被当成真实运行记录（"什么时候扫过 3 条？"）。
    落在临时目录里的日志照样能读能测，只是不再污染用户数据。
    """
    try:
        p = Path(str(path)).resolve()
    except Exception:
        return str(path)
    try:
        root = LOGS_DIR.resolve()
        inside = (p == root) or (root in p.parents)
    except Exception:
        inside = False
    if inside and test_mode():
        alt = _test_log_path()
        try:
            print("[paths] 测试进程拒绝写生产日志 %s，已改用临时日志：%s" % (p, alt),
                  file=sys.stderr)
        except Exception:
            pass
        return alt
    return str(p)


# ---------------------------------------------------------------------------
# 数据目录护栏（与数据库/日志同一套判据）
# ---------------------------------------------------------------------------

_test_data_root: str | None = None


def _test_data_dir() -> str:
    """本进程专用的临时数据根（同一进程内保持一致，子路径按原名映射）。"""
    global _test_data_root
    if _test_data_root is None:
        d = tempfile.mkdtemp(prefix="dsh_test_data_")
        _test_data_root = d
        atexit.register(lambda: shutil.rmtree(d, ignore_errors=True))
    return _test_data_root


def guard_data_path(path: str | Path) -> str:
    """测试进程写**用户真实数据目录 data/** → 改到临时数据根并告警。

    真实事故：实验报告 `Writer._save()` 直接写模块级 `GEN_DIR`（当时没有注入点），
    每跑一次测试就往用户 `data/generated` 丢 2 个报告文件——该目录堆到 1146 份，
    其中 780 份（68%）是测试垃圾（标题是夹具用的「同一标题」「题」）；
    `data/review` 同源，785 份全是「测试课程_第一次作业_*」。
    后果不是磁盘占用，而是**真实交付物与测试残渣混在一起**，
    "哪份报告是最终版"无从判断，产物目录失去可信度。

    数据库与日志有各自的专用护栏（`guard_db_path` / `guard_log_path`），
    不要用本函数替代它们。非测试进程原样返回入参（不 resolve），保持调用方口径。
    """
    try:
        p = Path(str(path))
        q = (p if p.is_absolute() else (BASE_DIR / p)).resolve()
        root = DATA_DIR.resolve()
        inside = (q == root) or (root in q.parents)
        rel = q.relative_to(root) if inside else None
    except Exception:
        return str(path)
    if inside and rel is not None and test_mode():
        alt = Path(_test_data_dir()) / rel
        try:
            alt.parent.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        try:
            print("[paths] 测试进程拒绝写生产数据目录 %s，已改用临时目录：%s" % (q, alt),
                  file=sys.stderr)
        except Exception:
            pass
        return str(alt)
    return str(path)
