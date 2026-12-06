# -*- coding: utf-8 -*-
"""backend —— 无 Qt 的后端层（前后端分离后的"后端"）。

前端（ui/）、脚本、测试统一从这里拿能力：

```python
from backend import create_backend

be = create_backend().start()          # 装插件 + 起提醒/监视 worker
api = be.api                           # 唯一入口
api.on_log(lambda msg, level="info", task_id="": print(msg))
api.scan(on_done=lambda ok, res: print(ok, len(res or [])))
be.stop()
```

命令行（完全不需要 Qt）：

```
python -m backend             # 后端自检：装配 + 插件装载 + 健康清单
python -m backend status      # 健康快照（JSON）
python -m backend plugins     # 各插件装载状态
python -m backend tasks       # 本地缓存的任务列表（不联网）
python -m backend scan        # 真实扫描（联网 + 需已配置账号）
```

**这个包绝不 import PySide6**（`tests/test_backend_api.py` 用 import 钩子强制验证）。
"""
from __future__ import annotations

from backend.api import HomeworkAPI
from backend.app import Backend, create_backend
from backend.events import BackendEvents

__all__ = ["Backend", "create_backend", "HomeworkAPI", "BackendEvents"]
