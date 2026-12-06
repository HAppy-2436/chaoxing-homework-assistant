"""配置管理：加载/保存 config.yaml，提供类型化访问。

- 原子写（tmp + os.replace），断电不留半截 YAML（P0-9）；
- YAML 损坏自愈：坏文件改名留档 + 回默认，不让程序起不来（P0-9）；
- 分层：顶层各 section 由对应插件认领（如 `llm:` 归 llm 插件），
  `plugins:` 是内核保留的元配置（enabled/disabled）。
"""
from __future__ import annotations
import os
import shutil
import time
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any
import yaml

from kernel.paths import BASE_DIR, CONFIG_PATH   # noqa: F401  （对外导出）

# 扫描/抓题/登录 的页面选择器默认值（可在 GUI「扫描器」里调整）
DEFAULT_SELECTORS = {
    "login_user": "input[placeholder*='手机号'], input[name*='phone'], input[placeholder*='学号'], #phone, input[type=text]",
    "login_pwd": "input[placeholder*='密码'], input[name*='pwd'], input[type=password], #pwd",
    "login_btn": "text=登录",
    "course_link": "a",
    "course_url_match": "courseId=",
    "course_url_match_alt": "entercoursenewfy",
    "work_item": "[data*='workId'], [data*='work/task'], [onclick*='goTask'], [data*='goTask']",
    "work_match": "workId",
    "exam_item": "[data*='examId'], [data*='exam'], [onclick*='exam'], a[href*='exam']",
    "exam_match": "exam",
    "question_block": "div.questionLi, div.singleQuesId",
    "question_option": "li, .option, [class*='option']",
    "upload_input": "input[type=file]",
    "submit_btn": "text=提交",
    # 答题页（mooc-ans/work）回填/提交相关
    "work_form": "#submitForm",
    "work_submit": "a.completeBtn",
    "work_pop_ok": "#popok",
    "work_pop_no": "#popno",
    "work_verify_mask": ".verify-mask",
}

# 服务器 SSH（实验类作业可在服务器完成）默认值，可在 GUI「服务器」里调整。
# P0-9：默认值不再内置任何个人/公司服务器地址——用户自己填，配置文件里已保存的照常生效。
DEFAULT_SSH = {
    "host": "",
    "port": 22,
    "user": "",
    "auth": "key",
    "password": "",
    "key_filename": "",
    "timeout": 15,
    "lab_command": "",
}


@dataclass
class LLMConfig:
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    model: str = "gpt-4o-mini"
    temperature: float = 0.7
    timeout: int = 60
    prompt_style: str = "student"
    # 备用模型链：主模型把重试跑完仍失败（余额耗尽/认证失败/5xx/网络）时，按顺序切过去。
    # 每一项：{name, base_url, model, api_key, api_key_env, timeout, temperature}
    #   · `api_key_env` 只声明**环境变量名**，密钥不落盘——config.yaml 是进 git 的。
    # 这个字段必须在这里声明：`AppConfig.llm` 和 llm 插件都按 dataclass 字段名过滤，
    # 没声明的键会被**静默丢掉**（不是报错），排查起来很费劲。
    fallback: list = field(default_factory=list)


@dataclass
class HumanizeConfig:
    # 「整卷目标正确率」：1.0=全对（默认，绝不动答案）；0.85=整卷约 15% 的题被故意答错。
    # 与旧口径的关系：target_accuracy = 1 - choice_wrong_rate。旧配置仍被识别。
    target_accuracy: float = 1.0
    choice_accuracy: float | None = None    # 旧键（兼容读）
    choice_wrong_rate: float | None = None  # 旧键（兼容读）
    choice_random_when_unsure: bool = False  # 旧键：不再使用（改错由整卷抽签决定，见 plan_errors）
    fill_allow_omit: bool = True
    fill_style: str = "student"
    action_delay_ms: list = field(default_factory=lambda: [300, 1200])
    answer_delay_ms: list = field(default_factory=lambda: [800, 2500])
    unsure_threshold: float = 0.4   # 低于此置信度视为"不确定"（与 solver.min_confidence 协同）


class AppConfig:
    def __init__(self, raw: dict | None = None, path: Path = CONFIG_PATH):
        self.raw = raw or {}
        self.path = path

    # ---- 分区访问 ----
    @property
    def account(self) -> dict:
        return self.raw.setdefault("account", {})

    @property
    def browser(self) -> dict:
        return self.raw.setdefault("browser", {})

    @property
    def llm(self) -> LLMConfig:
        d = self.raw.get("llm", {})
        keys = LLMConfig.__dataclass_fields__
        return LLMConfig(**{k: v for k, v in d.items() if k in keys})

    @property
    def humanize(self) -> HumanizeConfig:
        d = self.raw.get("humanize", {})
        keys = HumanizeConfig.__dataclass_fields__
        return HumanizeConfig(**{k: v for k, v in d.items() if k in keys})

    @property
    def reminder(self) -> dict:
        return self.raw.setdefault("reminder", {})

    @property
    def classification(self) -> dict:
        return self.raw.setdefault("classification", {})

    @property
    def solver(self) -> dict:
        return self.raw.setdefault("solver", {})

    @property
    def selectors(self) -> dict:
        """页面选择器：默认值 + 用户在 GUI 的覆盖。"""
        return {**DEFAULT_SELECTORS, **self.raw.get("selectors", {})}

    @property
    def ssh(self) -> dict:
        """服务器 SSH：默认值 + 用户在 GUI 的覆盖。"""
        return {**DEFAULT_SSH, **self.raw.get("ssh", {})}

    @property
    def storage(self) -> dict:
        return self.raw.setdefault("storage", {})

    # ---- 插件元配置（内核保留段）----
    @property
    def plugins(self) -> dict:
        """{enabled: [...], disabled: [...]} — 插件启停名单（空=全部启用）。"""
        return self.raw.setdefault("plugins", {})

    def plugin_section(self, section: str, defaults: dict | None = None) -> dict:
        """取某插件的配置段：用户覆盖 + 插件默认值。"""
        merged = dict(defaults or {})
        merged.update(self.raw.get(section, {}) or {})
        return merged

    def get(self, *keys: str, default: Any = None) -> Any:
        node = self.raw
        for k in keys:
            if not isinstance(node, dict) or k not in node:
                return default
            node = node[k]
        return node

    def set(self, *keys_and_value: Any) -> None:
        """set('a','b','c', value) — 逐级写入。"""
        *keys, value = keys_and_value
        node = self.raw
        for k in keys[:-1]:
            node = node.setdefault(k, {})
        node[keys[-1]] = value

    # 顶层段落清单：写入时若比磁盘上少了这些段中的任何一个，判为"写坏"并拒写。
    # （真实事故：config.yaml 曾被写成只剩 solver/startup 三行 → 账号、LLM key、
    #  选择器、存储全丢，表现为「登录/刷新都用不了」。所以这里加一道硬闸。）
    _GUARD_SECTIONS = ("account", "llm", "browser", "selectors", "storage", "humanize")

    def save(self, backup_keep: int = 5) -> bool:
        """原子写 + 写前校验 + 自动备份。

        校验：磁盘上已有的关键段落（account/llm/browser/selectors/storage/humanize）
        不允许在写入时凭空消失——少了任一段就拒写并留档，避免又把配置写残。
        备份：写前把旧文件另存为 config.backup.<时间戳>.yaml（保留最近 N 份）。
        返回是否真的写入。
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        old = None
        try:
            if self.path.exists():
                with open(self.path, "r", encoding="utf-8") as f:
                    old = yaml.safe_load(f)
        except Exception:
            old = None
        if isinstance(old, dict) and isinstance(self.raw, dict):
            missing = [k for k in self._GUARD_SECTIONS
                       if k in old and k not in self.raw]
            if missing:
                try:
                    bad = self.path.with_name(
                        "%s.rejected.%d.yaml" % (self.path.stem, int(time.time())))
                    with open(bad, "w", encoding="utf-8") as f:
                        yaml.safe_dump(self.raw, f, allow_unicode=True, sort_keys=False)
                    print("[config] 拒绝写入：会丢掉段落 %s（已留档 %s）"
                          % (", ".join(missing), bad.name))
                except Exception:
                    pass
                return False
        if old is not None:
            self._backup(backup_keep)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            yaml.safe_dump(self.raw, f, allow_unicode=True, sort_keys=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
        return True

    def _backup(self, keep: int = 5):
        """写前备份：config.backup.<时间戳>.yaml，只保留最近 keep 份。"""
        try:
            stamp = time.strftime("%Y%m%d_%H%M%S")
            dst = self.path.with_name("%s.backup.%s%s" % (self.path.stem, stamp, self.path.suffix))
            if not dst.exists():
                shutil.copy2(str(self.path), str(dst))
            olds = sorted(self.path.parent.glob("%s.backup.*%s" % (self.path.stem, self.path.suffix)))
            for p in olds[:-max(1, int(keep))]:
                try:
                    p.unlink()
                except Exception:
                    pass
        except Exception:
            pass


def load_config(path: Path = CONFIG_PATH) -> AppConfig:
    """加载配置；YAML 损坏时自愈：坏文件改名留档 + 回默认，不让程序起不来（P0-9）。"""
    if not path.exists():
        return AppConfig(raw={}, path=path)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        if not isinstance(data, dict):
            raise ValueError("config 顶层不是映射")
        return AppConfig(raw=data, path=path)
    except Exception as e:
        try:
            bad = path.with_suffix(path.suffix + ".broken.%d" % int(time.time()))
            os.replace(path, bad)
            try:
                print("[config] %s 解析失败(%s)，已留档为 %s，使用默认配置" % (path, e, bad.name))
            except Exception:
                pass   # pythonw 下 stdout=None，绝不因打印而崩
        except Exception:
            pass
        return AppConfig(raw={}, path=path)
