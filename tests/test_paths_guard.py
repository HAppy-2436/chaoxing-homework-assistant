# -*- coding: utf-8 -*-
"""数据目录护栏离线测试：**测试进程不得写用户 data/**。

背景（真实事故）：`Writer._save()` 直接写模块级 `GEN_DIR`（当时无注入点），
测试每跑一次就往用户 `data/generated` 丢 2 个报告文件——该目录堆到 1146 份，
其中 780 份（68%）是测试垃圾（夹具标题「同一标题」「题」）；
`data/review` 同源，785 份全是「测试课程_第一次作业_*」。
真实交付物与测试残渣混在一起，"哪份报告是最终版"无从判断。

本测试锁三件事：
  A. 测试进程写 data/ → 必须改到进程级临时目录（保留子目录结构）；
  B. `Writer` / `save_review_sheet_ex` 的落盘路径不得在 data/ 下；
  C. 生产进程必须**原样放行**（否则用户产物会被改到临时目录里丢失）。
"""
from __future__ import annotations

import atexit
import os
import pathlib
import shutil
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
DATA = ROOT.joinpath("data").resolve()

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)) if detail and not cond else ""))


def in_data(p) -> bool:
    try:
        return DATA in pathlib.Path(p).resolve().parents
    except Exception:
        return False


def main():
    from kernel import paths

    print("== A. 护栏本身 ==")
    tmp = pathlib.Path(paths.guard_data_path(paths.GENERATED_DIR))
    check("测试进程判定为 test_mode", paths.test_mode())
    check("data/ 写入被改到别处", not in_data(tmp), str(tmp))
    check("保留子目录名 generated", tmp.name == "generated", str(tmp))
    check("落到系统临时目录", str(tmp.resolve()).startswith(str(pathlib.Path(tempfile.gettempdir()).resolve())),
          str(tmp))
    check("同进程内路径稳定", str(paths.guard_data_path(paths.GENERATED_DIR)) == str(tmp))
    outside = ROOT / "outputs" / "x.md"
    check("data/ 之外不受影响", str(paths.guard_data_path(outside)) == str(outside))

    print("== B. 真实写入点不再污染 data/ ==")
    from plugins.lab_report.writer import Writer
    saved = pathlib.Path(Writer(None)._save("护栏测试", "x", ext="md"))
    check("Writer._save 不在 data/", saved.exists() and not in_data(saved), str(saved))

    inj = pathlib.Path(tempfile.mkdtemp(prefix="dsh_test_inject_"))
    atexit.register(lambda: shutil.rmtree(inj, ignore_errors=True))
    s2 = pathlib.Path(Writer(None, out_dir=inj)._save("显式注入", "y", ext="md"))
    check("显式 out_dir 优先于护栏", s2.exists() and inj.resolve() in s2.resolve().parents, str(s2))

    from plugins.review.service import save_review_sheet_ex
    from kernel.models import Task
    ok, p, err, _w = save_review_sheet_ex(
        Task(task_id="T1", course_name="护栏课程", title="护栏作业"), [], [])
    check("核对单不在 data/review", ok and not in_data(p), "%s / %s" % (ok, p or err))

    print("== C. 生产进程必须原样放行 ==")
    saved_env = os.environ.pop(paths.ENV_TEST_MODE, None)
    saved_argv = sys.argv[0]
    try:
        sys.argv[0] = "prod_app.py"          # 非 test_*.py 形态
        check("生产进程判定为非测试", not paths.test_mode())
        got = str(paths.guard_data_path(paths.GENERATED_DIR))
        check("生产进程原样放行", got == str(paths.GENERATED_DIR), got)
    finally:
        sys.argv[0] = saved_argv
        if saved_env is not None:
            os.environ[paths.ENV_TEST_MODE] = saved_env

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
