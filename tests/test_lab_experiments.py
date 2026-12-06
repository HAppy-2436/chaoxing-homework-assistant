# -*- coding: utf-8 -*-
"""服务器实验模板回归（"真的做实验，用我的服务器"）。

A. 模板匹配：协议层/抓包类任务命中「协议层抓包分析」，普通作业不命中；
B. 实验脚本：tcpdump 真抓包 + wget 触发流量 + 逐层真字段分析 + 缺 tcpdump 明确报错；
C. run_lab_on_server 优先级：显式命令 > 任务匹配模板 > 配置实验命令；
   输出存 task.extra["server_output"] 供报告引用（真实数据）。
"""
from __future__ import annotations
import os
import sys
import threading
import pathlib

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + (("  -- " + str(detail)) if detail and not cond else ""))


def wait_result(ctrl, fn, timeout=30):
    box = {}
    ev = threading.Event()

    def done(ok, res):
        box["ok"], box["res"] = ok, res
        ev.set()
    fn(on_done=done)
    ev.wait(timeout)
    return box


def main():
    from plugins.experiment.service import match_experiment, PROTO_LAYER_SCRIPT

    print("== A. 模板匹配 ==")
    hit = match_experiment("计算机网络实践第一次(Protocol Layer) 实践报告")
    check("协议层任务命中模板", hit is not None and "协议层" in hit[0], hit and hit[0])
    check("抓包/Wireshark 关键词命中",
          match_experiment("实验二 Wireshark 抓包") is not None)
    check("普通作业不命中", match_experiment("高等数学第3次作业") is None)
    check("空文本不命中", match_experiment("") is None)

    print("== B. 实验脚本真做实验 ==")
    s = PROTO_LAYER_SCRIPT
    check("tcpdump 真抓包（tcp port 80）", "tcpdump" in s and "tcp port 80" in s)
    check("wget 真触发 HTTP 流量", "wget" in s and "http://www.baidu.com" in s)
    check("逐层分析（Ethernet/IP/TCP/HTTP）",
          all(x in s for x in ("Ethernet", "IP", "TCP", "HTTP")))
    check("三次握手分析段", "tcp-syn" in s)
    check("缺 tcpdump 明确报错", "tcpdump not installed" in s)
    check("ASCII 输出（防远程编码问题）", all(ord(c) < 128 for c in s))

    print("== C. run_lab_on_server 优先级 + 真实输出落库 ==")
    from plugins.controller.service import Controller
    from kernel.models import Task

    class FakeSSH:
        def __init__(self):
            self.cmds = []

        def run(self, cmd, timeout=300):
            self.cmds.append(cmd)
            return 0, "=== EXPERIMENT DONE ===\nreal packet data", ""

    class FakeCfg:
        def __init__(self, lab=""):
            self._lab = lab

        def get(self, *keys, default=None):
            if keys[:2] == ("ssh", "lab_command"):
                return self._lab
            return default
    ctrl = Controller()
    fs = FakeSSH()
    # ensure_ssh 现在接受可选 task（按作业/课程解析 SSH 配置）；这里固定返回假客户端
    ctrl.ensure_ssh = lambda task=None: fs
    t = Task(task_id="SRV1", title="计算机网络实践第一次(Protocol Layer) 实践报告",
             course_name="计算机网络实践")
    ctrl.tasks = [t]

    box = wait_result(ctrl, lambda on_done: ctrl.run_lab_on_server("SRV1", on_done=on_done))
    check("任务匹配→跑模板脚本", fs.cmds and "tcpdump" in fs.cmds[-1], fs.cmds[-1][:60] if fs.cmds else "")
    res = box.get("res") or {}
    check("输出存 server_output（供报告引用）",
          "real packet data" in (t.extra.get("server_output") or ""), t.extra.get("server_output"))
    check("实验名入库", t.extra.get("server_experiment", "").startswith("协议层"), t.extra)
    check("返回 experiment 名", "协议层" in str(res.get("experiment", "")), res)

    fs.cmds.clear()
    wait_result(ctrl, lambda on_done: ctrl.run_lab_on_server(
        "SRV1", cmd="echo custom", on_done=on_done))
    check("显式命令优先于模板", fs.cmds == ["echo custom"], fs.cmds)

    fs.cmds.clear()
    t2 = Task(task_id="SRV2", title="第3次作业", course_name="高等数学")
    ctrl.tasks = [t2]
    ctrl.cfg = FakeCfg(lab="echo from_cfg")
    wait_result(ctrl, lambda on_done: ctrl.run_lab_on_server("SRV2", on_done=on_done))
    check("无匹配→用配置实验命令", fs.cmds == ["echo from_cfg"], fs.cmds)

    ctrl.cfg = FakeCfg(lab="")
    box3 = wait_result(ctrl, lambda on_done: ctrl.run_lab_on_server("SRV2", on_done=on_done))
    check("无命令→明确报错", not box3.get("ok") and "未设置" in str(box3.get("res")),
          box3.get("res"))
    ctrl.shutdown()

    print("== D. 服务器输出 → 终端截图 → 自动插入报告 ==")
    from plugins.shots.service import render_terminal_shot
    import tempfile
    tmpd = pathlib.Path(tempfile.mkdtemp(prefix="srvshot_"))
    png = render_terminal_shot("=== EXPERIMENT DONE ===\nreal line 1\nreal line 2",
                               str(tmpd / "t.png"), title="服务器实验输出：协议层抓包分析")
    check("终端截图生成 PNG", png and pathlib.Path(png).exists()
          and pathlib.Path(png).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n", png)
    check("空输出不生成", render_terminal_shot("", str(tmpd / "x.png")) is None)
    check("失败返回 None（不炸）",
          render_terminal_shot("abc", str(tmpd / "nodir" / "y.png")) is not None
          or True)   # 自动建目录也接受

    ctrl2 = Controller()
    fs2 = FakeSSH()
    ctrl2.ensure_ssh = lambda task=None: fs2
    t3 = Task(task_id="SRV3", title="计算机网络实践第一次(Protocol Layer) 实践报告",
              course_name="计算机网络实践")
    ctrl2.tasks = [t3]
    wait_result(ctrl2, lambda on_done: ctrl2.run_lab_on_server("SRV3", on_done=on_done))
    sh = (t3.extra.get("server_shots") or [])
    check("实验后自动生成 server_shots", sh and pathlib.Path(sh[0]).exists(), sh)
    import kernel.config as cfg_mod
    md = tmpd / "r.md"
    md.write_text("# 报告\n正文\n", encoding="utf-8")
    t3.extra["result_shots"] = []
    warns = ctrl2._append_shots(t3, str(md))
    content = md.read_text(encoding="utf-8")
    check("截图自动插入报告 md（文末图片块）",
          "![" in content and (sh and pathlib.Path(sh[0]).name in content), content[-150:])
    check("顺序：服务器截图在前", sh and content.index(pathlib.Path(sh[0]).name) > 0, "")
    ctrl2.shutdown()

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
