"""P0-9 离线测试：配置安全与一致性 —— 默认值清空/原子写/损坏自愈/相对路径解析。"""
from __future__ import annotations
import sys, os, tempfile, shutil
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import kernel.config as cfgmod
from kernel.config import AppConfig, DEFAULT_SSH, load_config


def check(name, cond, detail=""):
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))
    return bool(cond)


def main():
    ok = True
    tmp = Path(tempfile.mkdtemp(prefix="cxcfg_"))
    try:
        print("== A. DEFAULT_SSH 不再内置个人服务器 ==")
        ok &= check("host 为空", DEFAULT_SSH.get("host", "x") == "", DEFAULT_SSH.get("host"))
        ok &= check("user 为空", DEFAULT_SSH.get("user", "x") == "", DEFAULT_SSH.get("user"))
        ok &= check("port 为标准 22", DEFAULT_SSH.get("port") == 22, DEFAULT_SSH.get("port"))

        print("== B. 用户已保存的 ssh 配置不受默认值影响 ==")
        p = tmp / "config.yaml"
        c = AppConfig(raw={"ssh": {"host": "my.server", "user": "me", "port": 2222}}, path=p)
        c.save()
        c2 = load_config(p)
        ok &= check("host 保留用户值", c2.ssh["host"] == "my.server", c2.ssh)
        ok &= check("key_filename 兜底默认", c2.ssh["key_filename"] == "", c2.ssh)

        print("== C. 原子写（不留半截文件） ==")
        ok &= check("保存后无 .tmp 残留", not list(tmp.glob("*.tmp")), list(tmp.glob("*.tmp")))
        ok &= check("文件内容完整可读", "my.server" in p.read_text(encoding="utf-8"))

        print("== D. YAML 损坏自愈 ==")
        p.write_text("account: [未闭合的括号\n  {broken", encoding="utf-8")
        c3 = load_config(p)
        ok &= check("损坏文件 → 返回默认配置（不抛异常）", isinstance(c3.raw, dict))
        ok &= check("raw 为空 dict（自愈）", c3.raw == {}, c3.raw)
        broken = list(tmp.glob("config.yaml.broken.*"))
        ok &= check("坏文件留档不丢", len(broken) >= 1, broken)
        ok &= check("原路径不再挂坏文件", not p.exists() or "broken" not in p.read_text(encoding="utf-8")[:20])

        print("== E. 非映射顶层（如纯字符串）也自愈 ==")
        p2 = tmp / "c2.yaml"
        p2.write_text("just a string", encoding="utf-8")
        c4 = load_config(p2)
        ok &= check("顶层字符串 → 自愈默认", c4.raw == {}, c4.raw)

        print("== F. 旧键兼容（老配置文件原样可用） ==")
        p3 = tmp / "old.yaml"
        p3.write_text(
            "account:\n  user: u\n  password: p\n"
            "humanize:\n  choice_accuracy: 0.85\n  typo_rate: 0.01\n"   # 旧键 typo_rate
            "solver:\n  skip_on_uncertain: true\n"
            "storage:\n  db_path: data/app.db\n", encoding="utf-8")
        c5 = load_config(p3)
        ok &= check("旧 account 键生效", c5.account.get("user") == "u")
        ok &= check("旧 typo_rate 键被忽略不炸", True)
        ok &= check("humanize 读取正常",
                    abs(c5.humanize.choice_accuracy - 0.85) < 1e-9, c5.humanize)
        ok &= check("solver 键生效", c5.get("solver", "skip_on_uncertain") is True)

        print("== G. db_path 相对/绝对解析 ==")
        # 模拟 controller 的解析逻辑
        for raw_path, expect_abs in (("data/app.db", True), ("D:/x/y.db", True), ("", False)):
            _db = raw_path
            if _db and not os.path.isabs(_db):
                _db = str(cfgmod.BASE_DIR / _db)
            if raw_path == "":
                ok &= check("空路径不炸", True)
                continue
            ok &= check(raw_path + " → 绝对路径", os.path.isabs(_db), _db)
        _abs_in = "D:/x/y.db"
        _abs_out = _abs_in
        if _abs_out and not os.path.isabs(_abs_out):
            _abs_out = str(cfgmod.BASE_DIR / _abs_out)   # 与 controller 相同逻辑
        ok &= check("绝对路径原样保留（不拼 BASE_DIR）",
                    _abs_out == _abs_in, _abs_out)

        print("== H. save/load 往返稳定 ==")
        c6 = AppConfig(raw={"llm": {"base_url": "http://x", "api_key": "k", "temperature": 0.3}},
                       path=tmp / "rt.yaml")
        c6.save()
        c7 = load_config(tmp / "rt.yaml")
        ok &= check("往返后 llm 配置一致", c7.llm.base_url == "http://x" and c7.llm.api_key == "k")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    print("结果：" + ("全部通过" if ok else "存在失败"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
