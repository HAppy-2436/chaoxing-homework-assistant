# -*- coding: utf-8 -*-
"""诊断包（P2-8）：日志 + 配置脱敏 + 最近任务快照，打包 zip 方便反馈问题。

- `redact_config`：配置文本脱敏（password/api_key/secret/token → ***）；
- `build_diag_bundle`：生成 diag_<时间戳>.zip，含 logs/app.log*、
  config.redacted.yaml、tasks.json、env.txt。返回 (ok, path, error)。
"""
from __future__ import annotations
import re
import sys
import json
import time
import zipfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent
LOG_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "logs"
CONFIG_PATH = Path(__file__).resolve().parent.parent.parent / "config.yaml"

_SENSITIVE_RE = re.compile(
    r"(?im)^(\s*)(password|passwd|api_key|apikey|secret|token|access_key|private_key)"
    r"(\s*:\s*).+$")


def redact_config(text: str) -> str:
    """配置文本脱敏：敏感键的值替换为 ***（P2-8）。"""
    return _SENSITIVE_RE.sub(lambda m: m.group(1) + m.group(2) + m.group(3) + "***",
                             str(text or ""))


def build_diag_bundle(out_dir=None, db=None, config_path=None) -> tuple:
    """生成诊断包 zip。→ (ok, path, error)。

    含：logs/app.log*（轮转一并打包）、config.redacted.yaml（脱敏）、
    tasks.json（最近任务快照）、env.txt（运行环境）。
    """
    try:
        out_dir = Path(out_dir or (BASE_DIR / "data" / "diag"))
        # 唯一目录护栏：测试进程写用户真实 data/ 时自动改到临时数据根。
        # 真实事故：`test_diagnostics` 里 `win._export_diagnostics()` 走的正是本函数，
        # 于是测试往用户 `data/diag/` 丢了一堆**只有测试夹具配置**的 700 字节空包——
        # 事后排查时它们混在真实诊断包里，分不清哪份是这次运行的证据。
        # 走 `guard_data_path`：非测试进程原样返回（生产行为不变）。
        try:
            from kernel.paths import guard_data_path
            out_dir = Path(guard_data_path(out_dir))
        except Exception:
            pass
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y%m%d_%H%M%S")
        zpath = out_dir / ("diag_%s.zip" % ts)
        n = 1
        while zpath.exists():   # 毫秒+序号唯一（同秒两次不覆盖）
            n += 1
            zpath = out_dir / ("diag_%s_%d.zip" % (ts, n))
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
            # 1) 日志（含轮转）
            try:
                for lg in sorted(LOG_DIR.glob("app.log*")):
                    if lg.is_file():
                        z.write(lg, "logs/" + lg.name)
            except Exception as e:
                z.writestr("logs_ERROR.txt", str(e))
            # 2) 配置脱敏
            cfg_p = Path(config_path or CONFIG_PATH)
            try:
                if cfg_p.exists():
                    z.writestr("config.redacted.yaml",
                               redact_config(cfg_p.read_text(encoding="utf-8",
                                                             errors="replace")))
            except Exception as e:
                z.writestr("config_ERROR.txt", str(e))
            # 3) 最近任务快照
            tasks = []
            try:
                if db is not None:
                    for t in (db.list_tasks() or []):
                        d = getattr(t, "__dict__", None)
                        if isinstance(d, dict):
                            tasks.append({k: v for k, v in d.items()
                                          if not k.startswith("_")})
                        else:
                            tasks.append({"repr": repr(t)})
            except Exception as e:
                tasks = [{"snapshot_error": str(e)}]
            z.writestr("tasks.json", json.dumps(tasks, ensure_ascii=False,
                                                default=str, indent=1))
            # 4) 运行环境
            z.writestr("env.txt", "python %s\nplatform %s\ntime %s\n"
                       % (sys.version.split()[0], sys.platform,
                          time.strftime("%Y-%m-%d %H:%M:%S")))
        return (True, str(zpath), "")
    except Exception as e:
        return (False, "", str(e))
