# -*- coding: utf-8 -*-
"""启动链路真实回归（治"双击啥也打不开"）。

背景：GUI 测试都用 StubCtrl / Controller.__new__ 绕过真实构造，
导致 Controller.__init__ 的 `cfg.get("status_watch", {})`（dict 当 key）
这类启动即崩的错误漏到用户手上，且 pythonw 无控制台 → 静默闪退。

A. 真实 Controller() 离线构建成功（不联网不登录）；
B. 静态扫描：app/ 内无 cfg.get("k", {}) / cfg.get("k", []) 位置默认误用；
C. pythonw main.py --selfcheck 端到端退出 0（pythonw 静默崩溃回归）。
"""
from __future__ import annotations
import os
import re
import sys
import subprocess
import pathlib

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


def main():
    print("== A. 真实 Controller() 离线构建 ==")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        from plugins.controller.service import Controller
        ctrl = Controller()
        check("Controller() 构建成功", True)
        check("StatusWatcher 已注入配置", getattr(ctrl, "watcher", None) is not None)
        check("watcher 配置含默认项",
              isinstance(getattr(ctrl.watcher, "cfg", None), dict)
              and "enabled" in ctrl.watcher.cfg, getattr(ctrl.watcher, "cfg", None))
        ctrl.shutdown()
        check("shutdown 干净退出", True)
    except Exception as e:
        import traceback
        check("Controller() 构建成功", False, traceback.format_exc()[-400:])

    print("== B. 静态扫描：Config.get 位置默认误用 ==")
    pat = re.compile(r"\.cfg\.get\(\s*[\"'][^\"']+[\"']\s*,\s*(\{\}|\[\])")
    bad = []
    # 生产代码现分布于 plugins/ kernel/ ui/ backend/（app/ 已在 M3h 整树删除）；
    # 只扫真实生产模块，避免扫到测试夹具/Section 默认 dict。
    for prod_root in (ROOT / "plugins", ROOT / "kernel", ROOT / "ui", ROOT / "backend"):
        if not prod_root.exists():
            continue
        for p in prod_root.rglob("*.py"):
            for i, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if pat.search(line):
                    bad.append("%s:%d %s" % (p.name, i, line.strip()))
    for p in [ROOT / "main.py", ROOT / "bootstrap.py"]:
        for i, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if pat.search(line):
                bad.append("%s:%d %s" % (p.name, i, line.strip()))
    check("无 cfg.get(key, {}) / (key, []) 误用（须用 default=）", not bad, bad)

    print("== C. pythonw main.py --selfcheck（pythonw 静默崩溃回归） ==")
    exe = pathlib.Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    target = str(pyw if pyw.exists() else exe)
    err_file = ROOT / "tests" / "_tmp_selfcheck_err.txt"
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    # 跑 2 次：teardown 竞态是偶发的（曾观测到 2 连中 1 崩），单次会漏
    rcs, err = [], ""
    for _i in range(2):
        with open(err_file, "w", encoding="utf-8") as fe:
            r = subprocess.run([target, str(ROOT / "main.py"), "--selfcheck"],
                               cwd=str(ROOT), env=env, stdout=fe, stderr=fe,
                               timeout=120)
        rcs.append(r.returncode)
        err += err_file.read_text(encoding="utf-8", errors="replace") if err_file.exists() else ""
    check("selfcheck 2 连退出 0（pythonw 起得来）", all(c == 0 for c in rcs),
          "rcs=%s err=%s" % (rcs, err[-400:]))
    check("selfcheck 无 traceback 泄漏", "Traceback" not in err, err[-400:])
    try:
        err_file.unlink()
    except Exception:
        pass

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
