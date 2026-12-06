# -*- coding: utf-8 -*-
"""启动脚本编码回归（教训固化）：.bat 必须纯 ASCII，中文提示由 bootstrap.py 输出。

cmd 在中文 Windows 按 GBK 解析批处理，UTF-8 中文字节会撕裂引号/括号，
导致 'xxx' is not recognized 一类碎裂错误——本测试锁死该约束。

A. 启动.bat / 安装依赖.bat 纯 ASCII 且只调用 bootstrap.py；
B. cmd /c 干跑（DSH_BOOTSTRAP_DRY=1）解析干净、退出 0、无碎裂报错；
C. bootstrap.py 干跑直接可用。
"""
from __future__ import annotations
import os
import sys
import subprocess
import pathlib

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


def main():
    print("== A. .bat 纯 ASCII ==")
    for name in ("启动.bat", "安装依赖.bat"):
        data = (ROOT / name).read_bytes()
        try:
            data.decode("ascii")
            ok_ascii = True
        except UnicodeDecodeError:
            ok_ascii = False
        check(name + " 纯 ASCII（无非 ASCII 字节）", ok_ascii)
        txt = data.decode("ascii", "replace")
        check(name + " 只调用 bootstrap.py", "bootstrap.py" in txt, txt[:120])

    print("== B. cmd /c 干跑解析干净 ==")
    env = dict(os.environ, DSH_BOOTSTRAP_DRY="1")
    for name, want in (("启动.bat", "pythonw main.py"),
                       ("安装依赖.bat", "requirements")):
        r = subprocess.run(["cmd", "/c", str(ROOT / name)], capture_output=True,
                           env=env, cwd=str(ROOT), timeout=120)
        out = (r.stdout or b"").decode("gbk", "replace") + \
              (r.stderr or b"").decode("gbk", "replace")
        check(name + " 退出 0", r.returncode == 0, "rc=%s out=%s" % (r.returncode, out[:200]))
        check(name + " 无解析碎裂报错", "is not recognized" not in out
              and "syntax is incorrect" not in out, out[:200])
        check(name + " 到达 bootstrap 干跑", want in out, out[:200])

    print("== C. bootstrap.py 直接干跑 ==")
    r = subprocess.run([sys.executable, str(ROOT / "bootstrap.py"), "install"],
                       capture_output=True, env=env, cwd=str(ROOT), timeout=120)
    # 解码：bootstrap 现在把 stdout 切成 UTF-8（以修中文乱码），
    # 但老终端/老版本可能是 GBK。按"哪种能解出中文就用哪种"来判，
    # 而不是写死 GBK——写死会让"编码已修好"反而被误判为失败。
    raw = r.stdout or b""
    out = ""
    for enc in ("utf-8", "gbk"):
        try:
            cand = raw.decode(enc)
        except Exception:
            continue
        if "干跑" in cand or enc == "utf-8":
            out = cand
            if "干跑" in cand:
                break
    check("bootstrap install 干跑退出 0", r.returncode == 0, out[:200])
    check("bootstrap 干跑有说明", "干跑" in out, out[:200])

    print("== D. requirements.txt pip 安全（BOM→locale 的教训） ==")
    req = (ROOT / "requirements.txt").read_bytes()
    bom_utf8 = req.startswith(b"\xef\xbb\xbf")
    try:
        req.decode("ascii")
        req_ok = True
    except UnicodeDecodeError:
        req_ok = bom_utf8   # 非 ASCII 时必须带 UTF-8 BOM（pip 才认）
    check("requirements.txt 纯 ASCII 或 UTF-8-BOM", req_ok)
    # sanitize：任何编码进来，出去都必须纯 ASCII 且保留包行
    from bootstrap import sanitize_requirements
    tmpd = ROOT / "tests" / "_tmp_req"
    tmpd.mkdir(exist_ok=True)
    for enc, label in (("utf-8", "utf-8中文注释"), ("gb18030", "gbk中文注释")):
        src = tmpd / ("req_" + label + ".txt")
        src.write_bytes(("== 超星依赖 ==\nplaywright>=1.40  # 浏览器\n# 图像处理\nPillow>=10.0\n"
                         ).encode(enc))
        dst = tmpd / ("out_" + label + ".txt")
        note = sanitize_requirements(src, dst)
        out_b = dst.read_bytes()
        try:
            out_b.decode("ascii")
            pure = True
        except UnicodeDecodeError:
            pure = False
        txt = out_b.decode("ascii", "replace")
        check("sanitize(%s) → 纯 ASCII" % label, pure, repr(out_b[:80]))
        check("sanitize(%s) 保留包行丢注释" % label,
              "playwright>=1.40" in txt and "Pillow>=10.0" in txt
              and "图像" not in txt and "超星" not in txt, txt)
        check("sanitize(%s) 回报原编码" % label, bool(note), note)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
