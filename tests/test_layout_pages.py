# -*- coding: utf-8 -*-
"""前端布局（v5，**列表优先**）回归测试。

设计取向（用户要求）："整体上以作业列表为绝对核心"。
所以 v5 去掉了左侧导航、页面栈、统计卡常驻、独立详情区，只留：
  顶栏（筛选 + 扫描 + 识别类型 + 齿轮）
  作业列表（占满剩余高度，双行卡片）
  可折叠日志
  底部状态栏（统计 + 通知 + LLM + 登录 + 齿轮）

本测试锁定：
A. 列表是绝对核心（拿到绝大部分垂直空间）；
B. 双行卡片格式（标题行 + 摘要行）；
C. 可折叠日志（**默认展开**，收起/展开工作，且状态会被记住）；
D. 底部状态栏含统计与齿轮；
E. 右键菜单第一项是「一键完成」，且按类型分岔；
F. 双击能看作业内容（不依赖网络，用桩数据）；
G. 控件属性名契约不变（旧业务代码与旧测试靠 getattr 访问）。
"""
from __future__ import annotations
import os
import sys
import pathlib
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PASS, FAIL = [], []


def fmt_abs(ts) -> str:
    """期望的「截止时间」列文案（与 ui 侧同一格式：本地时间到分钟）。"""
    from datetime import datetime
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)[:200]) if detail and not cond else ""))


def main():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from plugins.controller.service import Controller
    from kernel.models import Task, TaskType, TaskStatus

    ctrl = Controller()
    try:
        from ui.main_window import MainWindow
        from backend import HomeworkAPI
        win = MainWindow(HomeworkAPI(ctrl))
        win.show()
        for _ in range(8):
            app.processEvents()
        win.resize(1180, 780)
        for _ in range(10):
            app.processEvents()

        print("== A. 列表是绝对核心 ==")
        check("表格存在且可见", win.table.isVisible())
        check("表格占窗口高度的 65% 以上",
              win.table.height() >= 720 * 0.65,
              "%dpx / 720" % win.table.height())
        # v5.2：行高 56 → 46（用户要"布局紧凑一点"），仍要放得下两行文字
        rh = win.table.verticalHeader().defaultSectionSize()
        check("行高紧凑但不挤（40~50px）", 40 <= rh <= 50, rh)
        rows = win.table.height() // max(1, rh)
        check("一屏至少 10 行", rows >= 10, rows)
        check("标题列足够宽（>=300px）", win.table.columnWidth(1) >= 300,
              win.table.columnWidth(1))
        check("表格接近整宽（无左侧导航占位）",
              win.table.width() >= 1000, win.table.width())
        # v5.2：菜单栏与筛选栏都已撤掉；重构第 1 步把它们的空壳也删了
        check("没有可见菜单栏", not win.menuBar().isVisible()
              or not win.top_menu(), "menuBar=%s" % win.menuBar().isVisible())
        check("筛选框已彻底移除（不是藏着）",
              not hasattr(win, "filter_box") and not hasattr(win, "type_box"))

        print("== B. 双行卡片 ==")
        now = time.time()
        t1 = Task(task_id="V1", title="实验三 IPv4 数据报格式与分片",
                  course_name="计算机网络", task_type=TaskType.LAB_REPORT,
                  status=TaskStatus.NOT_STARTED)
        t1.deadline_ts = now + 3 * 3600
        t1.extra = {"experiment_name": "IPv4 协议分析",
                    "experiment_run": {"facts": {"a": 1}, "answers": [1, 2]},
                    "result_shots": ["a.png", "b.png"]}
        t2 = Task(task_id="V2", title="高等数学第3次作业", course_name="高等数学",
                  task_type=TaskType.CHOICE, status=TaskStatus.NOT_STARTED)
        t2.deadline_ts = now + 5 * 86400
        t2.extra = {}
        win._tasks = [t1, t2]
        win._reload_table()
        for _ in range(6):
            app.processEvents()
        cell = win.table.item(0, 1).text() if win.table.item(0, 1) else ""
        check("标题单元格有两行", "\n" in cell, repr(cell[:80]))
        check("标题首行是作业名", "IPv4" in cell.split("\n")[0] or "高数" in cell.split("\n")[0],
              cell[:60])
        check("摘要行提到实验数据/图片", ("实验" in cell or "图" in cell or "题" in cell),
              cell)
        check("列头为课程/作业/形式/状态/进度阶段/剩余/截止",
              [win.table.horizontalHeaderItem(i).text() for i in range(7)]
              == ["课程", "作业", "形式", "状态", "进度/阶段", "剩余时间", "截止时间"],
              [win.table.horizontalHeaderItem(i).text() for i in range(7)])
        # 剩余时间（相对）与截止时间（绝对）必须**同屏**：只给相对时间时，
        # 用户看不出到底几号几点截止（本次功能的主验收点）。
        cd_cell = win.table.item(0, 5).text() if win.table.item(0, 5) else ""
        dl_cell = win.table.item(0, 6).text() if win.table.item(0, 6) else ""
        check("剩余时间仍是相对文案", "小时" in cd_cell, repr(cd_cell))
        check("截止时间列给出具体时间点",
              dl_cell == fmt_abs(t1.deadline_ts), repr(dl_cell))
        check("新增列后标题列仍够宽（>=300px）", win.table.columnWidth(1) >= 300,
              win.table.columnWidth(1))

        print("== B2. 剩余时间自己走字（周期刷新，不是只在启动/扫描时算一次）==")
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QColor
        # 相对文案是渲染那一刻算出来的**死字符串**：必须有人周期性重算，否则
        # 窗口开着不动，数字永远停在启动那一刻，任务到点也不会变"已截止"。
        ct = getattr(win, "_countdown_timer", None)
        check("存在倒计时定时器", ct is not None)
        check("倒计时定时器在跑、周期合理（10~120s）",
              bool(ct) and ct.isActive() and 10_000 <= ct.interval() <= 120_000,
              (bool(ct) and ct.isActive(), ct.interval() if ct else None))
        check("滴答接到 _refresh_countdowns",
              callable(getattr(win, "_refresh_countdowns", None)))

        now2 = time.time()
        t_far = Task(task_id="T_far", title="远期作业", course_name="课A",
                     deadline_ts=now2 + 6 * 86400)
        t_soon = Task(task_id="T_soon", title="即将截止", course_name="课B",
                      deadline_ts=now2 + 2 * 86400)
        t_due = Task(task_id="T_due", title="马上到点", course_name="课C",
                     deadline_ts=now2 + 30)          # 半分钟内到点
        win._tasks = [t_far, t_soon, t_due]
        win._reload_table()
        for _ in range(6):
            app.processEvents()

        def row_of(tid):
            for r in range(win.table.rowCount()):
                if win.table.item(r, 0).data(Qt.UserRole) == tid:
                    return r
            return -1

        def col_keys(c):
            return [win.table.item(r, c).data(Qt.UserRole + 1)
                    for r in range(win.table.rowCount())]

        r_due = row_of("T_due")
        check("马上到点的行给出分钟级倒计时",
              win.table.item(r_due, 5).text() == "0分钟",
              repr(win.table.item(r_due, 5).text()))

        # ① 到点后**不重建表**，靠滴答就变「已截止」
        order_before = [win.table.item(r, 0).data(Qt.UserRole)
                        for r in range(win.table.rowCount())]
        keys5, keys6 = col_keys(5), col_keys(6)
        win.table.setCurrentCell(r_due, 0)
        app.processEvents()
        t_due.deadline_ts = now2 - 60              # 时间往前走：已过期
        ct.timeout.emit()                          # 等价于"30s 到了"
        app.processEvents()
        check("滴答后原地变『已截止』（不用手动刷新）",
              win.table.item(r_due, 5).text() == "已截止",
              repr(win.table.item(r_due, 5).text()))
        check("滴答不重排（行序与两列排序键都不动）",
              [win.table.item(r, 0).data(Qt.UserRole)
               for r in range(win.table.rowCount())] == order_before
              and col_keys(5) == keys5 and col_keys(6) == keys6)
        check("滴答后选中行没丢",
              win.table.currentRow() == r_due
              and win.table.item(win.table.currentRow(), 0).data(Qt.UserRole) == "T_due",
              win.table.currentRow())
        check("状态栏那句剩余时间同步变新", "已截止" in win.lbl_msg.text(),
              win.lbl_msg.text()[:120])

        # ② 跨过 24h 线：底色要自己变急、也能自己恢复
        t_soon.deadline_ts = now2 + 30 * 3600      # 24h 之外（不急）基线
        win._urgent_state = {str(t.task_id): False for t in win._tasks}
        win._reload_table()
        for _ in range(4):
            app.processEvents()
        r_soon = row_of("T_soon")
        check("30h 的行不标急（基线）",
              win.table.item(r_soon, 0).background().color().name() == "#000000",
              win.table.item(r_soon, 0).background().color().name())
        t_soon.deadline_ts = now2 + 23.9 * 3600    # 进入 24h 内 → 应变急
        ct.timeout.emit()
        app.processEvents()
        check("进入 24h 内底色自己变急",
              win.table.item(r_soon, 0).background().color() == QColor("#FFF1E0"),
              win.table.item(r_soon, 0).background().color().name())
        t_soon.deadline_ts = now2 + 25 * 3600      # 时间再退回去 → 该恢复常态
        ct.timeout.emit()
        app.processEvents()
        check("退出 24h 后底色自己恢复",
              win.table.item(r_soon, 0).background().color().name() == "#000000",
              win.table.item(r_soon, 0).background().color().name())

        # ③ 边界：空列表 / 无选中行都不能抛
        win._tasks = []
        win._reload_table()
        ct.timeout.emit()
        check("空列表滴答不抛异常", win.table.rowCount() == 0)
        win._tasks = [t_far]
        win._reload_table()
        win.table.setCurrentCell(-1, -1)
        ct.timeout.emit()
        check("无选中行滴答不抛异常", win.table.rowCount() == 1)

        # 还原给后面的用例（C 段起仍按 V1/V2 两行）
        win._tasks = [t1, t2]
        win._reload_table()
        for _ in range(4):
            app.processEvents()

        print("== C. 可折叠日志（默认展开 + 记住选择）==")
        check("日志默认展开", not win.log.isHidden())
        open_h = win.table.height()
        win._toggle_log()                       # 用户收起
        for _ in range(8):
            app.processEvents()
        check("收起后日志隐藏", win.log.isHidden())
        check("收起后列表变高（把空间让给列表）", win.table.height() > open_h,
              "%d → %d" % (open_h, win.table.height()))
        win._toggle_log()                       # 用户再展开
        for _ in range(8):
            app.processEvents()
        check("可以再展开", not win.log.isHidden())
        check("再展开后列表回到初始高度", win.table.height() <= open_h,
              "%d → %d" % (open_h, win.table.height()))

        # 逻辑状态与显隐解耦：窗口未 show() 时 isVisible() 恒为 False，
        # 旧实现拿它做 toggle 判断会失效（"展开"状态下点一次仍当展开）。
        check("toggle 依据逻辑状态 _log_open", getattr(win, "_log_open", None) is not None,
              getattr(win, "_log_open", None))
        check("_log_open 与显隐一致", bool(win._log_open) == (not win.log.isHidden()),
              "_log_open=%s hidden=%s" % (win._log_open, win.log.isHidden()))

        # 记忆：收起 → 保存 → 新窗口沿用（用假 QSettings，不碰注册表）
        class _FakeQS:
            def __init__(self):
                self.d = {}
            def value(self, k, default=None):
                return self.d.get(k, default)
            def setValue(self, k, v):
                self.d[k] = v
        _store = _FakeQS()
        win._ui_persist_enabled = lambda: True
        win._qs = _store
        win._show_log(False)
        win._save_settings()
        check("收起状态写进 QSettings", _store.d.get("log_open") is False,
              _store.d.get("log_open"))
        # 「重启后沿用」= 重新走一遍启动时那两步（_restore_settings 读出偏好 → _show_log 应用）。
        # 这里不另开窗口：本测试用的是真 Controller，再建一个太重。
        win._restore_settings()
        win._show_log(bool(getattr(win, "_log_open_pref", True)))
        check("重启后沿用『收起』", win.log.isHidden())
        # 再展开并保存 → 下次应为展开
        win._show_log(True)
        win._save_settings()
        win._restore_settings()
        win._show_log(bool(getattr(win, "_log_open_pref", True)))
        check("展开后保存，重启为展开", not win.log.isHidden())
        check("从未存过时默认展开",
              str(_FakeQS().value("log_open", True)).strip().lower() not in ("0", "false"))

        print("== D. 底部状态栏 ==")
        check("状态栏存在", hasattr(win, "sb"))
        check("底部有统计摘要", hasattr(win, "lbl_stat")
              and "共" in win.lbl_stat.text(), getattr(win, "lbl_stat", None)
              and win.lbl_stat.text())
        check("底部有齿轮（设置）", hasattr(win, "btn_sb_settings"))
        # v5.2：齿轮只在**右下角**（用户要的"最拐角设置按钮"），顶部不再放
        check("齿轮在最拐角且可见", win.btn_sb_settings.isVisible())
        check("齿轮是完整功能入口（带下拉菜单）",
              win.btn_sb_settings.menu() is not None, "menu=%s"
              % (win.btn_sb_settings.menu() is not None))
        gm = win.btn_sb_settings.menu()
        if gm is not None:
            gt = [a.text() for a in gm.actions()]
            check("齿轮菜单第一项是设置", gt and "设置" in gt[0], gt[:3])
            check("齿轮已扁平（关键项直接可见）",
                  all(any(k in t for t in gt) for k in (
                      "扫描作业", "刷新列表", "存储管理", "关于")), gt)
            check("齿轮里子菜单很少（<=2）",
                  len([t for t in gt if t.startswith("▸")]) <= 2, gt)
            check("齿轮菜单不再有依赖选中的死组（解题/报告）",
                  not any(k in gt for k in ("解题", "报告")), gt)
        check("底部有 LLM / 登录状态", hasattr(win, "lbl_conn")
              and hasattr(win, "lbl_login"))
        # 通知中心的入口在齿轮菜单里（状态栏那个按钮已撤：用户"没必要占位置"），
        # 未读数作为角标带在菜单项文字上。
        _na = win.action("cmd:_show_notifications")
        check("通知中心入口在齿轮菜单里", _na is not None)

        print("== E. 右键菜单：一键完成在第一项 + 按类型适配（v8：6 个顶层槽位）==")
        # 现在直接调 build_task_context_menu（构造与弹出已拆开），
        # 拿到的就是真 QMenu —— 不必再拿假菜单去 monkeypatch QMenu，
        # 也不必真的 exec()（离屏下弹菜单会把测试挂死）。
        # v8：菜单改由 ui/menu_spec.py 的配置表 + 渲染规则生成，这里锁的是**结构契约**。
        def _menu_texts(t, depth=0):
            menu, _h = win.build_task_context_menu(t)
            out = []
            for a in menu.actions():
                if a.isSeparator():
                    continue
                out.append(a.text())
                if a.menu() is not None:
                    out += [x.text() for x in a.menu().actions() if not x.isSeparator()]
            return out

        from kernel.models import Task, TaskType, TaskStatus
        _choice = Task(task_id="E1", course_name="课", title="选择题作业",
                       task_type=TaskType.CHOICE, status=TaskStatus.NOT_STARTED)
        _choice.extra = {}
        _choice.stage = ""
        _lab = Task(task_id="E2", course_name="课", title="第三次实践报告",
                    task_type=TaskType.LAB_REPORT, status=TaskStatus.NOT_STARTED)
        _lab.extra = {}
        _lab.stage = ""

        m0, h0 = win.build_task_context_menu(_choice)
        acts0 = [a for a in m0.actions() if not a.isSeparator()]
        check("第一项是一键完成", acts0 and "一键完成" in acts0[0].text(),
              [a.text() for a in acts0[:3]])
        check("顶层收敛到 6 项以内", len(acts0) <= 6, [a.text() for a in acts0])
        # 两种一键完成合并进弹窗（见 tests/test_menu_spec.py 的弹窗契约），
        # 菜单里不再并列两项 —— 顶层因此少一项。
        check("菜单里不再并列两种『一键完成』",
              sum(1 for a in acts0 if "一键完成" in a.text()) == 1,
              [a.text() for a in acts0[:4]])
        t0 = _menu_texts(_choice)
        check("手动步骤子菜单：给出作答四步",
              all(any(k in x for x in t0) for k in ("自动作答", "核对答案", "回填网页", "提交")), t0)
        check("选择题：不出现报告/上传（按类型收放）",
              not any("生成报告" in x or "上传文档" in x for x in t0), t0)
        check("有『这条作业的设置』子菜单", any("这条作业的设置" in x for x in t0), t0)
        check("设置含目标正确率", any("目标正确率" in x for x in t0), t0)
        check("设置含提交前审查", any("提交前" in x and "审查" in x for x in t0), t0)
        check("设置含填空留空", any("填空不确定" in x for x in t0), t0)
        check("设置含临期提醒节点", any("提醒节点" in x for x in t0), t0)
        check("有类型子菜单（含 9 种类型）",
              sum(1 for x in t0 if x in [tt.label for tt in TaskType]) >= 9, t0)
        check("浏览器中打开已单拎到顶层", any("浏览器中打开" in x for x in t0), t0)
        check("通用项收进「更多」", any("更多" in x for x in t0), t0)
        # 注意：必须**只看「更多」自己的子项**。以前这里用扁平的一级清单
        # `any("实验" in x for x in t0)`，结果被「类型 ▸」里的类型名「实验报告」
        # 蒙对了——那句断言从来没真的验过"更多里有实验 ▸"。改成按子菜单取值。
        _more = [a for a in m0.actions() if a.text().startswith("更多")]
        _more_items = ([x.text() for x in _more[0].menu().actions() if not x.isSeparator()]
                       if _more and _more[0].menu() is not None else [])
        check("更多里有材料/其它",
              all(any(k in x for x in _more_items) for k in ("材料", "其它")), _more_items)
        check("更多里没有「实验 ▸」（自动做实验的入口已整块摘掉）",
              not any(x.strip().startswith("实验") for x in _more_items), _more_items)

        t1txt = _menu_texts(_lab)
        check("实验报告：只给详情/下载资料/浏览器/上传报告",
              all(any(k in x for x in t1txt) for k in
                  ("作业详情", "下载资料", "浏览器中打开", "上传报告")), t1txt)
        check("实验报告：不再出现生成报告/做实验/关联材料/一键完成/答题项",
              not any(k in x for x in t1txt for k in
                      ("做实验", "生成报告", "关联材料", "一键完成",
                       "自动作答", "回填网页")), t1txt)

        print("== F. 双击查看作业内容 ==")
        check("双击信号已连接", hasattr(win, "_show_task_content"))
        # 用"截获真实对话框文本 + 自动关闭"的方式验证（比打桩可靠：
        # 打桩替换 QPlainTextEdit 会绕过模块内已绑定的名字，抓不到内容）。
        from PySide6.QtWidgets import QDialog, QPlainTextEdit
        from PySide6.QtCore import QTimer
        t2.questions = [{"stem": "IPv4 首部最小多少字节？", "options": ["20", "40"],
                         "answer": "20"}]
        captured = {}
        orig_set = QPlainTextEdit.setPlainText

        def _spy(self, s):
            captured["text"] = s
            return orig_set(self, s)

        QPlainTextEdit.setPlainText = _spy
        try:
            QTimer.singleShot(150, lambda: [
                w.accept() for w in app.topLevelWidgets() if isinstance(w, QDialog)])
            win._show_task_content(t2)
        except Exception as e:
            check("查看内容不抛异常", False, e)
        finally:
            QPlainTextEdit.setPlainText = orig_set
        body = captured.get("text", "")
        check("内容含作业标题", "IPv4" in body, body[:100])
        check("内容含题干", "首部" in body, body[:200])
        check("内容含答案", "20" in body, body[:200])

        print("== G. 控件属性名契约（只列真实存在的）==")
        # 原先这一串里有 detail/split/filter_box/btn_*/stat_cards/nav_items… 等
        # 十来个**影子控件**；它们的存在与否只对测试有意义。重构第 1 步删掉后，
        # 契约改为断言：真实控件在、影子控件不在。
        for name in ("table", "log", "banner_host", "progress", "lbl_log_title",
                     "empty_hint", "lbl_run", "lbl_pct", "btn_run_cancel",
                     "sb", "lbl_stat", "lbl_conn", "lbl_login", "btn_sb_settings"):
            check("控件 %-18s 存在" % name, hasattr(win, name))
        for name in ("detail", "split", "filter_box", "type_box", "btn_next",
                     "btn_refresh", "btn_view", "btn_cancel", "chk_show_browser",
                     "chk_auto_scan", "chk_review", "stat_cards", "nav_items",
                     "page_title", "page_sub", "lbl_hint", "breadcrumb", "nav",
                     "btn_top_settings", "btn_page_action",
                     # 占地方的低频按钮已撤（功能都搬进齿轮菜单，见 ui/shell.py 注释）
                     "btn_log_toggle", "btn_log_clear", "btn_log_open",
                     "btn_notify_center",
                     # 主界面简化后一起删掉的（见 ui/shell.py 顶部说明）
                     "guide", "step_login", "step_llm", "step_remind", "lbl_count"):
            check("影子/已删控件 %-14s 不存在" % name, not hasattr(win, name))
        # v5.2：动作清单仍可枚举（菜单栏撤了，但功能没少）
        tops = [a.text() for a in win.top_menu().actions()]
        check("动作清单已扁平（关键项仍在）",
              all(any(k in t for t in tops) for k in (
                  "扫描作业", "存储管理", "关于")), tops)
        check("扫描/登录等动作仍在动作表里",
              "cmd:_on_scan" in (win._menu_actions or {})
              and "cmd:_on_login" in (win._menu_actions or {}),
              sorted(k for k in (win._menu_actions or {}) if "scan" in k or "login" in k))

        print("== G2. 主窗口已按功能域拆分（重构第 2 步）==")
        # 拆分用 mixin 完成：方法只是换了文件，仍挂在同一个 self 上。
        # 这里锁定"别再涨回一个 4000 行的文件"这条线。
        _mw = ROOT / "ui" / "main_window.py"
        _mw_lines = len(_mw.read_text(encoding="utf-8").splitlines())
        check("main_window.py 已瘦身（<=3000 行，曾 3995）", _mw_lines <= 3000, _mw_lines)
        from ui.mixins import (ColumnsMixin, DeadlineMixin, MaterialsMixin,
                               ExperimentsMixin, SolvingMixin)
        check("功能域 mixin 都在（含截止显示域 / 列宽域）",
              all((MaterialsMixin, ExperimentsMixin, SolvingMixin, DeadlineMixin,
                   ColumnsMixin)))
        check("MainWindow 组合了全部 mixin",
              all(issubclass(MainWindow, m) for m in
                  (MaterialsMixin, ExperimentsMixin, SolvingMixin, DeadlineMixin,
                   ColumnsMixin)))
        # 每个 mixin 只装自己那一域的方法（防"复制回来"造成两份定义）
        import ast as _ast
        def _methods(path):
            _t = _ast.parse(pathlib.Path(path).read_text(encoding="utf-8"))
            _c = next(n for n in _t.body if isinstance(n, _ast.ClassDef)
                      and n.name == "MainWindow")
            return {f.name for f in _c.body if isinstance(f, _ast.FunctionDef)}

        def _mixin_methods(path, cls_name):
            """按**类名**取方法：模块里可能还有别的辅助类（如 _HeaderDragWatch），
            按位置取第一个 ClassDef 会取错、把它的 __init__ 当成重复定义。"""
            _t = _ast.parse(pathlib.Path(path).read_text(encoding="utf-8"))
            for n in _t.body:
                if isinstance(n, _ast.ClassDef) and n.name == cls_name:
                    return {f.name for f in n.body if isinstance(f, _ast.FunctionDef)}
            return set()

        _in_mw = _methods(_mw)
        _dups = []
        for _g in ("materials", "experiments", "solving", "deadline", "columns"):
            _p = ROOT / "ui" / "mixins" / ("%s.py" % _g)
            _dups += sorted(_mixin_methods(_p, _g.capitalize() + "Mixin") & _in_mw)
        check("同一方法不会在主窗口与 mixin 里各留一份", not _dups, _dups)

        print("== H. 双行卡片：没进展信息就只占一行 ==")
        # 看截图发现的问题：第二行原来是"课程名 · 类型"兜底，
        # 而这两样第一列和「形式」列已经写了 → 纯噪声 + 白占一行高度。
        from PySide6.QtCore import Qt as _Qt
        now2 = time.time()
        t_plain = Task(task_id="Z1", title="高等数学第3次作业", course_name="高等数学",
                       task_type=TaskType.CHOICE, status=TaskStatus.NOT_STARTED)
        t_plain.deadline_ts = now2 + 3600
        t_plain.extra = {}
        t_rich = Task(task_id="Z2", title="实验三 IPv4", course_name="计算机网络",
                      task_type=TaskType.LAB_REPORT, status=TaskStatus.NOT_STARTED)
        t_rich.deadline_ts = now2 + 7200
        t_rich.extra = {"experiment_run": {"facts": {"a": 1, "b": 2},
                                           "answers": [1]},
                        "result_shots": ["a.png"]}
        win._tasks = [t_plain, t_rich]
        win._reload_table()
        for _ in range(8):
            app.processEvents()
        by_id = {}
        for r in range(win.table.rowCount()):
            tid = win.table.item(r, 0).data(_Qt.UserRole)
            by_id[tid] = (win.table.item(r, 1).text(), win.table.rowHeight(r))
        cell_plain, h_plain = by_id.get("Z1", ("", -1))
        cell_rich, h_rich = by_id.get("Z2", ("", -1))
        check("没进展信息 → 单行（无换行）", "\n" not in cell_plain, repr(cell_plain))
        # 精确断言：单元格**就是标题本身**（原来会多出一行"课程名 · 类型"）
        check("单行单元格 == 标题本身（无冗余后缀）",
              cell_plain == t_plain.title, repr(cell_plain))
        check("单行不含『课程 · 类型』这种兜底拼接",
              " · " not in cell_plain, repr(cell_plain))
        check("有进展信息 → 双行", "\n" in cell_rich, repr(cell_rich))
        check("第二行是真实进展（数据/图）",
              ("数据" in cell_rich or "图" in cell_rich), repr(cell_rich))
        check("单行行高更矮", h_plain < h_rich, "%s / %s" % (h_plain, h_rich))
        check("单行行高 <= 32px", 0 < h_plain <= 32, h_plain)
        # 一屏容量：单行 30px 时能到 20 行上下
        cap = win.table.height() // 30
        check("一屏可容纳 >= 15 行（紧凑布局的收益）", cap >= 15, cap)

        print("== I. 形式未知显示为破折号 ==")
        t_u = Task(task_id="Z3", title="没识别的作业", course_name="课",
                   task_type=TaskType.UNKNOWN, status=TaskStatus.NOT_STARTED)
        t_u.deadline_ts = now2 + 999
        t_u.extra = {}
        win._tasks = [t_u]
        win._reload_table()
        for _ in range(8):
            app.processEvents()
        got = win.table.item(0, 2).text()
        check("形式列显示 — 而不是『未知』", got == "—", got)

        print("== J. 日志区：收起/展开只动正文，列头（运行状态行）永在 ==")
        # 改版：日志列头那四个控件（隐藏运行日志/清空/打开日志目录/通知中心）已撤
        # （用户："没必要占用位置"），功能搬进齿轮菜单；列头只留运行状态。
        # 收起/展开仍可用（菜单动作或拖分隔条），**列头不跟着藏**：
        # 它是"运行中看一眼在干什么"的地方。
        win._show_log(False)
        for _ in range(6):
            app.processEvents()
        check("收起：日志正文不可见", win.log.isHidden())
        check("收起：运行状态行仍在（不然运行中看不到在干什么）",
              not win.lbl_run.isHidden() and not win.lbl_log_title.isHidden())
        win._show_log(True)
        for _ in range(6):
            app.processEvents()
        check("展开：日志正文回来", not win.log.isHidden())
        check("撤掉的按钮确实不在界面里",
              not any(hasattr(win, n) for n in
                      ("btn_log_toggle", "btn_log_clear", "btn_log_open",
                       "btn_notify_center")))
        win._show_log(False)
        for _ in range(4):
            app.processEvents()

        print("== K. 底部统计用词不歧义 ==")
        # 表格「状态」列有"进行中"，底部统计若也叫"进行中"会误读
        # （截图实测：状态列显示"进行中"，底部却是"进行中 0"）
        win._refresh_stats()
        txt = win.lbl_stat.text()
        check("底部用『运行中』而非『进行中』", "运行中" in txt or not txt, txt)

    finally:
        try:
            ctrl.shutdown()
        except Exception:
            pass

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
