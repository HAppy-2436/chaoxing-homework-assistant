# -*- coding: utf-8 -*-
"""插件管理（一览 + 启停 + 配置）的回归测试 —— offscreen，不联网，**不碰真实配置**。

背景：用户问「插件底下为啥只有一个导出诊断，按理说应该可以调整每个部分的插件才对啊」。
查下来两个事实：
  · `插件 ▸` 只聚合插件贡献的**菜单命令**，28 个插件里只有 diagnostics 贡献了 1 个；
  · `settings_pages` 扩展点贡献数为 **0** —— "调整每个插件"的界面根本不存在。

本测试锁住补上的那一环，以及"绝不写坏真实文件"这条底线。
"""
from __future__ import annotations
import hashlib
import json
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
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("DSH_TEST_MODE", "1")

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)) if detail and not cond else ""))


def _sha(p: pathlib.Path) -> str:
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except Exception:
        return "-"


def main():
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import Qt
    app = QApplication.instance() or QApplication([])

    real_cfg = ROOT / "config.yaml"
    if not real_cfg.exists():          # 公开仓库只有 example，不提交真实配置
        real_cfg = ROOT / "config.example.yaml"
    cfg_before = _sha(real_cfg)
    db_before = _sha(ROOT / "data" / "app.db")

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="dsh_plugin_"))
    tmp_cfg = tmp / "config.yaml"
    shutil.copy2(real_cfg, tmp_cfg)

    from backend import create_backend
    be = create_backend(config_path=str(tmp_cfg))
    be.start()
    api = be.api

    print("== A. 名录：含未装载的插件 ==")
    cat = api.plugin_catalog()
    check("名录非空", len(cat) >= 20, len(cat))
    check("每条都有必需字段",
          all({"id", "name", "version", "status", "config_section",
               "config_defaults", "config", "contributes", "state"} <= set(p)
              for p in cat), cat[:1])
    ids = {p["id"] for p in cat}
    check("包含 controller / llm / diagnostics", {"controller", "llm", "diagnostics"} <= ids)
    check("全部已装载（真实环境）",
          all(p["status"] == "loaded" for p in cat),
          [p["id"] for p in cat if p["status"] != "loaded"])
    diag = next(p for p in cat if p["id"] == "diagnostics")
    check("diagnostics 的菜单命令被归属统计到",
          (diag["contributes"] or {}).get("commands", 0) >= 1, diag["contributes"])
    reminder = next(p for p in cat if p["id"] == "reminder")
    check("reminder 的 worker 被归属统计到",
          (reminder["contributes"] or {}).get("workers", 0) >= 1, reminder["contributes"])
    llm = next(p for p in cat if p["id"] == "llm")
    check("llm 有配置段与默认值", llm["config_section"] == "llm" and llm["config_defaults"])
    check("llm 当前值覆盖了默认值（base_url 非默认）",
          llm["config"].get("base_url") and llm["config"]["base_url"] != llm["config_defaults"]["base_url"],
          llm["config"].get("base_url"))

    print("== B. 启停：写 plugins.disabled（重启生效）==")
    ok = api.set_plugin_enabled("shots", False)
    check("停用调用成功", ok)
    dis = tmp_cfg.read_text(encoding="utf-8")
    check("临时配置里出现 shots", "shots" in dis, dis[-200:])
    check("plugins.disabled 是列表且含 shots",
          "shots" in (api.get_setting("plugins", "disabled", default=[]) or []))
    api.set_plugin_enabled("shots", True)
    check("重新启用后从 disabled 移除",
          "shots" not in (api.get_setting("plugins", "disabled", default=[]) or []))

    print("== B2. 配置路径必须「粘住」（曾经的真 bug）==")
    # 真实事故：Controller.reload_config() 写死 load_config()（默认路径），
    # 于是 save_config() = 先存到指定文件、再 reload 成默认文件 → 之后每次保存
    # 都悄悄写真实 config.yaml（--config 别的文件形同虚设）。
    check("reload 之后 cfg.path 仍是传入的临时路径",
          str(getattr(api._ctrl.cfg, "path", "")) == str(tmp_cfg),
          getattr(api._ctrl.cfg, "path", None))
    for _i in range(3):
        api.set_plugin_config("humanize", {"fill_style": "pathstick-%d" % _i})
    check("连续保存后路径依然没跑偏",
          str(getattr(api._ctrl.cfg, "path", "")) == str(tmp_cfg),
          getattr(api._ctrl.cfg, "path", None))

    print("== C. 配置写入：只写该插件的段 ==")
    before_humanize = dict(api.get_setting("humanize", default={}) or {})
    ok = api.set_plugin_config("humanize", {"fill_style": "口语化（测试）"})
    check("写入成功", ok)
    check("值已生效",
          api.get_setting("humanize", "fill_style", default="") == "口语化（测试）",
          api.get_setting("humanize", "fill_style", default=None))
    check("同段其它键没被动",
          api.get_setting("humanize", "fill_allow_omit",
                          default=None) == before_humanize.get("fill_allow_omit"),
          (api.get_setting("humanize", default={}), before_humanize))
    check("落到的是**临时**配置文件",
          "口语化（测试）" in tmp_cfg.read_text(encoding="utf-8"))
    check("失败路径不抛异常（空段名）", api.set_plugin_config("", {"x": 1}) is False)

    print("== D. 对话框：列表 / 表单 / 密码框 ==")
    from ui.plugin_dialog import PluginManagerDialog
    dlg = PluginManagerDialog(api, None)
    check("摘要显示总数与状态", "%d 个插件" % len(cat) in dlg.lbl_summary.text(),
          dlg.lbl_summary.text())
    check("列表条数 = 名录条数", dlg.lst.count() == len(cat),
          (dlg.lst.count(), len(cat)))
    # 筛选
    dlg.ed_filter.setText("reminder")
    check("筛选生效", dlg.lst.count() == 1, dlg.lst.count())
    dlg.ed_filter.setText("")
    check("清空筛选后恢复", dlg.lst.count() == len(cat))

    # 切到 llm：表单键齐全 + api_key 用密码框
    row = next(i for i in range(dlg.lst.count())
               if dlg.lst.item(i).data(Qt.UserRole) == "llm")
    dlg.lst.setCurrentRow(row)
    app.processEvents()
    check("llm 选中正确", dlg._cur.get("id") == "llm", dlg._cur.get("id"))
    check("表单生成了全部键",
          set(dlg._editors) == set(llm["config_defaults"]), list(dlg._editors))
    from PySide6.QtWidgets import QCheckBox, QLineEdit, QSpinBox, QDoubleSpinBox
    w_key = dlg._editors["api_key"][0]
    check("api_key 是密码框", isinstance(w_key, QLineEdit)
          and w_key.echoMode() == QLineEdit.Password)
    check("temperature 是小数框", isinstance(dlg._editors["temperature"][0], QDoubleSpinBox))
    check("timeout 是整数框", isinstance(dlg._editors["timeout"][0], QSpinBox))
    check("模型名是普通文本框", isinstance(dlg._editors["model"][0], QLineEdit)
          and dlg._editors["model"][0].echoMode() == QLineEdit.Normal)

    print("== E. 从对话框保存（端到端）==")
    dlg._editors["model"][0].setText("test-model-xyz")
    dlg._on_save()
    check("保存后配置已更新",
          api.get_setting("llm", "model", default="") == "test-model-xyz",
          api.get_setting("llm", "model", default=None))
    check("提示区告知已保存", "已保存" in dlg.lbl_hint.text(), dlg.lbl_hint.text())

    # 停用勾选框 → 保存 → 落到临时配置
    row = next(i for i in range(dlg.lst.count())
               if dlg.lst.item(i).data(Qt.UserRole) == "shots")
    dlg.lst.setCurrentRow(row)
    app.processEvents()
    dlg.chk_enabled.setChecked(False)
    dlg._on_save()
    check("对话框停用写入 disabled",
          "shots" in (api.get_setting("plugins", "disabled", default=[]) or []))
    check("提示告知重启生效", "重启" in dlg.lbl_hint.text(), dlg.lbl_hint.text())
    dlg.chk_enabled.setChecked(True)
    dlg._on_save()

    print("== F. 没有配置段的插件 ==")
    row = next(i for i in range(dlg.lst.count())
               if dlg.lst.item(i).data(Qt.UserRole) == "judge")
    dlg.lst.setCurrentRow(row)
    app.processEvents()
    check("judge 无配置段", not dlg._cur.get("config_section"), dlg._cur.get("config_section"))
    check("此时保存按钮禁用（没有可保存的东西）", not dlg.btn_save.isEnabled())

    print("== G. 插件菜单：管理入口 + 不再双箭头 ==")
    from ui.main_window import MainWindow
    win = MainWindow(api)
    for _ in range(6):
        app.processEvents()
    pm = getattr(win, "_plugin_menu", None)
    check("插件菜单存在", pm is not None)
    check("标题无多余箭头", pm is not None and "▸" not in pm.title(),
          pm.title() if pm else None)
    texts = [a.text() for a in pm.actions() if not a.isSeparator()] if pm else []
    check("第一项是插件管理…", texts and "插件管理…" in texts[0], texts)
    check("仍保留插件贡献的命令（导出诊断包）",
          any("诊断" in t for t in texts), texts)
    check("齿轮里的动作注册表也有它（可查启用状态）",
          win.action("_on_plugin_manager") is not None)
    # 唯一可见入口是 插件 ▸ 的第一项（工具组里刻意不放，避免同文案两处）
    tool_items = []
    for _a in win.top_menu().actions():
        _m = _a.menu()
        if _m is not None and _a.text() == "工具":
            tool_items = [x.text() for x in _m.actions() if not x.isSeparator()]
    check("工具组里不重复放插件管理（避免同文案两处）",
          not any("插件管理" in t for t in tool_items), tool_items)

    print("== H. 底线：真实文件没被碰 ==")
    check("真实 config.yaml 未被修改", _sha(real_cfg) == cfg_before,
          (cfg_before, _sha(real_cfg)))
    check("真实 app.db 未被修改", _sha(ROOT / "data" / "app.db") == db_before)
    check("真实配置里没有测试写入的痕迹",
          "口语化（测试）" not in real_cfg.read_text(encoding="utf-8")
          and "test-model-xyz" not in real_cfg.read_text(encoding="utf-8"))

    be.stop()
    shutil.rmtree(tmp, ignore_errors=True)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
