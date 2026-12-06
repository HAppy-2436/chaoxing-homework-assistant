# -*- coding: utf-8 -*-
"""服务器实验模板库（兼容层）——已迁移到实验定义体系。

历史：本模块原来把"协议层抓包分析"这**一个**实验的 tcpdump 脚本
硬编码成 `PROTO_LAYER_SCRIPT`，并用泛词正则（抓包/数据包/ethernet）
匹配——结果是手册里 7 个实验**全部命中同一个**，第二次课以后完全不适用。

现在：
- 实验定义在 `experiments/builtin/*.yaml`（7 个）+ `experiments/custom/*.yaml`；
- 匹配走 `plugins.experiment.catalog`（strong/weak/exclude 分级，取最高分）；
- 本模块只保留**旧调用点的兼容接口**，行为等价或更准确。

对外契约（保持）：
- `match_experiment(text) -> (name, script) | None`
- `experiment_names() -> list[str]`
- `EXPERIMENTS`（列表视图）
- `PROTO_LAYER_SCRIPT`（协议层实验的服务器脚本，迁移为从 YAML 取）
"""
from __future__ import annotations

from plugins.experiment.catalog import catalog
from plugins.experiment.spec import ExperimentSpec

__all__ = [
    "match_experiment", "experiment_names", "EXPERIMENTS", "PROTO_LAYER_SCRIPT",
    "server_script_for", "all_specs", "experiment_by_id", "spec_summary",
    "match_task_experiment", "SERVER_CAPABLE",
]

# 哪些实验有"服务器上跑"的实现（environment=server/both，或定义了 command 阶段）
SERVER_CAPABLE = ("protocol_layer",)


def all_specs() -> list:
    """全部实验定义（按 order 排序）。"""
    return catalog.all()


def experiment_by_id(eid: str):
    return catalog.get(eid)


def spec_summary() -> list:
    """给 UI 的实验清单。"""
    return catalog.summary()


def _server_script(spec: ExperimentSpec) -> str:
    """取某实验的服务器脚本：优先 collect 里带 script/command 的阶段。"""
    if spec is None:
        return ""
    for st in spec.collect:
        if st.script:
            return st.script
        if st.command:
            return st.command
    return ""


def server_script_for(eid: str) -> str:
    return _server_script(catalog.get(eid))


def match_experiment(text: str):
    """按文本匹配实验 → (name, server_script) 或 None。

    兼容旧签名。语义（保持与旧实现一致，供 run_lab_on_server 使用）：
    - 只要文本里有"要做协议层/抓包类服务器实验"的意图，就返回带 tcpdump 脚本的
      协议层实验——旧实现在这一点上是**宽松**的（泛词也命中），
      因为它的用途是"猜任务是否需要跑服务器实验"，猜错只是多跑一次服务器命令；
    - 普通作业（如"高等数学第3次作业"）不命中。

    注意：新代码请用 `catalog.match()` 做**精确**匹配（分级打分 + 阈值），
    它才能把手册 7 个实验正确区分开。本函数是给旧调用点的兼容壳。
    """
    t = text or ""
    if not t.strip():
        return None

    # 1) 精确匹配：命中某个实验且该实验有服务器脚本 → 直接用
    spec, _score, _why = catalog.match(t)
    if spec is not None:
        script = _server_script(spec)
        if script:
            return spec.name, script

    # 2) 宽松回退：文本里出现"抓包/协议层/wireshark/数据包/tcpdump"等词，
    #    且没有明确指向"只在本机做"的其他实验（如 ARP/UDP/TCP 专项分析）
    #    → 视为协议层服务器实验（与旧行为一致）。
    strong_others = ("arp", "udp", "tcp", "socket", "以太网帧", "路由", "traceroute")
    low = t.lower()
    has_generic = any(k in low for k in
                      ("抓包", "wireshark", "tshark", "tcpdump", "数据包",
                       "packet", "protocol layer", "协议层", "协议分层"))
    if has_generic and not any(k in low for k in strong_others):
        script = server_script_for("protocol_layer")
        if script:
            spec0 = catalog.get("protocol_layer")
            return (spec0.name if spec0 else "协议层抓包分析"), script
    return None


def match_task_experiment(task, min_score: int = 0):
    """按任务对象匹配 → (spec, score, reason)。新代码用这个。"""
    return catalog.match_task(task, min_score=min_score)


def experiment_names() -> list:
    """全部实验显示名（兼容旧签名）。"""
    return catalog.names()


# ---------------------------------------------------------------------------
# 兼容视图：旧代码/测试引用的 EXPERIMENTS 与 PROTO_LAYER_SCRIPT
# ---------------------------------------------------------------------------
def _compat_experiments() -> list:
    """把新定义投影成旧结构 [{key,name,match,script}]。

    保留它是因为 tests/test_lab_experiments.py 等会检查实验清单；
    内容现在来自 YAML，不再是硬编码单元素。
    """
    out = []
    for s in all_specs():
        script = _server_script(s)
        if not script:
            continue
        out.append({
            "key": s.id,
            "name": s.name,
            "match": list(s.match.strong) + list(s.match.weak),
            "script": script,
        })
    return out


class _ExperimentsView(list):
    """懒加载的兼容列表：首次访问时才扫描磁盘（避免 import 期做 IO）。"""

    def __init__(self):
        super().__init__()
        self._filled = False

    def _fill(self):
        if not self._filled:
            super().clear()
            super().extend(_compat_experiments())
            self._filled = True

    def __iter__(self):
        self._fill()
        return super().__iter__()

    def __len__(self):
        self._fill()
        return super().__len__()

    def __getitem__(self, i):
        self._fill()
        return super().__getitem__(i)

    def __bool__(self):
        self._fill()
        return super().__bool__()


EXPERIMENTS = _ExperimentsView()


class _LazyScript:
    """懒加载的脚本访问器：首次使用时才去 YAML 取（避免 import 期做磁盘 IO）。

    支持 `str(PROTO_LAYER_SCRIPT)`、`PROTO_LAYER_SCRIPT in text`、
    `if PROTO_LAYER_SCRIPT:` 等旧用法。
    """

    __slots__ = ("_eid", "_val")

    def __init__(self, eid: str = "protocol_layer"):
        self._eid = eid
        self._val = None

    @property
    def value(self) -> str:
        if self._val is None:
            self._val = server_script_for(self._eid)
        return self._val

    # ---- 常用字符串协议 ----
    def __str__(self):
        return self.value

    def __repr__(self):
        return repr(self.value)

    def __bool__(self):
        return bool(self.value)

    def __len__(self):
        return len(self.value)

    def __contains__(self, x):
        return x in self.value

    def __eq__(self, other):
        return self.value == other

    def __hash__(self):
        return hash(self.value)

    def __iter__(self):
        return iter(self.value)

    def __getattr__(self, name):
        # strip / splitlines / split / startswith … 一律转发给真正的字符串
        return getattr(self.value, name)


PROTO_LAYER_SCRIPT = _LazyScript("protocol_layer")
