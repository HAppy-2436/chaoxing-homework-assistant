# -*- coding: utf-8 -*-
"""实验相关的前端行为：实验菜单 / 实验向导 / 本机 Wireshark / 服务器 tcpdump。

从 `ui/main_window.py` 拆出来的（重构第 2 步），mixin 形式——只搬文件、
不改调用语义。实验的**能力**在后端 `backend` + `plugins/experiment`；
这里只负责"问用户、起任务、把结果讲清楚"。
"""
from __future__ import annotations

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QFileDialog, QInputDialog, QMessageBox, QMenu

from kernel.paths import BASE_DIR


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
    ex = getattr(t, "extra", None)
    return ex if isinstance(ex, dict) else {}


class ExperimentsMixin:
    def _experiment_gate(self, t) -> str:
        """实验报告生成前：'guide'（进实验向导）/ 'direct'（直接生成）。

        判断依据：已有实验数据 / 向导已走完 / 跳过过 / 材料分析结论=不需要截图 → 直接生成。"""
        extra = _ex(t)
        plan = extra.get("experiment_plan")
        if (extra.get("server_output") or extra.get("experiment_skipped")
                or extra.get("experiment_done")):
            return "direct"
        if plan and not plan.get("needs_shots"):
            return "direct"   # 分析过：这份作业不需要实验截图
        return "guide"        # 需要截图或还没分析过 → 向导（先分析材料）

    def _start_experiment_guide(self, t):
        """分析老师材料 → 实验步骤向导（每一步程序告诉你怎么做，直到提供截图）。"""
        extra = _ex(t)
        plan = extra.get("experiment_plan")
        if plan:
            self._open_experiment_wizard(t, plan)
            return
        self._append_log("正在分析老师材料（PPT/Word），整理实验步骤指导…")
        self._job_start("正在分析老师材料（PPT/Word）…\n整理实验步骤指导，完成后一步步带你做")

        def done(ok, res):
            # on_done 在 worker 线程——GUI 动作必须排回主线程（否则卡死）
            self._main_call.emit(lambda: self._guide_after_plan(t, ok, res))
        self.api.plan_experiment(t.task_id, on_done=done)

    def _guide_after_plan(self, t, ok, res):
        self._job_end()
        if ok and isinstance(res, dict) and res.get("steps"):
            self._open_experiment_wizard(t, res)
            return
        # 分析失败：指导链路绝不提供『直接生成报告』，只给重试/手动做实验
        err = str(res)[:120] if isinstance(res, str) else ""
        self._append_log("未能自动整理实验步骤"
                         + (("：" + err) if err else "")
                         + "。请选择手动方式")
        act = self._ask_guide_fallback(t, err)
        if act == "retry":
            try:
                extra = dict(_ex(t))
                extra.pop("experiment_plan", None)
                t.extra = extra
                self.api.set_task_extra(str(t.task_id), extra)
            except Exception:
                pass
            self._start_experiment_guide(t)
        elif act == "local":
            self._on_local_experiment(t)
        elif act == "server":
            self._on_server(direct=True)
        elif act == "manual":
            self._append_log("请照着『实验操作手册_协议层.md』手动做实验；"
                             "截好图后用「③ 提供实验结果图片…」交给我，再点「生成报告」")
            try:
                import os as _os
                manual = str(BASE_DIR / "实验操作手册_协议层.md")
                if _os.path.exists(manual) and hasattr(_os, "startfile"):
                    _os.startfile(manual)
            except Exception:
                pass

    def _ask_guide_fallback(self, t, err: str = "") -> str:
        """向导失败的降级选择：重试 / 手动做实验 / 自己照手册做 / 取消。"""
        from PySide6.QtWidgets import QMessageBox
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("实验步骤整理失败")
        box.setText("没能整理出实验步骤。"
                    + (("原因：" + err + "\n") if err else "")
                    + "你想怎么继续？")
        b_retry = box.addButton("重试分析材料", QMessageBox.AcceptRole)
        b_local = box.addButton("手动做实验：本机（Wireshark）", QMessageBox.ActionRole)
        b_srv = box.addButton("手动做实验：服务器", QMessageBox.ActionRole)
        b_manual = box.addButton("我照手册自己做（打开操作手册）", QMessageBox.ActionRole)
        box.addButton("取消", QMessageBox.RejectRole)
        box.exec()
        c = box.clickedButton()
        if c is b_retry:
            return "retry"
        if c is b_local:
            return "local"
        if c is b_srv:
            return "server"
        if c is b_manual:
            return "manual"
        return "cancel"

    def _open_experiment_wizard(self, t, plan):
        """打开实验向导；完成后截图入库、给『下一步：生成报告』。"""
        # 非主线程 → 排回主线程（跨线程碰 GUI 会卡死）
        try:
            from PySide6.QtCore import QThread, QCoreApplication
            app = QCoreApplication.instance()
            if app is not None and app.thread() is not QThread.currentThread():
                self._main_call.emit(lambda: self._open_experiment_wizard(t, plan))
                return
        except Exception:
            pass
        if not self._interactive():
            self._on_report()   # 无界面：直接生成
            return
        try:
            from ui.experiment_wizard import ExperimentWizardDialog
        except Exception as e:
            self._append_log("实验向导组件加载失败(%s)，改为直接生成报告"
                             % str(e)[:80])
            self._on_report()
            return
        dlg = ExperimentWizardDialog(plan, getattr(t, "title", ""), self)
        if dlg.exec():
            shots = list(dlg.shots or [])
            try:
                from plugins.storage.service import to_rel
                _prev = _ex(t)
                t.extra = {**_prev,
                           "experiment_done": True,
                           "result_shots": [to_rel(s) for s in shots] + list(
                               (_prev.get("result_shots") or []))}
                self.api.set_task_extra(str(t.task_id), t.extra)
            except Exception as e:
                self._append_log("实验进度保存失败（截图可能未入库）: " + str(e)[:120])
            self.bus.finish.emit("实验步骤指导完成",
                                 "按指导把实验做完即可（截图可以做完再补）。\n"
                                 "之后想生成报告时：点主界面『下一步』\n"
                                 "或菜单『报告 → 生成报告』。现在不会自动写报告。",
                                 "", None)   # 指导链路不放『生成报告』按钮
        else:
            self._append_log("已退出实验向导（下次点「② 做实验（一步步指导）」重新进入，进度不丢）")

    def _ask_guide_or_report(self, t) -> str:
        """生成报告前的选择：去向导做实验 / 直接生成（留占位）/ 取消。"""
        from PySide6.QtWidgets import QMessageBox
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("实验还没做？")
        box.setText("《%s》需要实验数据/截图才能写好报告。\n"
                    "你想怎么来？" % str(t.title)[:30])
        b_guide = box.addButton("进实验向导（推荐）", QMessageBox.AcceptRole)
        b_gen = box.addButton("直接生成（结果处留占位）", QMessageBox.DestructiveRole)
        box.addButton("取消", QMessageBox.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is b_guide:
            return "guide"
        if clicked is b_gen:
            return "report"
        return "cancel"

    def _ask_report_experiment(self, t) -> str:
        """生成实验报告前：没有实验数据就问是否先真做实验。→ local/server/skip/cancel

        选过『跳过』的不再问（experiment_skipped 记忆，持久）。"""
        extra = _ex(t)
        if extra.get("server_output") or extra.get("experiment_skipped"):
            return "skip"
        if not self._interactive():
            return "skip"
        box = QMessageBox(self)
        box.setWindowTitle("先做实验？")
        box.setText("这份实验报告还没有真实验数据。\n\n"
                    "建议先真做实验（数据和截图都是真实的）；不做实验生成的"
                    "『结果与分析』只能留「（此处需补充）」占位。")
        b1 = box.addButton("① 本机实验（Wireshark 真抓包+截图）", QMessageBox.AcceptRole)
        b2 = box.addButton("② 服务器实验（tcpdump）", QMessageBox.YesRole)
        b3 = box.addButton("跳过，直接生成", QMessageBox.NoRole)
        box.addButton("取消", QMessageBox.RejectRole)
        box.exec()
        c = box.clickedButton()
        if c == b1:
            return "local"
        if c == b2:
            return "server"
        if c == b3:
            try:
                t.extra = {**_ex(t), "experiment_skipped": True}
                self.api.set_task_extra(str(t.task_id), t.extra)
            except Exception as e:
                self._append_log("跳过标记保存失败: " + str(e)[:120])
            return "skip"
        return "cancel"

    def _on_local_experiment(self, t=None):
        """本机真做实验：tshark 真抓包 + Wireshark 真截图。"""
        t = t or self._current_task()
        if not t:
            self._no_task_hint()
            return
        self._append_log("本机实验：tshark 真抓包（捕获过滤器 tcp port 80，关闭混杂）"
                         "+ wget 触发 + Wireshark 自动截图…")
        self._job_start("正在本机做实验（约 30 秒）：\n真抓包 → 真分析 → 自动截 Wireshark 界面…")

        def done(ok, res):
            if ok:
                shots = len((res or {}).get("shots") or []) if isinstance(res, dict) else 0
                self.bus.done.emit(True,
                    "本机实验完成：真实数据已存，自动截图 %d 张（真 Wireshark 界面）" % shots)
                self.bus.finish.emit("本机实验完成（全自动：真抓包 + %d 张真截图）" % max(shots, 1),
                    "tshark 已真实抓包并分析（字段为真实值），Wireshark 界面截图"
                    "（包列表/三次握手/HTTP GET）已自动附加。\n"
                    "如需补充截图（如思考题对比图）：用『结果截图』/『关联材料』上传后"
                    "重新生成报告即可。",
                    "下一步：生成报告（带真实数据 + 真截图）", self._on_report)
            else:
                self.bus.done.emit(False, "本机实验失败: %s" % str(res))
        self.api.run_local_experiment(t.task_id, on_done=done)

    def _experiments(self) -> list:
        """从实验定义目录读取清单（experiments/builtin + custom）。"""
        try:
            return self.api.experiment_catalog() or []
        except Exception:
            return []

    def _install_experiment_menu(self):
        """菜单里只放**一条纯信息项**：「查看实验清单…」（幂等）。

        为什么不再铺一个「全部实验（按手册）」子菜单：
        那个子菜单的每一项都要**先选中一条作业**才能跑（`_run_experiment_ui` 取
        `_current_task()`），所以它本质是"作用在一条作业上"的动作，家应该在
        **作业行的右键菜单**里 —— 那边的「实验 ▸」现在直接列出全部实验，
        还会按任务标题自动匹配出 ★ 推荐项。

        齿轮这边只留不需要选中作业的东西：看清单（纯信息）。
        """
        top = getattr(self, "_exp_top_menu", None) or getattr(self, "_root_menu", None)
        if top is None:
            return
        for a in list(top.actions()):            # 幂等：清掉旧入口（含旧子菜单）
            if a.data() in ("exp_submenu", "exp_info"):
                top.removeAction(a)
        act = QAction("查看实验清单…", self)
        act.setData("exp_info")
        act.setToolTip("列出 experiments/*.yaml 里的全部实验与环境标注"
                       "（要跑某个实验：在作业行上右键 → 更多 → 实验）")
        act.triggered.connect(lambda: self._safe_call("_m_show_experiments"))
        anchor = getattr(self, "_exp_anchor", None)
        if anchor is not None:
            top.insertAction(anchor, act)        # 插在"报告模板"之后
        else:
            top.addAction(act)

    def _m_show_experiments(self):
        """查看实验清单：显示每个实验的名称/环境/依赖/覆盖度。"""
        exps = self._experiments()
        if not exps:
            QMessageBox.information(self, "实验清单",
                                    "没有找到实验定义。\n\n"
                                    "请确认 experiments/builtin/*.yaml 存在。")
            return
        lines = []
        for e in exps:
            env = {"local": "本机", "server": "服务器", "both": "本机+服务器",
                   "code": "编程（本机编译运行）",
                   "linux": "Linux/WSL（真命令+真截图）"}.get(e.get("environment"),
                                                              e.get("environment"))
            lines.append("%2d. %-14s [%s]  阶段 %d / 事实 %d / 问题 %d / 交付物 %d"
                         % (e.get("order", 0), e.get("name", ""), env,
                            self._exp_count(e.get("stages")),
                            self._exp_count(e.get("facts")),
                            self._exp_count(e.get("questions")),
                            self._exp_count(e.get("deliverables"))))
        title = "实验清单（共 %d 个）" % len(exps)
        body = "\n".join(lines)
        # 定义有问题时如实告知（坏 YAML 不会静默消失）
        try:
            probs = self.api.experiment_problems() or []
        except Exception:
            probs = []
        if probs:
            body += "\n\n定义问题：\n" + "\n".join("  · " + str(p)[:200] for p in probs[:5])
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setText(title)
        box.setDetailedText(body)
        box.setInformativeText(body if len(body) < 1500 else body[:1500] + "…")
        box.exec()

    def _m_pick_experiment(self):
        """选择实验并运行：列出全部实验，用真实的实验产出（数据+图+答案）。"""
        t = self._current_task()
        if not t:
            self._no_task_hint()
            return
        exps = self._experiments()
        if not exps:
            QMessageBox.warning(self, "实验", "没有找到实验定义（experiments/*.yaml）。")
            return

        # 自动匹配给出推荐项
        rec_id, rec_reason = "", ""
        try:
            spec, score, reason = self.api.match_experiment_for(t.task_id)
            if spec is not None:
                rec_id, rec_reason = spec.id, reason
        except Exception:
            pass

        from PySide6.QtWidgets import QInputDialog
        labels = []
        for e in exps:
            mark = "[推荐] " if e.get("id") == rec_id else "       "
            labels.append("%s%s（%s）" % (mark, e.get("name", ""),
                                          {"local": "本机", "server": "服务器",
                                           "both": "本机+服务器",
                                           "code": "编程",
                                           "linux": "Linux/WSL"}.get(e.get("environment"), "")))
        title = "选择要运行的实验"
        if rec_id:
            title += "（[推荐] = 按任务标题自动匹配：%s）" % rec_reason
        idx = 0
        for i, e in enumerate(exps):
            if e.get("id") == rec_id:
                idx = i
                break
        choice, ok = QInputDialog.getItem(self, "选择实验", title, labels, idx, False)
        if not ok or not choice:
            return
        i = labels.index(choice)
        eid = exps[i].get("id") or ""
        self._run_experiment_ui(eid, exps[i].get("name") or eid)

    def _experiment_done(self, label: str, fail_hint: str = ""):
        """实验结束的统一回显（普通实验与 AI 规划共用，避免两套口径漂移）。"""
        hint = fail_hint or ("\n\n常见原因：\n"
                             "· 未安装 Wireshark/TShark（抓包类实验需要）\n"
                             "· 未安装 gcc（Socket 编程实验需要）\n"
                             "· 网络被代理/防火墙拦截，抓不到包")

        def done(ok, res):
            if ok and isinstance(res, dict):
                n_f = res.get("facts", 0)
                n_a = res.get("answers", 0)
                n_d = res.get("deliverables", 0)
                shots = len(res.get("shots") or [])
                warns = res.get("warnings") or []
                extra_tip = ""
                if warns:
                    extra_tip = "\n\n提示：\n" + "\n".join(
                        "· " + str(w)[:160] for w in warns[:3])
                self.bus.done.emit(True, "实验完成：%s" % (res.get("experiment_name") or label))
                self.bus.finish.emit(
                    "实验完成：%s" % (res.get("experiment_name") or label),
                    "实测事实 %d 项、自动作答 %d 题、生成图表/交付物 %d 个、证据图 %d 张。\n"
                    "数据与图片已附到任务上，可直接『生成报告』。%s"
                    % (n_f, n_a, n_d, shots, extra_tip),
                    "下一步：生成报告（带真实数据 + 图表 + 作答）", self._on_report)
            else:
                msg = str(res)
                self.bus.done.emit(False, "实验失败: %s" % msg)
                QMessageBox.warning(self, "实验未能完成",
                                    "实验没有成功完成：\n\n%s\n%s" % (msg[:600], hint))
        return done

    def _run_experiment_ui(self, eid: str, ename: str = ""):
        """在界面上跑一个实验（结果自动进报告链路）。"""
        t = self._current_task()
        if not t:
            self._no_task_hint()
            return
        self._append_log("运行实验：%s（%s）…" % (ename or eid, eid))
        self._job_start("正在做实验「%s」：\n采集真实数据 → 提取事实 → 推导答案 → 生成图表…"
                        % (ename or eid))
        self.api.run_experiment(t.task_id, eid,
                                on_done=self._experiment_done(ename or eid))

    def _m_auto_exp(self):
        """AI 规划并执行实验：**没有实验定义可用时的兜底路径**。

        AI 读老师材料现场规划出可执行步骤，再交给同一套执行器真跑、真截图。
        """
        t = self._current_task()
        if not t:
            self._no_task_hint()
            return
        mats = ((getattr(t, "extra", None) or {}).get("materials") or "")
        if self._interactive() and not mats:
            QMessageBox.information(
                self, "AI 规划实验",
                "这个任务还没有关联老师材料。\n\n"
                "AI 必须读到实验指导/PPT 才能规划出可执行的步骤 —— 请先用"
                "『关联材料』把材料挂上，再回来点这一项。")
            return
        self._append_log("AI 规划实验：读材料 → 规划步骤 → 真跑取证…")
        self._job_start("AI 正在读老师材料并规划实验步骤…\n"
                        "规划完成后会真跑命令、真截窗口图、真提取事实。")
        self.api.run_auto_experiment(
            t.task_id,
            on_done=self._experiment_done(
                "AI 规划实验",
                "\n\n常见原因：\n"
                "· 任务没有关联老师材料（AI 没有规划依据）\n"
                "· 未配置大模型 API Key（设置 → 大模型）\n"
                "· AI 给的步骤缺少可执行命令，或用了不支持的步骤类型\n"
                "· 需要 WSL/Linux 环境但当前不可用"))

    def _on_server(self, direct: bool = False):
        t = self._current_task()
        if not t:
            self._no_task_hint()   # P1-2：按钮已置灰，不再弹窗
            return
        # 选择实验方式：本机真截图优先（真 Wireshark 界面，不是渲染图）
        ws, ts = self.api.find_wireshark()
        if self._interactive() and not direct:
            box = QMessageBox(self)
            box.setWindowTitle("做实验")
            b2 = None
            if ws and ts:
                box.setText("选择实验方式：\n\n"
                            "① 本机实验（推荐）：Wireshark 真抓包、真分析、"
                            "自动截 Wireshark 界面——报告贴的是真截图\n"
                            "② 服务器实验：在你的 SSH 服务器上跑 tcpdump（终端输出）")
                b1 = box.addButton("① 本机实验（真截图）", QMessageBox.AcceptRole)
                b2 = box.addButton("② 服务器实验", QMessageBox.YesRole)
            else:
                box.setText("本机未检测到 Wireshark/tshark。\n\n"
                            "可安装 Wireshark 后做本机实验（真截图），或先用服务器实验（tcpdump）。"
                            "\n安装：https://www.wireshark.org/download.html（勾选 TShark）")
                b1 = None
                b2 = box.addButton("服务器实验", QMessageBox.YesRole)
            box.addButton("取消", QMessageBox.RejectRole)
            box.exec()
            clicked = box.clickedButton()
            if b1 is not None and clicked == b1:
                self._on_local_experiment(t)
                return
            if clicked != b2:
                self._append_log("已取消")
                return
        # 内置实验模板（如协议层抓包分析）→ 服务器上真做实验，输出为真实数据
        hit = self.api.match_experiment(
            "%s %s" % (getattr(t, "title", "") or "", getattr(t, "course_name", "") or ""))
        if hit:
            exp_name, _script = hit
            self._append_log("服务器实验：%s（在你的服务器上真跑，约 20~30 秒）…" % exp_name)
            self._job_start("正在你的服务器上真跑实验：\n%s\n真抓包中，请稍候…" % exp_name)

            def done(ok, res):
                if ok and isinstance(res, dict):
                    self.bus.done.emit(True,
                        "服务器实验完成（%s）：真实输出已存，点「生成报告」自动带上结果"
                        % str(res.get("experiment") or exp_name))
                    self.bus.finish.emit("服务器实验完成",
                        "%s 已在你的服务器上真实执行，输出为真实实验数据（已存入任务）。"
                        % str(res.get("experiment") or exp_name),
                        "下一步：生成报告（自动带真实结果）", self._on_report)
                else:
                    self.bus.done.emit(False, "服务器实验失败: %s" % str(res))
            self.api.run_lab_on_server(t.task_id, on_done=done)
            return
        default_cmd = self.api.get_setting("ssh", "lab_command", default="") or ""
        cmd, ok = QInputDialog.getText(self, "服务器实验命令",
                                       "在服务器执行的命令（输出会写入报告）：", text=default_cmd)
        if not ok or not cmd.strip():
            self._append_log("已取消")
            return
        self._append_log("在服务器运行实验…")
        self.api.run_lab_on_server(
            t.task_id, cmd.strip(),
            on_done=lambda ok, res: self.bus.done.emit(
                ok, ("服务器实验完成，输出已存（点「生成报告」带上结果）" if ok else f"服务器实验失败: {res}")))

    def _m_local_exp(self):
        t = self._current_task()
        if t:
            self._on_local_experiment(t)

    def _m_server_exp(self):
        self._on_server(direct=True)

    def _m_guide_exp(self):
        t = self._current_task()
        if t:
            if str(getattr(self._task_type(t), "value", "")) != "lab_report":
                QMessageBox.information(
                    self, "提示",
                    "『实验步骤指导』是实验报告的向导。\n当前任务不是实验报告，"
                    "直接点「下一步」作答即可。")
                return
            self._start_experiment_guide(t)

    def _m_provide_result_shots(self, t=None):
        """「③ 提供实验结果图片…」：把你自己做实验时截的图交给程序，插进报告文末。

        为什么单独一步（向导最后一步已经能收图）：向导是"从头做一遍"的流程，
        而补图是**随时可能发生**的——做实验时漏截一张、过两天才想起来、
        或者实验是在别的机器上做的。落库口径与向导**完全一致**
        （`task.extra["result_shots"]`，新图在前、旧图保留、重复图去重），
        所以两条路可以任意穿插，不会互相覆盖。

        与 `_open_experiment_wizard` 的关键区别：这里**不碰** `experiment_done`，
        也不判断走不走向导——只加图，不替用户宣告"实验做完了"。
        """
        t = t or self._current_task()
        if t is None:
            self._no_task_hint()
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self, "选择实验结果图片（可多选）", "",
            "图片 (*.png *.jpg *.jpeg *.bmp *.webp)")
        if not paths:
            self._append_log("未选择图片")
            return
        try:
            from plugins.storage.service import to_rel
            prev = _ex(t)
            seen, merged = set(), []
            for s in [to_rel(p) for p in paths] + list(prev.get("result_shots") or []):
                if s and s not in seen:
                    seen.add(s)
                    merged.append(s)
            new_extra = {**prev, "result_shots": merged}
            # **先写库、成功了再改内存**：反过来的话，写库失败会留下
            # "界面/卡片显示有图、库里其实没有"的假象，下次刷新又变空。
            self.api.set_task_extra(str(t.task_id), new_extra)
            t.extra = new_extra
        except Exception as e:
            # 存不进去必须如实说：静默失败会让用户以为"图交了"，报告里却没有
            self._append_log("结果图片保存失败（报告里可能缺图）：" + str(e)[:120])
            self.bus.done.emit(False, "结果图片保存失败: " + str(e)[:120])
            return
        self._append_log("已收下 %d 张结果图片（这条作业共 %d 张），生成报告时插进文末"
                         % (len(paths), len(merged)))
        self.bus.finish.emit(
            "已收下 %d 张结果图片" % len(paths),
            "这条作业现在共 %d 张会插进报告文末。\n接着点「④ 生成报告…」即可。" % len(merged),
            "下一步：生成报告", self._on_report)
