# -*- coding: utf-8 -*-
"""作答链路的前端行为：自动作答 → 核对答案 → 回填网页 → 确认提交。

从 `ui/main_window.py` 拆出来的（重构第 2 步），mixin 形式——只搬文件、
不改调用语义。

这里最重要的一条契约是**「下一步」文案与实际动作同源**：
`_next_action_key` 判一次，`_next_step` 与 `_on_next_step` 都用它的结果，
所以不会再出现"提示上传文档、实际生成报告"这类分歧。
"""
from __future__ import annotations

import os

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from kernel.models import STAGE_LABELS, TaskType
from plugins.deadline.service import describe_countdown
from ui.answer_review import AnswerReviewDialog
from ui.fill_report import FillReportDialog

# `_next_action_key()` 的键 → 「下一步」文案。**唯一出处**：
# `_next_step` 与测试/菜单都读它，改文案只改这里一处。
NEXT_STEP_LABELS = {
    "solve": "自动作答",
    "check": "核对答案",
    "fill": "回填网页",
    "go": "确认提交",
    "detail": "打开作业详情（下载资料 / 查看网页 / 上传报告）",
    "experiment": "做实验（一步步指导）",
    "report": "生成报告",
    "submit_doc": "上传文档（提交）",
    "wait": "等待平台确认（如遇验证码可人工过验证后继续）",
    "done": "无（平台已交）",
}


def _ex(t) -> dict:
    """安全取 `t.extra`（保证 dict）——脏值（非 dict）不得让链路崩。

    实现落在 `kernel.models.Task.safe_extra()`；这里保留一层薄封装是为了
    兼容测试桩等"鸭子类型"对象，并避免 `ui.mixins` ↔ `ui.main_window`
    的循环导入。
    """
    fn = getattr(t, "safe_extra", None)
    if callable(fn):
        try:
            got = fn()
            if isinstance(got, dict):
                return got
        except Exception:
            pass
    got = getattr(t, "extra", None)
    return got if isinstance(got, dict) else {}


class SolvingMixin:
    def _next_action_key(self, t) -> str:
        """唯一的『下一步是什么』判定——文案与动作共用，杜绝"说一套做一套"。

        修复 1：原先 `_next_step` 只看 `doc_path` 非空就答"上传文档（提交）"，
        而 `_on_next_step` 还要求 `os.path.exists(doc)`。文件被删/移动后
        界面说"上传"、程序却"生成报告"。现在两者都走这里。

        修复 2（**必须走 `self._task_type`，不能读 `t.task_type`**）：
        `t.task_type` 只是数据库那一列，扫描时多为 unknown；用户在右键菜单里
        手动指定的类型写在 `extra["manual_type"]`（分类器把它当最高优先级），
        只有 `_task_type()` 这个 UI 统一入口能看到它。
        以前这里读的是 `t.task_type`，于是"把作业改成实验报告"之后：
          - 菜单里类型勾选对了、卡片/一键完成链路也对了，
          - 但『下一步』仍说"自动作答"、▶ 仍走作答+提交链路——
        用户看到的就是"改了类型不生效"和"选了实验报告却给我提交页面"。

        修复 3（实验报告要先"做实验"）：实验报告在**还没有真实验数据**时，
        『下一步』应该是『做实验』而不是『生成报告』——否则用户按引导一路点下去，
        拿到的报告"结果与分析"全是「（此处需补充）」占位，等于没做实验。
        判据复用 `_experiment_gate`（与生成报告前的确认框同一口径），
        不另写一套，避免又出现两处说法不一致。
        """
        if not t:
            return "solve"
        stage = getattr(t, "stage", "") or ""
        tt = self._task_type(t)
        tv = str(getattr(tt, "value", "") or "")
        if tv in ("lab_report", "upload"):
            # 2026-12-06：报告类不再有"生成报告/做实验/上传文档"的链路，
            # 唯一下一步是打开作业详情（下载资料 / 查看网页 / 上传报告）。
            return "detail"
        return {
            "": "solve",
            "answered": "check",
            "checked": "fill",
            "filled": "go",
            "submitted_pending": "wait",
            "platform_done": "done",
        }.get(stage, "solve")

    def _next_step(self, t) -> str:
        """选中任务后的『下一步』引导文案（与实际分发共用同一判定）。"""
        return NEXT_STEP_LABELS.get(self._next_action_key(t), "自动作答")

    def _on_next_step(self):
        """「下一步 ▶」：按任务类型/阶段自动执行正确的动作，用户不用认按钮。"""
        t = self._current_task()
        if not t:
            self._no_task_hint()
            return
        # 报告/上传类：没有"下一步"链——固定打开详情（下载资料 / 上传报告）。
        if self._task_type(t) in (TaskType.LAB_REPORT, TaskType.UPLOAD):
            self._open_report_task_dialog(t)
            return
        key = self._next_action_key(t)
        dispatch = {
            "solve": self._on_solve,
            "check": self._on_check,
            "fill": self._on_fill,
            "go": self._on_go,
            "detail": lambda: self._open_report_task_dialog(t),
            "experiment": lambda: self._start_experiment_guide(t),
            "report": self._on_report,
            "submit_doc": self._on_submit,
        }
        fn = dispatch.get(key)
        if fn is None:
            # 终态（wait/done）：不弹模态框，用状态栏 + 横幅提示
            if key not in ("wait", "done"):
                # 兜底：出现没登记的键说明"判定"与"分发"又分叉了。
                # 绝不能默认说"已提交"——那会把"程序没接上"谎报成"你交过了"。
                msg = "暂时没有可执行的动作（判定结果：%s）。请右键选具体步骤。" % key
                self._show_status(msg, 6000)
                self.show_banner(msg, level="warn", autohide_ms=6000, key="nextstep")
                return
            stage = getattr(t, "stage", "") or ""
            msg = ("该任务已提交（%s）。下一步是等待平台确认；如遇验证码可点「人工辅助」。"
                   % (STAGE_LABELS.get(stage, stage) or stage))
            self._show_status(msg, 6000)
            self.show_banner(msg, level="info", autohide_ms=6000, key="nextstep")
            return
        fn()
        return

    # ---------- 一键完成·「到提交前停下」档（按类型分岔） ----------
    def _one_click_staged(self, t):
        """提交前停下：**按任务类型分岔**，最后一步都留给用户确认。

        修复（用户报障「实验报告被当成答题」）：
        以前这个方法把 `chain` 只用来打印日志，真正的动作是写死的
        `solve_task` → `fill_task(submit=False)`——于是不管 `_one_click_chain`
        的预览写的是"做实验 → 生成报告"，选「到提交前停下」时实验报告
        照样被拉去自动作答 + 回填网页。这正是 `_next_action_key` 的注释里
        反复要杜绝的"说一套做一套"。
        现在**唯一判定**仍走 `_next_action_key`，与「下一步 ▶」同源：
          - report / submit_doc / experiment → 报告链路（生成报告，不调作答）
          - solve / check / fill / go        → 在线题链路（作答 → 审查 → 回填草稿）
        """
        key = self._next_action_key(t)
        # 报告/上传类：一键完成已不存在（不生成报告），固定打开详情窗。
        if self._task_type(t) in (TaskType.LAB_REPORT, TaskType.UPLOAD):
            self._open_report_task_dialog(t)
            return
        chain = self._one_click_chain(t, self._task_type(t), True)
        self._append_log("一键完成（提交前停下）《%s》：%s" % (str(t.title)[:20], chain))
        self._job_start("正在一键完成《%s》…\n%s" % (str(t.title)[:20], chain))
        if key in ("report", "submit_doc", "experiment"):
            self._one_click_staged_doc(t, key)
            return
        tid = str(t.task_id)

        def after_fill(ok, res):
            if isinstance(res, dict) and res.get("need_confirm"):
                # 页面上已有作答：**绝不能静默覆盖**（不可逆），停下等用户处理
                self.bus.done.emit(False, "页面已有作答，已停下（未覆盖）")
                self.bus.finish.emit(
                    "页面已有作答：《%s》" % str(t.title)[:24],
                    "程序**没有**覆盖超星页面上已有的作答。要覆盖请走"
                    "「手动步骤 → ③ 回填网页」（会逐次询问后确认）。",
                    "知道了", None)
                return
            biz_ok = (not isinstance(res, dict)) or (res.get("ok") is not False)
            if ok and biz_ok:
                self.bus.done.emit(True, "已回填草稿（未提交），确认后可提交")
                self.bus.finish.emit(
                    "已到提交前停下：《%s》" % str(t.title)[:24],
                    "答案已回填成草稿，**没有提交**。核对无误后点下面的按钮提交。",
                    "回填并提交", lambda: self._safe_call("_on_go"))
            else:
                self.bus.done.emit(False, "回填失败: %s" % str(res))

        def do_fill():
            self.api.fill_task(tid, submit=False, on_done=after_fill)

        review_on = True
        try:
            review_on = bool(self.api.get_setting("solver", "review_before_submit",
                                                  default=True))
        except Exception:
            review_on = True

        def after_solve(ok, res):
            biz_ok = (not isinstance(res, dict)) or (res.get("ok") is not False)
            if not (ok and biz_ok):
                self.bus.done.emit(False, "自动作答失败: %s" % str(res))
                return
            if not review_on:
                do_fill()
                return
            # 审查框要在 GUI 线程弹；`_after_review` 是"审查通过后接着做"的钩子
            try:
                answers = self.api.load_answers(tid) or []
            except Exception:
                answers = []
            self._after_review = do_fill
            self.bus.review.emit(t, answers)

        self.api.solve_task(tid, on_done=after_solve)

    def _one_click_staged_doc(self, t, key: str):
        """提交前停下·**文档链路**（实验报告 / 上传）：生成报告 → 停在"待上传"。

        `key` 取自 `_next_action_key`（与「下一步 ▶」同源）：
          - `report`      ：还没文档 → 直接生成报告，停下等用户确认上传；
          - `experiment`  ：实验报告且还没真实验数据 → **先引导做实验**，
                            做实验本身是交互流程，这里只把用户送到向导/做实验入口，
                            绝不替他决定"跳过实验生成空壳报告"；
          - `submit_doc`  ：文档已存在 → 直接停在"待上传"，不重复生成。

        与在线题链路的关键区别：**全程不调 `solve_task` / `fill_task`**。
        以前这两条链路被混在一起，实验报告才会被拉去自动作答。
        """
        title20 = str(getattr(t, "title", ""))[:24]

        # ① 文档已就绪：不用再生成，直接停在"待上传"
        if key == "submit_doc":
            self._job_end()
            self._append_log("一键完成（提交前停下）《%s》：文档已存在，停在待上传" % title20)
            self.bus.done.emit(True, "文档已就绪（未上传）")
            self.bus.finish.emit(
                "已到提交前停下：《%s》" % title20,
                "报告/文档已生成，**没有上传**。确认无误后点下面的按钮上传提交。",
                "上传文档", lambda: self._safe_call("_on_submit"))
            return

        # ② 实验报告且还没有真实验数据：先把人送去"做实验"，不生成空壳报告
        if key == "experiment":
            self._job_end()
            self._append_log("一键完成（提交前停下）《%s》：还没有实验数据 → 先做实验" % title20)
            self.bus.done.emit(True, "还没有真实验数据，先做实验")
            self.bus.finish.emit(
                "先做实验：《%s》" % title20,
                "这份实验报告还没有真实验数据，直接生成的话『结果与分析』"
                "只能留「（此处需补充）」占位。\n"
                "先做完实验（真实数据 + 截图），再点下面的按钮生成报告。",
                "开始做实验", lambda: self._safe_call("_start_experiment_guide", t))
            return

        # ③ 生成报告 →（不自动上传）停下
        # 与 `_on_report` 同一口径：实验报告走 gen_lab_report（带实验数据/截图），
        # 普通上传类走 gen_report——若这里写死 gen_lab_report，
        # 上传类会被套上实验报告的章节/模板，又是一次"说一套做一套"。
        use_lab = (str(getattr(self._task_type(t), "value", "")) == "lab_report")
        cb = self.api.gen_lab_report if use_lab else self.api.gen_report
        self._append_log("一键完成（提交前停下）《%s》：%s"
                         % (title20, "生成实验报告" if use_lab else "生成文档"))

        def done(ok, result):
            # on_done 在 worker 线程——GUI/事件必须排回主线程
            self._main_call.emit(lambda: self._staged_doc_done(t, title20, ok, result))
        cb(t.task_id, on_done=done)

    def _staged_doc_done(self, t, title20: str, ok, result):
        """文档链路生成结束：成功则停在"待上传"，失败如实报错（不谎报已生成）。"""
        biz_ok = ok and isinstance(result, dict) and result.get("ok")
        if biz_ok:
            self._last_doc_path = result.get("path")
            self._last_doc_task_id = t.task_id     # P1-4：文档按 task_id 绑定
            self._job_end()
            path = str(result.get("path") or "")
            self.bus.done.emit(True, "报告已生成（未上传）")
            self.bus.finish.emit(
                "已到提交前停下：《%s》" % title20,
                "报告已生成%s，**没有上传**。确认无误后点下面的按钮上传提交。"
                % (("（%s）" % os.path.basename(path)) if path else ""),
                "上传文档", lambda: self._safe_call("_on_submit"))
            return
        self._job_end()
        err = ""
        if isinstance(result, dict):
            err = str(result.get("error") or result.get("note") or "")
        self._append_log("生成报告失败：" + (err or str(result))[:160])
        self.bus.done.emit(False, "生成报告失败: %s" % (err or str(result))[:160])

    def _review_answers(self, t, answers, show_finish=True):
        """弹出答案审查（由配置 `solver.review_before_submit` 控制）。

        原先读的是窗口里一个不可见勾选框——那个勾选框用户点不到，
        且与设置对话框里的值可能不一致。现在直接读配置（单一真相）。
        """
        if not bool(self.api.get_setting("solver", "review_before_submit", default=True)):
            if show_finish:
                self._finish("作答完成", "已生成 %d 题答案并保存。" % len(answers or []),
                             "下一步：核对答案", self._on_check)
            return
        try:
            dlg = AnswerReviewDialog(t, answers, self)
            if dlg.exec():
                self._last_answers = dlg.edited_answers()
                self._last_task = t
                try:
                    self.api.save_answers(t.task_id, self._last_answers)   # 审查改动落库
                    self.api.set_stage(t.task_id, "checked")               # P1-1：已核对
                except Exception:
                    pass
                self._reload_table()
                self._append_log("答案已确认（%d 题），可点「回填网页」" % len(self._last_answers))
                if show_finish:
                    self._finish("答案已确认", "%d 题答案已保存。" % len(self._last_answers),
                                 "下一步：回填网页", self._on_fill)
                # 一键完成·"提交前停下"要靠这个钩子把链路接下去（作答→审查→回填）
                cb = getattr(self, "_after_review", None)
                self._after_review = None
                if callable(cb):
                    try:
                        cb()
                    except Exception as e:
                        self._append_log("审查后的后续步骤出错: " + str(e))
            else:
                self._after_review = None
                self._append_log("已取消审查，答案未确认，请勿直接提交")
        except Exception as e:
            self._append_log("答案审查出错: " + str(e))

    def _on_check(self):
        """随时打开答案核对（含图片OCR对照），可补填/修改后落库。"""
        t = self._current_task()
        if not t:
            self._no_task_hint()   # P1-2：按钮已置灰，不再弹窗
            return
        if not t.questions:
            try:
                # 按题号【数值】排序（"10" 不能排在 "2" 前面，否则题干与答案整片错位）
                from kernel.models import qid_sort_key
                t.questions = sorted(self.api.load_questions(t.task_id),
                                     key=lambda q: qid_sort_key(getattr(q, "qid", "")))
            except Exception:
                t.questions = []
        answers = None
        if (self._last_answers and self._last_task is not None
                and self._last_task.task_id == t.task_id):
            answers = list(self._last_answers)
        if not answers:
            try:
                answers = self.api.load_answers(t.task_id)
            except Exception:
                answers = []
        if not t.questions and not answers:
            # 什么数据都没有（页面上还没抓过题）——别只甩一句提示，直接问要不要抓
            if self._offer_fetch_questions(t, empty_all=True):
                return
            return
        # 题目信息缺失（核对框会整片显示「（无题目信息）」）——先说清楚，再帮用户抓回来
        if self._questions_missing(t, answers):
            if self._offer_fetch_questions(t):
                return      # 抓题完成后再打开核对框
            return
        self._open_review(t, answers)

    def _questions_missing(self, t, answers) -> bool:
        """答案存在、但题目严重不足（qid 对不上或压根没抓到）。"""
        try:
            nq = len(getattr(t, "questions", None) or [])
            na = len(answers or [])
            if nq == 0:
                self._diag("review 无题目：task=%s 答案=%d 题目=0"
                           % (getattr(t, "task_id", "?"), na))
                return na > 0
            qids = {str(getattr(q, "qid", "")) for q in t.questions}
            hit = sum(1 for a in answers if str(getattr(a, "qid", "")) in qids)
            # 大半答案找不到对应题目 → 也认为题目信息缺失（避免整片"无题目信息"）
            if na and hit < max(1, na // 2):
                self._append_log("题目信息与答案对不上：题目 %d 道、答案 %d 条，仅 %d 条能配上"
                                 % (nq, na, hit))
                self._diag("review 题号对不上：task=%s 题目=%d 答案=%d 配上=%d "
                           "题号样例=%s 答案号样例=%s"
                           % (getattr(t, "task_id", "?"), nq, na, hit,
                              sorted(qids)[:5], sorted({str(getattr(a, "qid", ""))
                                                        for a in answers})[:5]))
                return True
            return False
        except Exception:
            return False

    def _offer_fetch_questions(self, t, empty_all: bool = False) -> bool:
        """题目缺失/为空时询问是否现在就抓题；返回 True 表示已接管（走了抓题流程）。"""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("题目信息缺失" if not empty_all else "还没有题目")
        box.setText("【%s】%s\n\n%s\n要现在从作业页面抓一次题目吗？（需要能打开该作业页）"
                    % (getattr(t, "course_name", "") or "", getattr(t, "title", "") or "",
                       "这个任务还没有抓过题目（也没有答案），核对框里会是空的。"
                       if empty_all else
                       "这个任务只有答案、没有抓到题目，核对框里会整片显示「（无题目信息）」。"))
        b_fetch = box.addButton("现在抓题", QMessageBox.AcceptRole)
        if not empty_all:
            box.addButton("只看答案（不抓题）", QMessageBox.ActionRole)
        box.addButton("取消", QMessageBox.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is b_fetch:
            self._fetch_questions_then_review(t)
            return True
        if clicked is not None and clicked.text().startswith("只看答案"):
            try:
                ans = self.api.load_answers(t.task_id) or []
            except Exception:
                ans = []
            self._open_review(t, ans)
            return True
        return True

    def _fetch_questions_then_review(self, t):
        """后台重抓题目 → 抓完自动打开核对框（不阻塞界面）。"""
        self._append_log("正在重新抓取《%s》的题目…" % str(t.title)[:24])
        self._job_start("正在抓取《%s》的题目…\n（需要打开作业页，可能要十几秒）" % str(t.title)[:20])

        def done(ok, res):
            self.bus.refresh.emit()
            if not ok:
                self._diag("重新抓题失败：task=%s %s" % (getattr(t, "task_id", "?"), str(res)[:200]))
                self.bus.done.emit(False, "重新抓题失败: " + str(res))
                return
            try:
                from kernel.models import qid_sort_key
                qs = list(res or [])
                if qs:
                    t.questions = sorted(qs, key=lambda q: qid_sort_key(getattr(q, "qid", "")))
                else:
                    t.questions = sorted(self.api.load_questions(t.task_id),
                                         key=lambda q: qid_sort_key(getattr(q, "qid", "")))
            except Exception:
                t.questions = []
            try:
                ans = self.api.load_answers(t.task_id) or []
            except Exception:
                ans = list(self._last_answers or [])
            n_ok = sum(1 for a in ans
                       if str(getattr(a, "qid", "")) in {str(getattr(q, "qid", ""))
                                                         for q in (t.questions or [])})
            self.bus.log.emit("抓题完成：题目 %d 道，能配上 %d/%d 条答案"
                              % (len(t.questions or []), n_ok, len(ans)))
            self._diag("重新抓题完成：task=%s 题目=%d 答案=%d 配上=%d"
                       % (getattr(t, "task_id", "?"), len(t.questions or []), len(ans), n_ok))
            # 关键：抓题往往正是在"题目信息缺失"确认框的嵌套事件循环里完成的，
            # 此时直接 emit → 再开一个模态核对框会重入死锁（界面未响应）。
            # 统一延迟到外层事件循环再弹。
            QTimer.singleShot(0, lambda: self.bus.review.emit(t, ans))
        self.api.fetch_questions_for(t.task_id, on_done=done)

    def _open_review(self, t, answers):
        try:
            dlg = AnswerReviewDialog(t, answers, self)
            if dlg.exec():
                edited = dlg.edited_answers()
                self._last_answers = edited
                self._last_task = t
                try:
                    self.api.save_answers(t.task_id, edited)
                    self.api.set_stage(t.task_id, "checked")   # P1-1：已核对
                except Exception:
                    pass
                self._reload_table()
                self._append_log("已保存核对后的答案（%d 题）" % len(edited))
                self._finish("核对完成", "已保存 %d 题答案。" % len(edited),
                             "下一步：回填网页", self._on_fill)
        except Exception as e:
            # 打全栈：核对界面出问题时日志里要能直接看到是哪一行
            # （历史上这里只报一句话，排查「'str' object has no attribute 'get'」花了很久）
            import traceback
            self._append_log("核对出错: " + str(e))
            try:
                self._append_log("核对出错详细堆栈:\n" + traceback.format_exc())
            except Exception:
                pass

    def _on_solve(self):
        t = self._current_task()
        if not t:
            self._no_task_hint()   # P1-2：按钮已置灰，不再弹窗
            return
        target = self._target_accuracy_now()
        if target < 1.0:
            self._append_log("整卷目标正确率 %.1f%%：本卷会故意答错约 %d%% 的题"
                             "（优先挑难题；错的题保留正确答案可一键还原）"
                             % (target * 100, round((1 - target) * 100, 1)))
        self._append_log(f"自动作答：{t.title}")
        self._job_start("正在自动作答《%s》…\n请稍候，完成后会提示你" % str(t.title)[:24])
        def done(ok, res):
            self.bus.refresh.emit()   # P1-1：阶段变化→表格刷新
            if ok and res:
                self._last_answers = list(res)
                self._last_task = t
                self._report_accuracy(t, res)   # 作答后如实汇报"这次对了几道、错的是哪几道"
                # 延迟到外层事件循环再弹（避免在其它模态框的嵌套循环里再开模态框 → 重入死锁）
                QTimer.singleShot(0, lambda: self.bus.review.emit(t, res))
                self.bus.done.emit(True, "作答完成，已生成 %d 题答案" % len(res))
            else:
                self.bus.done.emit(False, "作答失败: " + str(res))
        # 本函数在 GUI 线程；控制器内部只读配置，不在此弹任何 UI（工作线程禁弹窗）
        self.api.solve_task(t.task_id, on_done=done)

    def _on_fill(self):
        self._fill_flow(submit=False)

    def _on_go(self):
        self._fill_flow(submit=True)

    def _fill_flow(self, submit: bool, confirm_overwrite: bool = False):
        """回填/提交流程。

        注意 `confirm_overwrite` 的**真实语义**：True = 已经确认过了，
        所以 `submit and not confirm_overwrite` 才弹提交确认框。
        它不是"覆盖页面上已有作答"的开关——别把它接到 UI 配置上，
        否则会变成"提交前不再确认"（不可逆操作，绝不能静默放宽）。
        """
        t = self._current_task()
        if not t:
            self._no_task_hint()   # P1-2：按钮已置灰，不再弹窗
            return
        answers = None
        if (self._last_answers and self._last_task is not None
                and self._last_task.task_id == t.task_id):
            answers = list(self._last_answers)
        if not answers:
            try:
                answers = self.api.load_answers(t.task_id)
            except Exception:
                answers = []
        if not answers:
            QMessageBox.information(self, "提示",
                                    "该任务还没有已生成的答案：请先点「自动作答」")
            return
        if submit and not confirm_overwrite:
            # P1-4/P1-5：确认框复述 课程 · 标题 · 截止 + 风险清单（留空/低置信）+ 返回核对
            left = describe_countdown(t.deadline_ts) if t.deadline_ts else (t.deadline or "未知")
            risk = self._risk_summary(answers)
            skip = getattr(t, "stage", "") == "filled"
            text = ("【%s】%s\n截止：%s\n%s\n将把 %d 题答案回填到超星答题页并点击【提交】。%s\n"
                    "提交后通常不可修改，请确认答案已审查无误。" % (
                        t.course_name, t.title, left,
                        (risk + "\n") if risk else "", len(answers),
                        "（草稿新鲜：将跳过重复回填，直接提交）" if skip else ""))
            act = self._ask_submit_confirm(text)
            if act == "review":
                self._on_check()
                return
            if act != "submit":
                self._append_log("已取消提交")
                return
        self._do_fill(t, answers, submit, confirm_overwrite)

    @staticmethod
    def _risk_summary(answers) -> str:
        """提交前风险清单：留空/低置信题号（P1-5）。"""
        blank, low, humanized, risky = [], [], [], []
        for i, a in enumerate(answers):
            qid = str(getattr(a, "qid", None) or (i + 1))
            v = getattr(a, "value", None)
            src = str(getattr(a, "source", "") or "")
            if src in ("missing", "omitted") or v is None or v == "" or v == []:
                blank.append(qid)
                continue
            if src == "humanized":
                humanized.append(qid)   # 按设定随机改过的题：提交前必须再确认一遍
            try:
                conf = float(getattr(a, "confidence", 0) or 0)
            except Exception:
                conf = 0.0
            if conf < 0.5:
                low.append(qid)
            try:
                from plugins.reliability.service import risk_of
                rel = getattr(a, "reliability", None) or {}
                rel = rel.get("reliability") if isinstance(rel, dict) and \
                    isinstance(rel.get("reliability"), dict) else rel
                # 只有拿到真实可信度的答案才敢说"可靠度低"；没记录的（旧数据）不乱标
                if isinstance(rel, dict) and rel.get("trust") is not None \
                        and risk_of(rel) == "high":
                    risky.append(qid)
            except Exception:
                pass
        out = []
        if blank:
            out.append("%d 题留空（%s）" % (len(blank), "、".join(blank[:10])))
        if low:
            out.append("%d 题自报低置信（%s）" % (len(low), "、".join(low[:10])))
        if risky:
            out.append("%d 题可靠度低（题面缺失/答案不匹配，请务必核对）（%s）"
                       % (len(risky), "、".join(risky[:10])))
        if humanized:
            out.append("%d 题是按你设定的概率随机改过的（%s）——务必逐题确认"
                       % (len(humanized), "、".join(humanized[:10])))
        return ("\n".join(out)) if out else ""

    def _ask_submit_confirm(self, text: str) -> str:
        """提交确认框：确认提交 / 返回核对 / 取消（P1-5）。"""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("确认提交")
        box.setText(text)
        b_submit = box.addButton("确认提交", QMessageBox.AcceptRole)
        b_review = box.addButton("返回核对", QMessageBox.ActionRole)
        box.addButton("取消", QMessageBox.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is b_submit:
            return "submit"
        if clicked is b_review:
            return "review"
        return "cancel"

    def _do_fill(self, t, answers, submit: bool, confirm_overwrite: bool = False):
        self._append_log(("提交" if submit else "回填") + "：" + t.title)
        self._job_start("正在%s《%s》…\n请稍候，完成后会提示你"
                        % ("提交" if submit else "回填", str(t.title)[:24]))
        skip_refill = bool(submit) and getattr(t, "stage", "") == "filled"   # P1-5：草稿新鲜跳过回填

        def done(ok, res):
            self.bus.refresh.emit()   # P1-1：阶段变化→表格刷新
            if ok and isinstance(res, dict) and res.get("need_confirm"):
                self.bus.fill_report.emit(t, res)   # P1-4：覆盖警告（GUI 线程弹窗）
                return
            if ok and isinstance(res, dict):
                msg = "回填 %d 题" % res.get("filled", 0)
                if res.get("failed"):
                    msg += "，失败 %d 题" % len(res["failed"])
                if res.get("skipped"):
                    msg += "，跳过 %d 题" % len(res["skipped"])
                if submit:
                    sr = res.get("submit") or {}
                    msg += "；提交：" + str(sr.get("msg", ""))
                    # P1-5：⑤ 结果分级——成功→提交摘要；验证码→人工继续；失败→动作按钮
                    if sr.get("submitted"):
                        self.bus.submit_summary.emit(t, res)   # B5：不再重复弹回填报告
                        self.bus.done.emit(True, msg)
                        return
                    if sr.get("need_captcha") or sr.get("unconfirmed"):
                        self.bus.captcha_help.emit(t, res)
                        self.bus.done.emit(True, msg)
                        return
                    self.bus.fail_actions.emit(t, res)   # C4
                    self.bus.done.emit(False, "提交未成功: " + str(sr.get("msg", "")))
                    return
                sv = res.get("save") or {}
                msg += "；" + str(sv.get("msg", ""))
                self.bus.done.emit(True, msg)
                self.bus.fill_report.emit(t, res)   # ④ 回填报告（截图+期望vs实际）
                # 提交成功 → 状态更新经 status_changed 信号自动刷新表格（勿在工作线程动 UI）
            else:
                self.bus.fail_actions.emit(t, res)   # P1-5/C4：失败→动作按钮
                self.bus.done.emit(False, "回填失败: " + str(res))
        self.api.fill_task(t.task_id, answers=answers, submit=submit,
                            confirm_overwrite=confirm_overwrite, skip_refill=skip_refill, on_done=done)

    def _show_fill_report(self, task, report):
        """回填报告弹窗（GUI 线程）：逐题截图 + 期望答案 vs 页面实际。"""
        try:
            if report.get("need_confirm"):   # P1-4：覆盖前必须警告 + 快照
                snap = report.get("page_before") or {}
                n = snap.get("count", 0)
                vals = "".join("  · " + str(v) + chr(10)
                               for v in (snap.get("values") or [])[:10])
                ret = QMessageBox.question(
                    self, "覆盖警告",
                    "页面上已有 %d 题作答，继续回填将覆盖它们！%s\n"
                    "（页面原答案将存入回填报告快照）确定覆盖？" % (
                        n, (chr(10) + vals) if vals else ""),
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
                if ret != QMessageBox.Yes:
                    self._append_log("已取消回填（页面原答案未动）")
                    return
                answers = None
                if (self._last_answers and getattr(self, "_last_task", None) is not None
                        and self._last_task.task_id == task.task_id):
                    answers = list(self._last_answers)
                if not answers:
                    try:
                        answers = self.api.load_answers(task.task_id)
                    except Exception:
                        answers = []
                self._do_fill(task, answers, bool(report.get("submit")), confirm_overwrite=True)
                return
            if (report.get("page_before") or {}).get("count"):
                self._append_log("已覆盖页面原有 %d 题作答（原答案快照已存入回填报告）"
                                 % report["page_before"]["count"])
            dlg = FillReportDialog(
                task, report, api=self.api, parent=self,
                on_retry=lambda t=task: self._do_fill(   # P1-8：一键重试失败项（只回填）
                    t, self._answers_for(t), False))
            dlg.exec()
            rep = report or {}
            self._finish("回填完成",
                         "回填 %d 题；失败 %d；跳过 %d。" % (
                             rep.get("filled", 0), len(rep.get("failed") or []),
                             len(rep.get("skipped") or [])),
                         "下一步：确认提交", self._on_go)
        except Exception as e:
            self._append_log("回填报告显示出错: " + str(e))

    def _show_submit_summary(self, task, report):
        """⑤ 成功 → 提交摘要（B5：不再重复弹回填报告）。"""
        try:
            sr = report.get("submit") or {}
            filled = report.get("filled", 0)
            msg = ("《%s》提交成功！\n\n"
                   "本次回填 %d 题；失败 %d；跳过 %d。\n"
                   "平台确认进度：已安排自动确认（约30s/2min/5min/15min 递进），"
                   "平台显示已交后状态列会更新为『平台已交』。\n"
                   "提交结果：%s" % (
                       getattr(task, "title", ""), filled,
                       len(report.get("failed") or []), len(report.get("skipped") or []),
                       str(sr.get("msg", ""))))
            QMessageBox.information(self, "提交成功", msg)
            self._append_log("提交摘要已显示")
            self._notify("提交成功", "《%s》已提交" % str(getattr(task, "title", ""))[:16],
                         str(getattr(task, "task_id", "")))
        except Exception as e:
            self._append_log("提交摘要显示出错: " + str(e))

    def _show_captcha_help(self, task, report):
        """需验证码/未确认 → 弹窗 + 自动切可见浏览器 + 『我已过验证，继续』。"""
        try:
            self._append_log("提交未获确认：已自动切到可见浏览器，请人工完成验证")
            try:
                self.api.set_browser_visible(
                    True, on_done=lambda ok, m: self.bus.status.emit(str(m)))
            except Exception:
                pass
            ret = QMessageBox.question(
                self, "需要人工验证",
                "提交未获确认（可能需要验证码或人工点击确认）。\n"
                "已自动切到可见浏览器，请在浏览器里完成验证/确认提交。\n\n"
                "完成后点『我已过验证，继续』，程序将补确认弹层并等待平台结果。",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
            if ret == QMessageBox.Yes:
                self.api.resume_submit(
                    task.task_id,
                    on_done=lambda ok, m: self.bus.done.emit(
                        ok, "补确认：" + str(m)))
            else:
                self._append_log("可稍后在回填报告里点『我已过验证，继续』")
        except Exception as e:
            self._append_log("验证码提示显示出错: " + str(e))

    def _show_failure_actions(self, task, report):
        """失败 → 横幅动作：重试 / 人工辅助 / 生成报告（C4）。"""
        try:
            detail = "《%s》执行失败：%s\n\n可选择后续动作。" % (
                getattr(task, "title", ""),
                str((report or {}).get("submit", {}) if isinstance(report, dict) else report)[:120])
            act = self._ask_failure_action("执行失败", detail)
            if act == "retry":
                self._append_log("重试上次操作…")
                self._do_fill(task, self._answers_for(task), bool((report or {}).get("submit")))
            elif act == "manual":
                self._on_manual()
            elif act == "report":
                self._on_report()
        except Exception as e:
            self._append_log("失败提示显示出错: " + str(e))

    def _ask_failure_action(self, title: str, detail: str) -> str:
        """失败动作选择框：返回 retry/manual/report/close。"""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle(title)
        box.setText(detail)
        b_retry = box.addButton("重试", QMessageBox.AcceptRole)
        b_manual = box.addButton("人工辅助", QMessageBox.ActionRole)
        b_report = box.addButton("生成报告", QMessageBox.ActionRole)
        box.addButton("关闭", QMessageBox.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is b_retry:
            return "retry"
        if clicked is b_manual:
            return "manual"
        if clicked is b_report:
            return "report"
        return "close"

    # ---------- 查看 / 抓取「作业内容」（从 main_window 搬来，方法只是换文件）----------

    @staticmethod
    def _render_question_lines(i: int, q) -> list:
        """一道题 → 若干行文本（兼容 Question 对象与 dict 两种来源）。

        页面原文带大量缩进制表符、还自带题号；这里统一折叠空白、摘掉重复题号，
        把题型标记提到题号后面 —— 否则显示出来是"1. 1.\\n\\t\\t(单选题)\\n\\t\\t题干"。
        """
        from kernel.textnorm import clean_inline, split_type_tag, strip_page_number
        if isinstance(q, dict):
            raw = q.get("raw") if isinstance(q.get("raw"), dict) else {}
            stem = (raw.get("stem") or q.get("stem") or q.get("text")
                    or q.get("content") or q.get("title") or "")
            opts = q.get("options") or []
            ans = q.get("answer") or ""
        else:
            raw = getattr(q, "raw", None)
            raw = raw if isinstance(raw, dict) else {}
            stem = raw.get("stem") or getattr(q, "content", "") or ""
            opts = getattr(q, "options", None) or []
            ans = ""
        tag, body = split_type_tag(strip_page_number(stem))
        head = clean_inline(" ".join(x for x in (tag, body) if x))
        out = ["%d. %s" % (i, head)]
        for o in (opts or [])[:10]:
            if isinstance(o, dict):
                lab = str(o.get("label") or "").strip()
                txt = clean_inline(o.get("text") or o.get("value"))
                out.append("      %s%s" % ((lab + ". ") if lab else "· ", txt[:200]))
            else:
                out.append("      · %s" % clean_inline(o)[:200])
        if ans:
            out.append("      答案：%s" % clean_inline(ans)[:300])
        out.append("")
        return out

    def _task_questions(self, t) -> list:
        """先看内存（作答/抓题后就在里面），没有再从库里读。"""
        qs = list(getattr(t, "questions", None) or [])
        if not qs:
            try:
                qs = list(self.api.load_questions(t.task_id) or [])
            except Exception:
                qs = []
        return qs

    def _fetch_content_then_show(self, t):
        """「抓取作业内容」：只抓题目/要求入库，不调大模型（与自动作答前的抓题同一口径）。"""
        self._append_log("正在抓取《%s》的作业内容…（打开作业页，约十几秒）" % str(t.title)[:24])
        self._job_start("正在抓取《%s》的作业内容…" % str(t.title)[:20])

        def done(ok, res):
            if not ok:
                # 失败原因必须落盘：以前只进 GUI 内存日志，事后无从查证
                self._diag("抓取作业内容失败：task=%s %s"
                           % (getattr(t, "task_id", "?"), str(res)[:300]))
                self.bus.done.emit(False, "抓取作业内容失败: " + str(res))
                return
            qs = list(res or [])
            t.questions = qs
            self._diag("抓取作业内容完成：task=%s 题目=%d"
                       % (getattr(t, "task_id", "?"), len(qs)))
            self.bus.done.emit(True, "已抓取《%s》的作业内容：%d 道题"
                               % (str(t.title)[:20], len(qs)))
            QTimer.singleShot(0, lambda: self._show_task_content(t))
        self.api.fetch_questions_for(t.task_id, on_done=done)

    def _show_task_content(self, t=None):
        """查看爬下来的内容（题目/要求/材料），不用开网页。

        入口：右键 → 查看作业内容…（双击是否走这里取决于「设置 → 界面与交互」）。
        报告/上传类（`lab_report` / `upload`）底部另有
        **「课程资料（下载材料）…」**：直接列课程『资料』清单（默认全勾），
        点「只下载到文件夹」就把材料存到 `data/course_files` 先看，
        省得为了一份 PPT 自己去网页里翻。
        """
        t = t or self._current_task()
        if t is None:
            self._no_task_hint()
            return
        # 报告/上传类：内容在附件/资料里，没有"题目"可看——统一走新详情窗
        # （下载资料 / 查看网页 / 上传报告），不再显示旧的"生成报告"引导。
        if self._task_type(t) in (TaskType.LAB_REPORT, TaskType.UPLOAD):
            self._open_report_task_dialog(t)
            return
        try:
            qs = self._task_questions(t)
            extra = _ex(t)
            # 报告/上传类：内容在附件/材料里，这条作业最需要的动作是"把课程材料
            # 弄到本地看一看"（再决定怎么写报告）。所以对话框底部直接给按钮，
            # 不用再去右键菜单里翻「材料 ▸ 从课程资料关联」。
            lab_like = self._task_type(t) in (TaskType.LAB_REPORT, TaskType.UPLOAD)
            lines = []
            lines.append("【%s】%s" % (t.course_name, t.title))
            lines.append("形式：%s    状态：%s    阶段：%s"
                         % (self._task_type(t).label, t.status_label,
                            self._stage_text(t)))
            if t.deadline_ts:
                lines.append("截止：%s" % describe_countdown(t.deadline_ts))
            if t.url:
                lines.append("页面：%s" % t.url)
            lines.append("")
            if qs:
                lines.append("──── 题目 / 作业内容（共 %d 题）────" % len(qs))
                for i, q in enumerate(qs[:60], 1):
                    lines.extend(self._render_question_lines(i, q))
                if len(qs) > 60:
                    lines.append("…（仅显示前 60 题）")
            else:
                body = str(extra.get("requirements") or extra.get("materials") or "")
                if lab_like:
                    lines += ["（这类作业没有在线题目 —— 作业内容在附件/材料里）", "",
                              "· 流程走「做实验 / 生成报告 → 上传文档」；",
                              "· 想先看材料：点下面的「课程资料（下载材料）…」按钮 ——",
                              "  程序会打开这门课的『资料』清单（含子文件夹里的文件），",
                              "  勾选后点「只下载到文件夹」就能存到本地看，不用自己开网页找；",
                              "· 材料已经在电脑里：右键 → 手动步骤 → ① 关联材料…"]
                else:
                    lines += ["（这个任务还没有抓取到题目内容）", "",
                              "作业内容在第一次扫描时会自动抓一次并入库；",
                              "若当时没抓到（或想重抓），点下面的按钮即可（只抓题、不调大模型）。"]
                if body:
                    lines += ["", "──── 作业要求 ────", body[:3000]]
            dlg = QDialog(self)
            dlg.setWindowTitle("作业内容 · %s" % str(t.title)[:40])
            dlg.resize(860, 640)
            lay = QVBoxLayout(dlg)
            txt = QPlainTextEdit()
            txt.setReadOnly(True)
            txt.setPlainText("\n".join(lines))
            lay.addWidget(txt)
            row = QHBoxLayout()
            row.addStretch(1)
            if lab_like:
                # 用户要的「底下直接加个按钮」：一键打开课程『资料』清单，
                # 进来就能下载材料（清单默认全勾，"只下载到文件夹"一键落地）。
                b_mat = QPushButton("课程资料（下载材料）…")
                b_mat.setToolTip("列出这门课『资料』栏里的文件（根目录 + 全部子文件夹，"
                                 "含嵌套；约 20~30 秒，文件夹多时更久）。\n"
                                 "清单默认全勾：点「只下载到文件夹」即可存到本地先看材料；\n"
                                 "也可以「下载并关联本任务」直接当作报告素材。")
                b_mat.setProperty("accent", True)
                b_mat.clicked.connect(
                    lambda: (dlg.accept(),
                             self._m_course_files(t, preselect_all=True)))
                row.addWidget(b_mat)
            if not qs:
                b_get = QPushButton("仍要尝试抓取在线题目"
                                    if lab_like else "现在抓取作业内容")
                b_get.setToolTip("报告/上传类作业通常没有在线题目，抓取多半会提示"
                                 "「未进入答题页」；内容请走材料/附件。" if lab_like else
                                 "打开作业页抓题目并入库；不调大模型、不提交")
                b_get.setProperty("accent", not lab_like)
                b_get.clicked.connect(
                    lambda: (dlg.accept(), self._fetch_content_then_show(t)))
                row.addWidget(b_get)
            b_web = QPushButton("在浏览器打开原网页")
            b_web.clicked.connect(lambda: self._on_view_task())
            row.addWidget(b_web)
            b_one = QPushButton("一键完成")
            b_one.clicked.connect(lambda: (dlg.accept(), self._one_click_prompt(t)))
            row.addWidget(b_one)
            b_close = QPushButton("关闭")
            b_close.clicked.connect(dlg.accept)
            row.addWidget(b_close)
            lay.addLayout(row)
            dlg.exec()
        except Exception as e:
            self._append_log("查看作业内容出错: " + str(e))
