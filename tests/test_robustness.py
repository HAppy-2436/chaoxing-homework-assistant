# -*- coding: utf-8 -*-
"""P2-9 离线测试：杂项健壮性。

A. classifier：词边界 / 加权评分 / 泛词降权 / 手动改类型优先；
B. browser：save_session 返回结果 / init-script 幂等 / quit 防进程残留 / 截图放行图片；
C. ssh：run 断线重连一次 / sftp finally 关闭；
D. GUI：右键手动改类型并持久化。
"""
from __future__ import annotations
import os
import sys
import json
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
    tmp = ROOT / "tests" / "_tmp_robust"
    tmp.mkdir(exist_ok=True)

    print("== A. classifier（词边界/加权/降权/手动） ==")
    from plugins.classifier.service import Classifier
    from kernel.models import Task, TaskType
    c = Classifier()
    check("强词命中 EXAM", c.classify_title("期末考试一") == TaskType.EXAM)
    check("英文词边界（examination 不算 exam）",
          c.classify_title("examination practice") == TaskType.UNKNOWN,
          c.classify_title("examination practice").value)
    check("英文整词命中", c.classify_title("final exam 练习") == TaskType.EXAM)
    check("加权：实验报告上传 → LAB_REPORT",
          c.classify_title("实验报告上传") == TaskType.LAB_REPORT,
          c.classify_title("实验报告上传").value)
    check("泛词降权：仅『图片』不定类",
          c.classify_title("第一章 图片素材") == TaskType.UNKNOWN,
          c.classify_title("第一章 图片素材").value)
    check("强词不受泛词干扰", c.classify_title("第三章 简答题") == TaskType.SUBJECTIVE)
    t = Task(task_id="X", title="随便什么", extra={"manual_type": "exam"})
    check("手动类型优先", c.classify_task(t) == TaskType.EXAM)
    t2 = Task(task_id="Y", title="期末考试二")
    check("无手动标记走自动", c.classify_task(t2) == TaskType.EXAM)

    print("== B. browser ==")
    import plugins.browser_session.service as _br_shim
    import plugins.browser_session.service as br   # 实现所在模块：DATA_DIR 可补丁
    assert br.Browser is _br_shim.Browser

    class FakeCtx:
        def __init__(self):
            self.init_scripts = []
            self.routes = []
            self.unroutes = []
            self.closed = False
            self.pages = []

        def cookies(self):
            return []

        def add_init_script(self, js):
            self.init_scripts.append(js)

        def route(self, pattern, handler):
            self.routes.append((pattern, handler))

        def unroute(self, pattern, handler=None):
            self.unroutes.append((pattern, handler))

        def close(self):
            self.closed = True

    class FakePage:
        def __init__(self):
            self.shots = []

        def evaluate(self, js):
            return None

        def wait_for_load_state(self, *a, **k):
            pass

        def screenshot(self, path=None, **k):
            self.shots.append(path)

    class FakePW:
        def __init__(self):
            self.stopped = False

        def stop(self):
            self.stopped = True

    orig_dir = br.DATA_DIR
    br.DATA_DIR = tmp / "bdata"
    br.DATA_DIR.mkdir(exist_ok=True)
    try:
        b = br.Browser({"headless": True})
        ctx = FakeCtx()
        b._ctx = ctx
        b.page = FakePage()
        ok, err = b.save_session()
        check("save_session 成功返回 (True, '')", ok is True and err == "", repr((ok, err)))
        # init-script 幂等
        cache = br.DATA_DIR / "cache"
        cache.mkdir(parents=True, exist_ok=True)
        (cache / "session.json").write_text(json.dumps({
            "cookies": [], "storage": {"https://x.com": {"local": {"k": "v"}, "session": {}}}}),
            encoding="utf-8")
        b.load_session()
        b.load_session()
        check("init-script 幂等（两次加载只加一次）", len(ctx.init_scripts) == 1,
              str(len(ctx.init_scripts)))
        # 截图放行图片
        b._media_blocked = True
        b._route_fn = lambda r: None
        ctx.routes.clear()
        ctx.unroutes.clear()
        p = b.screenshot("shot_test")
        check("截图成功", p is not None and b.page.shots)
        check("截图前放行图片（unroute+route）",
              len(ctx.unroutes) >= 1 and len(ctx.routes) >= 2,
              repr((len(ctx.unroutes), len(ctx.routes))))
        # quit 防进程残留：ctx.close 抛错也要 stop
        class BoomCtx(FakeCtx):
            def close(self):
                raise RuntimeError("ctx-close-boom")
        b2 = br.Browser({})
        b2._ctx = BoomCtx()
        b2._pw = FakePW()
        b2.quit()
        check("ctx.close 失败仍 stop playwright", b2._pw.stopped)
        # save_session 失败返回 (False, msg)
        blocker = tmp / "blocker"
        blocker.write_text("x", encoding="utf-8")
        br.DATA_DIR = blocker   # 同名文件占住目录 → 写 session.json 必失败
        b3 = br.Browser({})
        b3._ctx = FakeCtx()
        ok, err = b3.save_session()
        check("save_session 失败返回 (False, err)", (not ok) and bool(err), repr((ok, err)))
    finally:
        br.DATA_DIR = orig_dir

    print("== C. ssh ==")
    from plugins.ssh.service import SSHClient

    class BoomSftp:
        def __init__(self):
            self.closed = False

        def put(self, *a):
            raise RuntimeError("put-boom")

        def get(self, *a):
            raise RuntimeError("get-boom")

        def close(self):
            self.closed = True

    class FakeSSH:
        def __init__(self, fail_first=False):
            self.fail_first = fail_first
            self.exec_calls = 0
            self.sftp = BoomSftp()

        def exec_command(self, cmd, timeout=0):
            self.exec_calls += 1
            if self.fail_first and self.exec_calls == 1:
                raise RuntimeError("conn-lost")
            raise AssertionError("should not reach")

        def open_sftp(self):
            return self.sftp

        def close(self):
            pass

    cli = SSHClient("h", 22, "u")
    calls = {"n": 0}
    fake = FakeSSH(fail_first=True)

    def fake_connect():
        calls["n"] += 1
        return fake
    cli._connect = fake_connect
    try:
        cli.run("ls")
    except AssertionError:
        pass   # 第二次 exec 到达了 exec_command → 重连成功
    except Exception as e:
        pass
    check("run 断线重连一次", calls["n"] == 2 and fake.exec_calls == 2,
          repr((calls["n"], fake.exec_calls)))
    cli2 = SSHClient("h", 22, "u")
    cli2._connect = lambda: fake
    try:
        cli2.upload("a", "b")
    except RuntimeError:
        pass
    check("upload 失败也关 sftp", fake.sftp.closed)
    fake.sftp.closed = False
    try:
        cli2.download("a", "b")
    except RuntimeError:
        pass
    check("download 失败也关 sftp", fake.sftp.closed)

    print("== D. GUI 手动改类型 ==")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QInputDialog
    from ui.main_window import MainWindow
    from backend import HomeworkAPI

    app = QApplication.instance() or QApplication([])

    class FakeDB:
        def __init__(self):
            self.upserts = []

        def upsert_task(self, row, only=None):
            self.upserts.append((row, only))

        def list_tasks(self):
            return []

    class StubCtrl:
        def __init__(self):
            self.d = {}
            self.db = FakeDB()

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
                    pass

                def save(s):
                    return True
            self.cfg = C(self.d)
            self.llm = type("L", (), {"ready": False})()

        def start_status_watch(self):
            pass

        def is_busy(self):
            return False

        def job_status(self):
            return {"busy": False, "label": "", "progress": "", "queued": 0}

        def task_progress(self, tid):
            return (0, 0)

    _stub = StubCtrl()
    win = MainWindow(HomeworkAPI(_stub))
    app.processEvents()
    task = Task(task_id="T9", course_name="课", title="某作业")
    win._tasks = [task]
    win._reload_table()
    orig_get = QInputDialog.getItem
    QInputDialog.getItem = staticmethod(
        lambda *a, **k: (next((x for x in a[3] if "考" in x), a[3][0]), True))
    try:
        win._change_task_type(task)
    finally:
        QInputDialog.getItem = orig_get
    check("手动改类型生效", task.task_type == TaskType.EXAM, task.task_type.value)
    check("extra 持久化 manual_type", task.extra.get("manual_type") == "exam",
          repr(task.extra))
    check("写入数据库", any(r.get("task_id") == "T9" for r, _o in _stub.db.upserts),
          repr(_stub.db.upserts))

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
