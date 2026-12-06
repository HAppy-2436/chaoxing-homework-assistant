# -*- coding: utf-8 -*-
"""插件管理：一览 + 启用/停用 + 每个插件的配置。

## 为什么要有这个对话框

用户问「插件底下为啥只有一个导出诊断，按理说应该可以调整每个部分的插件才对啊」。
查下来的事实：`插件 ▸` 菜单只聚合**插件贡献的菜单命令**，而 28 个插件里只有
diagnostics 贡献了一个；而且 `settings_pages` 扩展点**贡献数为 0** —— 没有任何
插件注册过设置页，所以"调整每个插件"的界面根本不存在（那 5 个设置页是硬编码的）。

这个对话框补上那一环：

    左：全部插件（含**未装载**的，否则停用/装载失败的插件列不出来 → 无法重新启用）
    右：清单信息 + 贡献明细 + 启用开关 + **按类型自动生成的配置表单**

## 配置表单怎么来的

插件在 manifest 里声明 `config_section` 与 `config_defaults`，所以表单可以**自动**生成：
bool→勾选框、int→数字框、float→小数框、list→逗号分隔、dict→JSON 框、str→文本框
（键名含 password/secret/token/key 的用密码框）。以后新插件只要声明默认值就自动有界面。

## 安全约定

- 只写 `config.yaml` 里该插件**自己的**配置段，不做跨段写入；
- 启用/停用写 `plugins.disabled`，**重启生效**（运行期拆装要动 worker 和已注册服务，风险大）；
- 密码类字段照常显示在密码框里（本机配置本来就明文存），但日志/提示里不回显。
"""
from __future__ import annotations

import json

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton,
    QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from ui.style import T

# 配置段 → 内置设置页的 key（能"打开设置页"直达）；见 ui/settings.py 的 5 个页
_SECTION_TAB = {
    "account": "account", "browser": "account", "autostart": "account",
    "llm": "llm",
    "profile": "profile",
    "humanize": "solve", "solver": "solve",
    "reminder": "watch", "status_watch": "watch",
    "rescue": "watch",
    "extractor": "extract",
    "selectors": "adv",
}

# 这些键名当密码处理（只影响显示方式）
_SECRET_HINTS = ("password", "passwd", "secret", "token", "api_key", "apikey", "key")

_STATUS_TEXT = {"loaded": "已装载", "disabled": "已停用", "failed": "装载失败",
                "unknown": "? 未装载"}


def _is_secret(key: str) -> bool:
    k = str(key).lower()
    return any(h in k for h in _SECRET_HINTS)


def _parse_list(text: str, orig) -> list:
    """逗号（含中文逗号）分隔 → 列表；能全解析成数字就转数字，否则保持字符串。"""
    parts = [p.strip() for p in str(text).replace("，", ",").split(",") if p.strip()]
    if not parts:
        return []
    def _num(x):
        try:
            return int(x)
        except Exception:
            pass
        try:
            return float(x)
        except Exception:
            return None
    nums = [_num(p) for p in parts]
    if all(n is not None for n in nums):
        return nums
    return parts


class PluginManagerPanel(QWidget):
    """插件一览 + 启停 + 配置（纯面板，可嵌进设置对话框，也可被对话框包起来）。

    拆成面板是为了让**设置成为唯一配置中心**（用户取舍 A）：插件页就是它。
    """

    def __init__(self, api, host_window=None, show_save_button=True):
        super().__init__()
        self.api = api
        self.host_window = host_window
        # 嵌进设置对话框时隐藏自带保存按钮：一个对话框只该有一个「保存」，
        # 否则两个保存按钮作用域不同、还藏在滚动区底部，用户必然困惑。
        self.show_save_button = bool(show_save_button)
        self._catalog: list = []
        self._cur: dict = {}
        self._editors: dict = {}          # key -> (widget, 原始值)
        self._dirty_plugins: set = set()  # 启停改动过的插件 id（重启生效）

        root = QVBoxLayout(self)
        root.setContentsMargins(T.S4, T.S4, T.S4, T.S4)
        root.setSpacing(T.S3)

        head = QHBoxLayout()
        self.lbl_summary = QLabel("正在读取插件…")
        self.lbl_summary.setObjectName("title")
        head.addWidget(self.lbl_summary)
        head.addStretch(1)
        self.ed_filter = QLineEdit()
        self.ed_filter.setPlaceholderText("筛选插件（id / 名称 / 说明）…")
        self.ed_filter.setFixedWidth(240)
        self.ed_filter.textChanged.connect(lambda _t: self._fill_list())
        head.addWidget(self.ed_filter)
        root.addLayout(head)

        body = QHBoxLayout()
        body.setSpacing(T.S4)
        self.lst = QListWidget()
        self.lst.setFixedWidth(300)
        self.lst.currentItemChanged.connect(lambda *_: self._show_current())
        body.addWidget(self.lst)

        right = QWidget()
        self.right_lay = QVBoxLayout(right)
        self.right_lay.setContentsMargins(0, 0, 0, 0)
        self.right_lay.setSpacing(T.S3)
        body.addWidget(right, 1)
        root.addLayout(body, 1)

        foot = QHBoxLayout()
        self.lbl_hint = QLabel("")
        self.lbl_hint.setObjectName("muted")
        self.lbl_hint.setWordWrap(True)
        foot.addWidget(self.lbl_hint, 1)
        self.btn_save = QPushButton("保存这个插件的配置")
        self.btn_save.clicked.connect(self._on_save)
        self.btn_save.setVisible(self.show_save_button)
        foot.addWidget(self.btn_save)
        root.addLayout(foot)

        self._load()

    # ------------------------------------------------------------------
    def _load(self):
        try:
            self._catalog = list(self.api.plugin_catalog() or [])
        except Exception as e:
            self._catalog = []
            self.lbl_summary.setText("读取插件失败：%s" % e)
        n = len(self._catalog)
        by = {}
        for p in self._catalog:
            by[p.get("status", "?")] = by.get(p.get("status", "?"), 0) + 1
        self.lbl_summary.setText(
            "共 %d 个插件　已装载 %d　已停用 %d　失败 %d"
            % (n, by.get("loaded", 0), by.get("disabled", 0), by.get("failed", 0)))
        self._fill_list()

    def _fill_list(self):
        kw = self.ed_filter.text().strip().lower()
        keep = (self._cur or {}).get("id")
        self.lst.blockSignals(True)
        self.lst.clear()
        for p in self._catalog:
            hay = " ".join([str(p.get("id", "")), str(p.get("name", "")),
                            str(p.get("description", ""))]).lower()
            if kw and kw not in hay:
                continue
            mark = {"loaded": "", "disabled": "", "failed": ""}.get(p.get("status"), "?")
            it = QListWidgetItem("%s %s  v%s" % (mark, p.get("name") or p.get("id"),
                                                 p.get("version") or ""))
            it.setData(Qt.UserRole, p.get("id"))
            it.setToolTip("%s\n%s" % (p.get("id"), p.get("description") or ""))
            self.lst.addItem(it)
        if self.lst.count():
            row = 0
            for i in range(self.lst.count()):
                if self.lst.item(i).data(Qt.UserRole) == keep:
                    row = i
                    break
            self.lst.setCurrentRow(row)     # 信号仍屏蔽：不给它机会触发第二次刷新
        self.lst.blockSignals(False)
        self._show_current()                # 唯一一次构建右侧面板

    def _find(self, pid):
        return next((p for p in self._catalog if p.get("id") == pid), None)

    # ------------------------------------------------------------------
    def _clear_right(self):
        """清空右侧。**必须先 setParent(None) 再 deleteLater()**。

        只 deleteLater() 的话，控件在事件循环真正销毁它之前**仍是父窗口的子控件**，
        会继续按旧几何位置绘制 —— 结果就是新面板和旧面板的字叠在一起
        （截图里能直接看到文字重叠）。
        """
        while self.right_lay.count():
            item = self.right_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self._editors = {}

    def _show_current(self):
        it = self.lst.currentItem()
        self._clear_right()
        if it is None:
            self.right_lay.addWidget(QLabel("左侧选择一个插件"))
            self.btn_save.setEnabled(False)
            return
        p = self._find(it.data(Qt.UserRole))
        if p is None:
            self.btn_save.setEnabled(False)
            return
        self._cur = p

        # ---- 清单信息 ----
        g1, f1 = QGroupBox("清单"), QFormLayout()
        g1.setLayout(f1)
        f1.addRow("标识", QLabel(str(p.get("id"))))
        f1.addRow("名称", QLabel("%s v%s" % (p.get("name"), p.get("version"))))
        desc = QLabel(str(p.get("description") or "（无说明）"))
        desc.setWordWrap(True)
        f1.addRow("说明", desc)
        st = str(p.get("status"))
        lab_st = QLabel(_STATUS_TEXT.get(st, st))
        if st == "failed":
            lab_st.setStyleSheet("color:#c0392b;")
            lab_st.setToolTip(str(p.get("error") or ""))
        elif st == "disabled":
            lab_st.setStyleSheet("color:#8a6d3b;")
        f1.addRow("状态", lab_st)
        if p.get("error"):
            err = QLabel(str(p["error"]))
            err.setWordWrap(True)
            err.setStyleSheet("color:#c0392b;")
            f1.addRow("失败原因", err)
        f1.addRow("依赖", QLabel("、".join(p.get("requires") or []) or "无"))
        f1.addRow("提供", QLabel("、".join(p.get("provides") or []) or "无"))
        c = p.get("contributes") or {}
        f1.addRow("贡献", QLabel(
            "服务 %d（%s）· 菜单命令 %d · 设置页 %d · 后台线程 %d · 托盘项 %d · 处理器 %d"
            % (len(c.get("services") or []), "、".join(c.get("services") or []) or "—",
               c.get("commands", 0), c.get("settings_pages", 0), c.get("workers", 0),
               c.get("tray_actions", 0), c.get("task_handlers", 0))))
        self.right_lay.addWidget(g1)

        # ---- 启用/停用 ----
        g2 = QGroupBox("启用 / 停用")
        v2 = QVBoxLayout(g2)
        self.chk_enabled = QCheckBox("启用这个插件（写 config.plugins.disabled）")
        self.chk_enabled.setChecked(not bool((p.get("state") or {}).get("disabled")))
        if p.get("status") == "failed":
            self.chk_enabled.setToolTip("它当前装载失败；修好依赖或配置后再启用")
        v2.addWidget(self.chk_enabled)
        note = QLabel("**改动重启主程序后生效**（插件在启动时完成发现与初始化，"
                      "运行期拆装会牵扯后台线程和已注册服务）。")
        note.setWordWrap(True)
        note.setObjectName("muted")
        v2.addWidget(note)
        self.right_lay.addWidget(g2)

        # ---- 配置 ----
        section = str(p.get("config_section") or "")
        values = dict(p.get("config") or {})
        defaults = dict(p.get("config_defaults") or {})
        g3 = QGroupBox("配置%s" % ("（config.%s）" % section if section else ""))
        v3 = QVBoxLayout(g3)
        if not section:
            lab = QLabel("该插件没有声明配置段（`config_section` 为空）——"
                         "它只提供服务，没有可调项。")
            lab.setWordWrap(True)
            v3.addWidget(lab)
            self.btn_save.setEnabled(False)
        else:
            merged = dict(defaults)
            merged.update(values)            # 当前值优先（含用户加过的键）
            if merged:
                form = QFormLayout()
                for k in merged:
                    w = self._make_editor(k, merged[k])
                    self._editors[k] = (w, merged[k])
                    form.addRow(str(k), w)
                v3.addLayout(form)
            else:
                raw = QPlainTextEdit("{}")
                raw.setFixedHeight(90)
                self._editors["__raw__"] = (raw, {})
                v3.addWidget(QLabel("该配置段当前为空。可直接写 JSON（对象），键值会合并进去："))
                v3.addWidget(raw)
            tab = _SECTION_TAB.get(section)
            if tab:
                btn = QPushButton("打开对应的设置页…")
                btn.setToolTip("这个插件的配置在内置设置页里也有更好用的界面")
                btn.clicked.connect(lambda _c=False, t=tab: self._open_tab(t))
                v3.addWidget(btn)
            self.btn_save.setEnabled(True)
        self.right_lay.addWidget(g3)
        self.right_lay.addStretch(1)

    def _make_editor(self, key: str, value):
        if isinstance(value, bool):
            w = QCheckBox()
            w.setChecked(bool(value))
            return w
        if isinstance(value, int):
            w = QSpinBox()
            w.setRange(-2_000_000_000, 2_000_000_000)
            w.setValue(int(value))
            return w
        if isinstance(value, float):
            w = QDoubleSpinBox()
            w.setDecimals(4)
            w.setRange(-1e9, 1e9)
            w.setValue(float(value))
            return w
        if isinstance(value, (list, tuple)):
            w = QLineEdit(", ".join(str(x) for x in value))
            w.setToolTip("逗号分隔；全为数字时按数字保存")
            return w
        if isinstance(value, dict):
            w = QPlainTextEdit(json.dumps(value, ensure_ascii=False, indent=2))
            w.setFixedHeight(110)
            return w
        w = QLineEdit(str(value))
        if _is_secret(key):
            w.setEchoMode(QLineEdit.Password)
            w.setToolTip("密码类字段（本机 config.yaml 明文保存）")
        return w

    def _open_tab(self, tab: str):
        try:
            win = self.host_window
            if win is not None and hasattr(win, "_on_settings"):
                win._on_settings(tab)
        except Exception:
            pass

    # ------------------------------------------------------------------
    def _on_save(self):
        p = self._cur or {}
        pid = str(p.get("id") or "")
        if not pid or getattr(self, "chk_enabled", None) is None:
            self.lbl_hint.setText("没有选中可保存的插件")
            return []
        problems = []

        # 启用/停用
        want = bool(self.chk_enabled.isChecked())
        was = not bool((p.get("state") or {}).get("disabled"))
        if want != was:
            if self.api.set_plugin_enabled(pid, want):
                self._dirty_plugins.add(pid)
                (p.setdefault("state", {}))["disabled"] = not want
                p["status"] = "loaded" if want else "disabled"
            else:
                problems.append("启停保存失败")

        # 配置
        section = str(p.get("config_section") or "")
        if section and self._editors:
            vals = {}
            for k, (w, orig) in list(self._editors.items()):
                if k == "__raw__":
                    try:
                        obj = json.loads(w.toPlainText() or "{}")
                        if not isinstance(obj, dict):
                            raise ValueError("必须是 JSON 对象")
                        vals.update(obj)
                    except Exception as e:
                        problems.append("JSON 解析失败: %s" % e)
                    continue
                try:
                    vals[k] = self._read_value(w, orig)
                except Exception as e:
                    problems.append("%s 保存失败: %s" % (k, e))
            if vals and not self.api.set_plugin_config(section, vals):
                problems.append("config.%s 写入失败" % section)

        if problems:
            self.lbl_hint.setText("；".join(problems))
            return problems
        bits = []
        if self._dirty_plugins:
            bits.append("启停改动 %d 个插件（重启后生效）：%s"
                        % (len(self._dirty_plugins), "、".join(sorted(self._dirty_plugins))))
        if section and self._editors:
            bits.append("config.%s 已保存" % section)
        self.lbl_hint.setText("；".join(bits) if bits else "没有改动")
        return []

    @staticmethod
    def _read_value(w, orig):
        """控件 → 值（按原始值的类型归一）。"""
        if isinstance(orig, bool):
            return bool(w.isChecked())
        if isinstance(orig, int):
            return int(w.value())
        if isinstance(orig, float):
            return float(w.value())
        if isinstance(orig, (list, tuple)):
            return _parse_list(w.text(), orig)
        if isinstance(orig, dict):
            return json.loads(w.toPlainText() or "{}")
        return w.text()

    def _has_changes(self) -> bool:
        """当前插件有没有被改过（启停勾选 或 任一配置项）。

        **为什么必须先问这个**：内嵌在设置里时，用户点「保存」是为了保存他在
        其它页改的东西；如果插件页什么都没动却照样去写一遍配置，一旦写失败
        就会弹出模态警告（实测把测试卡死在 180s 超时上），而且也是无谓的写盘。
        """
        p = self._cur or {}
        # 没有选中插件、或没有后端（测试里的精简 cfg）→ 没有可保存的东西。
        # **不能**在这里返回 True：那会让"打开设置按保存"去走一次注定失败的写入，
        # 再弹一个模态警告框把调用方卡死（实测把 3 个用例拖到 180s 超时）。
        if not p or getattr(self, "chk_enabled", None) is None:
            return False
        try:
            was = not bool((p.get("state") or {}).get("disabled"))
            if bool(self.chk_enabled.isChecked()) != was:
                return True
        except Exception:
            return False
        for k, (w, orig) in list(self._editors.items()):
            try:
                if k == "__raw__":
                    txt = (w.toPlainText() or "").strip()
                    if txt not in ("", "{}"):
                        return True
                    continue
                if self._read_value(w, orig) != orig:
                    return True
            except Exception:
                return True
        return False

    def save_current(self) -> list:
        """公开入口：保存当前选中插件的启停与配置，返回问题列表（空=成功）。

        设置对话框的「保存」会调它 —— 于是插件页与其它页共用一个保存按钮。
        """
        if not self._has_changes():
            return []            # 没改动就不写盘（也就不可能弹警告）
        try:
            return list(self._on_save() or [])
        except Exception as e:
            return ["插件页保存失败: %s" % e]


class PluginManagerDialog(QDialog):
    """独立打开的插件管理（面板 + 关闭按钮）。

    主界面现在走「设置 → 插件」这一页（配置只有一个家）；
    这个壳保留给需要独立窗口的场合，也让既有测试继续可用。
    """

    def __init__(self, api, parent=None):
        super().__init__(parent)
        self.setWindowTitle("插件管理 —— 谁在跑、谁挂了、每一项怎么调")
        self.resize(980, 660)
        lay = QVBoxLayout(self)
        self.panel = PluginManagerPanel(api, host_window=parent)
        lay.addWidget(self.panel)
        foot = QHBoxLayout()
        foot.addStretch(1)
        btn = QPushButton("关闭")
        btn.clicked.connect(self.accept)
        foot.addWidget(btn)
        lay.addLayout(foot)

    # 兼容既有调用方（main_window 读 dlg._dirty_plugins）
    @property
    def _dirty_plugins(self):
        return self.panel._dirty_plugins

    # 既有测试直接戳这些属性/方法
    def __getattr__(self, name):
        panel = self.__dict__.get("panel")
        if panel is not None and hasattr(panel, name):
            return getattr(panel, name)
        raise AttributeError(name)
