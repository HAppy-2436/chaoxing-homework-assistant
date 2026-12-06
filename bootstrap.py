# -*- coding: utf-8 -*-
"""启动/安装引导（由 启动.bat / 安装依赖.bat 调用）。

为什么存在：cmd 批处理在中文 Windows 上按 GBK 解析文件，.bat 里的 UTF-8 中文
会撕裂引号/括号导致脚本碎裂——所以两个 .bat 保持**纯 ASCII**，所有中文提示
由本脚本输出（Python 按控制台编码打印，GBK 控制台下中文正常显示）。

用法：
  python bootstrap.py start              # 检查依赖 → 分离控制台启动 GUI（pythonw main.py）
  python bootstrap.py install            # 安装 Python 依赖 + Playwright Chromium
  python bootstrap.py autostart on|off|status   # 开机自启动管理
环境变量 DSH_BOOTSTRAP_DRY=1             # 干跑（只检查和打印，不安装不启动不写注册表，供测试用）

已在运行（start）：直接请已有实例把主窗口调到最前，然后**一个字都不打印**地退出
（不再出现"正在启动…"，更不会弹"已在运行"对话框）——见 kernel/single_instance.py。
"""
from __future__ import annotations
import os
import sys
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DRY = os.environ.get("DSH_BOOTSTRAP_DRY") == "1"


def _ensure_utf8_stdout():
    """把控制台输出切成 UTF-8（幂等）。

    为什么需要：Windows 控制台默认 GBK(cp936)，而本文件的提示是 UTF-8 源码里的
    中文。直接 print 时 Python 会用 locale 编码去编，编不出来就变成
    "骞茶窇"（UTF-8 字节被当 GBK 解释的典型乱码），测试断言 "干跑" 因此失败。
    切到 UTF-8 后中文正常；老终端不支持时 print 的 except 分支仍能兜底。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None and hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


_ensure_utf8_stdout()


def say(msg: str):
    """按控制台编码安全打印（已切 UTF-8；异常时降级 replace）。"""
    try:
        print(msg)
    except Exception:
        try:
            enc = getattr(sys.stdout, "encoding", None) or "utf-8"
            sys.stdout.write(msg.encode(enc, "replace").decode(enc, "replace") + "\n")
        except Exception:
            pass


def have_deps() -> bool:
    try:
        import PySide6  # noqa: F401
        import playwright  # noqa: F401
        import yaml  # noqa: F401
        return True
    except Exception:
        return False


def have_chromium() -> bool:
    d = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
    try:
        return any("chromium" in p.name.lower() for p in d.iterdir())
    except Exception:
        return False


def sanitize_requirements(src: Path, dst: Path) -> str:
    """把 requirements 规整成纯 ASCII 临时文件（pip 在 GBK locale 只认
    BOM→locale 编码，裸 UTF-8 中文注释会炸；规整后永远免疫）。→ 原编码说明"""
    raw = src.read_bytes()
    note = "ascii"
    text = None
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw.decode(enc)
            note = enc
            break
        except Exception:
            continue
    if text is None:
        text = raw.decode("latin-1", "replace")
        note = "latin-1(fallback)"
    out_lines = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue          # 注释（含中文）直接丢弃
        try:
            line.encode("ascii")
            out_lines.append(line)
        except UnicodeEncodeError:
            out_lines.append(line.encode("ascii", "replace").decode("ascii"))
    dst.write_text("\n".join(out_lines) + "\n", encoding="ascii", errors="replace")
    return note


def install_deps() -> bool:
    if DRY:
        say("[干跑] 将执行: pip install -r <净化后的 requirements> + playwright install chromium")
        return True
    say("[1/2] 正在安装 Python 依赖，请稍候…")
    import tempfile
    req_src = ROOT / "requirements.txt"
    with tempfile.TemporaryDirectory() as td:
        req = Path(td) / "requirements.ascii.txt"
        try:
            note = sanitize_requirements(req_src, req)
            if note not in ("ascii", "utf-8-sig"):
                say("[提示] requirements.txt 原为 %s 编码，已净化为纯 ASCII 再安装" % note)
        except Exception as e:
            say("[错误] 读取 requirements.txt 失败: %s" % e)
            return False
        r = subprocess.run([sys.executable, "-m", "pip", "install", "-r", str(req)])
    if r.returncode != 0:
        say("[错误] 依赖安装失败，请检查网络后重试")
        return False
    say("[2/2] 正在安装浏览器内核（Playwright Chromium）…")
    subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"])
    say("安装完成！可双击「启动.bat」运行程序。")
    return True


def launch_gui() -> int:
    if DRY:
        say("[干跑] 将分离控制台启动: pythonw main.py")
        return 0
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    target = str(pyw if pyw.exists() else exe)
    kwargs = {}
    if hasattr(subprocess, "DETACHED_PROCESS"):   # Windows：分离控制台
        kwargs["creationflags"] = (subprocess.DETACHED_PROCESS
                                   | subprocess.CREATE_NEW_PROCESS_GROUP)
    try:
        subprocess.Popen([target, str(ROOT / "main.py")], cwd=str(ROOT),
                         close_fds=True, **kwargs)
        say("已在后台启动（无控制台窗口）。")
        say("运行日志: data\\logs\\app.log；如需控制台实时日志可运行: python main.py")
        return 0
    except Exception as e:
        say("[错误] 启动失败: %s" % e)
        return 1


def handle_running_instance() -> bool:
    """已有实例在跑 → 请它把主窗口调到最前，返回 True（调用方静默退出）。

    为什么放在依赖检查**之前**、且一句提示都不打：用户双击快捷方式想要的是
    "窗口出来"。既然已经有实例在跑，就没依赖要装、也没内容要说——连
    "正在启动…"都不该闪一下（旧行为还会弹一个"已在运行"的对话框挡在前面）。

    activate() 只是"尽力而为"：旧版本实例没装监听器、或窗口还没创建时叫不动，
    但**无论如何都不能再开一份**，所以只看 is_running() 的结果。
    """
    try:
        from kernel.single_instance import activate, is_running
    except Exception:
        return False
    try:
        if not is_running():
            return False
    except Exception:
        return False
    try:
        activate()
    except Exception:
        pass
    return True


def autostart(action: str) -> int:
    """开机自启动管理：on / off / status。"""
    from plugins.autostart import service as au
    if DRY:
        say("[干跑] autostart %s（不写注册表）当前=%s 命令=%s"
            % (action, au.status() if au._writable() else "n/a", au.command()))
        return 0
    if action == "on":
        ok, msg = au.enable()
    elif action == "off":
        ok, msg = au.disable()
    else:
        say("开机自启动: " + ("已开启" if au.status() else "未开启"))
        say("自启动命令: " + au.command())
        return 0
    say(("成功：" if ok else "失败：") + msg)
    return 0 if ok else 1


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "start"
    if sys.version_info < (3, 10):
        say("[错误] 需要 Python 3.10+，当前 %s" % sys.version.split()[0])
        return 1
    if mode == "install":
        return 0 if install_deps() else 1
    if mode == "autostart":
        return autostart(sys.argv[2] if len(sys.argv) > 2 else "status")
    # start：已在运行 → 唤起已有窗口后静默退出（干跑模式只看不启动，跳过）
    if not DRY and handle_running_instance():
        return 0
    if not have_deps():
        say("[提示] 首次运行：正在安装依赖，请稍候…")
        if not install_deps():
            return 1
    if not have_chromium():
        say("[提示] 正在安装浏览器内核…")
        if DRY:
            say("[干跑] 将执行: playwright install chromium")
        else:
            subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"])
    say("正在启动 超星学习通 作业自动化…")
    return launch_gui()


if __name__ == "__main__":
    sys.exit(main())
