# -*- coding: utf-8 -*-
"""主窗口的功能域拆分（重构第 2 步）。

每个模块是一个 mixin，承载一个功能域的方法。`MainWindow` 多继承组合它们，
所以方法之间照旧用 `self` 互相调用，行为与拆分前完全一致。
"""
from ui.mixins.columns import ColumnsMixin
from ui.mixins.deadline import DeadlineMixin
from ui.mixins.experiments import ExperimentsMixin
from ui.mixins.materials import MaterialsMixin
from ui.mixins.progress import ProgressMixin
from ui.mixins.refresh import RefreshMixin
from ui.mixins.report_ops import ReportOpsMixin
from ui.mixins.scopes import ScopesMixin
from ui.mixins.solving import SolvingMixin

__all__ = ["MaterialsMixin", "ExperimentsMixin", "SolvingMixin", "ScopesMixin",
           "DeadlineMixin", "ColumnsMixin", "ProgressMixin", "RefreshMixin",
           "ReportOpsMixin"]
