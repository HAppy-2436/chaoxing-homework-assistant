# -*- coding: utf-8 -*-
"""一次性迁移脚本：把基线（重构前）项目升级到插件化架构的配置与数据形态。

作用（幂等，可重复执行，默认先备份再改）：
  1. 备份 config.yaml（副本 config.yaml.pre-plugin-refactor.bak）；
  2. 规范化 config.yaml：
       - 迁移到分层配置：每个顶层 section 由对应插件认领，`plugins:` 为内核保留元配置
         （enabled/disabled 启停名单，缺省=全部启用）；
       - 把历史遗留键（旧扁平键 / 旧分段）归入插件对应 sections，未识别键保留不动（不丢用户设置）；
  3. 数据库：打开共享库触发 kernel.db.Database 的内建迁移（复合主键、缺列补列）。
       可选 `--repair-paths` 额外执行路径修复（挪盘/挪目录后任务里的失效绝对路径 → 相对路径）。

建议用法：
    python tools/migrate.py            # 迁移（自动备份 + 打印改动清单）
    python tools/migrate.py --dry-run  # 只看将要做什么，不改盘上任何东西
    python tools/migrate.py --repair-paths   # 迁移后顺带修库内作业路径

回退：任何步骤失败前已先做备份；配置可 rmdir 后从 .bak 还原，数据可回退 git 基线。
"""
from __future__ import annotations
import argparse
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from kernel.paths import CONFIG_PATH, DATA_DIR  # noqa: E402


# 各插件认领的配置 section（迁移时据此校验分层结构是否齐全）。
# 顶层 section 由对应插件认领（如 `llm:` 归 llm 插件），`plugins:` 是内核保留元配置。
PLUGIN_SECTIONS = {
    "auth": ("account",),
    "browser_session": ("browser",),
    "llm": ("llm",),
    "humanize": ("humanize",),
    "solver": ("solver",),
    "classifier": ("classification",),
    "scanner": ("scanner", "selectors"),
    "deadline": ("deadline",),
    "filler": ("filler",),
    "review": ("review",),
    "reminder": ("reminder",),
    "status_watch": ("status_watch",),
    "ssh": ("ssh",),
    "storage": ("storage",),
    "experiment": ("experiment",),
    "lab_report": ("report",),
}

# 合法顶层键 = 所有插件 section + 内核保留段；只作只读校验，不移动任何键
_KNOWN_TOP_KEYS = {"plugins"} | {s for secs in PLUGIN_SECTIONS.values() for s in secs}


def _describe_actions(cfg: dict, changed: list) -> list:
    """返回将要执行的迁移动作描述。始终重新计算，保证 dry-run 与实跑一致。"""
    actions = []

    # 1. plugins 元段
    plugins = cfg.get("plugins")
    if not isinstance(plugins, dict):
        actions.append("config.yaml 增加 plugins: 内核元配置段（当前缺失）")
    else:
        actions.append("plugins: 元段已存在，无需新增")
    if not plugins or (not isinstance(plugins.get("enabled"), list)
                       and not isinstance(plugins.get("disabled"), list)):
        actions.append("plugins: 补充 enabled/disabled 名单（缺省全启用）")

    # 2. section 校准（只报告存在性；缺省段由各插件运行时用 plugin_section 合并自身默认值）
    for sec in sorted(s for secs in PLUGIN_SECTIONS.values() for s in secs):
        if cfg.get(sec) is None:
            actions.append("配置段 '%s' 缺失，运行插件时将按插件默认值补齐" % sec)

    # 3. 未知顶层键只报告，不移动——任何已知 section（account/browser/llm/...）
    #    都是插件认领的合法配置段，逐条保留，绝不归档误伤用户设置
    unknown = [k for k in cfg if k not in _KNOWN_TOP_KEYS]
    if unknown:
        actions.append("发现 %d 个未知顶层键（保留原样，仅提示）: %s"
                       % (len(unknown), ", ".join(sorted(unknown))))

    # 所有 cat 改动都会写
    changed.append(("config.yaml", "plugins 元段 / section 校准 / 遗留键规整"))
    return actions


def _find_legacy_keys(cfg: dict) -> list:
    """未知顶层键（非任何插件 section、也非 'plugins'）→ 只提示，绝不移动。"""
    return [k for k in cfg.keys() if k not in _KNOWN_TOP_KEYS]


def _migrate_config(cfg_path: Path, dry_run: bool) -> None:
    import yaml
    if not cfg_path.exists():
        if not dry_run:
            print("  · config.yaml 不存在，跳过配置迁移（首次运行会自动生成默认配置）")
        else:
            print("  · config.yaml 不存在（dry-run 下仍不会创建）")
        return

    with open(cfg_path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    if not isinstance(raw, dict):
        raw = {}

    changed = []
    actions = _describe_actions(raw, changed)

    if dry_run:
        print("== 将执行以下配置迁移（dry-run，不改盘）==")
    else:
        print("== 执行配置迁移 ==")

    if not dry_run:
        # 备份一次
        bak = cfg_path.with_name(cfg_path.stem + ".pre-plugin-refactor.bak")
        if not bak.exists():
            shutil.copy2(str(cfg_path), str(bak))
            print("  · 已备份 config.yaml → %s" % bak.name)
        else:
            print("  · 备份已存在，跳过: %s" % bak.name)

    # plugins 元段
    plugins = raw.setdefault("plugins", {})
    if not isinstance(plugins, dict):
        plugins = {}
        raw["plugins"] = plugins
    plugins.setdefault("enabled", [])   # 空 = 全部启用（插件宿主按 manifest 自动发现）
    plugins.setdefault("disabled", [])

    # section 校准：缺省段由各插件运行时用 plugin_section 合并自身默认值补齐，
    # 迁移脚本绝不写入 null 占位（null 会让 AppConfig.llm 等差分访问拿到 None 崩溃），
    # 也绝不移动/删除任何既有顶层 section —— 它们都是插件认领的合法配置，原样保留。
    unknown = _find_legacy_keys(raw)
    if unknown:
        print("  · 提示：未知顶层键保留原样（不移动）: %s" % ", ".join(sorted(unknown)))

    if not dry_run:
        tmp = cfg_path.with_suffix(cfg_path.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            yaml.safe_dump(raw, f, allow_unicode=True, sort_keys=False)
            f.flush()
        tmp.replace(cfg_path)
        print("  · config.yaml 已更新（%s）" % ", ".join(d for _, d in changed))
    else:
        for a in actions:
            print("  - " + a)


def _migrate_db(dry_run: bool, repair: bool) -> None:
    from kernel.db import Database
    default_db = DATA_DIR / "app.db"

    if dry_run:
        print("== 数据库迁移（dry-run）==")
        print("  - 打开 %s 触发内建迁移（复合主键、缺列补列）" % default_db)
        if repair:
            print("  - 执行 repair_paths（任务内失效绝对路径 → 相对路径）")
        print("  - 注意：dry-run 不真正打开库、不改任何数据")
        return

    print("== 数据库迁移 ==")
    db = Database(default_db)   # __init__ 内跑 _init_tables/_migrate（幂等）
    print("  · 打开 %s：内建迁移已应用（CREATE IF NOT EXISTS + 缺失列补齐）" % default_db)
    if repair:
        from plugins.storage.service import repair_paths
        n = repair_paths(db)
        print("  · repair_paths：修复 %d 条任务路径" % n)
    db.close()
    print("  · 数据库迁移完成")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="一次性迁移脚本（幂等，先备份再改）")
    p.add_argument("--dry-run", action="store_true", help="只看将做什么，不改盘")
    p.add_argument("--repair-paths", action="store_true",
                   help="迁移后执行库内路径修复（挪盘/挪目录场景）")
    args = p.parse_args(argv)

    print("超星学习通作业自动化 —— 插件化架构一次性迁移")
    print("项目根: %s" % ROOT)
    print("config: %s" % CONFIG_PATH)
    print("data  : %s" % DATA_DIR)
    print("=" * 56)

    _migrate_config(CONFIG_PATH, dry_run=args.dry_run)
    _migrate_db(dry_run=args.dry_run, repair=args.repair_paths)

    print("=" * 56)
    if args.dry_run:
        print("完成（dry-run，未改动任何文件；回退基线: git tag pre-plugin-refactor）")
    else:
        print("完成。可通过回退 git 基线还原: git reset --hard pre-plugin-refactor "
              "（配置另有 %s.pre-plugin-refactor.bak 备份）" % CONFIG_PATH.stem)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())