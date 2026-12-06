# -*- coding: utf-8 -*-
"""跑完 tests/ 下所有测试文件（每个文件独立进程，输出 通过/失败 汇总）。

运行：python tools\run_all_tests.py [--only 关键字]
每个测试文件本身就是独立脚本（print PASS/FAIL 后 return code），这里只做汇总，
不引入 pytest 依赖。
"""
from __future__ import annotations
import os
import pathlib
import subprocess
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"


def main() -> int:
    only = ""
    if "--only" in sys.argv:
        i = sys.argv.index("--only")
        only = sys.argv[i + 1] if i + 1 < len(sys.argv) else ""
    timeout = 180
    if "--timeout" in sys.argv:
        try:
            timeout = int(sys.argv[sys.argv.index("--timeout") + 1])
        except Exception:
            pass
    files = sorted(p for p in TESTS.glob("test_*.py") if only in p.name)
    print("共 %d 个测试文件%s\n" % (len(files), ("（筛选：%s）" % only) if only else ""))
    # 声明"这是测试进程"：kernel.paths 会把任何指向生产库 data/app.db 的
    # 打开请求换成进程级临时库，测试再也写不进用户真实数据。
    env = dict(os.environ, DSH_TEST_MODE="1")
    ok_files, bad = [], []
    for p in files:
        t0 = time.time()
        try:
            r = subprocess.run([sys.executable, "-X", "utf8", str(p)],
                               cwd=str(ROOT), env=env, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=timeout)
            rc, so, se = r.returncode, r.stdout or "", r.stderr or ""
        except subprocess.TimeoutExpired as e:
            # 超时不再让整套挂死：明确报出哪个文件、卡了多久（这是真实踩过的坑：
            # 阻塞的模态框会让测试永远不返回，而旧版 runner 没有超时 → 整套无限等待）
            dt = time.time() - t0
            print("✘ %-34s %6.1fs  超时（> %ds）" % (p.name, dt, timeout))
            _so = e.stdout
            if isinstance(_so, bytes):
                _so = _so.decode("utf-8", "replace")
            bad.append((p.name, "TIMEOUT", str(_so or ""),
                        "超过 %d 秒未结束，判定失败（常见原因：离屏下弹了模态框 / "
                        "非 daemon 线程未退出）" % timeout))
            continue
        dt = time.time() - t0
        tail = [l for l in so.strip().splitlines() if l.strip()][-1:] or [""]
        good = rc == 0
        print("%s %-34s %6.1fs  %s" % ("✔" if good else "✘", p.name, dt, tail[0][:90]))
        if good:
            ok_files.append(p.name)
        else:
            bad.append((p.name, rc, so[-2000:], se[-2000:]))
    print("\n结果：%d 文件通过，%d 文件失败（共 %d）" % (len(ok_files), len(bad), len(files)))
    for name, code, out, err in bad:
        print("\n===== 失败：%s（%s） ====="
              % (name, "超时" if code == "TIMEOUT" else "exit %s" % code))
        print(out)
        if str(err).strip():
            print("--- stderr ---")
            print(err)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
