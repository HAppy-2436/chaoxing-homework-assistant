# -*- coding: utf-8 -*-
"""P2-8 离线测试：日志与可观测性（诊断包）。

A. 配置脱敏（password/api_key/secret/token → ***，其余保留）；
B. 诊断包 zip：logs(含轮转) + config.redacted.yaml + tasks.json + env.txt；
C. 同秒两次不覆盖；D. 后台异常留痕（worker 出错写日志）；E. GUI 导出入口。
"""
from __future__ import annotations
import os
import sys
import json
import time
import zipfile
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


class FakeDB:
    def list_tasks(self):
        from kernel.models import Task
        return [Task(task_id="T1", course_name="高数", title="作业A")]


def main():
    tmp = ROOT / "tests" / "_tmp_diag"
    tmp.mkdir(exist_ok=True)

    print("== A. 配置脱敏 ==")
    import plugins.diagnostics.service as diag
    cfg_text = ("llm:\n  base_url: https://api.x.com/v1\n  api_key: sk-TEST\n"
                "account:\n  username: user1\n  password: TESTPASS456\n"
                "ssh:\n  password: SSHPASS789\n  host: example.com\n"
                "token: TOKVAL\n")
    red = diag.redact_config(cfg_text)
    check("api_key 脱敏", "sk-TEST" not in red and "api_key: ***" in red, red)
    check("password 脱敏", "TESTPASS456" not in red and "SSHPASS789" not in red, red)
    check("token 脱敏", "TOKVAL" not in red, red)
    check("非敏感项保留", "https://api.x.com/v1" in red and "user1" in red
          and "example.com" in red, red)

    print("== B/C. 诊断包 ==")
    logdir = tmp / "logs"
    logdir.mkdir(exist_ok=True)
    (logdir / "app.log").write_text("日志行1\n出错行\n", encoding="utf-8")
    (logdir / "app.log.1").write_text("旧日志\n", encoding="utf-8")
    cfgp = tmp / "config.yaml"
    cfgp.write_text(cfg_text, encoding="utf-8")
    orig_log, orig_cfg = diag.LOG_DIR, diag.CONFIG_PATH
    diag.LOG_DIR, diag.CONFIG_PATH = logdir, cfgp
    try:
        ok, path, err = diag.build_diag_bundle(out_dir=tmp / "out", db=FakeDB())
        check("诊断包生成", ok and pathlib.Path(path).exists(), err)
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            check("含日志与轮转", "logs/app.log" in names and "logs/app.log.1" in names,
                  repr(names))
            check("含脱敏配置", "config.redacted.yaml" in names)
            zr = z.read("config.redacted.yaml").decode("utf-8")
            check("包内配置无明文密码", "TESTPASS456" not in zr and "sk-TEST" not in zr,
                  zr)
            tj = json.loads(z.read("tasks.json").decode("utf-8"))
            check("含任务快照", tj and tj[0].get("title") == "作业A", repr(tj))
            check("含运行环境", "env.txt" in names)
        ok2, path2, err2 = diag.build_diag_bundle(out_dir=tmp / "out", db=None)
        check("同秒两次不覆盖", ok2 and path2 != path, repr((path, path2)))
    finally:
        diag.LOG_DIR, diag.CONFIG_PATH = orig_log, orig_cfg

    print("== D. 后台异常留痕 ==")
    from plugins.controller.service import Controller
    ctrl = Controller.__new__(Controller)
    from kernel.jobs import JobQueue
    ctrl._jobs = JobQueue(name="diag", on_error=ctrl._append_event_log)
    ev_log = tmp / "worker.log"

    class Ev:
        def __init__(self):
            self.lines = []

        def append(self, msg, level="info"):
            self.lines.append((level, msg))
    ctrl._event_log = Ev()

    def boom():
        raise RuntimeError("worker-boom-xyz")
    boom._job_name = "测试任务"
    ctrl._jobs.submit(boom, None, "测试任务")
    ctrl._jobs.submit(boom, None, "测试任务2")
    ctrl._jobs.submit(lambda: None, None, "ok")   # 排在同队列，等待全部跑完
    time.sleep(0.5)
    joined = "\n".join(m for _lv, m in ctrl._event_log.lines)
    check("worker 异常写日志", "worker-boom-xyz" in joined and "后台任务出错" in joined, joined)
    check("日志带 traceback 线索", "Traceback" in joined or "RuntimeError" in joined, joined)

    print("== E. GUI 导出入口 ==")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox, QMenu
    from ui.main_window import MainWindow
    from backend import HomeworkAPI

    app = QApplication.instance() or QApplication([])

    class StubCtrl:
        def __init__(self):
            self.d = {}

            class C:
                def __init__(s, d):
                    s.d = d

                def get(s, *k, default=None):
                    v = s.d
                    for kk in k:
                        if not isinstance(v, dict) or kk not in v:
                            return default
                        v = v[kk]
                    return v

                def set(s, *kv):
                    *ks, val = kv
                    v = s.d
                    for kk in ks[:-1]:
                        v = v.setdefault(kk, {})
                    v[ks[-1]] = val

                def save(s):
                    return True
            self.cfg = C(self.d)
            self.llm = type("L", (), {"ready": False})()
            self.db = None

        def start_status_watch(self):
            pass

        def is_busy(self):
            return False

        def job_status(self):
            return {"busy": False, "label": "", "progress": "", "queued": 0}

        def task_progress(self, tid):
            return (0, 0)
    win = MainWindow(HomeworkAPI(StubCtrl()))
    app.processEvents()
    # 改版：帮助段不再重复放一份 ——「导出诊断包」由 diagnostics 插件贡献到「插件 ▸」，
    # 一个功能只留一个入口（审计发现的字面重复就是这么来的）。
    texts = [a.text() for a in win.top_menu().actions() if not a.isSeparator()]
    check("帮助段不再重复放导出诊断包",
          not any(t == "导出诊断包…" for t in texts), repr(texts))
    # 这个用例的 StubCtrl 没有插件宿主，所以「插件 ▸」里只有插件管理…；
    # 「导出诊断包」由 diagnostics 插件贡献，只有真宿主才出现（test_plugin_menu 覆盖）。
    _pm = getattr(win, "_plugin_menu", None)
    _pm_texts = [a.text() for a in _pm.actions() if not a.isSeparator()] if _pm else []
    check("「插件 ▸」存在且含插件管理…（无宿主时无贡献命令）",
          any("插件管理" in t for t in _pm_texts), repr(_pm_texts))
    diag.LOG_DIR, diag.CONFIG_PATH = logdir, cfgp
    orig_info, orig_warn = QMessageBox.information, QMessageBox.warning
    shown = []
    QMessageBox.information = staticmethod(lambda *a, **k: shown.append(a))
    QMessageBox.warning = staticmethod(lambda *a, **k: shown.append(a))
    try:
        win._export_diagnostics()
        check("GUI 导出成功提示", any("诊断包已生成" in str(a[1]) for a in shown), repr(shown))
    finally:
        QMessageBox.information, QMessageBox.warning = orig_info, orig_warn
        diag.LOG_DIR, diag.CONFIG_PATH = orig_log, orig_cfg

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
