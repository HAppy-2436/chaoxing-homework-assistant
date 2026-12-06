# -*- coding: utf-8 -*-
"""报告类作业的操作域：详情窗 / 上传报告 / 结果反馈 / 用浏览器打开。

2026-12-06 改版后：
- 主界面**不再接受拖放**（报告类是少数，不值得占主界面交互）；
- 拖入文件只在「上传报告」面板里生效（见 `ui/report_upload.py`）；
- 本程序不再生成报告、不做实验、不管模板——只做资料下载与报告上传。
"""
from __future__ import annotations

import os

from PySide6.QtWidgets import QMessageBox

from kernel.submit_files import is_report_type, validate_submit_file
from ui.deadline_display import deadline_cells, is_submitted


class ReportOpsMixin:
    # ---------- 入口 ----------
    def _open_report_task_dialog(self, task=None):
        """双击报告类作业 / 右键「作业详情」→ 非模态详情窗。"""
        task = task or self._current_task()
        if task is None:
            self._no_task_hint()
            return None
        from ui.report_task_dialog import open_report_task_dialog
        return open_report_task_dialog(self, task)

    def _open_report_upload_dialog(self, task=None):
        """打开「上传报告」面板（拖入/选择文件）。"""
        task = task or self._current_task()
        if task is None:
            self._no_task_hint()
            return None
        from ui.report_upload import ReportUploadDialog
        dlg = ReportUploadDialog(self, task, parent=self)
        dlg.exec()
        # 上传开始后刷新一下详情窗里的"最近提交"
        d = getattr(self, "_report_dialog", None)
        if d is not None:
            try:
                d.refresh_info()
            except Exception:
                pass
        return dlg

    def _download_report_materials(self, task=None):
        """只下载资料（不关联、不解析、不生成报告）。"""
        task = task or self._current_task()
        if task is None:
            self._no_task_hint()
            return
        self._m_course_files(task, preselect_all=True, download_only=True)

    # ---------- 真正提交 ----------
    def _submit_report_paths(self, task, paths, confirm: bool = True) -> bool:
        """校验 + （可选）确认 + 调后端上传。返回是否已开始上传。

        `confirm=False` 用于上传面板：面板本身已经写清目标/不可撤销，
        再弹一次 QMessageBox 就是重复确认。
        """
        paths = [p for p in (paths or []) if p]
        if len(paths) != 1:
            self._warn_report_submit("一次只能提交一个文件（你选了 %d 个）。"
                                     "请只选那一份最终报告。" % len(paths))
            return False
        info = validate_submit_file(paths[0], max_mb=self._submit_max_mb())
        if not info.get("ok"):
            self._warn_report_submit(str(info.get("error") or "文件不可提交"))
            return False
        if task is None:
            self._warn_report_submit("没有指定要提交到哪条作业。")
            return False
        tv = str(getattr(self._task_type(task), "value", "") or "")
        extra = ""
        if not is_report_type(tv):
            tt_obj = self._task_type(task)
            label = getattr(tt_obj, "label", None) or str(tt_obj)
            extra = ("\n\n注意：这条作业当前形式是「%s」，不是实验报告/上传类。"
                     "如果确实是它的附件作业，可以继续。" % (label,))
        if is_submitted(task):
            extra += "\n\n提示：平台显示这条作业**已交**，再交一次会覆盖/新增一次提交记录。"
        if confirm:
            text = self._report_submit_text(task, info) + extra
            if not self._ask_report_submit(text):
                self._append_log("已取消提交报告")
                return False

        self._append_log("开始提交报告：%s（%.2f MB）→《%s》"
                         % (info["name"], info["mb"],
                            str(getattr(task, "title", ""))[:24]))
        self.show_banner("正在上传并提交 %s …" % info["name"], level="info",
                         autohide_ms=0, key="report_submit")

        def done(ok, res):
            self._on_report_submit_done(task, ok, res)

        try:
            self.api.submit_report_file(str(task.task_id), info["path"], on_done=done)
        except Exception as e:
            self._on_report_submit_done(task, False, {"error": str(e)})
            return False
        return True

    @staticmethod
    def _report_submit_text(task, info: dict) -> str:
        try:
            _cd, dl, _tip = deadline_cells(task)
        except Exception:
            dl = ""
        return ("即将提交文件：\n    %s（%.2f MB）\n\n"
                "到作业：\n    【%s】%s\n    截止：%s\n\n"
                "提交后通常不可撤销（平台会记录本次上传）。确定现在上传并提交吗？"
                % (info.get("name", ""), float(info.get("mb") or 0),
                   getattr(task, "course_name", "") or "—",
                   str(getattr(task, "title", "") or "")[:60],
                   dl or "未设置"))

    def _ask_report_submit(self, text: str) -> bool:
        ret = QMessageBox.question(
            self, "确认提交报告", text,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        return ret == QMessageBox.Yes

    def _warn_report_submit(self, text: str) -> None:
        try:
            QMessageBox.warning(self, "提交报告", str(text))
        except Exception:
            self._append_log("提交报告：" + str(text))

    def _submit_max_mb(self) -> float:
        try:
            return float(self.api.get_setting("submit", "max_file_mb", default=50))
        except Exception:
            return 50.0

    # ---------- 结果三态 ----------
    def _on_report_submit_done(self, task, ok, res) -> None:
        res = res if isinstance(res, dict) else {}
        biz_ok = bool(ok) and (res.get("ok") is not False)
        submitted = bool(res.get("submitted"))
        unconfirmed = bool(res.get("unconfirmed"))
        need_captcha = bool(res.get("need_captcha"))
        msg = str(res.get("msg") or res.get("error") or "")
        title = str(getattr(task, "title", "") or "")[:30]
        self._append_log("提交结果：" + (msg or ("已提交" if submitted else "未确认")))
        try:
            self._reload_table()
        except Exception:
            pass
        d = getattr(self, "_report_dialog", None)
        if d is not None:
            try:
                d.refresh_info()
            except Exception:
                pass
        if submitted:
            self._notify("报告已提交", "《%s》已提交（平台确认）" % title,
                         str(getattr(task, "task_id", "") or ""))
            self.show_banner("《%s》已提交（平台确认）。" % title, level="info",
                             autohide_ms=8000, key="report_submit")
            return
        if need_captcha:
            self.show_banner(
                "超星要求图形验证码：点「在浏览器中打开」在可见浏览器里完成验证码，"
                "然后点页面上的提交即可。",
                level="warn", autohide_ms=0, key="report_submit",
                action_label="在浏览器中打开",
                action_cb=lambda: self._open_report_task_in_browser(task))
            return
        if biz_ok and unconfirmed:
            self._notify("报告已提交（待确认）",
                         "《%s》已点提交，等待平台确认" % title,
                         str(getattr(task, "task_id", "") or ""))
            self.show_banner(
                "《%s》已点提交，但平台还没回话。请先别重复提交，"
                "点「在浏览器中打开」核对是否已交。" % title,
                level="warn", autohide_ms=0, key="report_submit",
                action_label="在浏览器中打开",
                action_cb=lambda: self._open_report_task_in_browser(task))
            return
        self._notify("报告提交失败", "《%s》%s" % (title, (msg or "未完成")[:100]),
                     str(getattr(task, "task_id", "") or ""))
        self.show_banner(
            "《%s》提交未完成：%s　可点「在浏览器中打开」人工上传。"
            % (title, (msg or "未知原因")[:140]),
            level="danger", autohide_ms=0, key="report_submit",
            action_label="在浏览器中打开",
            action_cb=lambda: self._open_report_task_in_browser(task))

    def _open_report_task_in_browser(self, task) -> bool:
        """在**自动化浏览器**里打开作业页并保持可见（带登录态，可人工接手）。"""
        url = str(getattr(task, "url", "") or "")
        if not url:
            self._warn_report_submit("这条任务没有作业页地址，无法在浏览器中打开。")
            return False
        self._append_log("在可见浏览器中打开作业页：%s" % str(getattr(task, "title", ""))[:24])

        def done(ok, msg):
            self._append_log("浏览器: " + str(msg))

        try:
            self.api.open_task_in_browser(url, on_done=done, keep_visible=True)
            return True
        except Exception as e:
            self._warn_report_submit("打开浏览器失败：%s" % str(e)[:120])
            return False
