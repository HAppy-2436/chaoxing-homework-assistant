# -*- coding: utf-8 -*-
"""课程『资料』栏下载回归：点不动 → 改走 href 直连 + 强制点击兜底。

真实事故（2026-10-10）：用户在「课程资料」里勾选 lab1-intro-linux.pdf 点下载，
界面报「已下载 0 个文件」+「下载失败: ElementHandle.click: Timeout 4000ms exceeded.」

关键事实（别搞错因果）：
  * 清单**列得出来**（data/course_files 目录被创建 = 走过 bind_course_files）
  * 元素也**找得到**（否则报的是「资料列表里没找到该文件」，
    而实际报的是函数末尾那句「下载失败: …」）
  * 挂的是 **click 本身**：Playwright 的动作性点击要等"可见/位置稳定/能收指针事件/
    没被遮挡"，超星课程页有一堆 maskDiv 遮罩、nicescroll 覆盖层，
    于是耗满 4000ms 抛错——报的是 click，很像是"元素不存在"，其实不是。

所以本测试锁住三件事：
  A. 旧写法（裸 el.click()）在被遮挡时确实超时 —— 复现事故，防止"其实没病"的误判；
  B. 新写法优先级：href 直连下载 → 失败才退回点击，且点击用 force 绕过遮挡；
  C. 三档行为不被破坏：href 也没有、点了也不下载时，要如实报失败而不是静默成功。

不连真站：用本地 HTTP 服务 + 真实 Playwright 造遮挡，等价复现。
"""
from __future__ import annotations
import http.server
import pathlib
import socketserver
import sys
import threading

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASS, FAIL = [], []


def check(name: str, cond: bool, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)) if detail and not cond else ""))


# ---------------- 本地站点：一个被遮罩盖住的资料链接 ----------------
PAGE = """<!doctype html><html><body>
<div id="mask" style="position:fixed;left:0;top:0;width:100%;height:100%;
     z-index:9999;background:rgba(0,0,0,0.01)"></div>
<ul>
  <li><a id="f1" href="/files/lab1-intro-linux.pdf">lab1-intro-linux.pdf</a></li>
  <li><a id="f2" href="javascript:void(0);">no-href-file.docx</a></li>
</ul>
</body></html>"""


# ---------------- 懒渲染页：第二个文件约 1.5 秒后才出现 ----------------
# 复刻真实超星资料页：点开后先只有第一行，后面的文件是异步补进来的。
LAZY = """<!doctype html><html><body>
<ul id="1365524938" type="pdf"><a class="rename_title" title="lab1-intro-linux.pdf">lab1-intro-linux.pdf</a></ul>
<div id="later"></div>
<script>
setTimeout(function(){
  document.getElementById('later').innerHTML =
    '<ul id="1365524997" type="pdf">' +
    '<a class="rename_title" title="lab2-intro-pintos.pdf">lab2-intro-pintos.pdf</a></ul>';
}, 1500);
</script>
</body></html>"""


# ---------------- 子文件夹页：根目录 1 个文件 + 收起的文件夹里 1 个文件 ----------------
# 复刻真实超星『资料』栏：文件夹收起时子文件**不在 DOM 里**，点开（toOpen）才渲染。
# 真实事故（用户原话）：「应用似乎还不能爬取到"资料"栏文件夹中的文件，只能读取根目录文件」。
# 根因：get_course_files 里 `if not out:` 才去展开文件夹——只要根目录有一个文件，
# 子文件夹里的实验 PPT 就永远列不出来。
FOLDERED = """<!doctype html><html><body>
<ul id="1365524901" type="docx">
  <a class="rename_title" title="计算机网络实验手册.docx">计算机网络实验手册.docx</a>
</ul>
<ul type="afolder" id="folder_1">
  <a class="rename_title" title="实验二" href="javascript:;" onclick="toOpen(this)">实验二</a>
</ul>
<script>
function toOpen(a){
  if (a.getAttribute('data-opened')) return;
  a.setAttribute('data-opened','1');
  var ul = document.createElement('ul');
  ul.id = '1365524902'; ul.type = 'pptx';
  ul.innerHTML = '<a class="rename_title" ' +
    'title="实验二 Ethernet实验指导.pptx">实验二 Ethernet实验指导.pptx</a>';
  document.body.appendChild(ul);
}
</script>
</body></html>"""


class _H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):   # 静音
        pass

    def do_GET(self):
        if self.path.startswith("/lazy"):
            body = LAZY.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/foldered"):
            body = FOLDERED.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/files/"):
            # 模拟真实站点的防盗链：下载地址会 302 到 CDN，CDN 校验 Referer。
            # 不带 Referer 一律 403（实测超星就是这样）。
            if not (self.headers.get("Referer") or "").strip():
                body = b"<!doctype html><html>403 anti-leech</html>"
                self.send_response(403)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            body = b"%PDF-1.4 fake lab handout"
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Disposition",
                             'attachment; filename="lab1-intro-linux.pdf"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        body = PAGE.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def serve():
    """起本地站点。端口避开 Chromium 的 UNSAFE_PORT 黑名单（如 5060/6000 等），
    否则随机端口偶尔命中去撞黑名单，测试会因 ERR_UNSAFE_PORT 假失败。"""
    import socket
    for _ in range(50):
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        finally:
            s.close()
        if port in _UNSAFE_PORTS:
            continue
        try:
            httpd = socketserver.TCPServer(("127.0.0.1", port), _H)
        except OSError:
            continue
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        return httpd, port
    raise RuntimeError("找不到可用端口")


# Chromium 拒绝访问的端口（net::ERR_UNSAFE_PORT 的常见项）
_UNSAFE_PORTS = {1, 7, 9, 11, 13, 15, 17, 19, 20, 21, 22, 23, 25, 37, 42, 43, 53,
                 69, 77, 79, 87, 95, 101, 102, 103, 104, 109, 110, 111, 113, 115,
                 117, 119, 123, 135, 137, 138, 139, 143, 161, 179, 389, 427, 465,
                 512, 513, 514, 515, 526, 530, 531, 532, 540, 548, 554, 556, 563,
                 587, 601, 636, 989, 990, 993, 995, 1719, 1720, 1723, 2049, 3659,
                 4045, 5060, 5061, 6000, 6566, 6665, 6666, 6667, 6668, 6669, 6697,
                 10080}


def test_old_click_times_out(port: int):
    """A. 复现事故：裸 click() 撞上遮罩 → 超时。"""
    print("\nA. 复现事故：元素找得到，但裸 click() 被遮罩挡住而超时")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        pg = b.new_page()
        pg.goto("http://127.0.0.1:%d/" % port)
        el = pg.query_selector("#f1")
        check("元素确实找得到（不是『没找到该文件』）", el is not None)
        check("元素文本匹配得上", (el.inner_text() or "").strip() == "lab1-intro-linux.pdf")
        err = ""
        try:
            el.click(timeout=1500)          # 旧写法：动作性点击，等可点性
        except Exception as e:
            err = str(e)
        check("旧写法确实超时失败（复现事故）", "Timeout" in err or "timeout" in err, err[:120])
        b.close()


def test_new_strategy(port: int):
    """B. 新写法：href 直连成功；force 点击能绕过遮挡。"""
    print("\nB. 新写法：href 直连下载成功（不依赖点击）")
    from plugins.scanner.service import Scanner

    class _FakeBrowser:
        pass

    class _FakePage:
        def __init__(self, real):
            self._real = real

        def __getattr__(self, k):
            return getattr(self._real, k)

    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        ctx = b.new_context(accept_downloads=True)
        pg = ctx.new_page()
        pg.goto("http://127.0.0.1:%d/" % port)

        br = _FakeBrowser()
        br.page = _FakePage(pg)
        br._ctx = ctx
        sc = Scanner(br)

        import tempfile
        save = pathlib.Path(tempfile.mkdtemp(prefix="cfdl_"))

        # href 直连：带 Referer 才拿得到（服务器模拟防盗链，见 _H.do_GET）
        r = sc._download_by_href("http://127.0.0.1:%d/files/lab1-intro-linux.pdf" % port,
                                 "lab1-intro-linux.pdf", save, None)
        check("href 直连下载成功（带 Referer）", r.get("ok") is True, r)
        ok_path = pathlib.Path(str(r.get("path") or ""))
        check("文件真的落盘了", ok_path.exists() and ok_path.stat().st_size > 0, r.get("path"))
        check("文件名保持原名", ok_path.name == "lab1-intro-linux.pdf", ok_path.name)

        # 点击兜底：遮罩还在时 force=True 也点不动（实测），必须先隐藏遮罩
        err = ""
        try:
            el = pg.query_selector("#f1")
            with pg.expect_download(timeout=4000) as dl:
                el.click(timeout=4000, force=True)
            check("遮罩未清时 force 点击应失败（证明 force 不是遮挡解药）", False,
                  "竟然成功了")
        except Exception as e:
            err = str(e)
            check("遮罩未清时 force 点击确实失败（force 绕不过遮挡）",
                  "Timeout" in err, err[:100])

        # 关键：先隐藏遮罩，再点击 → 成功
        sc._clear_masks(None)
        try:
            el = pg.query_selector("#f1")
            with pg.expect_download(timeout=5000) as dl:
                el.click(timeout=4000, force=True)
            check("隐藏遮罩后点击拿到下载", True)
            dl.value.save_as(str(save / "after_clear.pdf"))
        except Exception as e:
            check("隐藏遮罩后点击拿到下载", False, str(e)[:120])
        b.close()


def test_referer_required(port: int):
    """B2. 防盗链：真下载地址不带 Referer 会被拒（403），带 Referer 才成功。

    这是"列表能搜到、下载必失败"的最后一道根因——站点会把下载请求 302 到
    CDN，CDN 校验 Referer；裸请求（ctx.request 默认不带 Referer）一律 403。
    """
    print("\nB2. 防盗链：无 Referer 被拒、带 Referer 成功")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        ctx = b.new_context()
        pg = ctx.new_page()
        pg.goto("http://127.0.0.1:%d/" % port)

        url = "http://127.0.0.1:%d/files/lab1-intro-linux.pdf" % port
        # 1) 不带 Referer → 服务器拒绝（模拟 CDN 防盗链）
        r1 = ctx.request.get(url, timeout=10000)
        check("不带 Referer 的请求被拒（403，复现事故）",
              r1.status == 403, "HTTP %s" % r1.status)
        # 2) 带 Referer → 200 且是真文件
        r2 = ctx.request.get(url, timeout=10000,
                             headers={"Referer": pg.url})
        check("带 Referer 的请求成功（200）", r2.status == 200,
              "HTTP %s" % r2.status)
        body = r2.body()
        check("拿到的确实是文件而不是错误页",
              body.startswith(b"%PDF"), repr(body[:12]))
        b.close()


def test_lazy_list_race(port: int):
    """B4. 懒渲染竞态：后面的文件晚 ~1.5s 出现，必须"等"到它，不能立刻放弃。

    真实事故：download_course_files 点开资料标签后马上查 DOM，只看到第一个文件，
    第二个文件取不到 dataId → 掉进点击兜底 → "Frame was detached"。
    数据本来能下，只是问得太早。
    """
    print("\nB4. 懒渲染竞态：晚出现的文件也要能取到 dataId")
    from plugins.scanner.service import Scanner

    class _FakeBrowser:
        pass

    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        ctx = b.new_context()
        pg = ctx.new_page()
        pg.goto("http://127.0.0.1:%d/lazy" % port)

        br = _FakeBrowser()
        br.page = pg
        br._ctx = ctx
        sc = Scanner(br)

        # 立刻查：第二个文件确实还没渲染出来（前提成立）
        d1, _ = sc._file_data_id("lab2-intro-pintos.pdf")
        check("刚打开时晚出现的文件确实不在 DOM 里（复现竞态前提）",
              d1 is None, d1)
        d2, _ = sc._file_data_id("lab1-intro-linux.pdf")
        check("先渲染出来的文件当场就能取到 dataId（现状没错）",
              str(d2) == "1365524938", d2)

        # 用"带等待"的版本：应当等到它出现
        did, fr = sc._file_data_id_wait("lab2-intro-pintos.pdf", timeout_s=8.0)
        check("带等待的查找拿到了晚出现的 dataId", str(did) == "1365524997", did)
        check("确实拿到了一帧（不是 None 帧）", fr is not None)

        # 等不到时要如实返回 None，不能假装找到
        did2, _ = sc._file_data_id_wait("根本不存在.pdf", timeout_s=1.0)
        check("真找不到时如实返回 None", did2 is None, did2)
        b.close()


def test_primary_path_uses_referer():
    """B3. 静态契约：主路径必须走 dataId→getFileDownloadUrl，且请求带 Referer。"""
    print("\nB3. 主路径契约：dataId 取地址 + 带 Referer")
    src = (pathlib.Path(__file__).resolve().parent.parent
           / "plugins" / "scanner" / "service.py").read_text(encoding="utf-8")
    check("存在按 dataId 的主路径 _download_via_data_id",
          "def _download_via_data_id" in src)
    check("用页面 JS getFileDownloadUrl 取真地址",
          "getFileDownloadUrl" in src)
    check("按行 ul 的 id 作为 dataId", "_file_data_id" in src)
    check("主路径请求显式带上 Referer",
          '"Referer"' in src or "'Referer'" in src)
    check("主路径排在点击兜底之前",
          src.index("_download_via_data_id") < src.index("expect_download"))
    check("打不开/取不到地址时会展开文件夹再找",
          "_expand_folders" in src)
    # 关键：href='javascript:' 是真值但没用，不能因此跳过主路径
    check("不因 href 存在就跳过主路径（javascript: 必须识别）",
          'startswith(\n                "javascript:")' in src
          or '"javascript:"' in src or "'javascript:'" in src)
    check("download_course_files 里区分了真假 href",
          "real_href" in src)
    # 懒渲染竞态：主路径必须用"带等待"的查找，不能查一次就放弃
    check("主路径用带等待的 dataId 查找（防懒渲染竞态）",
          "def _file_data_id_wait" in src)
    check("_download_one_file 调的是带等待的版本",
          "_file_data_id_wait(name)" in src)
    check("打开资料页后等列表行(ul[id])出现",
          '_query_all("ul[id]")' in src)
    # 防"假成功"：HTML 错误页不能当文件存下来
    check("挡掉 HTML 错误页（假成功）",
          "拿到的是网页而不是文件" in src)


def test_no_silent_success(port: int):
    """C. 兜底也不能假成功：链接无 href、点击不产生下载 → 必须如实报错。"""
    print("\nC. 无 href 且点击不下载 → 如实失败，不静默变成功")
    from plugins.scanner.service import Scanner
    from playwright.sync_api import sync_playwright
    import tempfile

    class _FakeBrowser:
        pass

    with sync_playwright() as pw:
        b = pw.chromium.launch()
        ctx = b.new_context(accept_downloads=True)
        pg = ctx.new_page()
        pg.goto("http://127.0.0.1:%d/" % port)
        br = _FakeBrowser()
        br.page = pg
        br._ctx = ctx
        sc = Scanner(br)
        save = pathlib.Path(tempfile.mkdtemp(prefix="cfdl2_"))
        r = sc._download_one_file("no-href-file.docx", save, None)
        check("找不到/点不动时 ok=False", r.get("ok") is False, r)
        check("带可读的错误原因", bool(str(r.get("error") or "").strip()), r)
        b.close()


def test_href_preferred_over_click():
    """D. 静态契约：下载优先走 href，且不再用裸 click(timeout=4000)。"""
    print("\nD. 静态契约（防回退）")
    src = (ROOT / "plugins" / "scanner" / "service.py").read_text(encoding="utf-8")
    check("存在 _download_by_href", "def _download_by_href" in src)
    check("点击兜底使用 force=True", "force=True" in src)
    check("清单收集时保留了 href", '"href": href' in src or "'href': href" in src)
    check("下载失败会留 dump 现场", "coursefilesdl" in src)
    # 关键顺序：点击前必须先隐藏遮罩（force 绕不过遮挡，实测）
    seg = src[src.index("def _download_one_file"):]
    seg = seg[:seg.index("def _find_file_element")]
    check("点击前先隐藏遮罩", "_clear_masks(log)" in seg)
    check("清遮罩出现在点击之前",
          seg.index("_clear_masks(log)") < seg.index("expect_download"))


def test_frame_detached_resilience():
    """E. Frame 被切掉后不崩：_frames 过滤死帧、查元素不抛 Frame was detached。

    真实事故（第二次）：报 "下载失败: Frame.query_selector: Frame was detached"——
    切标签会换 iframe，旧 Frame 句柄随即失效。"""
    print("\nE. Frame detach 韧性（切标签换 iframe 的后果）")
    from plugins.scanner.service import Scanner
    from playwright.sync_api import sync_playwright

    class _B:
        pass

    with sync_playwright() as pw:
        b = pw.chromium.launch()
        ctx = b.new_context()
        pg = ctx.new_page()

        class _H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                body = b"<html><body>page</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        httpd2, p2 = serve()
        try:
            pg.goto("http://127.0.0.1:%d/" % p2)
            # 导航后再插 iframe，确保它真的挂在这个页面上
            pg.evaluate("() => { const f = document.createElement('iframe');"
                        " f.id = 'f'; f.src = '/sub'; document.body.appendChild(f); }")
            pg.wait_for_timeout(500)
            fr = pg.frames[-1]
            br = _B()
            br.page = pg
            br._ctx = ctx
            sc = Scanner(br)

            # 关键：把 iframe 整个移除 → 旧 frame detach
            pg.evaluate("() => { const f = document.getElementById('f');"
                        " if (f) f.remove(); }")
            pg.wait_for_timeout(600)

            alive = sc._frames()
            det = []
            for f in alive:
                try:
                    if f.is_detached():
                        det.append(f)
                except Exception:
                    pass
            check("_frames 不返回已 detach 的帧", len(det) == 0,
                  "仍有 %d 个死帧" % len(det))
            err = ""
            try:
                sc._find_file_element("lab1-intro-linux.pdf")
            except Exception as e:
                err = str(e)
            check("_find_file_element 在帧切换后不抛异常", err == "", err[:120])
            try:
                was_detached = fr.is_detached()
            except Exception:
                was_detached = True
            check("旧帧确实已 detach（测试前提成立）", was_detached)
        finally:
            httpd2.shutdown()
        b.close()


def test_dump_absolute_path():
    """F. _dump 必须写绝对路径：相对 'data/' 依赖 CWD，换目录启动就存不下快照。"""
    print("\nF. 诊断快照用绝对路径（真实事故：快照保存失败）")
    src = (ROOT / "plugins" / "scanner" / "service.py").read_text(encoding="utf-8")
    check("_dump 不再用相对 data/ 路径",
          'open("data/debug_' not in src, "仍在用相对路径")
    seg = src[src.index("def _dump"):]
    seg = seg[:1200]
    check("_dump 走 DATA_DIR 绝对路径", "DATA_DIR" in seg)


def test_subfolder_expanded(port: int):
    """G. 根目录已有文件时，子文件夹仍必须展开（真实事故回归）。

    用户原话：「现在的应用似乎还不能爬取到"资料"栏文件夹中的文件，
    只能读取根目录文件」。根因一句话：旧代码 `if not out:` 才展开文件夹。
    所以本用例特意让**根目录先有 1 个文件**，再看文件夹里的 PPT 能不能列出来——
    这正是旧代码失手的那个条件，也就是最容易被"顺手放过"的回归点。
    """
    print("\nG. 子文件夹：根目录有文件时也要展开（真实事故回归）")
    from plugins.scanner.service import Scanner
    from playwright.sync_api import sync_playwright
    from kernel.models import Course

    class _B:
        pass

    with sync_playwright() as pw:
        b = pw.chromium.launch()
        ctx = b.new_context()
        pg = ctx.new_page()
        br = _B()
        br.page = pg
        br._ctx = ctx
        sc = Scanner(br)
        course = Course(course_id="C1", class_id="", cpi="",
                        name="计算机网络实践",
                        url="http://127.0.0.1:%d/foldered" % port)
        pg.goto(course.url)
        files = sc.get_course_files(course, None)
        names = [f["name"] for f in files]
        check("根目录文件在清单里", "计算机网络实验手册.docx" in names, names)
        check("子文件夹里的文件也在清单里（修复点）",
              "实验二 Ethernet实验指导.pptx" in names, names)
        check("不把文件夹节点本身当成文件", "实验二" not in names, names)
        b.close()


def main():
    httpd, port = serve()
    try:
        test_old_click_times_out(port)
        test_new_strategy(port)
        test_referer_required(port)
        test_lazy_list_race(port)
        test_no_silent_success(port)
        test_subfolder_expanded(port)
    finally:
        httpd.shutdown()
    test_primary_path_uses_referer()
    test_href_preferred_over_click()
    test_frame_detached_resilience()
    test_dump_absolute_path()

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + "、".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
