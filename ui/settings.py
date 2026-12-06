# -*- coding: utf-8 -*-
"""设置对话框（需求3/6/10 + P2-4 重组）：4 组标签 · 枚举中文化 · 就地校验 · LLM 测试连接。

- **基本**：账号 + 大模型（必填项标星）；
- **作答**：拟人化 + 答题策略（移除死设置「作答后自动提交」）；
- **提醒与监视**：提醒 + 状态监视（免打扰合并为全局一处）；
- **高级**：扫描器选择器 + 服务器（页面结构变化/实验作业才用）。
- 枚举显示中文、落盘存英文值；文本输入就地校验，错值不落盘；
- 「恢复默认」一键回默认值。
"""
from __future__ import annotations
import time
import threading
from types import SimpleNamespace

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QTabWidget, QWidget, QFormLayout, QLineEdit,
    QComboBox, QDoubleSpinBox, QSpinBox, QCheckBox, QDialogButtonBox,
    QHBoxLayout, QLabel, QPushButton, QScrollArea, QGroupBox, QMessageBox,
    QTableWidget, QTableWidgetItem, QPlainTextEdit, QFileDialog, QHeaderView,
)


class _EmptyProfile:
    """没有后端时的个人信息占位对象。

    只为了让「个人信息」设置页在"未连接后端"时也能正常渲染（字段全空、
    保存按不动），而不是一个 AttributeError 把整个设置对话框带崩。
    """

    def __init__(self):
        self.name = ""
        self.student_id = ""
        self.college = ""
        self.major = ""
        self.klass = ""
        self.phone = ""
        self.courses = []

    def teacher_for(self, course_name: str = "") -> str:
        return ""

    def identity_block(self, course_name: str = "") -> str:
        return ""


class EnumCombo(QComboBox):
    """显示中文标签、存英文值的下拉框（P2-4：枚举中文化）。"""

    def __init__(self, pairs, current: str = "", parent=None):
        super().__init__(parent)
        self._pairs = list(pairs)
        for lab, _v in self._pairs:
            self.addItem(lab)
        self.setValue(current)

    def setValue(self, value: str):
        for i, (_lab, v) in enumerate(self._pairs):
            if v == value:
                self.setCurrentIndex(i)
                return
        self.setCurrentIndex(0)

    def value(self) -> str:
        i = self.currentIndex()
        return self._pairs[i][1] if 0 <= i < len(self._pairs) else self._pairs[0][1]


def _mark_invalid(widget, ok: bool):
    """就地校验视觉反馈：错值红框（P2-4）。"""
    from ui.style import T
    widget.setStyleSheet("" if ok else "border: 1px solid %s;" % T.DANGER)


def _iter_leaf(d, prefix=""):
    """遍历嵌套 dict 的叶子：yield (点分键, 值)（只用于计数/展示）。"""
    for k, v in (d or {}).items():
        key = "%s.%s" % (prefix, k) if prefix else str(k)
        if isinstance(v, dict):
            yield from _iter_leaf(v, key)
        else:
            yield (key, v)


def _is_num_list(text: str) -> bool:
    parts = [x.strip() for x in str(text).replace("，", ",").split(",") if x.strip()]
    if not parts:
        return False
    for p in parts:
        try:
            if float(p) <= 0:
                return False
        except Exception:
            return False
    return True


class SettingsDialog(QDialog):
    _ssh_sig = Signal(str)
    _llm_sig = Signal(str)   # P2-4：LLM 测试连接结果回 GUI 线程

    def __init__(self, cfg, parent=None, registry=None, app=None, pages=None, api=None,
                 tab: str = ""):
        super().__init__(parent)
        self.cfg = cfg
        # 插件设置页来源：**优先显式列表**（后端门面给的 pages），
        # 其次 registry（兼容旧调用/测试），都没有就只用内置页。
        self.pages = list(pages) if pages else None
        self.registry = registry
        # `api` = 后端门面（HomeworkAPI）：个人信息 / 开机自启 / LLM·SSH 连接测试走它。
        # `app` = 交给插件设置页 factory(app) 的对象（保持原语义，插件也只该拿门面）。
        # 两者都可以是 None——没有后端时对话框照常打开，只是这些能力降级为"点不动"，
        # 不再像早先那样直接抛 AttributeError（那是"设置打不开"级别的故障）。
        self.api = api
        self.host = app
        self.plugin_pages = []            # [(SettingsPage, page_obj)] 持有引用
        self.applied_notes = []           # 插件页 apply() 返回的变更说明
        self.setWindowTitle("设置")
        # 具体尺寸在 _build() 之后按实际内容算（见 _resize_to_fit）——
        # 写死宽度会让标签栏出滚动箭头、后面的页签被藏起来
        # 尺寸记忆：关掉再开保持上次大小（此前每次都用 _resize_to_fit 算出来的值，
        # 用户调过的大小关掉就丢）。_qs 可注入，方便测试。
        try:
            from PySide6.QtCore import QSettings as _QS
            self._qs = _QS("chaoxing-auto", "homework-auto")
        except Exception:
            self._qs = None
        self._ssh_sig.connect(self._on_ssh_result)
        self._llm_sig.connect(self._on_llm_result)
        self._want_tab = str(tab or "")
        self._build()
        if self._want_tab:
            self._jump_to(self._want_tab)
        self._resize_to_fit()      # 按内容算默认尺寸：所有标签/选项都要看得见

    # ---------- 结构：5 组标签（P2-4） ----------
    def _build(self):
        root = QVBoxLayout(self)
        tabs = QTabWidget()
        # 记录 key→页签 的映射：右键菜单的「…设置」入口要能直达某一页
        self._tab_keys = {}
        # 按"配置的是什么东西"分页（用户取舍 A：设置 = 唯一配置中心）
        for _key, _title, _factory in (
                ("profile", "个人信息", self._profile_tab),
                ("course", "课程设置", self._course_tab),
                ("account", "账号与登录", self._account_tab),
                ("llm", "大模型", self._llm_tab),
                ("solve", "作答策略", self._solve_tab),
                ("watch", "提醒与监视", self._watch_tab),
                ("extract", "材料与文档", self._extract_tab),
                ("adv", "高级", self._adv_tab),
                ("ui", "界面与交互", self._ui_tab),
                ("plugins", "插件", self._plugins_tab)):
            self._tab_keys[_key] = tabs.addTab(self._scroll(_factory()), _title)
        self._extend_plugin_tabs(tabs)    # P3：插件注册的设置页追加为标签
        self.tabs = tabs
        root.addWidget(tabs)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        # Qt 默认不加载中文翻译 → 按钮会显示成 Save / Cancel。这里显式写中文。
        try:
            bb.button(QDialogButtonBox.Save).setText("保存")
            bb.button(QDialogButtonBox.Cancel).setText("取消")
        except Exception:
            pass
        self.btn_defaults = QPushButton("恢复默认")   # P2-4
        self.btn_defaults.clicked.connect(self._restore_defaults)
        bb.addButton(self.btn_defaults, QDialogButtonBox.ResetRole)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        root.addWidget(bb)

    def _extend_plugin_tabs(self, tabs: QTabWidget):
        """P3：把插件设置页追加为设置对话框的标签。

        factory(app) -> 含 widget()/load()/apply() 的对象（duck typing）。
        additive——不动内置 5 页；任一插件页出错只跳过该页，绝不打断设置对话框。
        页面来源：显式 `pages`（后端门面给的）> `registry.settings_pages()`。
        """
        try:
            if self.pages is not None:
                pages = sorted(self.pages, key=lambda p: (p.group, p.order, p.title))
            elif self.registry is not None:
                pages = sorted(self.registry.settings_pages(),
                               key=lambda p: (p.group, p.order, p.title))
            else:
                return
        except Exception:
            return
        if not pages:
            return
        import traceback as _tb
        for i, page in enumerate(pages):
            try:
                obj = page.factory(self.host)
                w = obj.widget()
                tabs.addTab(self._scroll(w), page.title)
                obj.load()
                self.plugin_pages.append((page, obj))
            except Exception:
                _tb.print_exc()

    def _apply_plugin_pages(self):
        """保存时调用插件页 apply()，收集变更说明（调用方已验证内置项合法）。"""
        for page, obj in self.plugin_pages:
            try:
                notes = obj.apply()
                if notes:
                    self.applied_notes.extend(notes)
            except Exception:
                pass

    @staticmethod
    def _scroll(w: QWidget) -> QScrollArea:
        s = QScrollArea()
        s.setWidgetResizable(True)
        s.setWidget(w)
        return s

    def _jump_to(self, key: str) -> None:
        """跳到内置页签（key: profile/basic/solve/watch/adv）。未知 key 就留在第一页。"""
        try:
            idx = (getattr(self, "_tab_keys", None) or {}).get(str(key))
            if idx is not None:
                self.tabs.setCurrentIndex(int(idx))
        except Exception:
            pass

    def _resize_to_fit(self):
        """按实际内容算默认尺寸：**让所有页签与选项都显示出来**。

        起因（用户反馈）：原来写死 780×680，而 10 个页签的标签栏实测需要 ≈827px，
        于是 Qt 在右端画出一对 ◂▸ 滚动箭头，最后两个页签（界面与交互 / 插件）
        直接被藏起来 —— "设置页默认宽度宽一点，尽量所有选项都能显示"。
        现在：标签栏需求 + 各页内容 sizeHint 取大者，再受屏幕宽度约束。
        """
        try:
            from PySide6.QtWidgets import QApplication
            tb = self.tabs.tabBar()
            need_tab = sum(tb.tabSizeHint(i).width() for i in range(tb.count()))
            need_content = 0
            for i in range(self.tabs.count()):
                w = self.tabs.widget(i)
                inner = w.widget() if hasattr(w, "widget") else w   # QScrollArea 内的真实页
                if inner is not None:
                    need_content = max(need_content, inner.sizeHint().width())
            margins = 48                                 # 对话框边距 + 页签边框
            # 标签栏能全部放下 + 内容最宽的那页也放得下（内容超过 1120 就不硬撑，留给滚动）
            target = max(880, need_tab + margins)
            if need_content:
                target = max(target, min(need_content + margins, 1120))
            # 下限 = "标签栏刚好不出滚动箭头"的位置（拖窄到这个宽度以下就会被藏页签）
            floor = max(720, int(need_tab) + 24)
            try:
                avail = QApplication.primaryScreen().availableGeometry().width() - 100
            except Exception:
                avail = None
            cap = max(860, avail) if avail is not None else 1120
            if cap >= floor:
                # 屏幕放得下 → 宽度落在 [floor, cap]：既不藏页签，也不超出屏幕
                target = min(max(target, floor), cap)
            else:
                # 屏幕比页签需求还窄（小屏/虚拟屏）：顶满屏幕；此时出箭头不可避免
                target = cap
            self.setMinimumWidth(min(int(target), floor))
            # 用户调过就用他调的（别每次打开都跳回算出来的值）
            saved = self._saved_size()
            if saved:
                self.resize(max(int(saved[0]), min(int(target), floor)),
                            max(int(saved[1]), 480))
            else:
                self.resize(int(target), 740)
        except Exception:
            self.resize(900, 740)

    def _saved_size(self):
        """上次用户拖出来的设置窗口尺寸（没有 / 不可信 → None）。"""
        try:
            if self._qs is None or not self._ui_persist_ok():
                return None
            w = int(self._qs.value("settings_w", 0) or 0)
            h = int(self._qs.value("settings_h", 0) or 0)
            if 640 <= w <= 4000 and 420 <= h <= 3000:
                return (w, h)
        except Exception:
            pass
        return None

    @staticmethod
    def _ui_persist_ok() -> bool:
        """offscreen（测试）下不读写 QSettings，避免污染真实用户配置。"""
        try:
            from PySide6.QtGui import QGuiApplication
            return QGuiApplication.platformName() != "offscreen"
        except Exception:
            return True

    def done(self, code):
        """关闭时记住窗口尺寸（点保存/取消/右上角 X 都算）。"""
        try:
            if self._qs is not None and self._ui_persist_ok():
                self._qs.setValue("settings_w", int(self.width()))
                self._qs.setValue("settings_h", int(self.height()))
        except Exception:
            pass
        super().done(code)

    @staticmethod
    def _group(title: str) -> tuple:
        g = QGroupBox(title)
        f = QFormLayout(g)
        return g, f

    def _wrong_rate_hint(self) -> QLabel:
        """目标正确率的实时说明（说清"整卷几道错、错的优先挑难题"）。"""
        lbl = QLabel("")
        lbl.setObjectName("muted")
        lbl.setWordWrap(True)

        def _upd(v=None):
            try:
                acc = float(self.wrong_rate.value())
            except Exception:
                acc = 100.0
            if acc >= 99.95:
                lbl.setText("100%：所有题都按 AI 的正确答案提交，不做任何人设化改错（推荐）。")
            else:
                n = max(1, int(round(30 * (100.0 - acc) / 100.0)))
                lbl.setText("整卷目标正确率 %.1f%%：以 30 题为例，会**故意答错 %d 道**"
                            "（优先挑难题：可靠度低、多选题、题干长的）；"
                            "被改的题保留正确答案，核对框可一键还原。" % (acc, n))
        try:
            self.wrong_rate.valueChanged.connect(_upd)
        except Exception:
            pass
        _upd()
        return lbl

    # ---------- 个人信息 / 课表 ----------
    def _profile_tab(self):
        """姓名/学号/班级 + 课表（课程→任课教师），生成报告自动署名。"""
        w = QWidget()
        v = QVBoxLayout(w)
        self._profile = self.api.profile() if self.api is not None else None
        if self._profile is None:
            self._profile = _EmptyProfile()
        g = QGroupBox("基本信息（生成报告自动署名）")
        f = QFormLayout(g)
        self.pf_name = QLineEdit(self._profile.name)
        self.pf_sid = QLineEdit(self._profile.student_id)
        self.pf_college = QLineEdit(self._profile.college)
        self.pf_major = QLineEdit(self._profile.major)
        self.pf_klass = QLineEdit(self._profile.klass)
        self.pf_phone = QLineEdit(self._profile.phone)
        f.addRow("姓名", self.pf_name)
        f.addRow("学号", self.pf_sid)
        f.addRow("学院", self.pf_college)
        f.addRow("专业", self.pf_major)
        f.addRow("班级", self.pf_klass)
        f.addRow("电话", self.pf_phone)
        v.addWidget(g)

        g2 = QGroupBox("课表（课程 → 任课教师；报告按课程名自动带出教师）")
        v2 = QVBoxLayout(g2)
        self.pf_sched = QPlainTextEdit()
        self.pf_sched.setPlaceholderText(
            "粘贴课表文本后点「解析并添加」。支持带表头的 CSV（最准），如：\n"
            "课程,教师,教室,周次,星期,节次\n"
            "计算机网络实践,李四,实验楼B201,1-16周,周二,3-4节\n"
            "也支持每行一门：计算机网络 李四 周二 3-4节")
        self.pf_sched.setMaximumHeight(96)
        v2.addWidget(self.pf_sched)
        hb = QHBoxLayout()
        b_parse = QPushButton("解析并添加")
        b_parse.clicked.connect(self._on_parse_schedule)
        b_file = QPushButton("导入课表文件…")
        b_file.clicked.connect(self._on_import_schedule)
        b_del = QPushButton("删除选中行")
        b_del.clicked.connect(self._on_del_course_rows)
        hb.addWidget(b_parse)
        hb.addWidget(b_file)
        hb.addWidget(b_del)
        hb.addStretch(1)
        v2.addLayout(hb)
        self.pf_table = QTableWidget(0, 6)
        self.pf_table.setHorizontalHeaderLabels(
            ["课程", "教师", "教室", "周次", "星期", "节次"])
        self.pf_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.pf_table.setMinimumHeight(150)
        for c in self._profile.courses:
            self._append_course_row(c)
        v2.addWidget(self.pf_table)
        self.pf_note = QLabel("解析不出来的行会如实提示；表格内容可直接改，保存即生效。")
        self.pf_note.setObjectName("muted")
        self.pf_note.setWordWrap(True)
        v2.addWidget(self.pf_note)
        v.addWidget(g2)
        v.addStretch(1)
        return w

    def _append_course_row(self, c):
        r = self.pf_table.rowCount()
        self.pf_table.insertRow(r)
        for i, val in enumerate((c.name, c.teacher, c.classroom,
                                 c.weeks, c.day, c.period)):
            self.pf_table.setItem(r, i, QTableWidgetItem(str(val or "")))

    def _on_parse_schedule(self):
        if self.api is None:
            return
        courses, errs = self.api.parse_schedule_text(self.pf_sched.toPlainText())
        self._add_courses(courses, errs)

    def _on_import_schedule(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "导入课表文件", "",
            "课表文件 (*.csv *.tsv *.txt *.xlsx *.doc *.docx *.png *.jpg *.jpeg *.bmp);;"
            "所有文件 (*.*)")
        if not path:
            return
        if self.api is None:
            return
        courses, errs = self.api.import_schedule_file(path)
        self._add_courses(courses, errs)

    def _add_courses(self, courses, errs):
        existing = set()
        for r in range(self.pf_table.rowCount()):
            def cell(i, r=r):
                it = self.pf_table.item(r, i)
                return it.text().strip() if it else ""
            existing.add(cell(0) + "|" + cell(1))
        added = 0
        for c in courses:
            key = str(c.name) + "|" + str(c.teacher)
            if key in existing:
                continue
            self._append_course_row(c)
            existing.add(key)
            added += 1
        note = "新增 %d 门课" % added
        if errs:
            note += "；" + "；".join(errs[:3])
        self.pf_note.setText(note)

    def _on_del_course_rows(self):
        rows = sorted({i.row() for i in self.pf_table.selectedIndexes()}, reverse=True)
        for r in rows:
            self.pf_table.removeRow(r)

    def _save_profile(self):
        """表格/表单 → data/profile.yaml。"""
        try:
            if self.api is None:
                return False
            pf = getattr(self, "_profile", None) or self.api.profile()
            pf.name = self.pf_name.text().strip()
            pf.student_id = self.pf_sid.text().strip()
            pf.college = self.pf_college.text().strip()
            pf.major = self.pf_major.text().strip()
            pf.klass = self.pf_klass.text().strip()
            pf.phone = self.pf_phone.text().strip()
            courses = []
            for r in range(self.pf_table.rowCount()):
                def cell(i, r=r):
                    it = self.pf_table.item(r, i)
                    return it.text().strip() if it else ""
                if cell(0):
                    courses.append(self.api.new_course(
                        name=cell(0), teacher=cell(1), classroom=cell(2),
                        weeks=cell(3), day=cell(4), period=cell(5)))
            pf.courses = courses
            return self.api.save_profile(pf)
        except Exception:
            return False

    def _account_tab(self):
        """账号 / 浏览器 / 开机自启（原「基本」页的前半）。

        大模型独立成页了 —— 它是最常改、最容易配错的一处，不该埋在"基本"里。
        """
        w = QWidget()
        v = QVBoxLayout(w)
        g1, f1 = self._group("账号")
        self.login_mode = EnumCombo(
            [("全自动", "auto"), ("半自动", "semi"), ("全手动", "manual")],
            self.cfg.get("account", "login_mode", default="semi"))
        self.username = QLineEdit(self.cfg.get("account", "username", default=""))
        self.password = QLineEdit(self.cfg.get("account", "password", default=""))
        self.password.setEchoMode(QLineEdit.Password)
        self.save_session = QCheckBox("保存登录态")
        self.save_session.setChecked(bool(self.cfg.get("account", "save_session", default=True)))
        self.autostart = QCheckBox("开机自启动（登录后自动常驻托盘）")
        try:
            self.autostart.setChecked(bool(self.api.autostart_enabled()) if self.api else False)
        except Exception:
            self.autostart.setChecked(False)
        f1.addRow("登录模式", self.login_mode)
        f1.addRow("账号", self.username)
        f1.addRow("密码", self.password)
        f1.addRow("", self.save_session)
        f1.addRow("", self.autostart)
        hint = QLabel("全自动=自动填写并提交表单；半自动=自动填+人工过验证；全手动=全程手动")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        f1.addRow("", hint)
        v.addWidget(g1)

        g2, f2 = self._group("浏览器")
        # 浏览器可见性：**这个偏好必须有个看得见的地方能改**。
        # （曾经它只有主窗口里一个勾选框，界面改版后那个框被收起来，
        #   用户"选了隐藏"却一直弹浏览器，却找不到地方改。）
        self.show_browser = QCheckBox("显示自动化浏览器窗口（不勾＝后台隐藏运行，更快）")
        self.show_browser.setChecked(
            not bool(self.cfg.get("browser", "headless", default=True)))
        self.show_browser.setToolTip(
            "勾选＝能看到浏览器在做什么，便于排查；\n"
            "不勾＝隐藏运行，速度更快也不打扰（推荐）。\n"
            "这是持久设置；临时『查看作业页面』不会改它。")
        f2.addRow("", self.show_browser)
        v.addWidget(g2)
        v.addStretch(1)
        return w

    def _llm_tab(self):
        """大模型（原「基本」页的后半，独立成页）。"""
        w = QWidget()
        v = QVBoxLayout(w)
        g2, f2 = self._group("大模型（* 为必填）")
        self.base_url = QLineEdit(self.cfg.get("llm", "base_url", default=""))
        self.api_key = QLineEdit(self.cfg.get("llm", "api_key", default=""))
        self.api_key.setEchoMode(QLineEdit.Password)
        self.model = QLineEdit(self.cfg.get("llm", "model", default=""))
        self.temperature = QDoubleSpinBox()
        self.temperature.setRange(0.0, 2.0)
        self.temperature.setSingleStep(0.1)
        self.temperature.setValue(float(self.cfg.get("llm", "temperature", default=0.7)))
        self.prompt_style = EnumCombo(
            [("学生口吻", "student"), ("简洁", "concise"), ("详细", "detailed")],
            self.cfg.get("llm", "prompt_style", default="student"))
        f2.addRow("接口地址 *", self.base_url)
        f2.addRow("API Key *", self.api_key)
        f2.addRow("模型 *", self.model)
        f2.addRow("温度", self.temperature)
        f2.addRow("作答口吻", self.prompt_style)
        self.llm_test_btn = QPushButton("测试连接")   # P2-4：当场验证
        self.llm_test_btn.clicked.connect(self._on_llm_test)
        self.llm_result = QLabel("")
        self.llm_result.setWordWrap(True)
        f2.addRow("", self.llm_test_btn)
        f2.addRow("", self.llm_result)
        self.base_url.textChanged.connect(lambda: self._check_llm_fields(silent=True))
        hint2 = QLabel("凭据以明文保存于本机 config.yaml，请勿随意外发；"
                       "反馈问题请用「导出诊断包」（配置自动脱敏）。\n"
                       "不想让它明文落盘：把密钥填到下面备用的「密钥环境变量」那一栏——"
                       "配置里只留变量名，密钥放环境变量里。")
        hint2.setObjectName("muted")
        hint2.setWordWrap(True)
        f2.addRow("", hint2)
        v.addWidget(g2)

        # ---- 备用模型：主模型不可用时自动切过去（引擎见 plugins/llm/service.py 的主备链）----
        # 为什么必须有这个界面：只写在 config.yaml 里的备用链是**用户看不见的**，
        # 出了问题只会看到"模型明明通却报错"或"报告不是我配的模型写的"。
        g3, f3 = self._group("备用模型（主模型不可用时自动切过去）")
        _fb = {}
        try:
            _chain = self.cfg.get("llm", "fallback", default=[]) or []
            _fb = dict((_chain or [{}])[0] or {})
        except Exception:
            _fb = {}
        self.fb_name = QLineEdit(str(_fb.get("name") or ""))
        self.fb_name.setPlaceholderText("例：DeepSeek（只用于日志与界面显示）")
        self.fb_base_url = QLineEdit(str(_fb.get("base_url") or ""))
        self.fb_base_url.setPlaceholderText("留空 = 不启用备用模型")
        self.fb_model = QLineEdit(str(_fb.get("model") or ""))
        self.fb_model.setPlaceholderText("例：deepseek-chat")
        self.fb_key_env = QLineEdit(str(_fb.get("api_key_env") or ""))
        self.fb_key_env.setPlaceholderText("推荐：环境变量名，例 DEEPSEEK_API_KEY")
        self.fb_api_key = QLineEdit(str(_fb.get("api_key") or ""))
        self.fb_api_key.setEchoMode(QLineEdit.Password)
        self.fb_api_key.setPlaceholderText("不推荐：会明文存进 config.yaml")
        f3.addRow("名称", self.fb_name)
        f3.addRow("接口地址", self.fb_base_url)
        f3.addRow("模型", self.fb_model)
        f3.addRow("密钥环境变量", self.fb_key_env)
        f3.addRow("API Key（可选）", self.fb_api_key)
        hint3 = QLabel("两个密钥栏都填时以「API Key」为准；只填「密钥环境变量」时"
                       "程序从该变量读取（改完密钥不需要重新填配置）。\n"
                       "主模型把重试跑完仍失败（余额耗尽 / 认证失败 / 5xx / 网络）才切备用，"
                       "切换会写进日志，不会悄悄换模型。")
        hint3.setObjectName("muted")
        hint3.setWordWrap(True)
        f3.addRow("", hint3)
        v.addWidget(g3)
        v.addStretch(1)
        return w

    def _solve_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        g1, f1 = self._group("拟人化（让作答像人）")
        h = self.cfg.humanize
        self.wrong_rate = QDoubleSpinBox()
        self.wrong_rate.setRange(0.0, 100.0)      # 语义 = **目标正确率**（%）
        self.wrong_rate.setSingleStep(1.0)
        self.wrong_rate.setDecimals(1)
        self.wrong_rate.setSuffix(" %")
        # 目标正确率：优先新键；老键（choice_wrong_rate / choice_accuracy）按 1-错误率折算
        try:
            _acc = float(getattr(h, "target_accuracy", 1.0) or 1.0)
        except Exception:
            _acc = 1.0
        _old_wr = getattr(h, "choice_wrong_rate", None)
        if _old_wr is not None and abs(_acc - 1.0) < 1e-9:
            try:
                _acc = 1.0 - float(_old_wr)
            except Exception:
                pass
        elif getattr(h, "target_accuracy", None) is None:
            _old_acc = getattr(h, "choice_accuracy", None)
            if _old_acc is not None:
                try:
                    _acc = float(_old_acc)
                except Exception:
                    pass
        self.wrong_rate.setValue(max(0.0, min(1.0, _acc)) * 100.0)
        self.wrong_rate.setToolTip(
            "整卷目标正确率：100% = 全部按 AI 的正确答案提交（默认）；"
            "例如 85% = 整卷约 15% 的题会被**故意答错**（优先挑难题）。\n"
            "被改的题会保留正确答案，答案核对框里能看到并可一键还原。")
        self.choice_acc = self.wrong_rate   # 兼容旧代码/旧测试里的名字（就是同一个控件）
        self.rand_unsure = None             # 旧选项已废弃（改错改由整卷抽签决定）
        self.fill_omit = QCheckBox("填空不确定时留空")
        self.fill_omit.setChecked(h.fill_allow_omit)
        self.fill_style = EnumCombo(
            [("学生口吻", "student"), ("简洁", "concise"), ("详细", "detailed")],
            h.fill_style)
        self.act_delay = QSpinBox()
        self.act_delay.setRange(0, 5000)
        self.act_delay.setValue(int(h.action_delay_ms[1]) if h.action_delay_ms else 0)
        self.ans_delay = QSpinBox()
        self.ans_delay.setRange(0, 8000)
        self.ans_delay.setValue(int(h.answer_delay_ms[1]) if h.answer_delay_ms else 0)
        self.unsure_th = QDoubleSpinBox()
        self.unsure_th.setRange(0.0, 1.0)
        self.unsure_th.setSingleStep(0.05)
        self.unsure_th.setValue(float(getattr(h, "unsure_threshold", 0.4) or 0.4))
        f1.addRow("整卷目标正确率", self.wrong_rate)
        f1.addRow("", self.fill_omit)
        f1.addRow("填空口吻", self.fill_style)
        f1.addRow("操作延迟上限(ms)", self.act_delay)
        f1.addRow("作答延迟上限(ms)", self.ans_delay)
        f1.addRow("不确定阈值(置信度)", self.unsure_th)
        f1.addRow("", self._wrong_rate_hint())
        v.addWidget(g1)

        g2, f2 = self._group("答题策略")
        s = self.cfg.solver
        # P2-4：移除死设置「作答后自动提交」（提交永远走人工确认）
        self.skip_uncertain = QCheckBox("不确定的题跳过，留人工")
        self.skip_uncertain.setChecked(bool(s.get("skip_on_uncertain", True)))
        self.recheck = QCheckBox("对可疑答案追加复答校验（多花一次调用/题，降误答）")
        self.recheck.setChecked(bool(s.get("recheck", True)))
        self.recheck.setToolTip(
            "题面有疑点（选项没抓到、图片未识别出字）或置信度偏低时，再问模型一次"
            "『题面是否完整、你是否维持原答案』；改口即判为不可靠，核对框标红。")
        # 这个开关以前只被程序内部读，设置里根本没有入口（真实缺口）；
        # 现补上，右键菜单「步骤配置」里也能一键切换。
        self.review_before_submit = QCheckBox("提交前弹出答案审查（推荐开着）")
        self.review_before_submit.setChecked(bool(s.get("review_before_submit", True)))
        self.review_before_submit.setToolTip(
            "自动作答完成后先给你逐题核对的机会；不勾则作答完成直接进入下一步。")
        f2.addRow("", self.skip_uncertain)
        f2.addRow("", self.recheck)
        f2.addRow("", self.review_before_submit)
        hint = QLabel("提交永远需要在主界面点「确认提交」，此处无自动提交选项。")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        f2.addRow("", hint)
        v.addWidget(g2)
        v.addStretch(1)
        return w

    def _watch_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        g1, f1 = self._group("提醒")
        r = self.cfg.reminder
        self.rem_enable = QCheckBox("启用提醒")
        self.rem_enable.setChecked(bool(r.get("enable", True)))
        self.rem_new = QCheckBox("发现新任务时提醒")   # P2-1：on_new 开关入口
        self.rem_new.setChecked(bool(r.get("notify_new_tasks", False)))
        self.check_min = QSpinBox()
        self.check_min.setRange(1, 120)
        self.check_min.setValue(int(r.get("check_interval_min", 10)))
        self.notify_hours = QLineEdit(",".join(str(x) for x in
            (r.get("rules", [{}])[0].get("notify_hours", [24, 6, 1]))))
        self.rem_test_btn = QPushButton("发送测试通知")
        self.rem_test_btn.setToolTip("立刻发一条系统通知，验证通知通道是否可用")
        self.rem_test_btn.clicked.connect(self._on_test_notify)
        f1.addRow("", self.rem_enable)
        f1.addRow("", self.rem_new)
        f1.addRow("", self.rem_test_btn)
        f1.addRow("检查间隔(分)", self.check_min)
        f1.addRow("提前几小时提醒(逗号分隔)", self.notify_hours)
        self.notify_hours.textChanged.connect(lambda: self._check_num_list(self.notify_hours))
        v.addWidget(g1)

        g2, f2 = self._group("免打扰（提醒与状态监视共用，P2-4 合并一处）")
        qh = r.get("quiet_hours", [23, 7])
        self.quiet_start = QSpinBox()
        self.quiet_start.setRange(0, 23)
        self.quiet_end = QSpinBox()
        self.quiet_end.setRange(0, 23)
        self.quiet_start.setValue(int(qh[0]) if len(qh) > 0 else 23)
        self.quiet_end.setValue(int(qh[1]) if len(qh) > 1 else 7)
        f2.addRow("免打扰起(时)", self.quiet_start)
        f2.addRow("免打扰止(时)", self.quiet_end)
        v.addWidget(g2)

        g3, f3 = self._group("状态监视")
        sw = self.cfg.get("status_watch", default={}) or {}
        self.sw_enable = QCheckBox("启用自动状态检查")
        self.sw_enable.setChecked(bool(sw.get("enabled", True)))
        self.sw_confirm = QLineEdit(str(sw.get("confirm_steps", "30,120,300,900")))
        self.sw_deadline_h = QSpinBox()
        self.sw_deadline_h.setRange(1, 72)
        self.sw_deadline_h.setValue(int(sw.get("deadline_hours", 24)))
        self.sw_interval = QSpinBox()
        self.sw_interval.setRange(5, 240)
        self.sw_interval.setValue(int(sw.get("interval_minutes", 15)))
        self.sw_full = QSpinBox()
        self.sw_full.setRange(0, 720)
        self.sw_full.setValue(int(sw.get("full_scan_minutes", 120)))
        self.sw_max_pages = QSpinBox()
        self.sw_max_pages.setRange(1, 10)
        self.sw_max_pages.setValue(int(sw.get("max_pages_per_round", 3)))
        f3.addRow("", self.sw_enable)
        f3.addRow("提交后确认时刻(秒，逗号分隔)", self.sw_confirm)
        f3.addRow("临近截止关注窗口(小时)", self.sw_deadline_h)
        f3.addRow("轻查间隔(分，自适应×1~4)", self.sw_interval)
        f3.addRow("自动全量刷新间隔(分，0=关)", self.sw_full)
        f3.addRow("每轮最多查课程数", self.sw_max_pages)
        self.sw_confirm.textChanged.connect(lambda: self._check_num_list(self.sw_confirm))
        hint = QLabel("提交后按递进时刻确认平台是否显示已交；临近截止的任务低频跟随；"
                      "自动全量刷新会重新扫全部课程：老师新布置的作业会自动出现在列表里"
                      "（并弹通知点名），手动提交的作业状态也能被发现。"
                      "免打扰时段见上方（全局一处）。")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        f3.addRow("", hint)
        v.addWidget(g3)

        # ---- 截止前自动提交（不可逆）----
        g4, f4 = self._group("截止前自动提交（不可逆）")
        rs = self.cfg.get("rescue", default={}) or {}
        if not isinstance(rs, dict):
            rs = {}
        self.resc_enable = QCheckBox(
            "启用：作业剩余 ≤ N 分钟仍没开始做时，自动完成并提交")
        self.resc_enable.setChecked(bool(rs.get("enabled", True)))
        self.resc_enable.setToolTip(
            "只处理**一点没动过**的在线题（选择/填空/判断/简答/混合）；"
            "实验报告、上传文件类永不自动提交；每项作业默认最多尝试两次。")
        self.resc_lead = QSpinBox()
        self.resc_lead.setRange(1, 60)
        self.resc_lead.setValue(int(rs.get("lead_minutes", 10) or 10))
        self.resc_lead.setSuffix(" 分钟")
        self.resc_retry = QCheckBox("硬失败（登录/网络/浏览器）自动重试一次")
        self.resc_retry.setChecked(int(rs.get("max_attempts", 2) or 2) > 1)
        self.resc_retry.setToolTip(
            "验证码、页面已有作答、平台已交等失败不会重试；"
            "重试前会先复核平台状态，避免重复提交。")
        self.resc_hint = QCheckBox("题干提到课件/附件/视频/阅读材料等资源时，不自动提交（只提醒）")
        self.resc_hint.setChecked(bool(rs.get("skip_if_resource_hint", True)))
        self.resc_exam = QCheckBox("考试也自动提交（不推荐：考试可能有时间/监考规则）")
        self.resc_exam.setChecked(bool(rs.get("include_exams", False)))
        self.resc_dry = QCheckBox("只提醒，不提交（先观察触发时机）")
        self.resc_dry.setChecked(bool(rs.get("dry_run", False)))
        f4.addRow("", self.resc_enable)
        f4.addRow("提前多少分钟触发", self.resc_lead)
        f4.addRow("", self.resc_retry)
        f4.addRow("", self.resc_hint)
        f4.addRow("", self.resc_exam)
        f4.addRow("", self.resc_dry)
        resc_hint = QLabel(
            "该功能只在「快到截止 + 完全没做」时动手；开工前会先复核平台状态"
            "（已交就放弃），并要求本地任务表足够新、大模型已配置。"
            "开始/成功/失败都会发系统通知；失败会进告警横幅。"
            "题干涉及课堂资源时程序无法替你“看”，会只提醒不提交。")
        resc_hint.setObjectName("muted")
        resc_hint.setWordWrap(True)
        f4.addRow("", resc_hint)
        v.addWidget(g4)
        v.addStretch(1)
        return w

    def _adv_tab(self):
        """高级：页面选择器（页面结构变化时在此调整，无需改代码）。"""
        w = QWidget()
        v = QVBoxLayout(w)
        g1, f1 = self._group("扫描器选择器（页面结构变化时在此调整，无需改代码）")
        self._sel_edits = {}
        labels = [
            ("login_user", "登录账号框选择器"),
            ("login_pwd", "登录密码框选择器"),
            ("login_btn", "登录按钮选择器"),
            ("course_link", "课程链接元素"),
            ("course_url_match", "课程URL特征①"),
            ("course_url_match_alt", "课程URL特征②"),
            ("work_item", "作业条目元素"),
            ("work_match", "作业URL特征"),
            ("exam_item", "考试条目元素"),
            ("exam_match", "考试URL特征"),
            ("question_block", "题目块元素"),
            ("question_option", "选项元素"),
        ]
        sel = self.cfg.selectors
        for key, lab in labels:
            ed = QLineEdit(str(sel.get(key, "")))
            self._sel_edits[key] = ed
            f1.addRow(lab, ed)
        v.addWidget(g1)

        v.addStretch(1)
        return w

    def _env_tab(self):
        """实验环境：服务器 SSH（原在「高级」里，SSH 跟"高级"没关系）。"""
        w = QWidget()
        v = QVBoxLayout(w)
        g2, f2 = self._group("服务器（实验类作业在服务器执行命令）")
        s = self.cfg.ssh
        self.ssh_host = QLineEdit(str(s.get("host", "")))
        self.ssh_port = QSpinBox()
        self.ssh_port.setRange(1, 65535)
        self.ssh_port.setValue(int(s.get("port", 22)))
        self.ssh_user = QLineEdit(str(s.get("user", "")))
        self.ssh_auth = EnumCombo(
            [("密钥 / SSH agent", "key"), ("密码", "password")],
            str(s.get("auth", "key")))
        self.ssh_password = QLineEdit(str(s.get("password", "")))
        self.ssh_password.setEchoMode(QLineEdit.Password)
        self.ssh_key = QLineEdit(str(s.get("key_filename", "")))
        self.ssh_lab_cmd = QLineEdit(str(s.get("lab_command", "")))
        self.ssh_test_btn = QPushButton("测试连接")
        self.ssh_test_btn.clicked.connect(self._on_ssh_test)
        self.ssh_result = QLabel("")
        self.ssh_result.setWordWrap(True)
        f2.addRow("主机", self.ssh_host)
        f2.addRow("端口", self.ssh_port)
        f2.addRow("用户名", self.ssh_user)
        f2.addRow("认证方式", self.ssh_auth)
        f2.addRow("密码/密钥口令", self.ssh_password)
        f2.addRow("私钥路径(留空=默认)", self.ssh_key)
        f2.addRow("实验命令(跑实验用)", self.ssh_lab_cmd)
        f2.addRow("", self.ssh_test_btn)
        f2.addRow("", self.ssh_result)
        hint = QLabel("密钥=复用本地终端 SSH 密钥/agent（推荐，与 ssh 命令一致）；密码=密码登录。"
                      "实验命令是实验类作业在服务器执行的命令，输出会写入实验报告。")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        f2.addRow("", hint)
        v.addWidget(g2)
        hint2 = QLabel("本机实验（Wireshark 抓包）与终端截图渲染的配置在「插件」页里逐项调整。")
        hint2.setObjectName("muted")
        hint2.setWordWrap(True)
        v.addWidget(hint2)
        v.addStretch(1)
        return w

    def _extract_tab(self):
        """材料与文档：附件抽取/OCR 的大小与页数上限（document 插件的 extractor 段）。

        以前这段配置**完全没有界面**，只能手改 config.yaml。
        """
        w = QWidget()
        v = QVBoxLayout(w)
        e = self.cfg.get("extractor", default={}) or {}
        g, f = self._group("附件 / OCR 抽取上限")
        self.ex_max_bytes = QSpinBox()
        self.ex_max_bytes.setRange(0, 500)
        self.ex_max_bytes.setSuffix(" MB")
        self.ex_max_bytes.setValue(int(e.get("max_bytes", 8 * 1024 * 1024) // (1024 * 1024)))
        self.ex_max_pages = QSpinBox()
        self.ex_max_pages.setRange(0, 500)
        self.ex_max_pages.setSuffix(" 页")
        self.ex_max_pages.setValue(int(e.get("max_pages", 40)))
        self.ex_max_seconds = QSpinBox()
        self.ex_max_seconds.setRange(0, 600)
        self.ex_max_seconds.setSuffix(" 秒")
        self.ex_max_seconds.setValue(int(e.get("max_seconds", 60)))
        f.addRow("单文件大小上限", self.ex_max_bytes)
        f.addRow("文档取前几页", self.ex_max_pages)
        f.addRow("OCR 最长耗时", self.ex_max_seconds)
        v.addWidget(g)
        hint = QLabel("上限越大，能读到的材料越全，但扫描/生成报告越慢。0 表示不限制。")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        v.addWidget(hint)
        v.addStretch(1)
        return w

    def _ui_tab(self):
        """界面与交互：双击行为、启动自动扫描（原先两者都没有界面入口）。

        - 双击行为：`ui.double_click`，取值表来自 MainWindow.DOUBLE_CLICK_CHOICES
          （**唯一取值来源**，设置页的文案不会与代码走样）；
        - 启动自动扫描：`startup.auto_scan` —— 这个开关以前**根本没有界面**，
          只能在 config.yaml 里手改。
        """
        w = QWidget()
        v = QVBoxLayout(w)

        g1, f1 = self._group("鼠标")
        from ui.main_window import MainWindow
        self.double_click = EnumCombo(
            [(label, key) for key, label, _tip in MainWindow.DOUBLE_CLICK_CHOICES],
            str(self.cfg.get("ui", "double_click",
                             default=MainWindow._DOUBLE_CLICK_DEFAULT)))
        f1.addRow("双击作业行", self.double_click)
        dc_hint = QLabel("")
        dc_hint.setObjectName("muted")
        dc_hint.setWordWrap(True)

        def _refresh_hint(*_a):
            tips = {k: t for k, _l, t in MainWindow.DOUBLE_CLICK_CHOICES}
            dc_hint.setText(tips.get(self.double_click.value(), ""))
        try:
            self.double_click.currentIndexChanged.connect(_refresh_hint)
        except Exception:
            pass
        _refresh_hint()
        f1.addRow("", dc_hint)
        key_hint = QLabel("键盘：回车 = 打开原网页；Ctrl+Enter = 执行「下一步」"
                          "（快捷键固定，不受这里影响）")
        key_hint.setObjectName("muted")
        key_hint.setWordWrap(True)
        f1.addRow("", key_hint)
        v.addWidget(g1)

        # ---- 窗口：点叉是退出还是最小化到托盘 ----
        g_win, f_win = self._group("窗口")
        _ca_keys = dict((k, 1) for k, _l, _t in MainWindow.CLOSE_ACTION_CHOICES)
        _cur_ca = str(self.cfg.get("ui", "close_action", default="") or "")
        if _cur_ca not in _ca_keys:
            # 兼容旧键：没设过 close_action 的老用户，实际行为要看 tray_hint_done——
            # 下拉必须显示**真实生效值**，否则会出现"设置里显示询问、实际却静默进托盘"
            _cur_ca = ("tray" if bool(self.cfg.get("ui", "tray_hint_done", default=False))
                       else MainWindow._CLOSE_ACTION_DEFAULT)
        self.close_action = EnumCombo(
            [(label, key) for key, label, _tip in MainWindow.CLOSE_ACTION_CHOICES],
            _cur_ca)
        f_win.addRow("点关闭按钮（✕）时", self.close_action)
        ca_hint = QLabel("")
        ca_hint.setObjectName("muted")
        ca_hint.setWordWrap(True)

        def _refresh_ca_hint(*_a):
            tips = {k: t for k, _l, t in MainWindow.CLOSE_ACTION_CHOICES}
            ca_hint.setText(tips.get(self.close_action.value(), ""))
        try:
            self.close_action.currentIndexChanged.connect(_refresh_ca_hint)
        except Exception:
            pass
        _refresh_ca_hint()
        f_win.addRow("", ca_hint)
        v.addWidget(g_win)

        g2, f2 = self._group("启动")
        self.auto_scan = QCheckBox("启动后自动登录并扫描（关掉＝启动后什么都不做）")
        # 默认值必须与 main_window._auto_start 一致（那里是 default=True）——
        # 两处不一致会出现"设置里没勾、程序却在自动扫描"的鬼状态。
        self.auto_scan.setChecked(bool(self.cfg.get("startup", "auto_scan", default=True)))
        self.auto_scan.setToolTip("开启后：启动 → 自动登录 → 扫描作业 → 自动识别作业形式；\n"
                                  "关闭后：启动后停在列表上，需要你按 F5。")
        f2.addRow("", self.auto_scan)
        # 刻意**不做**"启动时不显示窗口"这类开关：那需要改启动流程 + 依赖托盘取回窗口，
        # 而且我一度按印象加了个 startup.show_window —— 代码里根本没这个键，
        # 那就是个死开关（本项目刚清理过一批）。宁缺勿假。
        v.addWidget(g2)
        v.addStretch(1)
        return w

    def _plugins_tab(self):
        """插件页：设置成为**唯一配置中心**（用户取舍 A）。

        原来「插件管理」是另一个对话框，和设置改同一份配置 —— 两处入口、
        两套控件、两个"保存"，是冲突源。现在它就是设置里的一页。
        """
        from ui.plugin_dialog import PluginManagerPanel
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        if getattr(self, "api", None) is None:
            # 没有后端（例如测试里只给了 cfg）→ 不建面板：读不到插件，也无从保存
            v.addWidget(QLabel("当前没有可用的后端门面，无法列出插件。"))
            return w
        # 嵌进设置：隐藏面板自带的保存按钮，统一走对话框的「保存」
        self.plugin_panel = PluginManagerPanel(self.api, host_window=self.parent(),
                                              show_save_button=False)
        v.addWidget(self.plugin_panel)
        return w

    # ---------- 就地校验（P2-4：错值不落盘） ----------
    def _check_num_list(self, ed: QLineEdit) -> bool:
        ok = _is_num_list(ed.text())
        _mark_invalid(ed, ok)
        ed.setToolTip("" if ok else "请填正数列表，逗号分隔，如 24,6,1")
        return ok

    def _check_llm_fields(self, silent: bool = False) -> bool:
        url = self.base_url.text().strip()
        ok = (not url) or url.startswith("http://") or url.startswith("https://")
        _mark_invalid(self.base_url, ok)
        if not ok and not silent:
            self.llm_result.setText("接口地址应以 http:// 或 https:// 开头")
        # 备用模型的地址同样要校验（留空 = 不启用备用，是合法状态）
        try:
            fb = self.fb_base_url.text().strip()
            fb_ok = (not fb) or fb.startswith("http://") or fb.startswith("https://")
            _mark_invalid(self.fb_base_url, fb_ok)
            ok = ok and fb_ok
            if not fb_ok and not silent:
                self.llm_result.setText("备用模型的接口地址应以 http:// 或 https:// 开头")
        except Exception:
            pass
        return ok

    def _validate_all(self) -> str:
        """返回错误说明；空串=全部合法。"""
        if not self._check_num_list(self.notify_hours):
            return "『提前几小时提醒』应为正数列表（逗号分隔），如 24,6,1"
        if not self._check_num_list(self.sw_confirm):
            return "『提交后确认时刻』应为正数列表（逗号分隔，秒），如 30,120,300,900"
        if not self._check_llm_fields(silent=True):
            return "『接口地址』应以 http:// 或 https:// 开头"
        return ""

    # ---------- LLM 测试连接（P2-4） ----------
    def _on_test_notify(self):
        """发一条测试通知（从齿轮菜单搬进来：调试动作不该占主菜单的位置）。"""
        try:
            ok = bool(self.api is not None and self.api.test_notify())
        except Exception:
            ok = False
        self.rem_test_btn.setText("已发送" if ok else "发送失败（看日志）")
        QTimer.singleShot(2500, lambda: self.rem_test_btn.setText("发送测试通知"))

    def _on_llm_test(self):
        self.llm_result.setText("测试中…")
        self.llm_test_btn.setEnabled(False)
        # 把**备用链也带上**：这个按钮要回答的是"我这套大模型配置能用吗"，
        # 而不只是"我填的这个地址通不通"。主模型挂、备用兜住时，
        # 返回文案会写成"主模型不可用，已改用备用「X」"（见 backend/api.py::test_llm）。
        ns = SimpleNamespace(
            base_url=self.base_url.text().strip(), api_key=self.api_key.text().strip(),
            model=self.model.text().strip(), temperature=self.temperature.value(),
            timeout=30, fallback=self._fb_chain_from_form())

        def run():
            t0 = time.time()
            try:
                if self.api is None:
                    self._llm_sig.emit("未连接后端，无法测试")
                    return
                ok, msg = self.api.test_llm(ns)
                dt = time.time() - t0
                if ok:
                    self._llm_sig.emit("连接成功（%.1f 秒）%s" % (dt, msg))
                else:
                    self._llm_sig.emit("连接失败: " + str(msg)[:120])
            except Exception as e:
                self._llm_sig.emit("连接失败: " + str(e)[:120])
        threading.Thread(target=run, daemon=True, name="llm-test").start()

    def _on_llm_result(self, msg):
        self.llm_test_btn.setEnabled(True)
        self.llm_result.setText(str(msg))

    def _on_ssh_test(self):
        self.ssh_result.setText("测试中…")
        cfg = {"host": self.ssh_host.text().strip(), "port": self.ssh_port.value(),
               "user": self.ssh_user.text().strip(), "auth": self.ssh_auth.value(),
               "password": self.ssh_password.text(),
               "key_filename": self.ssh_key.text().strip()}

        def run():
            try:
                if self.api is None:
                    self._ssh_sig.emit("未连接后端，无法测试")
                    return
                ok, msg = self.api.test_ssh(cfg)
                self._ssh_sig.emit(("成功：" if ok else "失败：") + msg)
            except Exception as e:
                self._ssh_sig.emit("测试失败: " + str(e)[:120])
        threading.Thread(target=run, daemon=True).start()

    def _on_ssh_result(self, msg):
        self.ssh_result.setText(str(msg))

    # ---------- 恢复默认（P2-4） ----------
    def _restore_defaults(self):
        self.login_mode.setValue("semi")
        self.save_session.setChecked(True)
        self.temperature.setValue(0.7)
        self.prompt_style.setValue("student")
        # 「恢复默认」= 目标正确率 100%（全对，不做任何人设化改错）
        self.wrong_rate.setValue(100.0)
        self.fill_omit.setChecked(True)
        self.fill_style.setValue("student")
        self.act_delay.setValue(1200)
        self.ans_delay.setValue(2500)
        self.unsure_th.setValue(0.4)
        self.rem_enable.setChecked(True)
        self.rem_new.setChecked(False)
        self.check_min.setValue(10)
        self.notify_hours.setText("24,6,1")
        self.quiet_start.setValue(23)
        self.quiet_end.setValue(7)
        self.sw_enable.setChecked(True)
        self.sw_confirm.setText("30,120,300,900")
        self.sw_deadline_h.setValue(24)
        self.sw_interval.setValue(15)
        self.sw_full.setValue(120)
        self.sw_max_pages.setValue(3)
        self.skip_uncertain.setChecked(True)
        # 点叉行为也要回默认（默认 = 「每次询问」，即首次使用时弹一次）
        try:
            from ui.main_window import MainWindow as _MW
            self.close_action.setValue(_MW._CLOSE_ACTION_DEFAULT)
        except Exception:
            pass

    # ---------- 课程设置（全局 → 课程 → 单任务 的中间层） ----------
    def _course_tab(self):
        """课程层设置页：给"这门课的所有作业"配一套，未覆盖的项继承全局。

        这一页补上的是原先完全缺失的一层：模板/材料/策略以前只能全局配，
        需要按课区别时只能靠命名巧合。单条作业还能在右键「步骤配置」里再覆盖。
        """
        w = QWidget()
        v = QVBoxLayout(w)
        tip = QLabel(
            "课程层：这门课的所有作业都生效。**没勾「覆盖」的项一律继承全局**；"
            "单条作业还可以在右键「步骤配置」里再覆盖一次（优先级最高）。\n"
            "账号、API key 等凭据只能全局配置，不会出现在这一页。")
        tip.setWordWrap(True)
        tip.setObjectName("muted")
        v.addWidget(tip)

        row = QHBoxLayout()
        row.addWidget(QLabel("课程："))
        self.course_combo = QComboBox()
        row.addWidget(self.course_combo, 1)
        self.b_course_reload = QPushButton("重新载入")
        self.b_course_clear = QPushButton("清除这门课的全部覆盖")
        row.addWidget(self.b_course_reload)
        row.addWidget(self.b_course_clear)
        v.addLayout(row)

        self.course_hint = QLabel("")
        self.course_hint.setObjectName("muted")
        self.course_hint.setWordWrap(True)
        v.addWidget(self.course_hint)

        self.course_form = QWidget()
        self.course_form_lay = QFormLayout(self.course_form)
        self.course_form_lay.setLabelAlignment(Qt.AlignRight)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setWidget(self.course_form)
        v.addWidget(sc, 1)

        self._course_edits = {}          # dotted -> {override, editor, source, spec}
        self._course_ok = True           # 后端不可用时整页降级为只读说明
        self.b_course_reload.clicked.connect(self._load_courses)
        self.b_course_clear.clicked.connect(self._clear_course_overrides)
        self.course_combo.currentIndexChanged.connect(lambda _i: self._load_course_form())
        self._load_courses()
        return w

    def _load_courses(self):
        try:
            courses = list(self.api.list_courses() or []) if self.api is not None else []
        except Exception:
            courses = []
        cur = self.course_combo.currentData() if hasattr(self, "course_combo") else None
        self.course_combo.blockSignals(True)
        self.course_combo.clear()
        for c in courses:
            label = str(c.get("name") or c.get("course_id"))
            if c.get("teacher"):
                label += "（%s）" % c["teacher"]
            self.course_combo.addItem(label, str(c.get("course_id") or ""))
        if not courses:
            self.course_combo.addItem("（还没有课程：先扫描作业）", "")
        if cur:
            i = self.course_combo.findData(cur)
            if i >= 0:
                self.course_combo.setCurrentIndex(i)
        self.course_combo.blockSignals(False)
        self._load_course_form()

    def _course_editor(self, spec: dict):
        """按类型给控件（与插件配置表单同一套约定）。"""
        kind = str(spec.get("kind") or "str")
        secret = bool(spec.get("secret"))
        if kind == "bool":
            return QCheckBox()
        if kind == "int":
            e = QSpinBox(); e.setRange(-10_000_000, 10_000_000)
            return e
        if kind == "float":
            e = QDoubleSpinBox(); e.setRange(-1e9, 1e9); e.setDecimals(3)
            return e
        e = QLineEdit()
        if secret:
            e.setEchoMode(QLineEdit.Password)
        if kind in ("list", "dict"):
            e.setPlaceholderText("逗号分隔" if kind == "list" else "JSON")
        return e

    @staticmethod
    def _course_editor_get(kind: str, ed):
        if kind == "bool":
            return bool(ed.isChecked())
        if kind == "int":
            return int(ed.value())
        if kind == "float":
            return float(ed.value())
        return str(ed.text())

    def _course_editor_set(self, kind: str, ed, value):
        try:
            if kind == "bool":
                ed.setChecked(bool(value))
            elif kind == "int":
                ed.setValue(int(float(value or 0)))
            elif kind == "float":
                ed.setValue(float(value or 0))
            elif kind == "list":
                if isinstance(value, (list, tuple)):
                    ed.setText(",".join(str(x) for x in value))
                else:
                    ed.setText(str(value or ""))
            else:
                ed.setText("" if value is None else str(value))
        except Exception:
            pass

    def _load_course_form(self):
        """按当前选中的课程重建表单：每项一个「覆盖」勾 + 编辑器 + 来源。"""
        try:
            while self.course_form_lay.count():
                item = self.course_form_lay.takeAt(0)
                wid = item.widget()
                if wid is not None:
                    wid.deleteLater()
        except Exception:
            pass
        self._course_edits = {}
        cid = self.course_combo.currentData() or ""
        if self.api is None or not cid:
            self.b_course_clear.setEnabled(False)
            self.course_hint.setText("先扫描作业，让程序知道有哪些课程。")
            return
        self.b_course_clear.setEnabled(True)
        try:
            eff = self.api.course_effective_map(cid) or {}
        except Exception:
            eff = {}
        try:
            own = self.api.course_overrides(cid) or {}
        except Exception:
            own = {}
        n_ov = len([1 for _ in _iter_leaf(own)])
        self.course_hint.setText(
            "这门课当前覆盖了 %d 项设置；其余全部继承全局。"
            "（每条作业还可在右键「步骤配置」里单独覆盖）" % n_ov)

        groups: dict = {}
        for dotted, r in (eff or {}).items():
            groups.setdefault(str(r.get("group") or "其它"), []).append((dotted, r))
        for gname in sorted(groups):
            box = QGroupBox(gname)
            fl = QFormLayout(box)
            fl.setLabelAlignment(Qt.AlignRight)
            for dotted, r in sorted(groups[gname]):
                kind = str(r.get("kind") or "str")
                ov = QCheckBox("覆盖")
                ov.setToolTip("勾上=这门课单独设一个值；不勾=继承全局（清除已有的课程覆盖）")
                is_course = str(r.get("scope")) == "course"
                ov.setChecked(is_course)
                ed = self._course_editor(r)
                self._course_editor_set(kind, ed, r.get("value"))
                src = QLabel(str(r.get("source") or ""))
                src.setObjectName("muted")
                lab = QLabel(str(r.get("label") or dotted))
                if r.get("hint"):
                    lab.setToolTip(str(r["hint"]))
                ed.setEnabled(bool(is_course))
                def _toggle(on, _ed=ed, _src=src, _dotted=dotted):
                    _ed.setEnabled(bool(on))
                    _src.setText("课程覆盖" if on
                                 else (self._inherited_source(_dotted) or "跟随全局"))
                ov.toggled.connect(_toggle)
                row2 = QWidget()
                h = QHBoxLayout(row2)
                h.setContentsMargins(0, 0, 0, 0)
                h.addWidget(ed, 1)
                h.addWidget(src)
                fl.addRow(lab, row2)
                fl.addRow("", ov)
                self._course_edits[dotted] = {"override": ov, "editor": ed,
                                              "source": src, "spec": r, "kind": kind}
            self.course_form_lay.addRow(box)

    def _inherited_source(self, dotted: str) -> str:
        """未覆盖时来自哪里（只说全局，避免和课程层的"课程覆盖"混淆）。"""
        return "跟随全局"

    def _clear_course_overrides(self):
        cid = self.course_combo.currentData() or ""
        if not cid:
            return
        if QMessageBox.question(
                self, "清除课程覆盖",
                "确定清除这门课的全部覆盖？\n（这些设置会恢复为继承全局，"
                "全局设置与单条作业的覆盖都不受影响）") != QMessageBox.Yes:
            return
        try:
            self.api.clear_course_overrides(cid)
            self.applied_notes.append("已清除课程覆盖：%s" % self.course_combo.currentText())
            self._load_course_form()
        except Exception as e:
            QMessageBox.warning(self, "清除失败", str(e)[:160])

    def _apply_course_page(self) -> list:
        """保存时把课程层改动落盘。→ 错误说明列表（空 = 全部成功）。"""
        errs = []
        cid = self.course_combo.currentData() if hasattr(self, "course_combo") else ""
        if self.api is None or not cid:
            return errs
        changed = 0
        for dotted, st in (self._course_edits or {}).items():
            key = tuple(dotted.split("."))
            try:
                if st["override"].isChecked():
                    val = self._course_editor_get(st["kind"], st["editor"])
                    ok, msg = self.api.set_course_setting(cid, key, val)
                    if not ok:
                        errs.append("%s：%s" % (dotted, msg))
                    else:
                        changed += 1
                else:
                    self.api.clear_course_setting(cid, key)
            except Exception as e:
                errs.append("%s：%s" % (dotted, str(e)[:60]))
        if changed:
            self.applied_notes.append("课程《%s》已覆盖 %d 项设置"
                                      % (self.course_combo.currentText(), changed))
        return errs

    # ---------- 保存 ----------
    def _fb_chain_from_form(self) -> list:
        """表单里的「备用模型」→ config 的 `llm.fallback` 列表。

        抽成独立方法有两个原因：
          1. 保存与「测试连接」必须用**同一套**取值口径，否则又是"存的和测的不是一个东西"；
          2. 保存路径（`_save`）会写真实 config.yaml 与 profile.yaml，测试不方便直接调，
              而这条规则本身值得单测。

        规则：**接口地址留空 = 关闭备用**（返回空列表，整条清掉，不留半截配置）；
        只写用户真填了的字段——留一堆空串会让"环境变量没设"这类提示说不清楚。
        """
        url = self.fb_base_url.text().strip()
        if not url:
            return []
        return [{k: v for k, v in (
            ("name", self.fb_name.text().strip()),
            ("base_url", url),
            ("model", self.fb_model.text().strip()),
            ("api_key_env", self.fb_key_env.text().strip()),
            ("api_key", self.fb_api_key.text().strip()),
        ) if v}]

    def _save(self):
        err = self._validate_all()   # P2-4：错值不落盘
        if err:
            QMessageBox.warning(self, "设置有误", err)
            return
        self._save_profile()   # 个人信息/课表（data/profile.yaml，独立于 config）
        c = self.cfg
        c.set("account", "login_mode", self.login_mode.value())
        c.set("account", "username", self.username.text().strip())
        c.set("account", "password", self.password.text())
        c.set("account", "save_session", self.save_session.isChecked())
        # 浏览器可见性（勾选=True 表示显示 → headless 取反）
        try:
            c.set("browser", "headless", not self.show_browser.isChecked())
        except Exception:
            pass
        # 开机自启动（HKCU Run 键；测试环境自动 dry-run 不写注册表）
        try:
            if self.api is not None:
                self.api.set_autostart(bool(self.autostart.isChecked()))
        except Exception as e:
            QMessageBox.warning(self, "自启动设置失败",
                                "开机自启动设置失败（其他设置已保存）：%s" % str(e)[:120])

        c.set("llm", "base_url", self.base_url.text().strip())
        c.set("llm", "api_key", self.api_key.text().strip())
        c.set("llm", "model", self.model.text().strip())
        c.set("llm", "temperature", self.temperature.value())
        c.set("llm", "prompt_style", self.prompt_style.value())
        # 备用模型链（见 _fb_chain_from_form：留空接口地址 = 关闭备用）
        c.set("llm", "fallback", self._fb_chain_from_form())

        # 真源：整卷目标正确率（唯一正确率旋钮）；
        # 旧键按 1-正确率 同步写回，老配置读取方与老版本 GUI 都不会看到矛盾的值
        acc = max(0.0, min(1.0, float(self.wrong_rate.value()) / 100.0))
        c.set("humanize", "target_accuracy", round(acc, 4))
        c.set("humanize", "choice_wrong_rate", round(1.0 - acc, 4))
        c.set("humanize", "choice_accuracy", round(acc, 4))
        c.set("humanize", "fill_allow_omit", self.fill_omit.isChecked())
        c.set("humanize", "fill_style", self.fill_style.value())
        c.set("humanize", "action_delay_ms", [300, self.act_delay.value()])
        c.set("humanize", "answer_delay_ms", [800, self.ans_delay.value()])
        c.set("humanize", "unsure_threshold", self.unsure_th.value())

        c.set("reminder", "enable", self.rem_enable.isChecked())
        c.set("reminder", "notify_new_tasks", self.rem_new.isChecked())   # P2-1
        q1, q2 = self.quiet_start.value(), self.quiet_end.value()
        c.set("reminder", "quiet_hours", [q1, q2])
        c.set("status_watch", "quiet_hours", "%d,%d" % (q1, q2))   # P2-4：合并一处，双写兼容
        c.set("reminder", "check_interval_min", self.check_min.value())
        hours = [float(x) for x in self.notify_hours.text().replace("，", ",").split(",") if x.strip()]
        rules = c.get("reminder", "rules", default=[{}])
        if rules:
            rules[0]["notify_hours"] = hours
        c.set("reminder", "rules", rules)

        # P2-4：移除死设置「作答后自动提交」——不写 auto_submit（永远人工确认）
        c.set("solver", "skip_on_uncertain", self.skip_uncertain.isChecked())
        c.set("solver", "recheck", self.recheck.isChecked())
        c.set("solver", "review_before_submit", self.review_before_submit.isChecked())

        c.set("status_watch", "enabled", self.sw_enable.isChecked())
        c.set("status_watch", "confirm_steps", self.sw_confirm.text().strip() or "30,120,300,900")
        c.set("status_watch", "deadline_hours", self.sw_deadline_h.value())
        c.set("status_watch", "interval_minutes", self.sw_interval.value())
        c.set("status_watch", "full_scan_minutes", self.sw_full.value())
        c.set("status_watch", "max_pages_per_round", self.sw_max_pages.value())

        # 截止前自动提交（不可逆）：只写开关与窗口，其余键（types/关键词）原样保留
        try:
            c.set("rescue", "enabled", self.resc_enable.isChecked())
            c.set("rescue", "lead_minutes", int(self.resc_lead.value()))
            c.set("rescue", "max_attempts", 2 if self.resc_retry.isChecked() else 1)
            c.set("rescue", "skip_if_resource_hint", self.resc_hint.isChecked())
            c.set("rescue", "include_exams", self.resc_exam.isChecked())
            c.set("rescue", "dry_run", self.resc_dry.isChecked())
        except Exception:
            pass

        sel = {}
        for key, ed in self._sel_edits.items():
            sel[key] = ed.text().strip()
        c.set("selectors", sel)

        # 界面与交互
        try:
            c.set("ui", "double_click", self.double_click.value())
            c.set("ui", "close_action", self.close_action.value())
            c.set("startup", "auto_scan", self.auto_scan.isChecked())
        except Exception:
            pass

        # 材料与文档（extractor）：以前这段只能在 config.yaml 里手改
        try:
            c.set("extractor", "max_bytes", int(self.ex_max_bytes.value()) * 1024 * 1024)
            c.set("extractor", "max_pages", int(self.ex_max_pages.value()))
            c.set("extractor", "max_seconds", int(self.ex_max_seconds.value()))
        except Exception:
            pass

        c.set("ssh", "host", self.cfg.get("ssh", "host", default=""))
        c.set("ssh", "port", self.cfg.get("ssh", "port", default=22))
        c.set("ssh", "user", self.cfg.get("ssh", "user", default=""))
        c.set("ssh", "auth", self.cfg.get("ssh", "auth", default="key"))
        c.set("ssh", "password", self.cfg.get("ssh", "password", default=""))
        c.set("ssh", "key_filename", self.cfg.get("ssh", "key_filename", default=""))
        c.set("ssh", "lab_command", self.cfg.get("ssh", "lab_command", default=""))
        self._apply_plugin_pages()   # P3：落盘插件页设置，收集变更说明
        # 课程层（全局 → 课程 → 单任务 的中间层）：与其它页共用这一个「保存」
        try:
            course_errs = self._apply_course_page()
            if course_errs:
                QMessageBox.warning(self, "课程设置未全部保存",
                                    "；".join(course_errs[:6]))
        except Exception as e:
            QMessageBox.warning(self, "课程设置保存失败", str(e)[:160])
        # 插件页（唯一配置中心里的一页）：与其它页共用一个「保存」
        try:
            panel = getattr(self, "plugin_panel", None)
            if panel is not None:
                probs = panel.save_current()
                if probs:
                    QMessageBox.warning(self, "插件设置未保存", "；".join(probs))
                    return
                dirty = getattr(panel, "_dirty_plugins", None)
                if dirty:
                    self.applied_notes.append(
                        "插件启停已改（重启主程序后生效）：" + "、".join(sorted(dirty)))
        except Exception as e:
            QMessageBox.warning(self, "插件设置保存失败", str(e)[:160])
            return
        self.accept()
