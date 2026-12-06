# -*- coding: utf-8 -*-
"""插件目录 —— 每个功能一个自包含插件包（类似 dsh 的插件）：
内核只提供装载/注册/生命周期，业务能力全部在 plugins/<id>/ 里。

每个插件目录：
- plugin.py        入口：Plugin 子类，声明 manifest + setup/start/shutdown
- service.py 等    该插件的实现模块（按需组织）
- ui/              该插件的 GUI 贡献（对话框/面板），可选
- tests/           该插件的离线测试（归拢到 tests/ 也可）
"""