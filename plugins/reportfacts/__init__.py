# -*- coding: utf-8 -*-
"""reportfacts：实验事实提取、答案推导与自动绘图。

- facts.py     从抓包结果提取结构化事实（真实数值，报告与答案共用）
- answers.py   把事实映射成手册 Turn-in 问题的答案
- diagrams.py  生成包结构图/拓扑图/时序图/校验和表（手册"画图"类交付物）
- runner.py    编排：定义 → 采集 → 事实 → 答案 → 出图
"""
