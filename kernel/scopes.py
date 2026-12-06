# -*- coding: utf-8 -*-
"""设置作用域：全局 → 课程 → 单任务 三级覆盖。

## 为什么需要它

设置原先散在 config.yaml（全局）、task.extra（单任务）和若干库里，
"这个设置作用在多大范围"只能靠用户记。更糟的是**入口与作用域不匹配**：
右键某条作业的「步骤配置」看起来是改这一条，实际落的是全局 config
——用户以为改了这条，其实改了所有作业。

本模块把作用范围变成**设置项自己的属性**（`SettingSpec.scopes`），并提供
唯一的解析入口 `ScopeService.effective()`：

    task.extra["overrides"]  >  课程层(kv)  >  config.yaml  >  spec.default

逐键合并（不做整段替换），每次解析都带**来源**，界面据此显示
「跟随全局」/「课程：计算机网络」/「本作业」。

## 不变量

- **没登记的设置项不可写课程/任务层**（`set_*_value` 返回失败）。
  账号密码、API key、浏览器开关这类凭据与身份保持全局唯一——按课覆盖
  凭据会让排查问题变成灾难；
- **db 缺失时课程层降级为空**，解析仍然正确（单测/独立进程常见）；
- 课程键用平台 `course_id`（真机已确认唯一：6 门课 6 个 id）。

## 存储

- 课程层：`kv` 表，key = `scope:course:<course_id>`，值是**只含被覆盖过的键**
  的稀疏嵌套 dict，如 `{"humanize": {"target_accuracy": 1.0}}`；
- 任务层：`task.extra["overrides"]`，结构相同（旧 extra 键原样保留）。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, NamedTuple, Optional

SCOPE_GLOBAL = "global"
SCOPE_COURSE = "course"
SCOPE_TASK = "task"

_SCOPE_LABEL = {SCOPE_GLOBAL: "全局", SCOPE_COURSE: "课程", SCOPE_TASK: "本作业"}


class _Missing:
    """区分"键不存在"与"键存在但值是 None"。"""


_MISS = _Missing()


# ---------------------------------------------------------------- 工具


def norm_key(key) -> tuple:
    """把 ("humanize","target_accuracy") 或 "humanize.target_accuracy" 归一成元组。"""
    if isinstance(key, str):
        return tuple(x for x in key.split(".") if x)
    if isinstance(key, (list, tuple)):
        return tuple(str(x) for x in key if str(x))
    return (str(key),)


def dotted(key) -> str:
    return ".".join(norm_key(key))


def dget(d: dict, key) -> Any:
    """逐级取值；任一级缺失返回 `_MISS`（不是 None）。"""
    node = d
    for k in norm_key(key):
        if not isinstance(node, dict) or k not in node:
            return _MISS
        node = node[k]
    return node


def dset(d: dict, key, value) -> dict:
    """逐级写入（就地修改并返回 d）。"""
    keys = norm_key(key)
    node = d
    for k in keys[:-1]:
        nxt = node.get(k)
        if not isinstance(nxt, dict):
            nxt = {}
            node[k] = nxt
        node = nxt
    node[keys[-1]] = value
    return d


def ddel(d: dict, key) -> bool:
    """逐级删除；顺手清掉删空的父级，不留 `{"humanize": {}}` 这种残壳。"""
    keys = norm_key(key)
    chain = []
    node = d
    for k in keys[:-1]:
        if not isinstance(node, dict) or k not in node:
            return False
        chain.append((node, k))
        node = node[k]
    if not isinstance(node, dict) or keys[-1] not in node:
        return False
    del node[keys[-1]]
    for parent, k in reversed(chain):
        if isinstance(parent.get(k), dict) and not parent[k]:
            del parent[k]
    return True


def flatten(d: dict, prefix: tuple = ()) -> dict:
    """嵌套 dict → {点分键: 值}（界面列表用）。"""
    out: dict = {}
    for k, v in (d or {}).items():
        if isinstance(v, dict):
            out.update(flatten(v, prefix + (str(k),)))
        else:
            out[".".join(prefix + (str(k),))] = v
    return out


def unflatten(items: dict) -> dict:
    """{点分键: 值} → 嵌套 dict。"""
    out: dict = {}
    for k, v in (items or {}).items():
        dset(out, k, v)
    return out


def deep_merge(dst: dict, src: dict) -> dict:
    """把 src 深度并入 dst（就地修改并返回 dst）；同键 src 胜。"""
    for k, v in (src or {}).items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            deep_merge(dst[k], v)
        else:
            dst[k] = v
    return dst


def _norm_name(s: str) -> str:
    """课程名归一化：去空白/括号内容、小写（与 profile 同口径）。"""
    import re
    s = re.sub(r"[\s\u3000]+", "", str(s or ""))
    s = re.sub(r"[（(][^）)]*[）)]", "", s)
    return s.lower()


# ---------------------------------------------------------------- schema


@dataclass(frozen=True)
class SettingSpec:
    """一个设置项的声明：键、类型、默认值、**允许覆盖到哪一级**。

    这是本设计的核心——作用范围不再是用户的记忆负担，而是设置项的属性。
    插件在 manifest 里声明 `scope_specs = (SettingSpec(...),)` 即可参与，
    界面按 `scopes` 自动决定给不给课程级/任务级入口。
    """

    key: tuple
    kind: type = str
    default: Any = None
    scopes: tuple = (SCOPE_GLOBAL, SCOPE_COURSE, SCOPE_TASK)
    label: str = ""
    group: str = ""
    secret: bool = False
    hint: str = ""

    def __post_init__(self):
        object.__setattr__(self, "key", norm_key(self.key))
        sc = tuple(self.scopes) or (SCOPE_GLOBAL,)
        # 允许到某一级 = 允许到它上面的每一级（课程覆盖必须先能继承全局）
        ordered = [s for s in (SCOPE_GLOBAL, SCOPE_COURSE, SCOPE_TASK) if s in sc]
        object.__setattr__(self, "scopes", tuple(ordered))

    @property
    def dotted(self) -> str:
        return ".".join(self.key)

    def allows(self, scope: str) -> bool:
        return scope in self.scopes

    def display(self) -> str:
        return self.label or self.dotted


def coerce(spec: SettingSpec, value: Any) -> Any:
    """按声明类型转换；转换不了抛 ValueError（调用方转成"保存失败"提示）。"""
    if value is None:
        return None
    k = spec.kind
    try:
        if k is bool:
            if isinstance(value, str):
                return value.strip().lower() in ("1", "true", "yes", "on", "是", "开")
            return bool(value)
        if k is int:
            return int(float(value)) if isinstance(value, str) else int(value)
        if k is float:
            return float(value)
        if k is str:
            return str(value)
        if k is list:
            if isinstance(value, str):
                return [x.strip() for x in value.replace("，", ",").split(",") if x.strip()]
            if isinstance(value, (list, tuple)):
                return list(value)
            raise ValueError("应为列表")
        if k is dict:
            if isinstance(value, dict):
                return dict(value)
            if isinstance(value, str):
                return json.loads(value)
            raise ValueError("应为对象")
    except ValueError:
        raise
    except Exception as e:
        raise ValueError("值类型不对（%s: %s）" % (k.__name__, str(e)[:60]))
    return value


# 内置设置项：把 config.yaml 里**允许按课/按作业覆盖**的键登记出来。
# 没登记的键（account.*、browser.*、llm.api_key…）= 只能全局，写作用域会被拒。
BUILTIN_SPECS: tuple = (
    # —— 作答策略 ——
    SettingSpec(("humanize", "target_accuracy"), float, 1.0,
                label="整卷目标正确率", group="作答策略",
                hint="1.0=全对（默认，绝不动答案）；0.85=约 15% 的题被故意答错"),
    SettingSpec(("humanize", "fill_allow_omit"), bool, True,
                label="填空不确定时留空", group="作答策略"),
    SettingSpec(("humanize", "unsure_threshold"), float, 0.4,
                label="「不确定」的置信度阈值", group="作答策略"),
    SettingSpec(("solver", "skip_on_uncertain"), bool, True,
                label="跳过不确定的题", group="作答策略"),
    SettingSpec(("solver", "recheck"), bool, True,
                label="对可疑答案追加复答校验", group="作答策略"),
    SettingSpec(("solver", "review_before_submit"), bool, True,
                label="提交前弹出答案审查", group="作答策略"),
    SettingSpec(("solver", "retry_unanswered"), bool, True,
                label="未答题二轮补答", group="作答策略"),
    SettingSpec(("solver", "auto_submit"), bool, False,
                label="作答后自动提交", group="作答策略"),
    SettingSpec(("solver", "min_confidence"), float, 0.35,
                label="最低置信度阈值", group="作答策略"),

    # —— 大模型 —（api_key 刻意不登记：凭据只能全局）——
    SettingSpec(("llm", "model"), str, "", label="模型", group="大模型"),
    SettingSpec(("llm", "temperature"), float, 0.7, label="温度", group="大模型"),
    SettingSpec(("llm", "prompt_style"), str, "student",
                label="作答口吻", group="大模型"),

    # —— 提醒 ——
    SettingSpec(("reminder", "notify_hours"), list, [],
                label="临期提醒节点（小时）", group="提醒",
                hint="留空=沿用全局规则；填了则这门课/这次作业按这些节点提醒"),

    # —— 报告与模板 ——
    SettingSpec(("lab_report", "template"), str, "",
                label="报告模板（文件名/路径）", group="报告与模板",
                hint="显式指定后不再走模糊匹配"),
    SettingSpec(("materials", "course_files"), list, [],
                label="课程材料（这门课每次作业都带）", group="报告与模板"),

    # —— 实验环境 —（密码/私钥标 secret：允许按课存，但绝不进日志与导出）——
    SettingSpec(("ssh", "host"), str, "", label="服务器主机", group="实验环境"),
    SettingSpec(("ssh", "port"), int, 22, label="端口", group="实验环境"),
    SettingSpec(("ssh", "user"), str, "", label="用户名", group="实验环境"),
    SettingSpec(("ssh", "password"), str, "", label="密码", group="实验环境", secret=True),
    SettingSpec(("ssh", "key_filename"), str, "", label="私钥文件", group="实验环境",
                secret=True),
    SettingSpec(("ssh", "lab_command"), str, "", label="实验命令", group="实验环境"),
)


# ---------------------------------------------------------------- 存储


class ScopeStore:
    """作用域覆盖的持久化。

    - 课程层：宿主 `kv` 表（值已是 JSON），key = `scope:course:<course_id>`；
    - 任务层：`task.extra["overrides"]`（本类只提供纯函数式读写，落盘由调用方走
      `Database.upsert_task(..., only=("extra",))`）。
    """

    PREFIX = "scope:course:"

    def __init__(self, db=None):
        self.db = db

    # ---- 课程层 ----
    @property
    def available(self) -> bool:
        return self.db is not None and hasattr(self.db, "kv_get")

    def course_key(self, course_id) -> str:
        return "%s%s" % (self.PREFIX, str(course_id or ""))

    def course_overrides(self, course_id) -> dict:
        if not self.available or not course_id:
            return {}
        try:
            v = self.db.kv_get(self.course_key(course_id), default={})
        except Exception:
            return {}
        return dict(v) if isinstance(v, dict) else {}

    def save_course_overrides(self, course_id, data: dict) -> bool:
        if not self.available or not course_id:
            return False
        try:
            self.db.kv_set(self.course_key(course_id), dict(data or {}))
            return True
        except Exception:
            return False

    def course_ids(self) -> list:
        """有覆盖的课程 id（诊断/列表用）。"""
        if not self.available:
            return []
        try:
            rows = self.db.conn.execute(
                "SELECT key FROM kv WHERE key LIKE ?", (self.PREFIX + "%",)).fetchall()
        except Exception:
            return []
        return sorted(str(r[0])[len(self.PREFIX):] for r in rows)

    # ---- 任务层 ----
    @staticmethod
    def task_overrides(task) -> dict:
        extra = getattr(task, "extra", None) or {}
        ov = extra.get("overrides") if isinstance(extra, dict) else None
        return dict(ov) if isinstance(ov, dict) else {}

    @staticmethod
    def task_extra(task) -> dict:
        extra = getattr(task, "extra", None)
        return dict(extra) if isinstance(extra, dict) else {}


# ---------------------------------------------------------------- 解析


class Resolved(NamedTuple):
    """一次解析的结果：值 + 它是从哪一级来的。"""

    key: tuple
    value: Any
    scope: str          # task / course / global / default
    source: str         # 人读来源文字（界面直接显示）

    @property
    def overridden(self) -> bool:
        """是否被课程/任务层覆盖（= 不是继承来的）。"""
        return self.scope in (SCOPE_TASK, SCOPE_COURSE)


class ScopeService:
    """作用域解析与读写。宿主装一个（服务名 `scopes`），全局共用。"""

    def __init__(self, cfg, db=None, specs=None, extra_specs=None):
        self.cfg = cfg
        self.store = ScopeStore(db)
        self._specs: dict[str, SettingSpec] = {}
        for s in (BUILTIN_SPECS if specs is None else specs):
            self.register(s)
        for s in (extra_specs or ()):
            self.register(s)

    # ---------- schema ----------
    def register(self, spec: SettingSpec) -> SettingSpec:
        """登记/覆盖一个设置项声明（同名后者胜，便于插件扩展内置项）。"""
        if not isinstance(spec, SettingSpec):
            raise TypeError("register 需要 SettingSpec，收到 %r" % (type(spec),))
        self._specs[spec.dotted] = spec
        return spec

    def specs(self) -> list:
        return [self._specs[k] for k in sorted(self._specs)]

    def spec(self, key) -> Optional[SettingSpec]:
        return self._specs.get(dotted(key))

    def groups(self) -> list:
        """按 group 分组（设置页/课程设置页渲染用）。"""
        out: dict = {}
        for s in self.specs():
            out.setdefault(s.group or "其它", []).append(s)
        return [{"group": g, "specs": out[g]} for g in out]

    def is_secret(self, key) -> bool:
        s = self.spec(key)
        return bool(s and s.secret)

    def can_override(self, key, scope: str) -> bool:
        s = self.spec(key)
        return bool(s and s.allows(scope))

    # ---------- 解析 ----------
    def _course_of(self, task=None, course_id=None, course_name="") -> tuple:
        """定出课程身份：显式 course_id > task.course_id > 按课程名反查。"""
        cid = str(course_id or "")
        cname = str(course_name or "")
        if not cid and task is not None:
            cid = str(getattr(task, "course_id", "") or "")
            if not cid:
                extra = getattr(task, "extra", None) or {}
                if isinstance(extra, dict):
                    cid = str(extra.get("course_id") or "")
            cname = cname or str(getattr(task, "course_name", "") or "")
        if not cid and cname:
            cid = self.find_course_id(cname)
        if cid and not cname:
            cname = self.course_name(cid)
        return cid, cname

    def effective(self, key, task=None, course_id=None,
                  course_name="") -> Resolved:
        """解析生效值：任务覆盖 > 课程覆盖 > 全局配置 > 内置默认。"""
        k = norm_key(key)
        # ① 任务层
        if task is not None:
            v = dget(self.store.task_overrides(task), k)
            if v is not _MISS:
                return Resolved(k, v, SCOPE_TASK, "本作业")
        # ② 课程层
        cid, cname = self._course_of(task, course_id, course_name)
        if cid:
            v = dget(self.store.course_overrides(cid), k)
            if v is not _MISS:
                return Resolved(k, v, SCOPE_COURSE, "课程：%s" % (cname or cid))
        # ③ 全局配置
        try:
            v = self.cfg.get(*k, default=_MISS)
        except Exception:
            v = _MISS
        if v is not _MISS:
            return Resolved(k, v, SCOPE_GLOBAL, "全局配置")
        # ④ 内置默认
        spec = self.spec(k)
        if spec is not None:
            return Resolved(k, spec.default, "default", "内置默认")
        return Resolved(k, None, "default", "未定义")

    def value(self, key, task=None, default=None, **kw) -> Any:
        r = self.effective(key, task=task, **kw)
        return default if r.value is None else r.value

    def source_text(self, key, task=None, **kw) -> str:
        return self.effective(key, task=task, **kw).source

    def effective_all(self, task=None, course_id=None) -> dict:
        """所有**已登记**设置项的生效值（界面/诊断用）。"""
        return {s.dotted: self.effective(s.key, task=task, course_id=course_id)
                for s in self.specs()}

    # ---------- 写 课程层 ----------
    def _guard(self, key, scope: str, value):
        """校验：必须已登记、允许该作用域、值类型可转换。→ (ok, coerced_or_msg)"""
        spec = self.spec(key)
        if spec is None:
            return False, "该设置不支持按「%s」覆盖（未登记为可覆盖项）" % _SCOPE_LABEL.get(
                scope, scope)
        if not spec.allows(scope):
            return False, "该设置只能全局配置（涉及账号/凭据，不允许按%s覆盖）" % _SCOPE_LABEL.get(
                scope, scope)
        try:
            return True, coerce(spec, value)
        except ValueError as e:
            return False, "「%s」的值无法保存：%s" % (spec.display(), e)

    def set_course_value(self, course_id, key, value) -> tuple:
        """写课程层一个键（value=None 等价于清除）。→ (ok, msg)"""
        if not course_id:
            return False, "缺少课程标识"
        if value is None:
            return self.clear_course_value(course_id, key)
        ok, payload = self._guard(key, SCOPE_COURSE, value)
        if not ok:
            return False, payload
        data = self.store.course_overrides(course_id)
        dset(data, key, payload)
        if not self.store.save_course_overrides(course_id, data):
            return False, "保存失败（存储不可用）"
        return True, "已保存到课程：%s" % (self.course_name(course_id) or course_id)

    def clear_course_value(self, course_id, key) -> tuple:
        """课程层恢复继承全局。"""
        if not course_id:
            return False, "缺少课程标识"
        data = self.store.course_overrides(course_id)
        if not ddel(data, key):
            return True, "该课程本来就没覆盖这一项"
        self.store.save_course_overrides(course_id, data)
        return True, "已恢复继承全局"

    def course_overrides(self, course_id) -> dict:
        return self.store.course_overrides(course_id)

    def clear_course(self, course_id) -> bool:
        return self.store.save_course_overrides(course_id, {})

    # ---------- 写 任务层 ----------
    def set_task_value(self, task, key, value) -> tuple:
        """写任务层一个键（就地改 `task.extra["overrides"]`）。

        **不落盘**——落盘由调用方走既有路径（`api.set_task_extra`），
        这样"改内存 + 持久化失败提示"和项目里其它 task.extra 写入保持一致。
        """
        if task is None:
            return False, "没有选中作业"
        if value is None:
            return self.clear_task_value(task, key)
        ok, payload = self._guard(key, SCOPE_TASK, value)
        if not ok:
            return False, payload
        extra = self.store.task_extra(task)
        ov = dict(extra.get("overrides") or {})
        dset(ov, key, payload)
        extra["overrides"] = ov
        task.extra = extra
        return True, "已保存到本作业"

    def clear_task_value(self, task, key) -> tuple:
        if task is None:
            return False, "没有选中作业"
        extra = self.store.task_extra(task)
        ov = dict(extra.get("overrides") or {})
        if not ddel(ov, key):
            return True, "本作业本来就没覆盖这一项"
        if ov:
            extra["overrides"] = ov
        else:
            extra.pop("overrides", None)
        task.extra = extra
        return True, "已恢复继承"

    def task_overrides(self, task) -> dict:
        return self.store.task_overrides(task)

    def overrides_for(self, task=None, sections=None) -> dict:
        """课程层 + 任务层**已被覆盖的键**合并成 `{section: {key: value}}`（任务胜）。

        给消费端用：答案引擎/提醒/SSH 拿到它就能在"照常跑"的前提下临时套用生效值，
        不必把每一个键都改写成 resolve 调用。
        """
        out: dict = {}
        cid, _ = self._course_of(task)
        if cid:
            deep_merge(out, self.store.course_overrides(cid))
        if task is not None:
            deep_merge(out, self.store.task_overrides(task))
        if sections:
            out = {k: v for k, v in out.items() if k in sections}
        return out

    def clear_task(self, task) -> bool:
        if task is None:
            return False
        extra = self.store.task_extra(task)
        extra.pop("overrides", None)
        task.extra = extra
        return True

    # ---------- 课程清单 ----------
    def course_list(self) -> list:
        """课程清单：DB courses 表 ∪ 已有覆盖的课程。→ [{course_id,name,...}]"""
        out: dict = {}
        db = self.store.db
        if db is not None and hasattr(db, "list_courses"):
            try:
                for row in db.list_courses():
                    if isinstance(row, dict):
                        cid = str(row.get("course_id") or "")
                        if cid:
                            out[cid] = {"course_id": cid, "name": str(row.get("name") or ""),
                                        "teacher": str(row.get("teacher") or ""),
                                        "class_id": str(row.get("class_id") or "")}
            except Exception:
                pass
        for cid in self.store.course_ids():
            out.setdefault(cid, {"course_id": cid, "name": "", "teacher": "",
                                 "class_id": ""})
        return sorted(out.values(), key=lambda c: (c.get("name") or "", c["course_id"]))

    def course_name(self, course_id) -> str:
        for c in self.course_list():
            if c["course_id"] == str(course_id):
                return c.get("name") or ""
        return ""

    def find_course_id(self, course_name) -> str:
        """按课程名反查 course_id（归一化后相等 > 互相包含）。"""
        target = _norm_name(course_name)
        if not target:
            return ""
        best, best_len = "", -1
        for c in self.course_list():
            n = _norm_name(c.get("name"))
            if not n:
                continue
            if n == target:
                return c["course_id"]
            if (n in target or target in n) and len(n) > best_len:
                best, best_len = c["course_id"], len(n)
        return best
