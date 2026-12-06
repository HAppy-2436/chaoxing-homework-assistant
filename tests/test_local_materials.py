# -*- coding: utf-8 -*-
"""P1 本地材料关联 + P3 结果页截图 离线测试。

A. attach_local_materials：docx/pptx/txt 解析入库（真实 Controller，异步 _run 等待）；
B. 坏文件/不存在文件逐项报告，不拖垮整体；材料/文件清单持久化到 app.db；
C. shot_result_page：截图归档进 task.extra["result_shots"]（FakeBrowser）；
D. 报告追加截图块（append_shots_to_md → md 含图片，转 docx 可内嵌）；
E. GUI 入口：「关联材料」按钮/右键可用，文件选择后走 attach。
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


def make_materials(tmp: pathlib.Path):
    files = {}
    try:
        from docx import Document
        p = tmp / "实验要求.docx"
        d = Document()
        d.add_paragraph("计算机网络实践第一次 Protocol Layer 实验要求")
        d.add_paragraph("请对照 PPT 完成分层结构实验并撰写报告。")
        d.save(str(p))
        files["docx"] = p
    except Exception:
        pass
    try:
        from pptx import Presentation
        p = tmp / "课件.pptx"
        prs = Presentation()
        s = prs.slides.add_slide(prs.slide_layouts[1])
        s.shapes.title.text = "Protocol Layer"
        prs.save(str(p))
        files["pptx"] = p
    except Exception:
        pass
    p = tmp / "补充.txt"
    p.write_text("思考题：为什么需要分层？", encoding="utf-8")
    files["txt"] = p
    bad = tmp / "坏文件.docx"
    bad.write_bytes(b"not a real docx")
    files["bad"] = bad
    return files


def main():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="mat_"))

    print("== A/B. attach_local_materials（真实 Controller）==")
    from plugins.controller.service import Controller
    from kernel.models import Task
    files = make_materials(tmp)
    ctrl = Controller()
    t = Task(task_id="MAT1", title="计算机网络实践第一次(Protocol Layer)",
             course_name="计算机网络实践", url="http://x/1")
    ctrl.tasks = [t]
    paths = [str(files[k]) for k in ("docx", "pptx", "txt", "bad")]
    paths.append(str(tmp / "不存在.docx"))
    box = wait_result(ctrl, lambda on_done: ctrl.attach_local_materials("MAT1", paths, on_done=on_done))
    res = box.get("res") if box.get("ok") else None
    check("attach 返回成功", bool(res), box)
    if res:
        det = {d["file"]: d for d in res.get("details", [])}
        check("docx 解析成功", det.get("实验要求.docx", {}).get("ok"), det.get("实验要求.docx"))
        if "pptx" in files:
            check("pptx 解析成功", det.get("课件.pptx", {}).get("ok"), det.get("课件.pptx"))
        check("txt 解析成功", det.get("补充.txt", {}).get("ok"), det.get("补充.txt"))
        check("坏文件逐项报告", det.get("坏文件.docx", {}).get("ok") is False,
              det.get("坏文件.docx"))
        check("不存在文件逐项报告", det.get("不存在.docx", {}).get("ok") is False,
              det.get("不存在.docx"))
        mats = (t.extra or {}).get("materials") or ""
        check("材料文本含 docx 内容", "Protocol Layer" in mats, mats[:120])
        check("材料文本含 txt 内容", "思考题" in mats)
        check("material_files 只记成功文件（失败/不存在不入列）",
              len((t.extra or {}).get("material_files") or []) == 3
              and all("坏文件" not in x and "不存在" not in x
                      for x in (t.extra or {}).get("material_files") or []),
              (t.extra or {}).get("material_files"))
        # 持久化：db 读回
        row = None
        try:
            row = ctrl.db.get_task("MAT1")
        except Exception:
            row = None
        check("材料已持久化到 db", bool(row) and "materials" in (row.get("extra") or {}),
              row)

    print("== C. shot_result_page（FakeBrowser）==")

    class FakePage:
        def __init__(self):
            self.gone = None

        def goto(self, url, **kw):
            self.gone = url

    class FakeBrowser:
        def __init__(self, png: pathlib.Path):
            self.page = FakePage()
            self._png = png
            self.shot_name = ""

        def screenshot(self, name):
            self.shot_name = name
            return self._png
    png = tmp / "shot.png"
    import base64 as _b64
    png.write_bytes(_b64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="))
    fb = FakeBrowser(png)
    ctrl.browser = fb
    ctrl.ensure_browser = lambda *a, **k: None
    box = wait_result(ctrl, lambda on_done: ctrl.shot_result_page("MAT1", "", on_done=on_done))
    res = box.get("res") if box.get("ok") else None
    check("shot_result_page 成功", bool(res) and res.get("ok"), box)
    check("截图前打开任务页", fb.page.gone == "http://x/1", fb.page.gone)
    shots = (t.extra or {}).get("result_shots") or []
    check("截图记入 result_shots", str(png) in shots, shots)

    print("== D. 报告追加截图块 ==")
    md = tmp / "报告.md"
    md.write_text("# 实验报告\n\n## 实验目的\n分层。", encoding="utf-8")
    from plugins.lab_report.writer import append_shots_to_md
    warns = append_shots_to_md(str(md), shots + [str(tmp / "已删.png")])
    txt = md.read_text(encoding="utf-8")
    check("md 追加截图块", "附：实验结果截图" in txt and "![实验结果]" in txt)
    check("缺失截图给出警告", any("缺失" in w for w in warns), warns)
    from plugins.lab_report.writer import Writer
    ok2, out, msg = Writer(None).to_docx_ex(str(md))
    if ok2:
        try:
            from docx import Document
            doc = Document(out)
            n = len(doc.inline_shapes)
        except Exception:
            n = -1
        check("docx 内嵌截图", n >= 1, "inline_shapes=%s" % n)
    else:
        check("docx 内嵌截图", False, msg)

    print("== E. GUI 入口 ==")
    from PySide6.QtWidgets import QApplication, QFileDialog
    app = QApplication.instance() or QApplication([])

    class StubCtrl:
        def __init__(self):
            self.attached = None

        def attach_local_materials(self, task_id, paths, on_done=None):
            self.attached = (task_id, list(paths))
            if on_done:
                on_done(True, {"ok": True, "details": [], "total_chars": 10,
                               "note": "已关联 1/1 份材料（10 字，跨扫描持久）"})
        is_busy = lambda self: False
        def job_status(self):
            return {}
        def cfg_get(self, *a, **k):
            return None

    import ui.main_window as mw_mod
    from ui.main_window import MainWindow
    from backend import HomeworkAPI

    class FakeCfg:
        def __init__(self):
            self.d = {"startup": {}, "ui": {}, "browser": {}, "solver": {},
                      "reminder": {}, "account": {}, "status_watch": {}}

        def get(self, *keys, default=None):
            v = self.d
            for k in keys:
                if not isinstance(v, dict) or k not in v:
                    return default
                v = v[k]
            return v
        def __getattr__(self, name):
            if name in self.d:
                return self.d[name]
            raise AttributeError(name)

    sc = StubCtrl()
    sc.cfg = FakeCfg()
    win = MainWindow.__new__(MainWindow)   # 只建需要的部分太绕 → 用轻量替身走方法
    win._current_task = lambda: t
    win._no_task_hint = lambda: None
    logs = []
    win._append_log = lambda s: logs.append(str(s))
    class Bus:
        class log:
            @staticmethod
            def emit(s):
                logs.append(str(s))
        class done:
            @staticmethod
            def emit(*a):
                pass
        class finish:
            @staticmethod
            def emit(*a):
                if a:
                    logs.append(str(a[0]))
    win.bus = Bus()
    win.api = HomeworkAPI(sc)
    orig = QFileDialog.getOpenFileNames
    QFileDialog.getOpenFileNames = staticmethod(
        lambda *a, **k: ([str(files["txt"])], "文档材料"))
    try:
        win._on_attach_materials()
    finally:
        QFileDialog.getOpenFileNames = orig
    check("GUI 选文件后调 attach", sc.attached is not None
          and sc.attached[0] == "MAT1" and str(files["txt"]) in sc.attached[1],
          sc.attached)
    check("GUI 回显材料说明", any("已关联" in s for s in logs), logs)
    # 动作表里有「关联本地材料」（原先查的是一个不可见的 btn_attach 空壳）
    _src_win = (ROOT / "ui" / "main_window.py").read_text(encoding="utf-8")
    check("『关联本地材料』动作存在且已连线",
          "关联本地材料" in _src_win and "cmd:_m_attach" in _src_win,
          [ln.strip()[:60] for ln in _src_win.splitlines() if "_m_attach" in ln][:2])
    ctrl.shutdown()

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
