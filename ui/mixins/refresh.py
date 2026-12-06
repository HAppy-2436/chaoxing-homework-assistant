# -*- coding: utf-8 -*-
"""后端整表推送（周期自动刷新）→ 刷新作业列表 / 提示新作业。

## 为什么单独拆一个功能域

真实缺陷（2026-10-20 用户反馈）：

> "这个项目从来都不自己刷新作业列表吗？老师新布置了作业这里面都没有，
>  还得手动 F5。"

后台 status_watch 每 `full_scan_minutes`（默认 120 分钟）确实在做全量扫描，
新作业也早已写进控制器和数据库（实测 19.5 小时前就入库了），但**整表刷新只有
"手动扫描完成 → `tasks_ready`"这一条链路**，自动刷新没有接收方——界面于是
永远停在旧列表，只能等用户按 F5。

`backend` 侧新增了整表推送（`TOPIC_TASKS`，source="auto_scan"），本 mixin 负责
GUI 端接住它：

1. `_set_tasks()` 用后端权威任务对象重建表格（新增作业因此真的出现）；
2. 新作业走通知中心/未读角标 + 非模态横幅点名（不弹模态框、不抢选中）；
3. 系统通知默认由提醒服务（reminder）发，本模块只在它被关掉时兜底，
   避免同一事件弹两次；
4. 后端推来空表（平台上任务都没了）时同步清空，防止控制器/界面分叉。

方法只是换了文件，仍挂在同一个 `self`（MainWindow）上。
"""


class RefreshMixin:
    """周期自动刷新推送 → 作业列表刷新 + 新作业提示。"""

    def _on_tasks_pushed(self, tasks: list, new_tasks: list | None = None,
                         source: str = "manual"):
        """后端整表推送（周期自动刷新）→ 更新列表，并**把新作业说出来**。

        真实事故（2026-10-20）：老师新布置的作业，周期自动刷新在后台每 2 小时
        都扫到了（日志里 11:00 / 15:00 的"状态自动更新"就是自动扫描完成的证据），
        但界面从不更新——只有用户自己按 F5 才出现。根因：自动刷新没有 on_done
        接收方，整表刷新只挂在手动扫描的 `tasks_ready` 上。这里接上推送：刷新
        表格 + 通知中心记录 + 横幅（不抢选中、不打断正在做的事）。
        """
        if str(source) != "auto_scan":
            return   # 手动扫描走 _scan_done → tasks_ready，别刷两遍
        tasks = list(tasks or [])
        if not tasks:
            # 后端推来"空表"= 平台上一条任务都没有了（自动扫描的异常空结果在
            # 控制器侧已按失败处理、不会推空）→ 界面必须跟着清空，否则控制器/界面
            # 分叉，后续操作会报"任务不存在"。
            if getattr(self, "_tasks", None):
                self._set_tasks([])
                self._append_log("自动刷新：平台上已没有作业，列表已清空")
            return
        self._set_tasks(tasks)
        new_tasks = list(new_tasks or [])
        if not new_tasks:
            return
        names = "、".join("《%s》" % (str(getattr(t, "title", "") or "")[:20])
                          for t in new_tasks[:3])
        more = ("等 %d 个" % len(new_tasks)) if len(new_tasks) > 3 else ""
        msg = "新增 %d 个作业：%s%s" % (len(new_tasks), names, more)
        # 系统通知默认由提醒服务（reminder）在扫描时给每个新任务发；只有它被关掉
        # 时才由这里补一条，避免同一事件弹两次。通知中心/未读角标始终记录。
        rem_toast = False
        try:
            v = self.api.get_setting("reminder", "notify_new_tasks", default=None)
            rem_toast = bool(v)
        except Exception:
            rem_toast = False
        self._notify("发现新作业", msg, toast=not rem_toast)
        first = str(getattr(new_tasks[0], "task_id", "") or "")
        try:
            self.show_banner("自动刷新 · " + msg, level="info",
                             action_label="定位第一个" if first else "",
                             action_cb=(lambda: self._goto_task(first)) if first else None,
                             autohide_ms=15000, key="auto_scan")
        except Exception:
            pass
