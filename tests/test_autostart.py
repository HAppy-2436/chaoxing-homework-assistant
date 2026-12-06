# -*- coding: utf-8 -*-
"""开机自启动 + 单动作启动 离线测试。

A. 自启动命令格式（pythonw + main.py + --autostart，路径带引号）；
B. offscreen 测试环境保护（不写注册表，除非 DSH_UI_PERSIST=1）；
C. 注册表 roundtrip：enable → status → disable（结束后恢复初始状态）；
D. bootstrap autostart 子命令干跑；E. 设置界面「开机自启动」开关联动。
"""
from __future__ import annotations
import os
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
    print("== A. 自启动命令格式 ==")
    from plugins.autostart import service as au
    cmd = au.command()
    check("指向 pythonw", "pythonw.exe" in cmd, cmd)
    check("指向 main.py", "main.py" in cmd, cmd)
    check("带 --autostart（隐藏启动）", "--autostart" in cmd, cmd)
    check("路径带引号", '"%s"' % (ROOT / "main.py") in cmd, cmd)

    print("== B. offscreen 测试环境保护 ==")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ.pop("DSH_UI_PERSIST", None)
    check("offscreen 判定不可写", not au._writable())
    ok, msg = au.enable()
    check("offscreen enable 为 dry-run", ok and "dry-run" in msg, msg)
    ok, msg = au.disable()
    check("offscreen disable 为 dry-run", ok and "dry-run" in msg, msg)

    print("== C. 注册表 roundtrip（结束后恢复） ==")
    if sys.platform != "win32":
        check("非 Windows 跳过注册表用例", True)
    else:
        os.environ["DSH_UI_PERSIST"] = "1"
        try:
            check("显式开启后可写", au._writable())
            was_on = au.status()
            ok, msg = au.disable()
            check("disable 成功", ok, msg)
            check("disable 后 status=False", not au.status())
            ok, msg = au.enable()
            check("enable 成功", ok, msg)
            check("enable 后 status=True", au.status())
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, au.RUN_KEY) as k:
                val, _t = winreg.QueryValueEx(k, au.VALUE_NAME)
            check("注册表值=自启动命令", val == au.command(), repr(val))
            # 恢复初始状态（用户本机已开启 → 保持开启）
            if was_on:
                au.enable()
            else:
                au.disable()
            check("恢复初始状态", au.status() == was_on,
                  "was_on=%s now=%s" % (was_on, au.status()))
        finally:
            os.environ.pop("DSH_UI_PERSIST", None)

    print("== D. bootstrap autostart 子命令 ==")
    env = dict(os.environ, DSH_BOOTSTRAP_DRY="1")
    r = subprocess.run([sys.executable, str(ROOT / "bootstrap.py"), "autostart", "status"],
                       capture_output=True, env=env, cwd=str(ROOT), timeout=60)
    out = (r.stdout or b"").decode("gbk", "replace")
    check("autostart status 干跑退出 0", r.returncode == 0, out[:200])
    check("干跑含命令回显", "--autostart" in out, out[:300])

    print("== E. 设置界面开关联动 ==")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from ui.settings import SettingsDialog

    class Section:
        def __init__(self, d):
            self.d = d

        def get(self, k, default=None):
            return self.d.get(k, default)

        def __getattr__(self, name):
            try:
                return self.d[name]
            except KeyError:
                raise AttributeError(name)

    class FakeCfg:
        def __init__(self):
            self.d = {
                "account": {"login_mode": "semi"},
                "llm": {}, "humanize": {"choice_accuracy": 0.85,
                                        "choice_random_when_unsure": False,
                                        "fill_allow_omit": True, "fill_style": "student",
                                        "action_delay_ms": [300, 1200],
                                        "answer_delay_ms": [800, 2500],
                                        "unsure_threshold": 0.4},
                "reminder": {"enable": True, "rules": [{"notify_hours": [24]}]},
                "status_watch": {}, "solver": {"skip_on_uncertain": True},
                "ssh": {"auth": "key"}, "selectors": {},
            }

        @property
        def humanize(self):
            return Section(self.d["humanize"])

        @property
        def reminder(self):
            return Section(self.d["reminder"])

        @property
        def solver(self):
            return Section(self.d["solver"])

        @property
        def ssh(self):
            return Section(self.d["ssh"])

        @property
        def selectors(self):
            return self.d["selectors"]

        def get(self, *keys, default=None):
            v = self.d
            for k in keys:
                if not isinstance(v, dict) or k not in v:
                    return default
                v = v[k]
            return v

        def set(self, *kv):
            pass

        def save(self):
            return True

    app = QApplication.instance() or QApplication([])
    # 设置页的开机自启走后端门面 → 这里用真后端，链路才是真被测到
    from plugins.controller.service import Controller
    from backend import HomeworkAPI
    _be = HomeworkAPI(Controller())
    dlg = SettingsDialog(FakeCfg(), api=_be)
    app.processEvents()
    check("设置含开机自启动开关", hasattr(dlg, "autostart")
          and "自启动" in dlg.autostart.text(), getattr(dlg, "autostart", None))
    calls = []
    # ui/settings.py 现直接 import plugins.autostart.service，需 patch 真实模块
    import plugins.autostart.service as au_mod
    orig_en, orig_dis = au_mod.enable, au_mod.disable
    au_mod.enable = lambda: (calls.append("on"), (True, "ok"))[1]
    au_mod.disable = lambda: (calls.append("off"), (True, "ok"))[1]
    try:
        dlg.autostart.setChecked(True)
        dlg._save()
        check("勾选保存 → enable", calls == ["on"], repr(calls))
        calls.clear()
        dlg2 = SettingsDialog(FakeCfg(), api=_be)
        dlg2.autostart.setChecked(False)
        dlg2._save()
        check("取消勾选保存 → disable", calls == ["off"], repr(calls))
    finally:
        au_mod.enable, au_mod.disable = orig_en, orig_dis
        try:
            _be.shutdown()
        except Exception:
            pass

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
