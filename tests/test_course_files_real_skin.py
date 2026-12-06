# -*- coding: utf-8 -*-
"""课程『资料』栏**真实皮肤**回归（超星 mooc2-ans，2026 版）。

复刻自真实现场，不是想象的结构：
  现场 A：`data/debug_coursefilesdl_266811048.html`（用户 2026-10-12 失败时的诊断快照）
  现场 B：`data/logs/app.log` 里那四行
      [资料] 未取到 dataId(计算机网络实验手册（含实验报告模板）.doc)，改用点击
      [资料] 直连失败(…)，改用点击: 该资料没有可直接下载的链接
      [资料] 失败: … → 下载失败: Frame.query_selector: Frame was detached
      [资料] 下载完成：成功 0 / 共 1

真皮肤与旧夹具（`<ul id><a class="rename_title">`）不同，三件事必须锁住：

  A. 行的名字锚点是 `<a class="rename_title" title="…">`，而**老师的文件名带全角括号**
     「计算机网络实验手册（含实验报告模板）.doc」。旧实现把名字规范化写了两套：
     Python 侧 `_norm_name` 会把全角括号转半角，JS 侧只去空白 → 比对永远不相等
     → "未取到 dataId"（随后掉进点击兜底 → Frame was detached）。**这就是主 bug。**
  B. 真下载地址藏在**行内隐藏的** `<ul class="operate" style="display:none">` 里
     （`<a href="…/coursedata/downloadData?dataId=…">下载</a>`）。旧实现只扫可见锚点，
     永远拿不到它 → 只剩 "该资料没有可直接下载的链接"。
  C. 文件夹的 onclick 挂在 `<li class="dataBody_file">` / `<dt>` 上，**不在 `<a>` 上**；
     旧展开器只在 `<a>` 上找 onclick → 一个文件夹都展不开 → "只能读取根目录文件"。
  D. （2026-10-24 用户复报）这套皮肤点文件夹是**导航**：整个列表被替换成该文件夹的
     内容，根目录的行全不在 DOM 里。旧实现把第一次点击后的列表当成全部 → 只剩
     "子目录里的 7 个 PPT"，根目录 2 个文件 + 其余文件夹全丢。C2 段用 NAV_PAGE
     复刻这条行为（含嵌套文件夹），锁住"根目录 + 全部文件夹 + 嵌套"都要列出来。

不连真站：本地 HTTP 服务 + 真实 Playwright，等价复现（含 Referer 防盗链）。
"""
from __future__ import annotations
import http.server
import pathlib
import socketserver
import sys
import threading
import urllib.parse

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


DOC_NAME = "计算机网络实验手册（含实验报告模板）.doc"     # 全角括号：真文件名
CHILD_NAME = "实验二 Ethernet实验指导.pptx"
FOLDER_NAME = "计算机网络实践1班课件"
DOC_ID = "1355760970"
FOLDER_ID = "1355760975"

# 真实皮肤（mooc2-ans）的资料页：行 = ul.dataBody_td[dataname][type][id]
PAGE = """<!doctype html><html><body>
<div class="dataBody">
  <ul class="dataBody_td" type="tch-courseware"><li class="dataBody_file">
    <a class="rename_title" href="javascript:">教师课件</a></li></ul>

  <ul tabindex="0" role="option" class="dataBody_td" vcount="1"
      dataname="%(folder)s" type="afolder" id="%(fid)s" isopen="0">
    <li class="dataBody_file" onclick="toOpen('%%E5%%AE%%9E','afolder',%(fid)s,'')">
      <img src="/mooc2-ans/images/coursedata/file.png"></li>
    <dt onclick="toOpen('%%E5%%AE%%9E','afolder',%(fid)s,'')">
      <div class="dataBody_ellipsis">
        <a class="rename_title cdoneLine" href="javascript:"
           title="%(folder)s">%(folder)s</a>
      </div>
    </dt>
  </ul>

  <ul tabindex="0" role="option" class="dataBody_td" vcount="8"
      dataname="%(doc)s" type="doc" id="%(did)s"
      objectid="77adbde6867b1913d40c03952e3309e8">
    <li class="dataBody_file"
        onclick="toOpen('%%E5%%AE%%9E','doc',%(did)s,'')"><img src="word.png"></li>
    <dt onclick="toOpen('%%E5%%AE%%9E','doc',%(did)s,'')">
      <div class="dataBody_ellipsis">
        <a class="rename_title cdoneLine" href="javascript:"
           title="%(doc)s">%(doc)s</a>
      </div>
    </dt>
    <li class="dataBody_name_stu">
      <ul class="operate" style="display: none;">
        <li class="operate_down">
          <a class="colorBlue fontClass" target="_blank"
             href="/coursedata/downloadData?dataId=%(did)s&amp;classId=154311909&amp;cpi=482497399&amp;courseId=266811048&amp;ut=s">下载</a>
        </li>
      </ul>
    </li>
  </ul>
</div>
<script>
// 真实站：文件夹的子行是**异步**补进来的（懒渲染）
function toOpen(name, type, id) {
  if (type !== 'afolder') return;
  if (document.getElementById('child_' + id)) return;
  setTimeout(function () {
    var ul = document.createElement('ul');
    ul.className = 'dataBody_td';
    ul.id = 'child_' + id;
    ul.setAttribute('dataname', '%(child)s');
    ul.setAttribute('type', 'pptx');
    ul.innerHTML = '<a class="rename_title" href="javascript:" title="%(child)s">' +
                   '%(child)s</a>';
    document.querySelector('.dataBody').appendChild(ul);
  }, 600);
}
</script>
</body></html>""" % {"folder": FOLDER_NAME, "fid": FOLDER_ID,
                     "doc": DOC_NAME, "did": DOC_ID, "child": CHILD_NAME}

DOC_BYTES = b"REAL-HANDBOOK-BYTES-" + b"x" * 64

# ---------------------------------------------------------------------------
# 2026-10-24 真机事故：**文件夹是"导航"，不是"原地展开"**
#
# 用户在「课程资料（下载材料）」里看到的清单只有子目录里的 7 个 PPT，
# 根目录 2 个文件 + 其余 5 个文件夹全都不见了。真机探针
# （data/_debug/folder_click.json）证实：点文件夹后整个列表被**替换**成该文件夹
# 的内容（走 isAjax，地址不变），根目录的行已不在 DOM 里；根 datalist 地址可以
# 反复 goto 复位。旧实现把第一次点击后的列表当成全部，于是"根目录全丢"。
#
# 这份夹具按真机行为复刻：点文件夹 → list 整体换掉；含一层嵌套文件夹。
# ---------------------------------------------------------------------------
NAV_PATH = ("/navigated/stu-datalist"
            "?courseid=266811048&clazzid=154311909&cpi=482497399&ut=s")

NAV_PAGE = """<!doctype html><html><body>
<!-- 课程页左侧导航里的「资料」标签：get_course_files 会先点它（真站也这样）。
     没有它时 `text=文件` 会误点到「文件夹A」——只是个夹具便利，不影响真实站。 -->
<div id="nav"><a class="nav-item" href="javascript:void(0);" title="资料">资料</a></div>
<div class="dataBody" id="list">
  <ul class="dataBody_td" dataname="文件夹A" type="afolder" id="NF1" isopen="0">
    <li class="dataBody_file" onclick="toOpen('folderA','afolder','NF1')">
      <img src="/file.png"></li>
    <dt onclick="toOpen('folderA','afolder','NF1')">
      <div class="dataBody_ellipsis">
        <a class="rename_title" href="javascript:" title="文件夹A">文件夹A</a>
      </div></dt>
  </ul>
  <ul class="dataBody_td" dataname="文件夹B" type="afolder" id="NF2" isopen="0">
    <li class="dataBody_file" onclick="toOpen('folderB','afolder','NF2')">
      <img src="/file.png"></li>
    <dt onclick="toOpen('folderB','afolder','NF2')">
      <div class="dataBody_ellipsis">
        <a class="rename_title" href="javascript:" title="文件夹B">文件夹B</a>
      </div></dt>
  </ul>
  <ul class="dataBody_td" dataname="根目录说明.docx" type="docx" id="NDOC">
    <dt onclick="toOpen('doc','docx','NDOC')">
      <div class="dataBody_ellipsis">
        <a class="rename_title" href="javascript:"
           title="根目录说明.docx">根目录说明.docx</a>
      </div></dt>
    <ul class="operate" style="display: none;">
      <li class="operate_down"><a class="colorBlue"
        href="/coursedata/downloadData?dataId=NDOC&amp;classId=154311909&amp;cpi=482497399&amp;courseId=266811048&amp;ut=s">下载</a></li>
    </ul>
  </ul>
</div>
<script>
function row(id, type, name) {
  return '<ul class="dataBody_td" dataname="' + name + '" type="' + type +
    '" id="' + id + '">' +
    '<li class="dataBody_file" onclick="toOpen(\\'x\\',\\'' + type + '\\',\\'' + id + '\\')">' +
    '<img src="/file.png"></li>' +
    '<dt onclick="toOpen(\\'x\\',\\'' + type + '\\',\\'' + id + '\\')">' +
    '<div class="dataBody_ellipsis"><a class="rename_title" href="javascript:" title="' +
    name + '">' + name + '</a></div></dt>' +
    '<ul class="operate" style="display: none;"><li class="operate_down">' +
    '<a class="colorBlue" href="/coursedata/downloadData?dataId=' + id +
    '&amp;classId=154311909&amp;cpi=482497399&amp;courseId=266811048&amp;ut=s">下载</a>' +
    '</li></ul></ul>';
}
// 真机皮肤：点文件夹 = 导航到该文件夹（整个列表被替换，地址不变）
function toOpen(name, type, id) {
  if (type !== 'afolder') return;
  var list = document.getElementById('list');
  if (id === 'NF1') {
    list.innerHTML = row('NF1a', 'afolder', '嵌套文件夹') +
                     row('NF11', 'pptx', '实验一 Protocol layer实验指导.pptx');
  } else if (id === 'NF1a') {
    list.innerHTML = row('NF111', 'pdf', '嵌套讲义.pdf');
  } else if (id === 'NF2') {
    list.innerHTML = row('NF21', 'xlsx', 'Socket编程评分标准.xlsx');
  }
}
</script>
</body></html>"""


# 真机第二次事故（2026-10-13）：超星 CD 头给的是**原始 UTF-8** 文件名（不是
# RFC5987 的 filename*=UTF-8''…），HTTP 头按 latin-1 解码 → 落盘成了
# 「å®éªä¸ Protocol layerå®éªæå¯¼(1).pptx」。这里就照原样造一个这种响应。
MOJI_NAME = DOC_NAME.encode("utf-8").decode("latin-1")


class _H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body: bytes, ctype="text/html; charset=utf-8", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/coursedata/downloadMojibake"):
            # 模拟超星：CD 头里塞原始 UTF-8 文件名（HTTP 层按 latin-1 解码 → 乱码）
            if not (self.headers.get("Referer") or "").strip():
                self._send(403, b"<!doctype html><html>403 anti-leech</html>")
                return
            self._send(200, DOC_BYTES, "application/msword",
                       {"Content-Disposition": 'attachment; filename="%s"' % MOJI_NAME})
            return
        if self.path.startswith("/navigated"):
            # 「文件夹=导航」夹具（见 NAV_PAGE 注释）：同一地址既可当资料列表，
            # 也能被反复 goto 复位（真机行为一致）。
            self._send(200, NAV_PAGE.encode("utf-8"))
            return
        if self.path.startswith("/coursedata/downloadData"):
            # 模拟 CDN 防盗链：没有 Referer 一律 403（实测超星就是这样）
            if not (self.headers.get("Referer") or "").strip():
                self._send(403, b"<!doctype html><html>403 anti-leech</html>")
                return
            cd = "attachment; filename*=UTF-8''" + urllib.parse.quote(DOC_NAME)
            self._send(200, DOC_BYTES, "application/msword",
                       {"Content-Disposition": cd})
            return
        if self.path.startswith(PAGE_PATH.split("?")[0]):
            # 只有"资料页"这个地址才有列表（真站里它是个 iframe）
            self._send(200, PAGE.encode("utf-8"))
            return
        self._send(200, b"<!doctype html><html><body>course shell</body></html>")


def serve():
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
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, port
    raise RuntimeError("找不到可用端口")


_UNSAFE_PORTS = {1, 7, 9, 11, 13, 15, 17, 19, 20, 21, 22, 23, 25, 37, 42, 43, 53,
                 69, 77, 79, 87, 95, 101, 102, 103, 104, 109, 110, 111, 113, 115,
                 117, 119, 123, 135, 137, 138, 139, 143, 161, 179, 389, 427, 465,
                 512, 513, 514, 515, 526, 530, 531, 532, 540, 548, 554, 556, 563,
                 587, 601, 636, 989, 990, 993, 995, 1719, 1720, 1723, 2049, 3659,
                 4045, 5060, 5061, 6000, 6566, 6665, 6666, 6667, 6668, 6669, 6697,
                 10080}

PAGE_PATH = ("/mooc2-ans/coursedata/stu-datalist"
             "?courseid=266811048&clazzid=154311909&cpi=482497399&ut=s")


def _scanner(pg, ctx):
    from plugins.scanner.service import Scanner

    class _B:
        pass

    br = _B()
    br.page = pg
    br._ctx = ctx
    return Scanner(br)


def test_data_id_fullwidth(port: int):
    """A. 主 bug：带全角括号的真文件名必须能查到 dataId（JS/Python 规范化一致）。"""
    print("\nA. 全角括号文件名 → 必须能取到 dataId（旧实现的主 bug）")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        ctx = b.new_context()
        pg = ctx.new_page()
        pg.goto("http://127.0.0.1:%d%s" % (port, PAGE_PATH))
        sc = _scanner(pg, ctx)

        did, fr = sc._file_data_id(DOC_NAME)
        check("按真文件名（全角括号）取到 dataId", str(did) == DOC_ID, did)
        check("拿到了行所在的 frame", fr is not None)

        # 半角括号的同一份文件也要命中（说明比的是"规范化后的名字"，不是字符串相等）
        did2, _ = sc._file_data_id("计算机网络实验手册(含实验报告模板).doc")
        check("半角括号写法同样命中（名字规范化生效）", str(did2) == DOC_ID, did2)

        d3, _ = sc._file_data_id("根本不存在的文件.pdf")
        check("真没有的文件如实返回 None", d3 is None, d3)
        b.close()


def test_data_id_in_iframe(port: int):
    """A2. 真机上资料页在 iframe 里：帧遍历照样要查到。"""
    print("\nA2. 资料页在 iframe 里也要查到 dataId（真实站就是 iframe）")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        ctx = b.new_context()
        pg = ctx.new_page()
        pg.goto("http://127.0.0.1:%d/" % port)
        pg.evaluate("""() => { const f = document.createElement('iframe');
            f.id = 'frame_content-zl'; f.src = %r;
            document.body.appendChild(f); }""" % PAGE_PATH)
        pg.wait_for_timeout(1200)
        sc = _scanner(pg, ctx)
        did, fr = sc._file_data_id(DOC_NAME)
        check("iframe 内的行也能取到 dataId", str(did) == DOC_ID, did)
        check("返回的 frame 就是那个 iframe",
              fr is not None and "datalist" in str(getattr(fr, "url", "")),
              getattr(fr, "url", ""))
        b.close()


def test_listing_captures_hidden_download_link(port: int):
    """B. 清单阶段必须抓到行内**隐藏**的 downloadData 直链（旧实现只扫可见锚点）。"""
    print("\nB. 清单要带上行内隐藏的 downloadData 直链")
    from playwright.sync_api import sync_playwright
    from kernel.models import Course
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        ctx = b.new_context()
        pg = ctx.new_page()
        sc = _scanner(pg, ctx)
        course = Course(course_id="266811048", class_id="154311909", cpi="482497399",
                        name="计算机网络实践",
                        url="http://127.0.0.1:%d%s" % (port, PAGE_PATH))
        files = sc.get_course_files(course, None)
        names = [f["name"] for f in files]
        check("根目录文件列出来了（全角括号名原样保留）", DOC_NAME in names, names)
        doc = next((f for f in files if f["name"] == DOC_NAME), {})
        check("带上了 data_id", str(doc.get("data_id")) == DOC_ID, doc)
        check("带上了 downloadData 直链",
              "downloadData" in str(doc.get("href") or "")
              and ("dataId=%s" % DOC_ID) in str(doc.get("href") or ""),
              doc.get("href"))
        check("根目录文件的原结构路径为空（显示在根层）",
              doc.get("folder") == "", doc.get("folder"))
        b.close()


def test_folder_expansion_real_skin(port: int):
    """C. 文件夹的 onclick 在 li/dt 上：必须能展开并列出里面的文件。"""
    print("\nC. 真皮肤文件夹展开（onclick 不在 <a> 上）")
    from playwright.sync_api import sync_playwright
    from kernel.models import Course
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        ctx = b.new_context()
        pg = ctx.new_page()
        sc = _scanner(pg, ctx)
        course = Course(course_id="266811048", class_id="154311909", cpi="482497399",
                        name="计算机网络实践",
                        url="http://127.0.0.1:%d%s" % (port, PAGE_PATH))
        files = sc.get_course_files(course, None)
        names = [f["name"] for f in files]
        check("根目录文件还在", DOC_NAME in names, names)
        check("文件夹里的文件也列出来了（修复点）", CHILD_NAME in names, names)
        check("不把文件夹节点本身当成文件", FOLDER_NAME not in names, names)
        child = next((f for f in files if f["name"] == CHILD_NAME), {})
        check("文件夹里的文件保留原文件夹结构",
              child.get("folder") == FOLDER_NAME, child.get("folder"))
        b.close()


def test_download_end_to_end(port: int):
    """D. 端到端：清单直链 + Referer → 真落盘，且文件名/字节都对。"""
    print("\nD. 端到端下载（直链 + Referer，先列后下）")
    from playwright.sync_api import sync_playwright
    from kernel.models import Course
    import tempfile
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        ctx = b.new_context()
        pg = ctx.new_page()
        sc = _scanner(pg, ctx)
        course = Course(course_id="266811048", class_id="154311909", cpi="482497399",
                        name="计算机网络实践",
                        url="http://127.0.0.1:%d%s" % (port, PAGE_PATH))
        files = sc.get_course_files(course, None)
        hrefs = {f["name"]: {"href": f["href"], "data_id": f["data_id"]}
                 for f in files}
        save = pathlib.Path(tempfile.mkdtemp(prefix="cfreal_"))

        results = sc.download_course_files(course, [DOC_NAME], save, None, hrefs=hrefs)
        r = results[0] if results else {}
        check("下载成功", bool(r.get("ok")), r)
        p = pathlib.Path(str(r.get("path") or ""))
        check("文件真的落盘", p.exists() and p.stat().st_size == len(DOC_BYTES),
              "%s / %s" % (p, p.stat().st_size if p.exists() else "缺失"))
        check("内容与原文件一致（不是错误页）",
              p.exists() and p.read_bytes() == DOC_BYTES)
        check("文件名保持真名（含全角括号）", p.name == DOC_NAME, p.name)

        # 反向：不带 Referer 的裸请求应当被拒（证明测试夹具的防盗链确实生效）
        resp = ctx.request.get(
            "http://127.0.0.1:%d/coursedata/downloadData?dataId=%s" % (port, DOC_ID),
            timeout=10000)
        check("无 Referer 的裸请求被拒（防盗链前提成立）", resp.status == 403,
              "HTTP %s" % resp.status)
        b.close()


def test_construct_url_fallback(port: int):
    """E. 页面没有 getFileDownloadUrl 时，按站点规律构造下载地址（本次 dump 实测 0 处）。"""
    print("\nE. 无 getFileDownloadUrl → 按 URL 参数构造下载地址")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        ctx = b.new_context()
        pg = ctx.new_page()
        pg.goto("http://127.0.0.1:%d%s" % (port, PAGE_PATH))
        sc = _scanner(pg, ctx)
        has_fn = pg.evaluate(
            "() => (typeof getFileDownloadUrl === 'function')")
        check("夹具里确实没有 getFileDownloadUrl（复现真站条件）", has_fn is False)
        url = sc._data_download_url(DOC_ID, pg.main_frame)
        for frag in ("coursedata/downloadData", "dataId=" + DOC_ID,
                     "classId=154311909", "cpi=482497399", "courseId=266811048"):
            check("构造出的地址含 %s" % frag, frag in str(url), url)
        b.close()


def test_mojibake_filename(port: int):
    """F. 文件名不能被 CD 头的乱码带跑（真机第二次事故）。"""
    print("\nF. 乱码文件名：清单名说了算")
    from plugins.scanner.service import Scanner
    from playwright.sync_api import sync_playwright
    import tempfile

    # F1：纯函数级（乱码串必须**按字节构造**：真乱码里混着 U+009E 这类
    # C1 控制字符，手打出来的"看起来像乱码的字符串"其实是错的）
    bad = "实验一 Protocol layer.pptx".encode("utf-8").decode("latin-1")
    check("乱码串能还原成真名",
          Scanner._fix_mojibake(bad) == "实验一 Protocol layer.pptx",
          repr(Scanner._fix_mojibake(bad)))
    check("还原后的字符串与手打的'假乱码'不同（说明测试没自欺）",
          bad != "å®éªä¸ Protocol layer.pptx")
    check("正常中文名不动它",
          Scanner._fix_mojibake(DOC_NAME) == DOC_NAME)
    check("纯 ASCII 名不动它",
          Scanner._fix_mojibake("lab1.pdf") == "lab1.pdf")

    # F2：端到端——服务器给乱码 CD，落盘必须是清单里的真名
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        ctx = b.new_context()
        pg = ctx.new_page()
        pg.goto("http://127.0.0.1:%d%s" % (port, PAGE_PATH))
        sc = _scanner(pg, ctx)
        url = "http://127.0.0.1:%d/coursedata/downloadMojibake?dataId=%s" % (port, DOC_ID)
        save = pathlib.Path(tempfile.mkdtemp(prefix="cfmoji_"))
        r = sc._download_one_file(DOC_NAME, save, None, href=url, data_id=DOC_ID)
        check("下载成功", bool(r.get("ok")), r)
        p = pathlib.Path(str(r.get("path") or ""))
        check("落盘文件名是真名（不是乱码）", p.name == DOC_NAME, p.name)
        check("乱码串没有出现在文件名里",
              p.name == DOC_NAME and "\u00e5" not in p.name, p.name)
        b.close()


def test_folder_navigation_real_skin(port: int):
    """C2. 第二类真皮肤：点文件夹=**导航**（列表被替换），根目录/其它文件夹不能丢。"""
    print("\nC2. 文件夹是导航（不是原地展开）：根目录 + 全部文件夹（含嵌套）都要列出来")
    from playwright.sync_api import sync_playwright
    from kernel.models import Course
    import tempfile
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        ctx = b.new_context()
        pg = ctx.new_page()
        sc = _scanner(pg, ctx)
        course = Course(course_id="266811048", class_id="154311909", cpi="482497399",
                        name="计算机网络实践",
                        url="http://127.0.0.1:%d%s" % (port, NAV_PATH))
        files = sc.get_course_files(course, None)
        names = [f["name"] for f in files]
        by = {f["name"]: f for f in files}
        check("根目录文件没丢（旧实现整类丢失）", "根目录说明.docx" in names, names)
        check("文件夹 A 里的文件列出来了", "实验一 Protocol layer实验指导.pptx" in names, names)
        check("嵌套文件夹里的文件列出来了", "嵌套讲义.pdf" in names, names)
        check("文件夹 B 里的文件列出来了", "Socket编程评分标准.xlsx" in names, names)
        check("一共 4 份（旧实现只会有 1 个文件夹的内容）", len(files) == 4, names)
        check("清单保留原文件夹结构（根目录为空，嵌套是 A/B）",
              by.get("根目录说明.docx", {}).get("folder") == ""
              and by.get("实验一 Protocol layer实验指导.pptx", {}).get("folder")
              == "文件夹A"
              and by.get("嵌套讲义.pdf", {}).get("folder") == "文件夹A/嵌套文件夹",
              {n: f.get("folder") for n, f in by.items()})
        check("文件夹里的文件也带 downloadData 直链",
              "downloadData" in str(by.get("嵌套讲义.pdf", {}).get("href") or "")
              and "dataId=NF111" in str(by.get("嵌套讲义.pdf", {}).get("href") or ""),
              by.get("嵌套讲义.pdf"))
        # 下载：清单已带直链 → 不必再点文件夹；落盘按原文件夹结构
        hrefs = {n: {"href": f["href"], "data_id": f["data_id"],
                     "folder": f.get("folder")}
                 for n, f in by.items()}
        save = pathlib.Path(tempfile.mkdtemp(prefix="cfnav_"))
        rs = sc.download_course_files(course, ["嵌套讲义.pdf"], save, None,
                                      hrefs=hrefs)
        r = rs[0] if rs else {}
        p = pathlib.Path(str(r.get("path") or ""))
        check("嵌套文件夹里的文件能直接下载（清单直链）",
              bool(r.get("ok")) and p.exists(), r)
        check("下载按原文件夹结构落盘（还原原结构）",
              p == save / "文件夹A" / "嵌套文件夹" / "嵌套讲义.pdf", str(p))
        b.close()


def main():
    httpd, port = serve()
    try:
        test_data_id_fullwidth(port)
        test_data_id_in_iframe(port)
        test_listing_captures_hidden_download_link(port)
        test_folder_expansion_real_skin(port)
        test_folder_navigation_real_skin(port)
        test_download_end_to_end(port)
        test_construct_url_fallback(port)
        test_mojibake_filename(port)
    finally:
        httpd.shutdown()

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + "、".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
