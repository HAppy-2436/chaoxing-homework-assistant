# -*- coding: utf-8 -*-
"""设置作用域相关的前端行为：单任务覆盖 / 生效值查看 / 报告模板指定。

从 `ui/main_window.py` 拆出来的（与 materials/experiments/solving 同一套路）。
用 mixin 是为了**只搬文件、不改调用语义**：这些方法依旧挂在同一个 `MainWindow`
实例上，互相之间照旧 `self.xxx()`。

这一组方法对应本轮"设置作用域"改造的用户可见部分：

- 右键「步骤配置（仅这条作业）」写的是 `task.extra["overrides"]`，不再是全局 config；
- 每一项后面标出**当前值来自哪一级**（全局 / 课程：X / 本作业）；
- 「查看这条作业的生效设置…」把三级分层的答案摆出来；
- 报告模板可以按作业显式指定（压过课程规则与模糊匹配）。
"""
from __future__ import annotations

from PySide6.QtWidgets import QInputDialog


class ScopesMixin:
    # ---------- 步骤配置（只有这条作业） ----------
    def _apply_step_option(self, key: str, value, task=None):
        """右键「步骤配置」的落地：**只写这条作业**（没有上下文时才退回全局）。

        这是本轮最关键的语义修正：入口长在单条作业的右键菜单上，
        作用域就必须是这条作业。以前它写全局 config，用户改了三条作业的
        正确率，其实是同一个全局值被改了三次。
        """
        try:
            if key == "accuracy":
                if task is not None:
                    ok = self.api.set_target_accuracy_for(task, float(value))
                    self._append_log(
                        "《%s》整卷目标正确率已设为 %d%%（只影响这条作业）"
                        % (str(getattr(task, "title", ""))[:16], round(float(value) * 100))
                        if ok else "目标正确率设置失败")
                else:
                    ok = self.api.set_target_accuracy(float(value))
                    self._append_log("整卷目标正确率已设为 %d%%（全部作业）"
                                     % round(float(value) * 100)
                                     if ok else "目标正确率设置失败")
                return
            mapping = {
                "skip_uncertain": ("solver", "skip_on_uncertain"),
                "recheck": ("solver", "recheck"),
                "review": ("solver", "review_before_submit"),
                "fill_omit": ("humanize", "fill_allow_omit"),
            }
            section, name = mapping[key]
            text = {
                "skip_uncertain": "不确定的题：%s" % ("跳过留人工" if value else "也让 AI 答"),
                "recheck": "复答校验：%s" % ("开" if value else "关"),
                "review": "提交前审查：%s" % ("开" if value else "关"),
                "fill_omit": "填空不确定时：%s" % ("留空" if value else "仍给答案"),
            }.get(key, key)
            if task is not None:
                ok, msg = self.api.set_task_setting(task, (section, name), bool(value))
                if not ok:
                    self._append_log("步骤配置保存失败：" + str(msg))
                    return
                self._append_log("已设置（仅这条作业）：" + text)
                self._reload_table()
            else:
                self.api.set_setting(section, name, bool(value))
                self.api.save_config()
                self._append_log("已设置（全部作业）：" + text)
        except Exception as e:
            self._append_log("步骤配置保存失败: " + str(e))

    def _set_accuracy_prompt(self):
        """「自定义…」：让用户填一个 0~100 的数字（作用于**当前选中的作业**）。"""
        t = self._current_task()
        cur = round(float(self.api.target_accuracy(t) or 1.0) * 100)
        val, ok = QInputDialog.getInt(self, "整卷目标正确率",
                                      "整卷大约答对多少 %？（100 = 完全按正确答案，不改错）\n"
                                      "只影响《%s》这条作业。"
                                      % str(getattr(t, "title", "当前作业"))[:20],
                                      cur, 0, 100, 1)
        if ok:
            self._apply_step_option("accuracy", val / 100.0, t)

    def _clear_task_overrides(self, t):
        """清掉这条作业的全部覆盖 → 恢复继承课程/全局。"""
        if t is None:
            self._no_task_hint()
            return
        try:
            ok = self.api.clear_task_overrides(t)
            self._append_log("已清除《%s》的全部覆盖，恢复继承课程/全局设置"
                             % str(getattr(t, "title", ""))[:16] if ok else "清除失败")
        except Exception as e:
            self._append_log("清除失败: " + str(e))

    # ---------- 生效值查看 ----------
    def _show_effective_settings(self, t):
        """列出这条作业每项设置的**生效值与来源**。

        三级分层一旦生效，"这个值到底从哪来"必须能被回答——这就是答案所在。
        凭据类只显示"已设置/未设置"，不回显值。
        """
        try:
            rows = self.api.effective_map(t) or {}
        except Exception as e:
            self._append_log("读取生效设置失败: " + str(e))
            return
        from PySide6.QtWidgets import (QDialog, QVBoxLayout, QLabel, QTableWidget,
                                       QTableWidgetItem, QPushButton, QHeaderView)
        dlg = QDialog(self)
        dlg.setWindowTitle("生效设置 —《%s》" % str(getattr(t, "title", ""))[:24])
        dlg.resize(720, 520)
        v = QVBoxLayout(dlg)
        info = QLabel("「本作业」只对这条作业生效 · 「课程：X」这门课所有作业生效 · "
                      "「全局」全部作业生效。\n想恢复继承：右键 →「这条作业的设置」→"
                      "「清除这条作业的全部覆盖」。")
        info.setWordWrap(True)
        v.addWidget(info)
        tbl = QTableWidget(0, 3)
        tbl.setHorizontalHeaderLabels(["设置项", "生效值", "来源"])
        tbl.setEditTriggers(QTableWidget.NoEditTriggers)
        tbl.verticalHeader().setVisible(False)
        try:
            tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
            tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
            tbl.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        except Exception:
            pass

        def _fmt(r):
            val = r.get("value")
            if r.get("secret"):
                return "（已设置）" if str(val or "").strip() else "（未设置）"
            if isinstance(val, bool):
                return "开" if val else "关"
            if isinstance(val, (list, tuple)):
                return "、".join(str(x) for x in val) or "（空）"
            return "（空）" if val in (None, "") else str(val)

        try:
            def _rank(kv):
                # 覆盖过的置顶（用户最需要看"我改过什么"），其余按分组排
                sc = (kv[1] or {}).get("scope")
                return (0 if sc == "task" else 1 if sc == "course" else 2,
                        kv[1].get("group") or "", kv[0])

            items = sorted(rows.items(), key=_rank)
            for dotted, r in items:
                i = tbl.rowCount()
                tbl.insertRow(i)
                spec_label = str(r.get("label") or dotted)
                mark = "[本作业] " if (r or {}).get("scope") == "task" else ""
                tbl.setItem(i, 0, QTableWidgetItem("%s%s（%s）"
                                                   % (mark, spec_label, r.get("group") or "")))
                tbl.setItem(i, 1, QTableWidgetItem(_fmt(r)))
                tbl.setItem(i, 2, QTableWidgetItem(str(r.get("source") or "")))
        except Exception:
            pass
        v.addWidget(tbl, 1)
        b = QPushButton("关闭")
        b.clicked.connect(dlg.accept)
        v.addWidget(b)
        dlg.exec()

    # ---------- 报告模板（仅这条作业） ----------
    def _template_library_files(self) -> list:
        """模板库里的模板文件名（右键菜单直接列出来点选）。"""
        try:
            return list(self.api.template_list() or [])
        except Exception:
            return []

    def _set_task_template(self, t, name: str):
        """显式指定/清除这条作业的报告模板（空字符串 = 恢复自动匹配）。"""
        if t is None:
            self._no_task_hint()
            return
        try:
            if not name:
                ok, msg = self.api.clear_task_setting(t, ("lab_report", "template"))
                self._append_log("报告模板已恢复自动匹配（按课程规则/模板库）" if ok
                                 else "恢复失败：" + str(msg))
                return
            ok, msg = self.api.set_task_setting(t, ("lab_report", "template"), str(name))
            self._append_log("《%s》报告模板已指定：%s（生成报告时优先用它）"
                             % (str(getattr(t, "title", ""))[:16], name) if ok
                             else "指定模板失败：" + str(msg))
        except Exception as e:
            self._append_log("指定模板失败: " + str(e)[:100])

    def _pick_task_template(self, t):
        """从磁盘选一个 .doc/.docx 作为这条作业的报告模板。"""
        from PySide6.QtWidgets import QFileDialog
        src, _ = QFileDialog.getOpenFileName(
            self, "选择这份作业的报告模板", "",
            "Word 模板 (*.doc *.docx);;所有文件 (*)")
        if src:
            self._set_task_template(t, src)
