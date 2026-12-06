# -*- coding: utf-8 -*-
"""GUI 外壳（ui/）：主窗口、设置对话框、托盘、向导、模板/存储对话框与主题样式。

与内核 kernel/ 解耦：ui 只通过 services/registry 与能力交互，不 import 内核实现细节，
保证同一套内核可在任意 GUI 外壳（Qt 桌面/CLI/远程）下复用。

app/gui/* 保留为兼容 shim，转发到 ui.*。
"""