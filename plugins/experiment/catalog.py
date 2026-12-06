# -*- coding: utf-8 -*-
"""实验目录（Catalog）：发现、缓存、按任务匹配最佳实验。

为什么要单独一层：
- 旧实现 `match_experiment()` 只返回"第一个正则命中"，手册 7 个实验
  因泛词全部命中同一个；这里对所有实验打分并取**最高分**，
  且同分时按 order 稳定排序（可预期）。
- 实验定义是磁盘数据，需要缓存 + 显式刷新（用户加了 YAML 后能立即生效）。
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from kernel.paths import BASE_DIR
from plugins.experiment.spec import (
    ExperimentSpec, SpecError, load_spec_file, load_specs, match_score,
)

__all__ = ["catalog", "Catalog", "experiment_dirs"]

EXPERIMENTS_DIR = BASE_DIR / "experiments"
BUILTIN_DIR = EXPERIMENTS_DIR / "builtin"
CUSTOM_DIR = EXPERIMENTS_DIR / "custom"


def experiment_dirs() -> list:
    """实验定义目录（先内置、后用户自定义——同名时内置先占）。"""
    return [BUILTIN_DIR, CUSTOM_DIR]


class Catalog:
    """实验定义目录（线程安全，带缓存）。"""

    def __init__(self, dirs: list | None = None):
        self._dirs = list(dirs) if dirs else experiment_dirs()
        self._lock = threading.RLock()
        self._specs: list[ExperimentSpec] = []
        self._problems: list[str] = []
        self._loaded = False

    # ---------- 加载 ----------
    def reload(self) -> list:
        """重新扫描磁盘（用户新增/修改 YAML 后调用）。

        同时做一次"期望数量"校验：内置目录里每个 .yaml 都应加载成功，
        少一个就说明有定义写坏了——记进 problems，避免静默丢实验
        （实测踩过：一个 YAML 少了换行，ethernet 实验直接从列表里消失）。
        """
        specs, problems = load_specs(self._dirs)
        try:
            expected = 0
            for d in self._dirs:
                p = Path(d)
                if p.is_dir():
                    expected += len(list(p.glob("*.yaml"))) + len(list(p.glob("*.yml")))
            if expected and len(specs) < expected:
                problems.append(
                    "实验定义加载不全：目录里有 %d 个 YAML，只成功加载 %d 个"
                    "（上面若有解析错误，就是原因）" % (expected, len(specs)))
        except Exception:
            pass
        with self._lock:
            self._specs = specs
            self._problems = problems
            self._loaded = True
        return specs

    def _ensure(self):
        if not self._loaded:
            self.reload()

    # ---------- 查询 ----------
    def all(self) -> list:
        self._ensure()
        with self._lock:
            return list(self._specs)

    def problems(self) -> list:
        """加载时发现的问题（坏文件如实报告，不静默丢弃）。"""
        self._ensure()
        with self._lock:
            return list(self._problems)

    def get(self, eid: str):
        self._ensure()
        with self._lock:
            for s in self._specs:
                if s.id == str(eid):
                    return s
        return None

    def names(self) -> list:
        return [s.name for s in self.all()]

    def by_course(self, course: str) -> list:
        """按课程过滤（course 为空视为通配）。"""
        c = str(course or "").strip()
        out = []
        for s in self.all():
            if not c or not s.course or (s.course in c) or (c in s.course):
                out.append(s)
        return out

    # ---------- 匹配 ----------
    def match(self, text: str, min_score: int = 0) -> tuple:
        """返回 (spec, score, reason)；没有合适的返回 (None, -1, 原因)。

        取**最高分**；同分按 order/id 稳定（先出现的优先）。
        `min_score` 用于要求"足够确定"——低于阈值视为**不确定**，
        由调用方决定是问用户还是用默认值（避免泛词标题被随便指派一个实验）。
        """
        best, best_score, best_reason = None, -1, "无匹配"
        for s in self.all():
            score, reason = match_score(s, text)
            if score > best_score:
                best, best_score, best_reason = s, score, reason
        if best is None or best_score < 0:
            return None, -1, best_reason
        if min_score and best_score < min_score:
            return None, best_score, "分数 %d 低于阈值 %d（%s）" % (
                best_score, min_score, best_reason)
        return best, best_score, best_reason

    def rank(self, text: str, limit: int = 5) -> list:
        """按分数排序的候选列表 → [(spec, score, reason)]（给"让用户挑"用）。"""
        out = []
        for s in self.all():
            score, reason = match_score(s, text)
            if score >= 0:
                out.append((s, score, reason))
        out.sort(key=lambda x: (-x[1], x[0].order, x[0].id))
        return out[:limit]

    def match_task(self, task, min_score: int = 0) -> tuple:
        """按任务匹配（标题 + 课程 + 材料片段）。

        **排除词只看标题/课程/要求，不看材料正文**：老师材料常把整学期的实验目录
        都列上（如 Lab1 指导书里写着"Lab2 PintOS环境搭建"），拿材料去判排除词会把
        正确的实验自己否决掉——实测踩过，Lab1 因此掉到 -1、系统匹配到了 TCP 实验。
        """
        title = str(getattr(task, "title", "") or "")
        course = str(getattr(task, "course_name", "") or "")
        extra = getattr(task, "extra", None) or {}
        mats = str(extra.get("materials") or "")[:4000]
        req = str(extra.get("requirement") or "")
        text = "\n".join(x for x in (title, course, req, mats) if x)
        head = "\n".join(x for x in (title, course, req) if x)
        best, best_score, best_reason = None, -1, "无匹配"
        for s in self.all():
            score, reason = match_score(s, text, exclude_text=head)
            if score > best_score:
                best, best_score, best_reason = s, score, reason
        if best is None or best_score < 0:
            return None, -1, best_reason
        if min_score and best_score < min_score:
            return None, best_score, "分数 %d 低于阈值 %d（%s）" % (
                min_score, best_score, best_reason)
        return best, best_score, best_reason

    def summary(self) -> list:
        """给 UI 用的清单。"""
        return [s.to_dict() for s in self.all()]


# 进程内默认目录（插件与 controller 共用）
catalog = Catalog()
