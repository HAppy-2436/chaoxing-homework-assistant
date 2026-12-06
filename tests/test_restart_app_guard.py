# -*- coding: utf-8 -*-
"""重启脚本的"只杀本程序"守卫回归（2026-10-20 真实事故）。

事故：`tools/restart_app.py` 旧实现只要求进程命令行包含 "main.py"，
于是重启作业自动化时，把用户另一个项目（桌面\\二胡）里
`python main.py --audio C:\\...\\take1.wav ...` 的进程一起 kill 了。

修复后按"本项目的 main.py 绝对路径"匹配；相对路径启动（启动.bat 的
`python main.py`）只认"main.py 后面的参数全是开关"。本文件锁住这两条，
尤其锁住"绝不误杀别的项目 / 测试进程"。
"""
from __future__ import annotations
import importlib.util
import pathlib
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)) if detail and not cond else ""))


def _load():
    path = ROOT / "tools" / "restart_app.py"
    spec = importlib.util.spec_from_file_location("_restart_app_guard", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    print("== 重启脚本只杀本程序（不误伤别的项目/测试）==")
    ra = _load()
    main_py = str(ROOT / "main.py")
    other_proj = pathlib.Path("C:/Users/Li/Desktop/二胡")

    cases = [
        # 本程序：autostart 注册表/重启脚本用的是绝对路径
        ('pythonw "' + main_py + '" --autostart', True, "绝对路径 + --autostart"),
        ('python "' + main_py + '"', True, "绝对路径无参数"),
        # 本程序：启动.bat 用的是相对 main.py（参数只有开关）
        ("python main.py --autostart", True, "相对路径 + 开关"),
        ("python main.py", True, "相对路径无参数"),
        # 别的项目：同样叫 main.py，但参数带文件路径
        ('python main.py --audio "' + str(other_proj / "runs/x.wav") + '" --score y.xml',
         False, "别的项目 main.py + 文件参数"),
        ('python "' + str(other_proj / "main.py") + '" --audio x.wav', False,
         "别的项目 main.py 绝对路径"),
        # 测试/工具进程
        ('python -X utf8 "' + str(ROOT / "tests" / "test_auto_refresh.py") + '"', False,
         "测试进程"),
        ('python "' + str(ROOT / "tools" / "run_all_tests.py") + '"', False,
         "测试汇总进程"),
        # 别的项目同名启动方式（无参数）也不能误认——它不在本项目目录，靠窗口兜底
        ('python "C:/Users/Li/Desktop/别的项目/main.py"', False, "别处 main.py"),
    ]
    for cmd, want, why in cases:
        got = ra._is_our_instance(cmd)
        check("%-4s %s" % ("✔" if want else "✘", why), got is want, "got=%r cmd=%r" % (got, cmd))

    # 兜底取 PID 的入口必须存在且安全（找不到窗口就返回 []，不能抛）
    try:
        pids = ra._window_pid()
        ok = isinstance(pids, list)
    except Exception as e:      # noqa: BLE001
        pids, ok = repr(e), False
    check("窗口标题兜底取 PID 可用且不抛", ok, pids)
    # 只读：确认 run_all_tests 不会被本工具当成自己
    check("不会把测试进程列为本程序",
          not ra._is_our_instance("python tools/run_all_tests.py --only x")
          and not ra._is_our_instance("python tests/test_backend_api.py"), "")

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
