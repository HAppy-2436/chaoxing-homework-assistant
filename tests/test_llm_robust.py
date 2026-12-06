"""P0-8 离线测试：LLM 层健壮性 —— 退避重试/错误分类/json 降级/JSON 解析校验。"""
from __future__ import annotations
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from types import SimpleNamespace
from plugins.llm.service import LLMClient, classify_error, _is_retryable, LLMResult
from kernel.config import LLMConfig


def check(name, cond, detail=""):
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))
    return bool(cond)


class FakeCompletions:
    """脚本化的行为序列：每项 = ('ok', text) 或 ('err', Exception)。"""
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if not self.script:
            raise RuntimeError("脚本耗尽")
        kind, payload = self.script.pop(0)
        if kind == "err":
            raise payload
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=payload))])


def make_client(script):
    c = LLMClient(LLMConfig(api_key="test-key", model="m", timeout=5))
    comp = FakeCompletions(script)
    c._client = SimpleNamespace(chat=SimpleNamespace(completions=comp))
    return c, comp


def main():
    ok = True

    print("== A. 瞬时错误退避重试后成功 ==")
    c, comp = make_client([
        ("err", RuntimeError("Rate limit exceeded, retry later")),
        ("err", RuntimeError("Connection reset by peer")),
        ("ok", '{"answer": "A", "confidence": 0.8, "reason": ""}'),
    ])
    r = c._chat("s", "u")
    ok &= check("重试 3 次后成功", r.ok and len(comp.calls) == 3, (r.ok, len(comp.calls)))
    ok &= check("成功结果带原文", "answer" in r.raw, r.raw)

    print("== B. 不可重试错误立即失败（不无限重试） ==")
    c, comp = make_client([
        ("err", RuntimeError("401 Unauthorized: invalid api key")),
    ])
    r = c._chat("s", "u")
    ok &= check("1 次即失败", (not r.ok) and len(comp.calls) == 1, (r.ok, len(comp.calls)))
    ok &= check("错误分类为人话（认证失败）", "认证" in r.error, r.error)

    print("== C. 重试耗尽 → 分类错误上抛 ==")
    c, comp = make_client([
        ("err", RuntimeError("503 Service Unavailable")),
        ("err", RuntimeError("503 Service Unavailable")),
        ("err", RuntimeError("503 Service Unavailable")),
    ])
    r = c._chat("s", "u")
    ok &= check("3 次耗尽后失败", not r.ok and len(comp.calls) == 3, (r.ok, len(comp.calls)))
    ok &= check("错误分类（服务不可用）", "不可用" in r.error or "5xx" in r.error, r.error)

    print("== D. json_object 不支持 → 自动降级普通模式 ==")
    c, comp = make_client([
        ("err", RuntimeError("Invalid parameter: response_format json_object is not supported")),
        ("ok", '{"answer": "B", "confidence": 0.7, "reason": ""}'),
    ])
    r = c._chat("s", "u", json_mode=True)
    ok &= check("降级后成功", r.ok, r.error)
    ok &= check("第二次调用不再带 response_format",
                "response_format" not in comp.calls[1], comp.calls[1].keys())
    ok &= check("首次调用带 response_format", "response_format" in comp.calls[0])

    print("== E. 空返回处理（不假成功） ==")
    c, comp = make_client([("ok", "   "), ("ok", ""), ("ok", " ")])
    r = c._chat("s", "u")
    ok &= check("空内容 → ok=False（3 次都空）", not r.ok and len(comp.calls) == 3, (r.ok, len(comp.calls)))
    ok &= check("错误含『空』", "空" in r.error, r.error)

    print("== F. JSON 解析容错与校验 ==")
    c, _ = make_client([])
    r = c._parse_json('```json\n{"answer": "A", "confidence": 0.9}\n```')
    ok &= check("代码围栏可解析", r.ok and r.data["answer"] == "A", r)
    r = c._parse_json('好的，答案如下：{"answer": "C", "confidence": "0.6"} 完。')
    ok &= check("夹杂文本可提取", r.ok and r.data["answer"] == "C", r)
    r = c._parse_json('{"answer": "A", "confidence": 3.5}')
    ok &= check("confidence 夹取到 1.0", r.ok and r.confidence == 1.0, r.confidence)
    r = c._parse_json('{"answer": "A", "confidence": -2}')
    ok &= check("confidence 夹取到 0.0", r.ok and r.confidence == 0.0, r.confidence)
    r = c._parse_json('{"confidence": 0.5}')
    ok &= check("缺 answer → 明确失败", (not r.ok) and "answer" in r.error, (r.ok, r.error))
    r = c._parse_json('{"answers": "D", "confidence": 0.5}')
    ok &= check("answers 别名兼容", r.ok and r.data["answer"] == "D", r)
    r = c._parse_json('完全不是 JSON 的话')
    ok &= check("垃圾输出 → 失败", not r.ok, r)
    r = c._parse_json('')
    ok &= check("空串 → 失败且带原因", not r.ok and r.error, r)
    r = c._parse_json('123')
    ok &= check("非对象 JSON → 失败", not r.ok, r)

    print("== G. 错误分类覆盖 ==")
    ok &= check("限流", "限流" in classify_error("429 rate_limit_exceeded"), classify_error("429 rate_limit_exceeded"))
    ok &= check("瞬时限流≠配额耗尽（不误导）",
                "自动重试" in classify_error("429 rate_limit_exceeded")
                and "配额不足" not in classify_error("429 rate_limit_exceeded"),
                classify_error("429 rate_limit_exceeded"))
    ok &= check("真·额度耗尽单独识别",
                "重试没用" in classify_error("insufficient_user_quota"),
                classify_error("insufficient_user_quota"))
    ok &= check("超时", "超时" in classify_error("Request timed out"), classify_error("Request timed out"))
    ok &= check("网络", "网络" in classify_error("Connection error"), classify_error("Connection error"))
    ok &= check("未知保留原文", classify_error("weird") == "weird")
    ok &= check("timeout 可重试", _is_retryable("read timeout"))
    ok &= check("401 不可重试", not _is_retryable("401 Unauthorized"))

    print()
    print("结果：" + ("全部通过" if ok else "存在失败"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
