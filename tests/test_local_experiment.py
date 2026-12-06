# -*- coding: utf-8 -*-
"""本机协议层实验回归（真抓包 + 真 Wireshark 截图）。

A. 检测：无 Wireshark/tshark → 明确报错（提示安装）；
B. 分析输出组装：抓包统计/三次握手/HTTP GET 段齐全（字段为 tshark 真实输出）；
C. controller.run_local_experiment：真实输出→server_output、截图→result_shots（自动进报告）、
   pcap 路径入库；GUI 入口触发 finish（下一步：生成报告）。
"""
from __future__ import annotations
import os
import sys
import threading
import pathlib
import tempfile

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
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="locexp_"))
    import plugins.local_exp.service as le

    print("== A. 检测与缺依赖报错 ==")
    old_dirs, old_which = le._WS_DIRS, le.shutil.which
    le._WS_DIRS = []
    le.shutil.which = lambda name: ""
    check("无 Wireshark → (空, 空)", le.find_wireshark() == ("", ""))
    r = le.run_protocol_experiment(str(tmp / "d1"))
    check("缺 tshark 明确报错（含安装指引）",
          not r["ok"] and "tshark" in r["error"] and "wireshark.org" in r["error"], r)
    le._WS_DIRS, le.shutil.which = old_dirs, old_which

    print("== B. 分析输出组装（tshark 真实字段）==")
    old_run = le._run
    calls = []

    def fake_run(cmd, timeout=60):
        calls.append(" ".join(str(x) for x in cmd))
        return "real field output for: " + str(cmd[0]) + " " + str(cmd[-1] if cmd else "")
    le._run = fake_run
    text = le._compose_analysis(str(tmp / "x.pcap"), "tshark", "wget http://www.baidu.com")
    le._run = old_run
    check("含抓包统计段", "packet count" in text, text[:80])
    check("含三次握手段（真实 MAC/IP/端口）", "TCP handshake" in text and "real MAC" in text)
    check("含 HTTP GET 逐层段", "HTTP GET" in text)
    check("含触发命令记录", "wget http://www.baidu.com" in text)
    check("调用 tshark 分析（-r pcap）", any("-r" in c for c in calls), calls[:2])

    print("== B2. 自动多张真截图（显示过滤器分镜）==")
    cmds, kills, popen_kwargs = [], [], []

    class FakeProc:
        def terminate(self):
            kills.append(1)

        def wait(self, timeout=5):
            return 0
    old_popen, old_sleep, old_grab = le.subprocess.Popen, le.time.sleep, le._grab_shot

    def fake_popen(cmd, **kw):
        popen_kwargs.append(kw)
        return (cmds.append(list(cmd)) or FakeProc())
    le.subprocess.Popen = fake_popen
    le.time.sleep = lambda s: None

    def fake_grab(p, bbox=None):
        pathlib.Path(p).write_bytes(b"\x89PNG\r\n\x1a\nfake")
        kills.append(("grab_bbox", bbox))
        return True
    le._grab_shot = fake_grab
    import os as _os
    _os.makedirs(str(tmp / "shots"), exist_ok=True)
    (tmp / "shots" / "capture.pcap").write_bytes(b"pcap")
    sh = le._capture_wireshark_shots("wireshark.exe", str(tmp / "shots" / "capture.pcap"),
                                     str(tmp / "shots"))
    le.subprocess.Popen, le.time.sleep, le._grab_shot = old_popen, old_sleep, old_grab
    check("自动截 3 张", len(sh) == 3, sh)
    check("分镜：全量/三次握手/HTTP GET",
          [pathlib.Path(x).name for x in sh]
          == ["wireshark_1_overview.png", "wireshark_2_handshake.png", "wireshark_3_http.png"], sh)
    check("用显示过滤器打开（-Y）",
          any("-Y" in c for c in cmds) and any("tcp.flags.syn==1" in c for c in cmds)
          and any("http.request" in c for c in cmds), cmds)
    check("每张截完关闭实例（不残留进程）", sum(1 for k in kills if k == 1) == 3, kills)
    check("后台进程无窗（终端不弹出来遮截图）",
          hasattr(le, "_NO_WINDOW")
          and le._NO_WINDOW == getattr(le.subprocess, "CREATE_NO_WINDOW", 0))
    check("窗口级截屏（无窗口退化全屏，不炸）",
          le._window_rect_for_pid(0) is None and len([k for k in kills if isinstance(k, tuple)]) == 3,
          kills)

    print("== C. controller + GUI 接线 ==")
    from plugins.controller.service import Controller
    from kernel.models import Task
    png = tmp / "shot.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 20)
    s2 = tmp / "s2.png"
    s2.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x01" * 20)   # 内容不同（去重不误伤）
    s3 = tmp / "s3.png"
    s3.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x02" * 20)

    def fake_exp(out_dir):
        return {"ok": True, "text": "=== EXPERIMENT DONE ===\nreal data",
                "shots": [str(png), str(s2), str(s3)],
                "pcap": str(tmp / "capture.pcap"), "error": ""}
    le.run_protocol_experiment = fake_exp
    ctrl = Controller()
    spy_calls = []
    _orig_up = ctrl.db.upsert_task

    def spy_up(t, only=None):
        spy_calls.append(t)
        return _orig_up(t, only=only)
    ctrl.db.upsert_task = spy_up
    t = Task(task_id="LE1", title="计算机网络实践第一次(Protocol Layer) 实践报告",
             course_name="计算机网络实践")
    ctrl.tasks = [t]
    box = wait_result(ctrl, lambda on_done: ctrl.run_local_experiment("LE1", on_done=on_done))
    check("运行成功", box.get("ok") is True, box)
    check("真实输出→server_output（报告引用）",
          "本机真实验" in (t.extra.get("server_output") or "")
          and "real data" in (t.extra.get("server_output") or ""), t.extra.get("server_output"))
    check("多张截图→result_shots（自动插报告）",
          (t.extra.get("result_shots") or [])[:1] == [str(png)]
          and len(t.extra.get("result_shots") or []) == 3, t.extra.get("result_shots"))
    check("pcap 路径入库", t.extra.get("local_pcap", "").endswith("capture.pcap"), t.extra)
    check("实验名入库", "本机" in t.extra.get("server_experiment", ""), t.extra)
    check("extra 持久化写库（刷新/重启不丢图）",
          any("result_shots" in (c.get("extra") or {}) for c in spy_calls), spy_calls[-2:])

    # GUI 入口：_on_local_experiment 触发 finish（下一步：生成报告）
    from ui.main_window import MainWindow
    from backend import HomeworkAPI

    class Bus:
        def __init__(self):
            self.log = type("S", (), {"emit": lambda self2, *a: None})()
            self.status = self.log
            self.done = self.log
            self.finish = type("S", (), {"emit": lambda self2, *a: calls.append(("finish", a))})()
            self.refresh = self.log
    mw = MainWindow.__new__(MainWindow)
    mw.api = HomeworkAPI(ctrl)
    mw.bus = Bus()
    logs = []
    mw._append_log = lambda m: logs.append(str(m))
    mw._job_start = lambda m: None
    mw._job_end = lambda *a: None
    mw._current_task = lambda: t
    mw._on_report = lambda *a, **k: None
    ctrl.run_local_experiment = lambda task_id, log=None, on_done=None: \
        on_done(True, {"shots": [str(png), str(tmp / "s2.png"), str(tmp / "s3.png")], "pcap": "x"})
    mw._on_local_experiment()
    check("GUI 入口触发『下一步：生成报告』",
          any(x[0] == "finish" and "生成报告" in str(x[1]) for x in calls if isinstance(x, tuple)),
          calls[-3:])
    check("完成弹窗保留『结果截图/关联材料』上传提示",
          any("结果截图" in str(x[1]) for x in calls if isinstance(x, tuple)), calls[-3:])
    ctrl.shutdown()

    print("== I. 空白截图剔除（假证据不出门）==")
    from PIL import Image
    import tempfile as _tf
    _tmpd = _tf.mkdtemp(prefix="shotblank_")
    blank = os.path.join(_tmpd, "blank.png")
    Image.new("RGB", (240, 160), (250, 250, 250)).save(blank)
    content = os.path.join(_tmpd, "content.png")
    img = Image.new("RGB", (240, 160), (250, 250, 250))
    for x in range(0, 240, 6):
        for y in range(0, 160, 6):
            img.putpixel((x, y), (x % 255, y % 255, (x * y) % 255))
    img.save(content)
    check("空白图→判定剔除", le._shot_is_blank(blank) is True)
    check("有内容图→保留", le._shot_is_blank(content) is False)
    check("文件不存在不炸", le._shot_is_blank(os.path.join(_tmpd, "no.png")) is False)

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
