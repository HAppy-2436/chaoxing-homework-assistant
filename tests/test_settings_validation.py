# -*- coding: utf-8 -*-
"""P2-4 离线测试：设置重组与校验（offscreen）。

A. 5 组标签重组（含个人信息）；B. 枚举中文化（显示中文/存英文）；C. 死设置「作答后自动提交」移除；
D. 就地校验：错值拦截不落盘、合法值落盘；E. 免打扰合并一处（双写兼容）；
F. 恢复默认；G. LLM 测试连接入口；H. 必填标星。
"""
from __future__ import annotations
import os
import sys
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
            "account": {"login_mode": "semi", "username": "u", "password": "p",
                        "save_session": True},
            "llm": {"base_url": "https://api.example.com/v1", "api_key": "k",
                    "model": "m1", "temperature": 0.7, "prompt_style": "student"},
            "humanize": {"choice_accuracy": 0.85, "choice_random_when_unsure": False,
                         "fill_allow_omit": True, "fill_style": "student",
                         "action_delay_ms": [300, 1200], "answer_delay_ms": [800, 2500],
                         "unsure_threshold": 0.4},
            "reminder": {"enable": True, "notify_new_tasks": False,
                         "quiet_hours": [23, 7], "check_interval_min": 10,
                         "rules": [{"name": "r1", "notify_hours": [24, 6, 1]}]},
            "status_watch": {"enabled": True, "confirm_steps": "30,120,300,900",
                             "deadline_hours": 24, "interval_minutes": 15,
                             "full_scan_minutes": 120, "quiet_hours": "0,7",
                             "max_pages_per_round": 3},
            "solver": {"auto_submit": False, "skip_on_uncertain": True},
            "ssh": {"host": "", "port": 22, "user": "", "auth": "key",
                    "password": "", "key_filename": "", "lab_command": ""},
            "selectors": {"work_item": ".work"},
        }
        self.sets = []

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

    def set(self, *keys_and_value):
        *keys, val = keys_and_value
        self.sets.append((tuple(keys), val))
        v = self.d
        for k in keys[:-1]:
            v = v.setdefault(k, {})
        v[keys[-1]] = val


def main():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox
    from ui.settings import SettingsDialog

    app = QApplication.instance() or QApplication([])
    cfg = FakeCfg()
    dlg = SettingsDialog(cfg)
    app.processEvents()

    print("== A. 4 组标签 ==")
    from PySide6.QtWidgets import QTabWidget
    tw = dlg.findChild(QTabWidget)
    labels = [tw.tabText(i) for i in range(tw.count())]
    check("5 组标签（含个人信息）",
          labels == ["个人信息", "课程设置", "账号与登录", "大模型", "作答策略", "提醒与监视",
               "材料与文档", "高级", "界面与交互", "插件"], repr(labels))

    print("== B. 枚举中文化（显示中文/存英文） ==")
    check("登录模式显示中文", dlg.login_mode.currentText() == "半自动",
          dlg.login_mode.currentText())
    check("登录模式存英文", dlg.login_mode.value() == "semi", dlg.login_mode.value())
    dlg.prompt_style.setCurrentText("详细")
    check("作答口吻存英文", dlg.prompt_style.value() == "detailed", dlg.prompt_style.value())

    print("== C. 死设置移除 ==")
    check("『作答后自动提交』已移除", not hasattr(dlg, "auto_submit"))
    from PySide6.QtWidgets import QLabel, QPushButton
    all_text = " ".join(w.text() for w in dlg.findChildren(QLabel)) + \
               " ".join(w.text() for w in dlg.findChildren(QPushButton))
    check("界面上无该文案", "作答后自动提交" not in all_text)

    print("== D. 就地校验：错值拦截 ==")
    warns = []
    orig_w = QMessageBox.warning
    QMessageBox.warning = staticmethod(lambda *a, **k: (warns.append(a), 0)[1])
    try:
        dlg.notify_hours.setText("abc")
        app.processEvents()
        check("非法提前量有红框提示", dlg.notify_hours.styleSheet() != "", dlg.notify_hours.styleSheet())
        dlg._save()
        check("错值 → 弹提示", any("设置有误" in str(a[1]) for a in warns), repr(warns))
        check("错值 → 不落盘不关闭", dlg.result() == 0 and not cfg.sets, repr(cfg.sets))
        dlg.sw_confirm.setText("x,y")
        dlg.notify_hours.setText("24,6,1")
        dlg._save()
        check("确认时刻非法拦截", dlg.result() == 0 and not cfg.sets, repr(cfg.sets))
        dlg.sw_confirm.setText("30,120,300,900")
        dlg.base_url.setText("ftp://bad")
        dlg._save()
        check("接口地址格式拦截", dlg.result() == 0 and not cfg.sets, repr(cfg.sets))

        print("== D2. 合法值落盘 ==")
        dlg.base_url.setText("https://api.example.com/v1")
        dlg.notify_hours.setText("24,6,1.5")
        dlg.quiet_start.setValue(1)
        dlg.quiet_end.setValue(7)
        dlg._save()
        check("合法 → 保存并关闭", dlg.result() != 0)
        check("提前量落盘为数值", cfg.d["reminder"]["rules"][0]["notify_hours"]
              == [24.0, 6.0, 1.5], repr(cfg.d["reminder"]["rules"][0]["notify_hours"]))
        print("== E. 免打扰合并一处 ==")
        check("免打扰写 reminder", cfg.d["reminder"]["quiet_hours"] == [1, 7],
              repr(cfg.d["reminder"]["quiet_hours"]))
        check("免打扰双写 status_watch", cfg.d["status_watch"]["quiet_hours"] == "1,7",
              repr(cfg.d["status_watch"]["quiet_hours"]))
        check("不写死设置 auto_submit",
              not any(k == ("solver", "auto_submit") for k, _v in cfg.sets), repr(cfg.sets))

        print("== F/G/H. 恢复默认 / 测试连接 / 必填标星 ==")
        dlg.notify_hours.setText("zz")
        dlg._restore_defaults()
        check("恢复默认：提前量", dlg.notify_hours.text() == "24,6,1", dlg.notify_hours.text())
        check("恢复默认：确认时刻", dlg.sw_confirm.text() == "30,120,300,900", dlg.sw_confirm.text())
        check("恢复默认：免打扰", (dlg.quiet_start.value(), dlg.quiet_end.value()) == (23, 7))
        check("LLM 测试连接按钮存在", dlg.llm_test_btn.text() == "测试连接")
        dlg.llm_test_btn.setEnabled(False)
        dlg._on_llm_result("✔ 连接成功（0.5 秒）")
        check("测试结果回线程后按钮恢复", dlg.llm_test_btn.isEnabled()
              and "✔" in dlg.llm_result.text(), dlg.llm_result.text())
        from PySide6.QtWidgets import QGroupBox
        star = ""
        for g in dlg.findChildren(QGroupBox):
            if "大模型" in g.title():
                star = g.layout().labelForField(dlg.base_url).text()
        check("必填标星", "*" in star, star)
    finally:
        QMessageBox.warning = orig_w

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
