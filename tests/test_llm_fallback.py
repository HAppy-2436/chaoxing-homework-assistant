# -*- coding: utf-8 -*-
"""LLM 主备链回归（2026-10-11：主模型余额/认证失败时自动切备用 DeepSeek）。

背景：config.yaml 里只配了一个模型（ecnu-max）。它一旦余额耗尽/被限/服务抖动，
整个作答与报告链路就全线失败。现在支持 `llm.fallback` 链：
主模型把**重试跑完**仍失败 → 按顺序切下一个；密钥可用 `api_key_env`
只声明环境变量名（config.yaml 进 git，密钥不该落盘）。

本文件锁的契约：

A. 单模型时**行为一字不变**（老路径 `_chat_one`，连错误文案都不变）——
   这是最重要的回归项：`test_llm_robust.py` 靠注入 `c._client` 打桩，
   所以第 0 位必须继续用 `self._client`；
B. 主模型成功 → 不碰备用（备用客户端**不该被创建**，省一次连接）；
C. 主模型失败 → 切备用成功，且结果**标明是备用给的**（provider/note 非空）；
D. 主备都失败 → 错误里同时说清两边的原因（不掩盖主模型的问题）；
E. `api_key_env` 从环境变量取密钥；变量缺失时**不静默**，说清是哪个变量没设；
F. `ready`：主模型没 key 但备用有 key 时也必须为 True（否则界面误报"未配置"）；
G. 配置链路：`llm.fallback` 能穿过 kernel.config 的 dataclass 过滤（掉了就静默失效）。
"""
from __future__ import annotations
import os
import sys
import pathlib
from types import SimpleNamespace

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from plugins.llm.service import LLMClient, _provider_from   # noqa: E402
from kernel.config import LLMConfig, AppConfig              # noqa: E402

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)) if detail and not cond else ""))


class FakeComp:
    """脚本化端点：每项 ('ok', text) / ('err', Exception)。"""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def create(self, **kw):
        self.calls.append(kw)
        if not self.script:
            raise RuntimeError("脚本耗尽")
        kind, payload = self.script.pop(0)
        if kind == "err":
            raise payload
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=payload))])


def fake_client(script):
    return SimpleNamespace(chat=SimpleNamespace(completions=FakeComp(script)))


def main():
    ENV = "TESTSHOT_DEEPSEEK_KEY"

    print("== A. 单模型：行为一字不变（老路径不许动）==")
    c = LLMClient(LLMConfig(api_key="k", model="m", timeout=5))
    comp = FakeComp([("err", RuntimeError("401 Unauthorized: invalid api key"))])
    c._client = SimpleNamespace(chat=SimpleNamespace(completions=comp))
    r = c._chat("s", "u")
    check("单模型只调 1 次（401 不可重试）", (not r.ok) and len(comp.calls) == 1,
          len(comp.calls))
    check("错误文案与旧版一致（认证失败）", "认证" in r.error, r.error)
    c2 = LLMClient(LLMConfig())            # 无 api_key
    r2 = c2._chat("s", "u")
    check("未配置 key 的文案不变", (not r2.ok) and r2.error == "LLM 未配置 api_key", r2.error)
    check("单模型 ready 语义不变", LLMClient(LLMConfig()).ready is False)
    c3 = LLMClient(LLMConfig(api_key="k", model="m"))
    check("有 key 则 ready", c3.ready is True)

    print("== B. 主模型成功 → 不碰备用 ==")
    cfg = LLMConfig(api_key="main-key", model="main-m", timeout=5, fallback=[
        {"name": "Backup", "base_url": "https://backup.example/v1",
         "model": "backup-m", "api_key": "backup-key"}])
    c = LLMClient(cfg)
    main_comp = FakeComp([("ok", '{"answer": "A"}')])
    c._client = SimpleNamespace(chat=SimpleNamespace(completions=main_comp))
    backup_comp = FakeComp([("ok", '{"answer": "WRONG"}')])
    c._fallback_clients = {1: SimpleNamespace(chat=SimpleNamespace(completions=backup_comp))}
    r = c._chat("s", "u")
    check("主模型结果可用", r.ok and "A" in r.raw, r.raw)
    check("备用一次都没调", len(backup_comp.calls) == 0, len(backup_comp.calls))
    check("provider 标主模型", r.provider == "main-m", r.provider)
    check("没有切换说明 note", r.note == "", r.note)

    print("== C. 主模型失败 → 切备用成功，且标明「是备用给的」 ==")
    c = LLMClient(cfg)
    main_comp = FakeComp([("err", RuntimeError("402 insufficient_user_quota"))])
    c._client = SimpleNamespace(chat=SimpleNamespace(completions=main_comp))
    backup_comp = FakeComp([("ok", '{"answer": "B"}')])
    c._fallback_clients = {1: SimpleNamespace(chat=SimpleNamespace(completions=backup_comp))}
    r = c._chat("s", "u")
    check("切备用后成功", r.ok and "B" in r.raw, (r.ok, r.raw, r.error))
    check("provider 标为备用", r.provider == "Backup", r.provider)
    check("note 说明切过模型（不静默换人）",
          "备用" in r.note and "Backup" in r.note, r.note)
    check("主模型失败原因被带进 note（可排查）",
          "余额" in r.note or "额度" in r.note, r.note)

    print("== D. 主备都失败 → 两边原因都要说清 ==")
    c = LLMClient(cfg)
    c._client = SimpleNamespace(chat=SimpleNamespace(completions=FakeComp(
        [("err", RuntimeError("401 Unauthorized"))])))
    c._fallback_clients = {1: SimpleNamespace(chat=SimpleNamespace(completions=FakeComp(
        [("err", RuntimeError("503 Service Unavailable"))])))}
    r = c._chat("s", "u")
    check("整体失败", not r.ok)
    check("错误里同时有主模型与备用两边的说明",
          "main-m" in r.error and "Backup" in r.error, r.error)

    print("== E. api_key_env：从环境变量取密钥；缺失时把变量名说出来 ==")
    os.environ.pop(ENV, None)
    p = _provider_from({"name": "DS", "base_url": "https://api.deepseek.com",
                        "model": "deepseek-chat", "api_key_env": ENV}, 1)
    check("变量未设置 → 不可用", not p.usable, p.api_key)
    check("原因里点名是哪个环境变量没设", ENV in p.why, p.why)
    os.environ[ENV] = "sk-env-secret"
    try:
        p2 = _provider_from({"name": "DS", "base_url": "https://api.deepseek.com",
                             "model": "deepseek-chat", "api_key_env": ENV}, 1)
        check("变量设置后取到密钥", p2.usable and p2.api_key == "sk-env-secret", p2.usable)
        check("记住密钥来源变量名（用于把话说清楚）", p2.key_from_env == ENV)
        p3 = _provider_from({"name": "DS", "api_key": "explicit", "api_key_env": ENV},
                            1)
        check("显式 api_key 优先于环境变量", p3.api_key == "explicit", p3.api_key)
    finally:
        os.environ.pop(ENV, None)

    print("== F. ready：主模型没 key、备用有 key 也算就绪 ==")
    cfg2 = LLMConfig(api_key="", model="main-m", fallback=[
        {"name": "DS", "base_url": "https://api.deepseek.com",
         "model": "deepseek-chat", "api_key": "bk"}])
    check("备用有 key → ready=True", LLMClient(cfg2).ready is True)
    cfg3 = LLMConfig(api_key="", model="main-m", fallback=[
        {"name": "DS", "base_url": "https://api.deepseek.com",
         "model": "deepseek-chat", "api_key_env": "NO_SUCH_VAR_XYZ"}])
    check("两边都没 key → ready=False", LLMClient(cfg3).ready is False)
    check("链上名字可枚举（供界面/日志显示）",
          LLMClient(cfg).provider_names() == ["main-m", "Backup"],
          LLMClient(cfg).provider_names())

    print("== G. 配置链路：fallback 能穿过 dataclass 过滤 ==")
    raw = {"llm": {"base_url": "https://a/v1", "api_key": "k", "model": "m",
                   "fallback": [{"name": "DS", "base_url": "https://api.deepseek.com",
                                 "model": "deepseek-chat",
                                 "api_key_env": ENV}]}}
    got = AppConfig(raw=raw).llm
    check("AppConfig.llm 能看到 fallback", bool(getattr(got, "fallback", None)),
          getattr(got, "fallback", None))
    check("fallback 项内容完整",
          got.fallback[0].get("api_key_env") == ENV, got.fallback)
    from plugins.llm.plugin import LLMPlugin
    check("插件默认值里声明了 fallback（否则装配时被丢）",
          "fallback" in LLMPlugin.config_defaults, list(LLMPlugin.config_defaults))

    print("== H. 设置页：备用链能显示、能改、能关 ==")
    # 只测「读进表单」与「表单→配置」这条纯规则：`_save()` 会写真实
    # config.yaml 与 profile.yaml，测试不碰它（所以序列化被抽成 _fb_chain_from_form）。
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from ui.settings import SettingsDialog

    raw = {"llm": {"base_url": "https://a/v1", "api_key": "k", "model": "m",
                   "fallback": [{"name": "DeepSeek",
                                 "base_url": "https://api.deepseek.com",
                                 "model": "deepseek-chat",
                                 "api_key_env": ENV}]}}
    dlg = SettingsDialog(AppConfig(raw=raw))
    check("已有备用链会回填到表单",
          dlg.fb_base_url.text() == "https://api.deepseek.com"
          and dlg.fb_model.text() == "deepseek-chat"
          and dlg.fb_key_env.text() == ENV,
          (dlg.fb_base_url.text(), dlg.fb_model.text(), dlg.fb_key_env.text()))
    check("表单→配置：保留已填字段、丢掉空字段",
          dlg._fb_chain_from_form() == [{"name": "DeepSeek",
                                         "base_url": "https://api.deepseek.com",
                                         "model": "deepseek-chat",
                                         "api_key_env": ENV}],
          dlg._fb_chain_from_form())
    dlg.fb_api_key.setText("sk-explicit")
    check("填了 API Key 就一起带上（优先级高于环境变量）",
          dlg._fb_chain_from_form()[0].get("api_key") == "sk-explicit",
          dlg._fb_chain_from_form())
    dlg.fb_base_url.setText("")
    check("接口地址清空 = 关闭备用（整条清掉，不留半截）",
          dlg._fb_chain_from_form() == [], dlg._fb_chain_from_form())
    check("没有备用链时表单是空的（不报错）",
          SettingsDialog(AppConfig(raw={})).fb_base_url.text() == "")

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + " / ".join(FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
