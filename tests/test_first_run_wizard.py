# -*- coding: utf-8 -*-
"""首次使用引导：检测条件、向导字段、保存与跳过（离线）。"""
from __future__ import annotations

import os
import pathlib
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from kernel.config import AppConfig  # noqa: E402

PASS, FAIL = [], []


def check(name, ok, detail=""):
    if ok:
        PASS.append(name)
        print("  ✔ " + name)
    else:
        FAIL.append(name)
        print("  ✘ %s  -- %s" % (name, detail))


class FakeAPI:
    def __init__(self, raw=None):
        self.config = AppConfig(raw=dict(raw or {}))
        self.saves = 0

    def save_config(self):
        self.saves += 1
        return True


def main():
    from PySide6.QtWidgets import QApplication
    from ui.onboarding import FirstRunWizard, needs_onboarding

    app = QApplication.instance() or QApplication([])
    os.environ.pop("DEEPSEEK_API_KEY", None)
    os.environ.pop("DSH_LLM_API_KEY", None)

    print("== A. 何时需要引导 ==")
    a = FakeAPI()
    check("空配置 → 需要引导", needs_onboarding(a))
    a.config.set("account", "username", "13800000000")
    a.config.set("account", "password", "x")
    check("只有账号、没有 Key → 仍需引导", needs_onboarding(a))
    a.config.set("llm", "api_key", "sk-test")
    check("账号 + Key 都齐 → 不弹", not needs_onboarding(a))
    a.config.set("ui", "onboarding_done", True)
    check("已标记完成 → 不弹", not needs_onboarding(a))

    a2 = FakeAPI()
    a2.config.set("ui", "onboarding_done", True)
    check("跳过标记优先", not needs_onboarding(a2))

    print("== B. 向导字段与保存 ==")
    api = FakeAPI()
    w = FirstRunWizard(api)
    check("四页向导", w.stack.count() == 4, w.stack.count())
    check("账号为空时初始页是欢迎", w.stack.currentIndex() == 0)
    w.agree.setChecked(True)
    w.username.setText("13800000000")
    w.password.setText("pw-test")
    w.base_url.setText("https://api.example.com/v1")
    w.api_key.setText("sk-test")
    w.model.setText("model-test")
    w.auto_scan.setChecked(False)
    w.rescue.setChecked(False)
    w._finish()
    cfg = api.config
    check("写到账号", cfg.get("account", "username") == "13800000000"
          and cfg.get("account", "password") == "pw-test", cfg.get("account", "username"))
    check("写到模型", cfg.get("llm", "base_url") == "https://api.example.com/v1"
          and cfg.get("llm", "api_key") == "sk-test"
          and cfg.get("llm", "model") == "model-test", cfg.get("llm", "model"))
    check("标记已完成", bool(cfg.get("ui", "onboarding_done", default=False)))
    check("保存调用一次", api.saves == 1, api.saves)
    check("结果已接受", w.result() == FirstRunWizard.Accepted, w.result())

    print("== C. 稍后配置 ==")
    api2 = FakeAPI()
    w2 = FirstRunWizard(api2)
    w2._skip()
    check("跳过也标记完成", bool(api2.config.get("ui", "onboarding_done", default=False)))
    check("跳过也落盘", api2.saves == 1, api2.saves)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + "；".join(FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
