"""任务扫描器（需求2/8）：抓取所有课程的作业与考试。

关键：超星大量使用【多层 iframe】，课程列表与作业列表都在 iframe 内，
因此本模块遍历 page.frames（帧感知）而不是只查主页面。

真实结构（来自 data/ 调试HTML）：
- 主页 i.mooc.chaoxing.com → iframe frame_content → fycourse...courselist/course（课程列表）
- 课程链接：<a href="/fyportal/courselist/entercoursenewfy?role=3&courseId=..&clazzId=..&cpi=..&ckenc=..">（注意 clazzId/ckenc）
- 课程页标签：<a title="作业" data-url="https://mooc1.chaoxing.com/mooc2/work/list">、title="考试"
- 作业条目在作业列表里，元素带 data=作业URL(含 workId) 或 onclick=goTask(this)
"""
from __future__ import annotations
import pathlib
import re
import time
from typing import Optional
from urllib.parse import urlparse, parse_qs
from kernel.models import Task, TaskType, TaskStatus, Course
from plugins.deadline.service import try_parse_deadline
from plugins.classifier.service import Classifier
from kernel.config import DEFAULT_SELECTORS

COURSE_HOME = "https://i.mooc.chaoxing.com/"
COURSE_LIST_BASE = "https://fycourse.fanya.chaoxing.com"

# 平台作业列表的**状态词表**（实测 2026-10-17，超星 mooc2-ans 作业列表）：
#   未开始 / 未交 / 待批阅 / 已完成 / 待重做  （考试列表另有 已过期）
# 「已完成」是自测题（自动判分）提交后的写法。旧词表只认 已交/已批/待批/逾期/未交/未完成，
# 于是**已交且已判分**的《第二章自测题》被判成"页面没给状态"、界面一直显示「未交」，
# 状态监视还反复告警"提交可能未成功"——用户看到的自相矛盾就是这么来的。
# 顺序：更具体的写法在前（已批阅 ⊃ 已批）；「已完成」与「未完成」互不包含，无歧义。
_STATUS_WORDS = (
    ("已批阅", TaskStatus.GRADED), ("已批改", TaskStatus.GRADED),
    ("已评分", TaskStatus.GRADED), ("已批", TaskStatus.GRADED),
    ("已完成", TaskStatus.SUBMITTED),
    ("已交", TaskStatus.SUBMITTED), ("已提交", TaskStatus.SUBMITTED),
    ("待批", TaskStatus.SUBMITTED),
    ("已过期", TaskStatus.OVERDUE), ("逾期", TaskStatus.OVERDUE),
    ("待重做", TaskStatus.NOT_STARTED),   # 被打回/需重做：还没做完，不能算完成
    ("未开始", TaskStatus.NOT_STARTED),
    ("未交", TaskStatus.NOT_STARTED), ("未完成", TaskStatus.NOT_STARTED),
)

_ALIAS = {
    "courseId": ("courseId", "courseid"),
    "classId": ("classId", "clazzId", "classid", "clazzid"),
    "cpi": ("cpi",),
    "workId": ("workId", "workid"),
    "answerId": ("answerId",),
    "enc": ("enc", "ckenc"),
    "examId": ("examId", "examid"),
}


def _params_from_url(url: str) -> dict:
    out = {}
    try:
        d = parse_qs(urlparse(url).query)
        for key, names in _ALIAS.items():
            for n in names:
                # 空值等于"没有这个参数"：`?examId=&...` 这种空参数若被当成存在，
                # 调用方会拿到 '' 并误判"有 examId"，进而退化成拿整条 URL 当 id
                # （真实事故：页面上的「申诉」链接因此变成一条叫「申诉」的假考试）。
                if n in d and d[n] and str(d[n][0]).strip():
                    out[key] = d[n][0]
                    break
        if "courseId" not in out:
            for key, names in _ALIAS.items():
                for n in names:
                    m = re.search(n + r"=([0-9A-Za-z]+)", url)
                    if m:
                        out.setdefault(key, m.group(1))
    except Exception:
        pass
    return out


class Scanner:
    def __init__(self, browser, classifier: Classifier | None = None,
                 selectors: dict | None = None):
        self.browser = browser
        self.page = browser.page
        self.classifier = classifier or Classifier()
        self.sel = {**DEFAULT_SELECTORS, **(selectors or {})}

    def _log(self, log, msg):
        if log:
            try: log(msg)
            except Exception: pass

    # ---- 帧感知：遍历所有 iframe ----
    def _frames(self):
        """当前存活的 frame 列表（自动剔除已 detach 的）。

        超星切标签 = 换 iframe：旧 Frame 句柄会失效，继续用它就抛
        "Frame was detached"。这里逐个 is_detached 探活，把死帧挡在外面。
        """
        out = []
        try:
            frames = list(self.page.frames)
        except Exception:
            return [self.page]
        for fr in frames:
            try:
                if fr.is_detached():
                    continue
            except Exception:
                pass
            out.append(fr)
        return out or [self.page]

    def _query_all(self, selector: str) -> list:
        out = []
        for fr in self._frames():
            try: out.extend(fr.query_selector_all(selector))
            except Exception: pass
        return out

    def _wait_items(self, fetch, timeout_s: float = 8.0, step: float = 0.25) -> list:
        """短超时 + 快轮询等元素出现（P2-3：替代固定 sleep，加载完立刻走）。"""
        deadline = time.time() + timeout_s
        while True:
            try:
                items = fetch()
            except Exception:
                items = []
            if items:
                return items
            if time.time() >= deadline:
                return items
            time.sleep(step)

    def _click_tab(self, titles, log=None) -> bool:
        """点开课程页的 作业/考试 标签（帧感知）。"""
        for title in titles:
            for fr in self._frames():
                for selr in ("a[title='" + title + "']", "text=" + title):
                    try:
                        el = fr.query_selector(selr)
                        if el and el.is_visible():
                            el.click(timeout=2500)
                            time.sleep(0.6)   # P2-3：标签切换短停顿（内容由 _wait_items 等）
                            self._log(log, "[导航] 已点开标签: " + title)
                            return True
                    except Exception:
                        continue
        self._log(log, "[导航] 未找到作业/考试标签")
        return False

    def _abs(self, el) -> str:
        try: return el.evaluate("e => e.href || e.getAttribute('data') || ''")
        except Exception: return el.get_attribute("href") or el.get_attribute("data") or ""

    def _dump(self, tag: str, log=None):
        try:
            self.browser.screenshot("debug_" + tag)
            parts = []
            for i, fr in enumerate(self._frames()):
                try:
                    parts.append("<!-- frame " + str(i) + " " + fr.url + " -->\n" + fr.content())
                except Exception: pass
            # 必须用绝对路径：相对 "data/..." 依赖进程 CWD，
            # 从别处启动时会 FileNotFoundError（真实事故：快照存不下来）。
            from kernel.paths import DATA_DIR
            out_dir = DATA_DIR
            try:
                out_dir.mkdir(parents=True, exist_ok=True)
            except Exception:
                pass
            (out_dir / ("debug_" + tag + ".html")).write_text(
                "\n\n".join(parts), encoding="utf-8")
            self._log(log, "[诊断] 已保存 " + str(out_dir / ("debug_" + tag)) + ".png/.html（含所有iframe）")
        except Exception as e:
            self._log(log, "[诊断] 保存失败: " + str(e))

    # ---------- 课程列表 ----------
    _COURSE_SEL = "a[href*='entercoursenewfy'], a[href*='courseId'], a[href*='courseid']"

    def _expand_folders_courses(self, log=None) -> list:
        """课程被整理进文件夹（大一下/大一上）时，逐个文件夹加载其中课程链接。"""
        out = []
        fids = []
        for f in self._query_all("[folderid]"):
            try:
                fid = f.get_attribute("folderid")
                if fid and fid != "0" and fid not in fids:
                    fids.append(fid)
            except Exception:
                pass
        if not fids:
            return out
        self._log(log, "[课程] 课程在 " + str(len(fids)) + " 个文件夹里，逐个加载…")
        for fid in fids:
            done = False
            # 尝试1：调超星自己的 getFolderCourse(文件夹id, 2)
            for fr in self._frames():
                try:
                    fr.evaluate("(id) => { try { if (typeof getFolderCourse === 'function') getFolderCourse(id, 2); } catch(e){} }", fid)
                    done = True
                    break
                except Exception:
                    continue
            # 尝试2：直接点文件夹
            if not done:
                for f in self._query_all("[folderid]"):
                    try:
                        if f.get_attribute("folderid") == fid:
                            f.click(timeout=2500)
                            break
                    except Exception:
                        pass
            for _ in range(5):
                time.sleep(1)
                ls = self._query_all(self._COURSE_SEL)
                if ls:
                    out.extend(ls)
                    break
        self._log(log, "[课程] 文件夹内共 " + str(len(out)) + " 条课程链接")
        return out

    def get_courses(self, log=None) -> list[Course]:
        courses: list[Course] = []
        seen = set()
        try:
            _ok = False
            for _t in range(2):
                try: self.browser.load_session()   # 恢复登录 token（cookie/local/session）
                except Exception: pass
                self.page.goto(COURSE_HOME, wait_until="domcontentloaded", timeout=25000)
                _u = self.page.url.lower()
                if "login" not in _u and "passport" not in _u:
                    _ok = True
                    break
                self._log(log, "[课程] 未登录(被重定向到登录页)，恢复登录态重试…")
            if not _ok:
                raise RuntimeError("登录已失效：请重新点「登录」后再扫描")
            self._log(log, "[课程] 打开 " + self.page.url)            # 课程链接在课程列表帧里（P2-3：短超时快轮询）
            links = self._wait_items(lambda: self._query_all(self._COURSE_SEL), timeout_s=10.0)
            if not links:
                # 顶层(本学期)没有才兜底试文件夹里的旧课
                links = self._expand_folders_courses(log)
            self._log(log, "[课程] 帧数 " + str(len(self._frames())) + "，可疑课程链接 " + str(len(links)) + " 个")
            for a in links:
                href = self._abs(a)
                p = _params_from_url(href)
                cid = p.get("courseId", "")
                if not cid or cid in seen:
                    continue
                seen.add(cid)
                name = (a.inner_text() or "").strip()
                if not name:
                    try:
                        name = (a.evaluate("e => { const li = e.closest('li'); return li ? (li.getAttribute('cname') || '') : ''; }") or "").strip()
                    except Exception:
                        name = ""
                if not name:
                    try:
                        name = (a.evaluate("e => { const li = e.closest('li'); const s = li && li.querySelector('.course-name'); return s ? s.textContent.trim() : ''; }") or "").strip()
                    except Exception:
                        name = ""
                courses.append(Course(
                    course_id=cid, class_id=p.get("classId", ""),
                    cpi=p.get("cpi", ""), name=name or ("课程" + cid),
                    enc=p.get("enc", ""), url=href))
            self._log(log, "[课程] 识别到 " + str(len(courses)) + " 门课程")
            if not courses:
                self._dump("courses", log)
        except RuntimeError:
            # 登录失效等已定义错误：必须上抛，不能吞成"0 门课程"（P0-6）
            self._dump("courses_err", log)
            raise
        except Exception as e:
            self._log(log, "[课程] 扫描出错: " + str(e))
            self._dump("courses_err", log)
            raise RuntimeError("扫描课程失败：%s（这不代表没有课程，请重试或重新登录）" % str(e)[:120])
        return courses

    # ---------- 作业/考试列表 ----------
    def get_tasks(self, course: Course, include_exam: bool = True, log=None) -> list[Task]:
        tasks: list[Task] = []
        try:
            if course.url:
                self.page.goto(course.url, wait_until="domcontentloaded", timeout=25000)
            time.sleep(0.5)
            self._click_tab(["作业", "作业与考试", "测验"], log)
            self._parse_errors = 0   # P2-3：单条解析失败计数
            items = self._wait_items(
                lambda: [e for e in self._query_all(self.sel["work_item"]) if self._is_work_entry(e)],
                timeout_s=8.0)
            self._log(log, "[" + course.name + "] 候选条目 " + str(len(items)) + " 个")
            for el in items:
                t = self._parse_work_item(el, course)
                if t:
                    tasks.append(t)
            if self._parse_errors:
                # P2-3：单条解析失败计数汇总（不静默丢）
                self._log(log, "[" + course.name + "] " + str(self._parse_errors)
                          + " 条条目解析失败已跳过（共 " + str(len(items)) + " 个候选）")
            if include_exam:
                self._click_tab(["考试"], log)
                tasks.extend(self._scan_exams(course))
            self._log(log, "[" + course.name + "] 作业/考试 " + str(len(tasks)) + " 条")
            if not tasks:
                self._dump("work_" + str(course.course_id), log)
        except RuntimeError:
            self._dump("workerr_" + str(course.course_id), log)
            raise
        except Exception as e:
            self._log(log, "[" + course.name + "] 扫描出错: " + str(e))
            self._dump("workerr_" + str(course.course_id), log)
            # 不吞成"该课程 0 条"：上抛让上层如实报"扫描失败"（P0-6）
            raise RuntimeError("[%s] 扫描失败：%s（不代表该课程没有作业）" % (course.name, str(e)[:120]))
        for t in tasks:
            t.task_type = self.classifier.classify_task(t)
        return tasks

    def _is_work_entry(self, el) -> bool:
        """只认真作业条目：data/onclick/href 里带 workId 或 goTask（排除导航项）。"""
        try:
            d = ((el.get_attribute("data") or "") + " " + (el.get_attribute("onclick") or "") + " " + (el.get_attribute("href") or ""))
            return ("workId" in d) or ("workid" in d) or ("work/task" in d) or ("goTask" in d)
        except Exception:
            return False

    def _status_cell(self, el) -> str:
        """读平台自己的状态元素（作业条目里的 `.status`）文本；取不到返回 ""。

        实测结构（mooc2-ans）：`<li>…<p class="overHidden2 fl">标题</p>
        <p class="status fl">已完成</p>…</li>`，条目元素可能是 li 本身，也可能是
        里面的 a/div，所以先查自身、再查最近的 li。**只读文本**，任何异常都退回 ""。
        """
        try:
            t = el.evaluate(
                "e => { try {"
                " const s = (e.querySelector && e.querySelector('.status'))"
                "   || (e.closest && e.closest('li')"
                "       ? e.closest('li').querySelector('.status') : null);"
                " return s ? ((s.innerText || s.textContent || '') + '').trim() : '';"
                " } catch (err) { return ''; } }")
            return t.strip() if isinstance(t, str) else ""
        except Exception:
            return ""

    def _parse_work_item(self, el, course: Course) -> Optional[Task]:
        try:
            data = el.get_attribute("data") or self._abs(el) or ""
            if self.sel["work_match"] not in data and "work/task" not in data:
                return None
            p = _params_from_url(data)
            work_id = p.get("workId")
            if not work_id:
                return None
            text = (el.inner_text() or "").strip()
            lines = [x.strip() for x in text.splitlines() if x.strip()]
            title = lines[0] if lines else ("作业" + work_id)
            # 状态优先读平台自己的状态元素（.status）；读不到才退回整行文本。
            # 好处：标题里出现「未完成」这类词不会误判成状态。
            status_text = self._status_cell(el) or text
            status = TaskStatus.NOT_STARTED
            status_known = False
            for kw, st in _STATUS_WORDS:
                if kw in status_text:
                    status = st
                    status_known = True
                    break
            deadline_text = ""
            # P2-3：优先取含"截止"的行（绝对时间），其次"剩余"，再次宽泛特征
            for kw in ("截止", "剩余"):
                for ln in lines:
                    if kw in ln:
                        deadline_text = ln
                        break
                if deadline_text:
                    break
            if not deadline_text:
                for ln in lines:
                    if ("天" in ln) or ("小时" in ln) or ("分钟" in ln) \
                            or ("月" in ln and "日" in ln) or (":" in ln and any(ch.isdigit() for ch in ln)):
                        deadline_text = ln
                        break
            ts, why = try_parse_deadline(deadline_text)
            if why and deadline_text:
                # 解析失败可见：不静默变"未知"，记进任务 extra 供界面提示（P0-7）
                self._log(None, "[deadline] %s: %s" % (title[:20], why))
            absurl = data if data.startswith("http") else (COURSE_LIST_BASE + data)
            extra = {}
            if why:
                extra["deadline_parse_error"] = why
            if not status_known:
                # P2-3：状态关键词没出现 → 标记"未知"，合并时保留旧值（不回退成"未交"）
                extra["status_unknown"] = True
                # 词表外的词必须留痕：否则界面只会一直显示旧值（看起来像工具在说谎）。
                # 把平台写的那行字存进 extra，界面/诊断包能直接看到该补哪个词。
                extra["status_raw"] = (status_text or text).replace("\n", " ")[:60]
            return Task(
                task_id=str(work_id), title=title,
                course_id=course.course_id, course_name=course.name,
                class_id=p.get("classId", course.class_id),
                cpi=p.get("cpi", course.cpi), enc=p.get("enc", ""),
                url=absurl, status=status, deadline=deadline_text,
                deadline_ts=ts,
                extra=extra)
        except Exception:
            self._parse_errors = getattr(self, "_parse_errors", 0) + 1   # P2-3
            return None

    def _scan_exams(self, course: Course) -> list[Task]:
        """抓课程页的考试条目。

        判定"是不是真考试"的唯一硬条件：**URL 里必须带非空的 examId（或 workId）**。

        为什么不能只看 `exam_match`（URL 含 "exam"）：页面上有大量带 `exam` 字样的
        普通链接，最典型的是「申诉」——
            /keeper/appeal/page/submit?clazzId=...&examId=&personId=...&type=4
        它含 "exam"，但 `examId` 是空的。旧实现在这种情况下会退化成
        `task_id = "exam_" + 整条URL`，于是作业列表里凭空多出一条叫「申诉」的"考试"，
        而且没有真实 id 可用来后续核对/提交。宁可漏抓，也不能把页面导航当作业。
        """
        out: list[Task] = []
        try:
            for el in self._query_all(self.sel["exam_item"]):
                href = self._abs(el) or el.get_attribute("data") or ""
                if not href or self.sel["exam_match"] not in href.lower():
                    continue
                p = _params_from_url(href)
                eid = str(p.get("examId") or "").strip() or str(p.get("workId") or "").strip()
                if not eid:
                    continue          # 没有真实考试 id → 不是考试条目，跳过
                title = (el.inner_text() or "").strip()
                out.append(Task(
                    task_id=("exam_" + eid), title=(title or "考试"),
                    course_id=course.course_id, course_name=course.name,
                    class_id=course.class_id, cpi=course.cpi,
                    url=href, is_exam=True, task_type=TaskType.EXAM))
        except Exception:
            pass
        return out

    # ---------- 课程『资料』栏目（材料直接从平台关联，不必先下载到本地） ----------
    _FILE_EXTS = (".ppt", ".pptx", ".doc", ".docx", ".pdf", ".xls", ".xlsx",
                  ".txt", ".md", ".wps", ".zip", ".rar", ".7z",
                  ".png", ".jpg", ".jpeg", ".bmp")

    # 真实资料页结构（mooc2-ans 皮肤，取自 data/debug_coursefilesdl_266811048.html）：
    #
    #   <ul class="dataBody_td" dataname="网络实验手册（含实验报告模板）.doc"
    #       type="doc" id="1355760970">
    #     <li class="dataBody_file" onclick="toOpen('…','doc',1355760970,…)">…
    #     <a class="rename_title" title="网络实验手册（含实验报告模板）.doc">…</a>
    #     <ul class="operate" style="display:none">
    #       <a href="https://mooc1.chaoxing.com/coursedata/downloadData?dataId=…">下载</a>
    #
    # 三个实证教训（2026-10-12 真事故；改这段前先看 data/logs/app.log 里那三行）：
    #   1. **名字规范化只在 Python 侧做**（`_norm_name` 会把全角括号转半角）。
    #      旧实现在 JS 里另写了一套"只去空白"的 normalizer，于是
    #      「…（含实验报告模板）.doc」这类带全角括号的名字在 JS 里永远等不上
    #      → 日志"未取到 dataId" → 掉进点击兜底 → "Frame was detached"。
    #   2. **展开文件夹要点的是带 onclick 的 li/dt**，不是 <a>：旧实现只在 <a> 上找
    #      onclick，这套皮肤上一个都找不到，文件夹里的文件永远列不出来。
    #   3. **每行自带的「下载」锚点就是真下载地址**；页面上的 JS `getFileDownloadUrl`
    #      在这套皮肤里并不存在（dump 里 0 处），只能当中小站点的备用路径。
    _JS_ROWS = """() => {
  const out = [];
  const els = new Set();
  document.querySelectorAll('ul[id]').forEach(e => els.add(e));
  document.querySelectorAll('ul.dataBody_td[dataname]').forEach(e => els.add(e));
  for (const u of els) {
    let a = null;
    try { a = u.querySelector('a.rename_title') || u.querySelector('a[title]') ||
              u.querySelector('.dataBody_ellipsis a'); } catch (e) {}
    let nm = a ? (((a.getAttribute('title') || a.textContent) || '') + '').trim() : '';
    if (!nm) nm = ((u.getAttribute('dataname') || '') + '').trim();
    if (!nm) continue;
    let dl = null, oc = '';
    try { dl = u.querySelector('a[href*="downloadData"]') ||
               u.querySelector('a[href*="download"]'); } catch (e) {}
    try {
      const c = u.querySelector('li.dataBody_file[onclick]') ||
                u.querySelector('dt[onclick]') || u.querySelector('a[onclick]') ||
                u.querySelector('[onclick]');
      oc = c ? ((c.getAttribute('onclick') || '') + '') : '';
    } catch (e) {}
    let href = '';
    if (dl) { try { href = dl.href || dl.getAttribute('href') || ''; } catch (e) {} }
    let vis = false;
    try { vis = !!(u.getClientRects && u.getClientRects().length); } catch (e) {}
    out.push({name: nm, dataId: (u.id || ''),
              type: ((u.getAttribute('type') || '') + '').toLowerCase(),
              href: (href || ''), onclick: oc.slice(0, 600), visible: vis});
  }
  return out;
}"""

    # 点"行"（展开文件夹 / 打开文件详情用）：JS 内点击，避免 Playwright 元素句柄
    # 在换 iframe 后失效（"Frame was detached"）。
    _JS_CLICK_ROW = """(arg) => {
  const full = s => (s || '').replace(/[\\uFF01-\\uFF5E]/g,
      c => String.fromCharCode(c.charCodeAt(0) - 0xFEE0));
  const norm = s => full(s).replace(/\\s+/g, '').toLowerCase();
  const els = new Set();
  document.querySelectorAll('ul[id]').forEach(e => els.add(e));
  document.querySelectorAll('ul.dataBody_td[dataname]').forEach(e => els.add(e));
  for (const u of els) {
    const a = u.querySelector('a.rename_title') || u.querySelector('a[title]') ||
              u.querySelector('.dataBody_ellipsis a');
    const nm = a ? ((a.getAttribute('title') || a.textContent) || '')
                 : (u.getAttribute('dataname') || '');
    const hit = arg.id ? (u.id === arg.id) : (norm(nm) === arg.want);
    if (!hit) continue;
    const t = u.querySelector('li.dataBody_file[onclick]') ||
              u.querySelector('dt[onclick]') || u.querySelector('a[onclick]') ||
              u.querySelector('[onclick]') || a;
    if (t) { try { t.click(); return true; } catch (e) {} }
  }
  return false;
}"""

    # 点"下载"：优先点这一行自带的 downloadData 锚点，其次点行本身。
    _JS_CLICK_DOWNLOAD = """(arg) => {
  const full = s => (s || '').replace(/[\\uFF01-\\uFF5E]/g,
      c => String.fromCharCode(c.charCodeAt(0) - 0xFEE0));
  const norm = s => full(s).replace(/\\s+/g, '').toLowerCase();
  const els = new Set();
  document.querySelectorAll('ul[id]').forEach(e => els.add(e));
  document.querySelectorAll('ul.dataBody_td[dataname]').forEach(e => els.add(e));
  for (const u of els) {
    const a = u.querySelector('a.rename_title') || u.querySelector('a[title]') ||
              u.querySelector('.dataBody_ellipsis a');
    const nm = a ? ((a.getAttribute('title') || a.textContent) || '')
                 : (u.getAttribute('dataname') || '');
    const hit = arg.id ? (u.id === arg.id) : (norm(nm) === arg.want);
    if (!hit) continue;
    const dl = u.querySelector('a[href*="downloadData"]') ||
               u.querySelector('a[href*="download"]');
    if (dl) { try { dl.click(); return 'href'; } catch (e) {} }
    const t = u.querySelector('li.dataBody_file[onclick]') ||
              u.querySelector('dt[onclick]') || u.querySelector('a[onclick]') ||
              u.querySelector('[onclick]') || a;
    if (t) { try { t.click(); return 'row'; } catch (e) {} }
  }
  return '';
}"""

    def _rows(self) -> list:
        """当前页面上的资料行（新皮肤 `ul.dataBody_td[dataname]` + 旧皮肤 `ul[id]`）。

        返回 `[{name, data_id, type, href, onclick, visible, frame}]`。
        **名字只在 Python 侧比对**（见上面教训 1）——JS 只负责把行原样搬出来。
        """
        out = []
        for fr in self._frames():
            try:
                rows = fr.evaluate(self._JS_ROWS) or []
            except Exception:
                continue
            for r in rows:
                if not isinstance(r, dict):
                    continue
                name = str(r.get("name") or "").strip()
                if not name:
                    continue
                out.append({
                    "name": name,
                    "data_id": str(r.get("dataId") or ""),
                    "type": str(r.get("type") or ""),
                    "href": str(r.get("href") or ""),
                    "onclick": str(r.get("onclick") or ""),
                    "visible": bool(r.get("visible")),
                    "frame": fr,
                })
        return out

    @staticmethod
    def _is_folder(row: dict) -> bool:
        """文件夹行：类型或 onclick 里带 afolder（实测两种皮肤都这样标）。"""
        return ("afolder" in str(row.get("type") or "").lower()
                or "afolder" in str(row.get("onclick") or "").lower())

    def _looks_like_file(self, name: str, href: str = "", typ: str = "") -> bool:
        """这一行是不是"文件"（而不是文件夹/导航项）。"""
        low = str(name or "").lower()
        if any(low.endswith(e) for e in self._FILE_EXTS):
            return True
        t = str(typ or "").lower()
        if t in ("doc", "docx", "ppt", "pptx", "pdf", "xls", "xlsx", "txt",
                 "wps", "zip", "rar", "7z", "png", "jpg", "jpeg", "bmp"):
            return True
        h = str(href or "").lower()
        return "download" in h or "resid" in h

    def _row_for(self, name: str, data_id: str = ""):
        """按 dataId（优先）或规范化文件名找行；找不到返回 None。"""
        want = self._norm_name(name)
        did = str(data_id or "")
        rows = self._rows()
        if did:
            for row in rows:
                if row["data_id"] == did:
                    return row
        for row in rows:
            if self._norm_name(row["name"]) == want:
                return row
        return None

    def _row_frames(self, row: dict) -> list:
        frames = []
        if row.get("frame") is not None:
            frames.append(row["frame"])
        frames += [f for f in self._frames() if f is not row.get("frame")]
        return frames

    def _click_row(self, row: dict) -> bool:
        """在页面内点这一行（用 JS click，见 _JS_CLICK_ROW 的注释）。"""
        did = str(row.get("data_id") or "")
        want = self._norm_name(row.get("name"))
        for fr in self._row_frames(row):
            try:
                if fr.evaluate(self._JS_CLICK_ROW, {"id": did, "want": want}):
                    return True
            except Exception:
                continue
        return False

    def _click_download_entry(self, row: dict) -> str:
        """点这一行的「下载」锚点（优先）或行本身。返回 'href' / 'row' / ''。"""
        did = str(row.get("data_id") or "")
        want = self._norm_name(row.get("name"))
        for fr in self._row_frames(row):
            try:
                mode = fr.evaluate(self._JS_CLICK_DOWNLOAD, {"id": did, "want": want})
            except Exception:
                continue
            if mode:
                return str(mode)
        return ""

    def _referer(self, frame=None) -> str:
        """下载请求的 Referer：优先资料页(iframe)地址，退主页地址。

        实测：真下载地址会 302 到 CDN，**裸请求一律 403**；Referer 用资料页地址
        （或其所在站点）才 200。"""
        try:
            u = str(getattr(frame, "url", "") or "")
        except Exception:
            u = ""
        if u.startswith("http"):
            return u
        try:
            for fr in self._frames():
                fu = str(getattr(fr, "url", "") or "")
                if "datalist" in fu or "coursedata" in fu:
                    return fu
        except Exception:
            pass
        try:
            return str(self.page.url or "")
        except Exception:
            return ""

    def get_course_files(self, course: Course, log=None) -> list:
        """课程『资料』栏目的文件清单
        → [{name, href, data_id, type, folder}]（`folder` 是原文件夹路径，根目录为空）。

        **文件夹要"点进去看"，不是原地展开**（2026-10-24 真机实证，见
        `data/_debug/folder_click.json`）：
          · 根目录 8 行 = 6 个 `type=afolder` + 2 个文件；
          · 点文件夹后，**整个列表被替换成该文件夹的内容**（走 isAjax；frame URL
            不变），根目录的文件和其它文件夹都不在 DOM 里了；
          · 根 datalist 地址可以反复 goto 复位（实测 8 行原样回来）。
        旧实现把"点一下"当成"原地展开"，并把第一次点击后的列表当成全部——
        用户看到的就是「只识别到子目录里的，根目录文件/文件夹都没识别到」。
        现在按「复位 → 逐级点进路径 → 收内容」遍历每个文件夹，嵌套也支持。
        每行自带的 downloadData 直链一并带出去，供下载层直连（不必再找元素点）。

        **`folder` 保留原始层级**：UI 按它把清单还原成"文件夹分组/树"，下载层按它
        在 `data/course_files/<原文件夹>/` 下落盘（用户要求"还原原结构"）。
        """
        def collect(rows):
            out = []
            for row in rows or []:
                if self._is_folder(row):
                    continue
                name, href = row["name"], row["href"]
                if not self._looks_like_file(name, href, row["type"]):
                    continue
                out.append({"name": name, "href": href,
                            "data_id": row["data_id"], "type": row["type"],
                            "folder": ""})
            return out

        out, seen = [], set()

        def add(items):
            for f in items:
                key = self._norm_name(f["name"])
                if not key or key in seen:
                    continue
                seen.add(key)
                out.append(f)

        try:
            if getattr(course, "url", ""):
                self.page.goto(course.url, wait_until="domcontentloaded", timeout=25000)
            time.sleep(0.5)
            self._click_tab(["资料", "文件", "资源"], log)
            # 列表是异步懒渲染的：先等到行元素出现，再等我们的行解析器收到东西
            self._wait_items(lambda: self._query_all("ul[id]"), timeout_s=8.0)
            self._wait_items(lambda: self._rows(), timeout_s=6.0)
            root_rows = self._rows()
            root_url = self._datalist_url(log)
            add(collect(root_rows))                    # 根目录文件：folder=""
            folders = [r for r in root_rows if self._is_folder(r)]
            self._log(log, "[资料] 根目录 %d 行（%d 个文件夹、%d 个文件）"
                      % (len(root_rows), len(folders),
                         len(collect(root_rows))))

            if not root_url:
                # 老皮肤/测试夹具：文件夹是**原地展开**的，走旧逻辑
                before = len(out)
                self._expand_folders(log)
                self._wait_items(lambda: len(collect(self._rows())) > before,
                                 timeout_s=6.0)
                add(collect(self._rows()))
            else:
                seen_folders = set()

                def explore(path_ids, fold_rows, parent_keys, path_names, depth=0):
                    """path_ids/names = 从根到当前视图的文件夹 id/名字。"""
                    if depth > 5:
                        return
                    for f in fold_rows:
                        fid = str(f.get("data_id") or "")
                        if not fid or fid in seen_folders:
                            continue
                        seen_folders.add(fid)
                        fname = str(f.get("name") or fid)
                        rows = None
                        try:
                            rows = self._open_folder_path(root_url, path_ids, f, log)
                        except Exception as e:
                            self._log(log, "[资料] 打开文件夹「%s」出错: %s"
                                      % (fname[:24], str(e)[:80]))
                        if rows is None:
                            self._log(log, "[资料] 文件夹「%s」没打开（内容可能为空）"
                                      % fname[:24])
                            continue
                        # **保留原结构**：这个文件夹里的文件都带上它的路径
                        items = collect(rows)
                        for it in items:
                            it["folder"] = "/".join(list(path_names) + [fname])
                        n0 = len(out)
                        add(items)
                        self._log(log, "[资料] 文件夹「%s」→ %d 个文件（新增 %d）"
                                  % (fname[:24], len(items), len(out) - n0))
                        # 嵌套文件夹：只认"这一层视图里新冒出来的"（原地展开的
                        # 皮肤里 rows 还包含父级行，不能把父级再当子级递归）。
                        view_keys = self._row_keys(rows)
                        subs = []
                        for r in rows:
                            if not self._is_folder(r):
                                continue
                            key = str(r.get("data_id") or self._norm_name(r.get("name")))
                            if not key or key == fid or key in parent_keys:
                                continue
                            if key in seen_folders:
                                continue
                            subs.append(r)
                        if subs:
                            explore(list(path_ids) + [fid], subs, view_keys,
                                    list(path_names) + [fname], depth + 1)

                explore([], folders, self._row_keys(root_rows), [])
                # 收尾：回根目录（下载兜底/失败截图都从根目录开始更稳）
                self._goto_datalist(root_url, log)
            self._log(log, "[资料] %s 共 %d 个文件"
                      % (str(getattr(course, "name", "")), len(out)))
            if not out:
                self._dump("coursefiles_" + str(getattr(course, "course_id", "")), log)
        except Exception as e:
            self._log(log, "[资料] 列取失败: " + str(e))
            self._dump("coursefileserr_" + str(getattr(course, "course_id", "")), log)
            raise RuntimeError("获取课程资料失败：%s" % str(e)[:120])
        return out

    # ---------- 资料列表遍历（文件夹是"导航"，不是"原地展开"） ----------
    def _datalist_url(self, log=None) -> str:
        """资料列表（datalist）的地址：优先 frame，其次当前页。找不到返回空串。"""
        try:
            for fr in self._frames():
                u = str(getattr(fr, "url", "") or "")
                if "datalist" in u:
                    return u
        except Exception:
            pass
        try:
            u = str(getattr(self.page, "url", "") or "")
            if "datalist" in u:
                return u
        except Exception:
            pass
        return ""

    @staticmethod
    def _row_keys(rows) -> set:
        return {(str(r.get("data_id") or "") or str(r.get("name") or ""))
                for r in (rows or [])}

    def _goto_datalist(self, url: str, log=None) -> bool:
        """回到资料列表根目录（实测同一地址可反复 goto 复位）。"""
        if not url:
            return False
        try:
            self.page.goto(url, wait_until="domcontentloaded", timeout=30000)
        except Exception as e:
            self._log(log, "[资料] 回到资料根目录失败: " + str(e)[:80])
            return False
        time.sleep(0.4)
        try:
            self._wait_items(lambda: self._rows(), timeout_s=8.0)
        except Exception:
            pass
        return True

    def _click_folder_wait(self, row: dict, log=None, timeout_s: float = 8.0):
        """点开一个文件夹，等列表真的换成它的内容；返回新行列表（超时返回 None）。"""
        before = self._row_keys(self._rows())
        if not self._click_row(row):
            return None
        deadline = time.time() + max(1.0, float(timeout_s))
        while time.time() < deadline:
            time.sleep(0.3)
            rows = self._rows()
            if self._row_keys(rows) != before:
                # 懒渲染：内容可能还在补。等行数稳定（连续两次相同）再返回。
                last_n, stable = -1, 0
                for _ in range(10):
                    n = len(rows)
                    stable = stable + 1 if n == last_n else 0
                    if stable >= 2:
                        break
                    last_n = n
                    time.sleep(0.25)
                    rows = self._rows()
                return rows
        return None

    def _open_folder_path(self, root_url: str, path_ids: list, target: dict, log=None):
        """复位到根目录 → 按 dataId 逐级点进 path_ids → 点开 target；返回 target 视图的行。

        每个文件夹都从根目录重新走一遍（文件夹视图切换是 isAjax，地址不变，
        浏览器没有历史可 go_back），换来的是"不依赖任何面包屑/DOM 细节"的确定性。
        """
        if not self._goto_datalist(root_url, log):
            return None
        rows = self._rows()
        for pid in (path_ids or []):
            hit = next((r for r in rows
                        if str(r.get("data_id") or "") == str(pid)), None)
            if hit is None:
                self._log(log, "[资料] 路径里找不到文件夹 id=%s" % pid)
                return None
            rows = self._click_folder_wait(hit, log)
            if rows is None:
                self._log(log, "[资料] 进入文件夹 id=%s 失败" % pid)
                return None
        hit = None
        tid = str(target.get("data_id") or "")
        if tid:
            hit = next((r for r in rows if str(r.get("data_id") or "") == tid), None)
        if hit is None:
            want = self._norm_name(target.get("name"))
            hit = next((r for r in rows if self._is_folder(r)
                        and self._norm_name(r.get("name")) == want), None)
        if hit is None:
            return None
        return self._click_folder_wait(hit, log)


    def download_course_files(self, course: Course, names: list, save_dir, log=None,
                              hrefs: dict | None = None) -> list:
        """下载『资料』里指定文件到 save_dir → [{name, ok, path|error}]。

        清单阶段已经把**每一行自带的 downloadData 直链**带过来了（hrefs），
        所以主路径是"用清单里的直链 + 带 Referer 请求"；清单没带链接时才退到
        dataId 取址，最后才是点击兜底。

        `hrefs` 的值允许是 str（兼容旧调用）或 {href, data_id, …}（清单条目）。"""
        from pathlib import Path as _P
        save = _P(str(save_dir))
        try:
            save.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            self._log(log, "[资料] 建下载目录失败: " + str(e)[:80])
        want = [str(n) for n in (names or [])]
        emap = {self._norm_name(k): v for k, v in (hrefs or {}).items()}
        # 打开课程资料页（供点击兜底用）。注意：**只开一次**，开完就不要再导航——
        # 每次 goto 都会把 iframe 换掉，旧 Frame 句柄随即失效，之后任何
        # fr.query_selector 都会抛 "Frame was detached"（真实事故）。
        try:
            if getattr(course, "url", ""):
                self.page.goto(course.url, wait_until="domcontentloaded", timeout=25000)
            time.sleep(0.5)
            self._click_tab(["资料", "文件", "资源"], log)
            self._wait_items(lambda: self._query_all("a"), timeout_s=6.0)
            # 列表是懒渲染的：等到文件行(ul[id])真的出现再往下走。否则后面的
            # 逐文件查找要各自"空等"，慢且容易掉进点击兜底（真实事故）。
            self._wait_items(lambda: self._query_all("ul[id]"), timeout_s=8.0)
            if not emap:
                # 清单没带 href：趁页面就在眼前，就地补一次链接（不再重新导航）
                self._log(log, "[资料] 清单未带链接，就地补取…")
                emap = self._collect_hrefs_here(emap, log)
            self._clear_masks(log)
            # 要下的文件可能在折叠的文件夹里：只有**缺直链**时才需要展开/点进去
            # （清单阶段已把每个文件自带的 downloadData 直链带过来了；2026-10-24
            #  文件夹是"导航"不是"原地展开"，乱点会把列表换走，纯属帮倒忙）。
            def _has_real_href(v) -> bool:
                h = v if isinstance(v, str) else str((v or {}).get("href") or "")
                return bool(h) and not h.strip().lower().startswith("javascript:")
            if all(_has_real_href(emap.get(self._norm_name(n))) for n in want):
                self._log(log, "[资料] 清单已带直链，跳过文件夹展开（直接下）")
            else:
                self._expand_folders(log)
        except Exception as e:
            self._log(log, "[资料] 打开课程资料失败: " + str(e)[:80])
        results = []
        for name in want:
            info = emap.get(self._norm_name(name)) or {}
            if isinstance(info, str):
                info = {"href": info}          # 旧调用：只给了链接
            href = str(info.get("href") or "")
            data_id = str(info.get("data_id") or info.get("dataId") or "")
            frame = info.get("frame")
            # **还原原结构**：清单带了原文件夹路径 → 存到 save_dir/<原文件夹>/。
            # 名字仍是清单名（所见即所得）；子目录逐段净化，拒绝目录穿越。
            rel_dir = self._safe_rel_dir(str(info.get("folder") or ""))
            file_dir = (save / rel_dir) if rel_dir else save
            # 注意：超星的链接是 href="javascript:"，它是**真值但没用**。
            # 早期版本只看"href 是否存在"就认定"可以直连"，于是跳过主路径、
            # 直奔点击兜底——列表里的 href 全是 javascript:，等于主路径从未生效。
            # 现在反过来：**只有真 http 链接才走直连**，并且直连失败也不放弃
            # dataId/点击（旧代码把 force_fallback 写成了 real_href，语义正好反了）。
            real_href = bool(href) and not str(href).strip().lower().startswith("javascript:")
            if real_href:
                self._log(log, "[资料] 走清单直链: %s%s"
                          % ((rel_dir + "/") if rel_dir else "", name))
            r = self._download_one_file(name, file_dir, log, href=href,
                                        data_id=data_id, frame=frame)
            if not r.get("ok"):
                self._log(log, "[资料] 失败: %s → %s"
                          % (name, str(r.get("error") or "")[:120]))
            results.append(r)
        if any(not r.get("ok") for r in results):
            # 失败留现场：以前这条链路零日志零快照，只能靠猜（真实教训）
            self._dump("coursefilesdl_" + str(getattr(course, "course_id", "")), log)
        return results

    def _collect_hrefs_here(self, hmap: dict, log=None):
        """在当前已打开的页面上就地收 {规范化名: 行信息}（不重新导航，避免 frame 失效）。"""
        for row in self._rows():
            if self._is_folder(row):
                continue
            key = self._norm_name(row["name"])
            if key and key not in hmap:
                hmap[key] = {"href": row["href"], "data_id": row["data_id"],
                             "type": row["type"], "frame": row["frame"]}
        return hmap

    # ---- 下载：优先 href 直连，点击只做兜底（见 _download_one_file 注释） ----
    _MASK_SEL = ("#mask", ".maskDiv", ".nicescroll-rails", "#ascrail2000",
                 "#ascrail2000-hr", ".markPopup", ".kfHover", ".xpopTips")

    def _clear_masks(self, log=None) -> int:
        """点掉/隐藏浮层遮罩：超星课程页的 maskDiv、nicescroll 覆盖层常盖住资料列表，
        导致动作性点击等不到"能收指针事件"而超时。返回隐藏的元素数。"""
        hidden = 0
        js = ("(sels) => { let n = 0; for (const s of sels) {"
              " for (const el of document.querySelectorAll(s)) {"
              "  try { const st = getComputedStyle(el);"
              "   if (st.display === 'none' || st.visibility === 'hidden') continue;"
              "   el.style.setProperty('display','none','important'); n++;"
              "  } catch(e){} } } return n; }")
        for fr in self._frames():
            try:
                hidden += int(fr.evaluate(js, list(self._MASK_SEL)) or 0)
            except Exception:
                continue
        if hidden:
            self._log(log, "[资料] 已隐藏 %d 个浮层遮罩" % hidden)
        return hidden

    # ---- 下载主路径：拿到"真下载地址"，再带 Referer 取文件 ----
    #
    # 站点事实（实测，2026-10-10 + 2026-10-12 真实资料页 dump）：
    #   * mooc2-ans 皮肤的文件名锚点是 `<a href="javascript:">`，但**每一行自带
    #     一个真的下载锚点**（`ul.operate > a[href*="downloadData"]`，内容为「下载」），
    #     形状：https://mooc1.chaoxing.com/coursedata/downloadData?dataId=…&
    #            classId=…&cpi=…&courseId=…&ut=s
    #     → 所以"直连"是成立的，前提是**取对了这个链接**（旧实现只扫可见锚点，
    #       而 `ul.operate` 是 `display:none`，于是永远拿不到）。
    #   * 页面 JS `getFileDownloadUrl(dataId, 1)` 只在部分皮肤存在（本次 dump 里 0 处），
    #     故只作备用；拿不到时按上面的形状**直接构造**。
    #   * 该地址会 302 到 CDN（d0.cldisk.com）。**裸请求一律 403**：
    #       无 Referer 的 request  -> HTTP 403（正文是 CDN 防盗链错误页）
    #       带 Referer=资料页 URL  -> HTTP 200 拿到真文件
    #     这就是"列表能搜到、下载必失败"的最后一道根因。

    def _file_data_id(self, name: str):
        """在资料列表里按文件名找到所在行的 dataId（= 行元素的 id）。

        文件夹里的文件也要能拿到：调用方先 `_expand_folders`。
        返回 (data_id, frame)；找不到返回 (None, None)。

        **名字比对只在 Python 侧做**（`_norm_name` 会把全角括号转半角）。
        旧实现在这里另写了一套 JS normalizer（只去空白、不做全角转换），于是
        「计算机网络实验手册（含实验报告模板）.doc」这类名字永远匹配不上——
        真实日志里那句"未取到 dataId(计算机网络实验手册（含实验报告模板）.doc)"
        就是这么来的（随后掉进点击兜底，报 Frame was detached）。
        """
        want = self._norm_name(name)
        for row in self._rows():
            if self._norm_name(row["name"]) == want:
                did = str(row["data_id"] or "")
                if did:
                    return did, row["frame"]
        return None, None

    def _expand_folders(self, log=None) -> int:
        """展开资料列表里的所有文件夹，让里面的文件行出现在 DOM 里。

        教训 2（真实资料页）：要点的元素是**带 onclick 的 li/dt**。
        旧实现只在 `<a>` 上找 onclick，而新皮肤（mooc2-ans）的 onclick 挂在
        `li.dataBody_file` / `dt` 上，于是永远返回 0 个——文件夹里的文件
        （用户的「实验二 PPT」）永远列不出来，表现就是"只能读取根目录文件"。

        多轮点击：文件夹可以嵌套，子行是懒渲染的，所以每轮点完等 DOM 变多。
        返回实际点开的文件夹数。
        """
        opened, seen = 0, set()
        for _round in range(4):
            todo = []
            for row in self._rows():
                if not self._is_folder(row):
                    continue
                key = row["data_id"] or self._norm_name(row["name"])
                if key in seen:
                    continue
                seen.add(key)
                todo.append(row)
            if not todo:
                break
            n = sum(1 for row in todo if self._click_row(row))
            if not n:
                break
            opened += n
            self._log(log, "[资料] 已展开 %d 个文件夹" % n)
            time.sleep(0.8)
            before = len(self._rows())
            deadline = time.time() + 6.0
            while time.time() < deadline and len(self._rows()) <= before:
                time.sleep(0.4)
        return opened

    def _data_download_url(self, data_id: str, frame=None):
        """取 dataId 对应的真下载地址。

        两条来源：
          1. 页面自己的 JS `getFileDownloadUrl(dataId, 1)`（有的皮肤有；实测
             mooc2-ans 的『资料』页**没有**这个函数，dump 里 0 处）；
          2. 按站点规律**直接构造**：
             https://mooc1.chaoxing.com/coursedata/downloadData?dataId=…&classId=…&cpi=…&courseId=…&ut=s
             （courseId/classId/cpi 从资料页 URL 里取；链接形状与页面每行自带的
             「下载」锚点完全一致，见 data/debug_coursefilesdl_266811048.html）
        """
        frames = [frame] if frame is not None else list(self._frames())
        for fr in frames:
            if fr is None:
                continue
            try:
                u = fr.evaluate(
                    """(did) => {
                        try {
                            if (typeof getFileDownloadUrl === 'function')
                                return getFileDownloadUrl(did, 1);
                        } catch(e) {}
                        return '';
                    }""", str(data_id))
            except Exception:
                continue
            if u:
                return str(u).strip()

        # 构造兜底：参数从资料页(或主页) URL 里拿
        p = {}
        for src in ([str(getattr(frame, "url", "") or "")] if frame is not None else []) + \
                   [str(getattr(f, "url", "") or "") for f in self._frames()] + \
                   [self._referer()]:
            try:
                got = _params_from_url(src)
            except Exception:
                got = {}
            if got.get("courseId"):
                p = got
                break
        cid = str(p.get("courseId") or "")
        if not (cid and str(data_id or "")):
            return ""
        q = "dataId=%s&ut=s" % str(data_id)
        if p.get("classId"):
            q = "dataId=%s&classId=%s&ut=s" % (str(data_id), str(p.get("classId")))
            if p.get("cpi"):
                q = "dataId=%s&classId=%s&cpi=%s&ut=s" % (
                    str(data_id), str(p.get("classId")), str(p.get("cpi")))
        if cid:
            q += "&courseId=%s" % cid
        return "https://mooc1.chaoxing.com/coursedata/downloadData?" + q

    def _download_via_data_id(self, data_id: str, name: str, save_dir,
                              log=None, frame=None) -> dict:
        """按 dataId 取真下载地址，带 Referer 下载（主路径之一）。

        Referer 是必须的：实测 CDN 会拒绝没有 Referer 的请求（403）。
        用 ctx.request 让请求天然带上浏览器登录态 cookie。
        """
        url = self._data_download_url(data_id, frame)
        if not url:
            return {"name": name, "ok": False, "error": "页面没有返回下载地址"}

        # Referer 用资料页（frame）地址最贴近真实点击；失败再退主页地址
        ref = self._referer(frame)
        r = self._http_download(url, name, save_dir, ref, log)
        if r.get("ok"):
            return r
        try:
            base = str(self.page.url or "")
        except Exception:
            base = ""
        if base and base != ref:
            r2 = self._http_download(url, name, save_dir, base, log)
            if r2.get("ok"):
                return r2
        return r

    def _http_download(self, url: str, name: str, save_dir, referer: str = "",
                       log=None) -> dict:
        """带登录 cookie + Referer 取文件（走浏览器上下文，登录态天然有效）。

        站点事实（实测 2026-10-10）：真下载地址会 302 到 CDN，
        无 Referer 的请求 -> HTTP 403（防盗链错误页），带 Referer -> 200 真文件。
        """
        ctx = getattr(getattr(self, "browser", None), "_ctx", None)
        if ctx is None:
            return {"name": name, "ok": False,
                    "error": "浏览器上下文不可用，无法直连下载"}
        headers = {"Referer": referer} if referer else {}
        try:
            resp = ctx.request.get(str(url), timeout=60000, headers=headers)
        except Exception as e:
            return {"name": name, "ok": False,
                    "error": "下载请求失败: " + str(e)[:80]}
        status = int(getattr(resp, "status", 0) or 0)
        if status != 200:
            return {"name": name, "ok": False,
                    "error": "下载被拒 HTTP %d（防盗链）" % status}
        try:
            body = resp.body()
        except Exception as e:
            return {"name": name, "ok": False,
                    "error": "读取内容失败: " + str(e)[:80]}
        cd = ""
        try:
            cd = resp.headers.get("content-disposition") or ""
        except Exception:
            pass
        return self._save_body(body, cd, name, save_dir, log)

    @staticmethod
    def _fix_mojibake(s: str) -> str:
        """把"UTF-8 字节被 latin-1 解码"造成的乱码修回来。

        真实事故（2026-10-13 真机下载）：超星的 Content-Disposition 直接给**原始
        UTF-8 文件名**（不是 RFC5987 的 `filename*=UTF-8''…`），而 HTTP 头按
        latin-1 解码 → 落盘文件名成了「å®éªä¸ Protocol layerå®éªæå¯¼(1).pptx」。

        只在"能无损还原"时修：真中文名 encode('latin-1') 会直接抛异常 → 原样返回；
        纯 ASCII 名不含高位字符 → 原样返回。
        """
        t = str(s or "")
        try:
            fixed = t.encode("latin-1").decode("utf-8")
        except Exception:
            return t
        if fixed == t:
            return t
        if any(0x80 <= ord(c) <= 0xFF for c in t):
            return fixed
        return t

    def _cd_filename(self, cd: str) -> str:
        """从 Content-Disposition 里取文件名（支持 filename= 与 filename*=UTF-8''…）。"""
        m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", str(cd or ""), re.I)
        if not m:
            return ""
        raw = m.group(1).strip()
        try:
            import urllib.parse as _up
            raw = _up.unquote(raw)
        except Exception:
            pass
        return self._fix_mojibake(raw)

    def _save_body(self, body, cd: str, name: str, save_dir, log=None,
                   tag: str = "已下载") -> dict:
        """落盘 + 防"假成功"（403 页面 / HTML 错误页都不能当文件存下来）。

        文件名策略：**以清单里的名字为准**（用户看到、勾选的就是它），
        Content-Disposition 只作兜底。真实教训：超星 CD 头里的中文名会乱码，
        直接采信会把文件存成「å®éªä¸ …」。"""
        if not body:
            return {"name": name, "ok": False, "error": "下载内容为空"}
        head = bytes(body[:16]).lstrip().lower()
        if head.startswith(b"<!doctype") or head.startswith(b"<html"):
            return {"name": name, "ok": False,
                    "error": "拿到的是网页而不是文件（可能未登录/无权限）"}
        fn = self._fix_mojibake(str(name or "").strip())
        cd_name = self._cd_filename(cd)
        if not fn and cd_name:
            fn = cd_name              # 清单没给名字（少见）→ 用服务器的
        elif cd_name and self._norm_name(cd_name) != self._norm_name(fn):
            # 差异只看一眼，不采信：乱码/别名都可能，保持"所见即所得"
            self._log(log, "[资料] 服务器文件名与清单名不同（用清单名）：%s"
                      % cd_name[:60])
        if not fn:
            fn = "download"
        fn = self._safe_name(fn, name)
        try:
            pathlib.Path(str(save_dir)).mkdir(parents=True, exist_ok=True)
            path = str(pathlib.Path(str(save_dir)) / fn)
            with open(path, "wb") as f:
                f.write(body)
        except Exception as e:
            return {"name": name, "ok": False, "error": "保存失败: " + str(e)[:80]}
        self._log(log, "[资料] %s: %s (%d 字节)" % (tag, fn, len(body)))
        return {"name": name, "ok": True, "path": path}

    def _download_by_href(self, href: str, name: str, save_dir, log=None,
                          referer: str = "") -> dict:
        """按链接直连下载（带登录 cookie + Referer）。

        超星新皮肤每行自带 `downloadData?…` 直链，这是最稳的一条路；
        `href="javascript:"` 在这里会被如实拒绝（不会盖掉别的路径的错误），
        其它站点/旧皮肤的真实 http(s) 链接同样适用。
        """
        import urllib.parse

        url = str(href or "").strip()
        if not url or url.lower().startswith("javascript:"):
            return {"name": name, "ok": False, "error": "该资料没有可直接下载的链接"}
        base = ""
        try:
            base = str(self.page.url or "")
        except Exception:
            base = ""
        if url.startswith("//"):
            scheme = urllib.parse.urlparse(base).scheme or "https"
            url = scheme + ":" + url
        elif url.startswith("/"):
            p = urllib.parse.urlparse(base)
            if not p.scheme or not p.netloc:
                return {"name": name, "ok": False, "error": "无法解析相对链接的站点"}
            url = "%s://%s%s" % (p.scheme, p.netloc, url)

        ref = referer or self._referer()
        ctx = getattr(getattr(self, "browser", None), "_ctx", None)
        if ctx is not None:
            r = self._http_download(url, name, save_dir, ref, log)
            if r.get("ok"):
                return r
            first_err = str(r.get("error") or "")
            if ref and base and ref != base:
                # 不同皮肤认的 Referer 不一样：换主页地址再试一次
                r2 = self._http_download(url, name, save_dir, base, log)
                if r2.get("ok"):
                    return r2
            return {"name": name, "ok": False, "error": first_err or "直连下载失败"}
        # 没有浏览器上下文（极少见）：urllib + cookie 兜底
        return self._download_by_urllib(url, name, save_dir, log, ref or base)

    def _download_by_urllib(self, url: str, name: str, save_dir, log=None,
                            referer: str = "") -> dict:
        """无浏览器上下文时的退路：urllib + 浏览器 cookie（尽力带上登录态）。"""
        import urllib.request
        import http.cookiejar

        cj = http.cookiejar.CookieJar()
        try:
            for c in (self.browser._ctx.cookies() or []):
                cj.set_cookie(http.cookiejar.Cookie(
                    version=0, name=c.get("name", ""), value=c.get("value", ""),
                    port=None, port_specified=False,
                    domain=c.get("domain", ""), domain_specified=True,
                    domain_initial_dot=str(c.get("domain", "")).startswith("."),
                    path=c.get("path", "/") or "/", path_specified=True,
                    secure=bool(c.get("secure")), expires=c.get("expires") or None,
                    discard=False, comment=None, comment_url=None, rest={}))
        except Exception:
            pass
        try:
            opener = urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(cj))
            req = urllib.request.Request(str(url), headers={
                "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                               "AppleWebKit/537.36 (KHTML, like Gecko) "
                               "Chrome/124.0 Safari/537.36"),
                "Referer": referer or str(url),
            })
            with opener.open(req, timeout=30) as resp:
                body = resp.read()
                cd = ""
                try:
                    cd = resp.headers.get("Content-Disposition") or ""
                except Exception:
                    pass
                return self._save_body(body, cd, name, save_dir, log,
                                       tag="已下载(直连)")
        except Exception as e:
            return {"name": name, "ok": False,
                    "error": "直连下载失败: " + str(e)[:80]}

    @staticmethod
    def _safe_name(fn: str, fallback: str) -> str:
        """文件名净化：去掉路径分隔与非法字符，避免写到目录外。"""
        fn = str(fn or "").replace("\\", "/").split("/")[-1].strip()
        fn = re.sub(r'[<>:"|?*\x00-\x1f]', "_", fn).strip(" .")
        return fn or str(fallback or "download")

    @staticmethod
    def _safe_rel_dir(folder: str) -> str:
        """把清单里的原文件夹路径净化成**安全的相对目录**（保留层级，拒绝 ..）。

        `get_course_files` 现在带 `folder`（原结构）。下载要"还原原结构"：
        存到 `data/course_files/<原文件夹>/文件`。这里逐段净化，段为空/`.`/`..`
        一律丢掉，防止目录穿越；全空返回 ""（=根目录，平铺）。
        """
        segs = []
        for seg in str(folder or "").replace("\\", "/").split("/"):
            seg = seg.strip()
            if not seg or seg in (".", ".."):
                continue
            segs.append(Scanner._safe_name(seg, "folder"))
        return "/".join(segs)

    def _file_data_id_wait(self, name: str, timeout_s: float = 8.0):
        """等目标文件行渲染出来再取 dataId。

        为什么必须等：资料列表是**异步懒渲染**的。实测（真实课程页）点开"资料"
        标签后立刻查 DOM，只有 3 行（含 1 个文件），另一个文件约 3 秒后才出现；
        此时 _file_data_id 返回 None，就会白白掉进点击兜底 → 触发
        "Frame was detached"（真实事故里第 2 个文件失败的成因）。
        数据本来就能下，只是"问得太早"。
        """
        deadline = time.time() + max(0.5, float(timeout_s))
        did, fr = self._file_data_id(name)
        if did:
            return did, fr
        # 文件夹要展开才有里面的文件；展开后重新等
        try:
            self._expand_folders()
        except Exception:
            pass
        while time.time() < deadline:
            time.sleep(0.35)
            did, fr = self._file_data_id(name)
            if did:
                return did, fr
        return None, None

    def _download_one_file(self, name: str, save_dir, log=None,
                           href: str = "", force_fallback: bool = False,
                           data_id: str = "", frame=None) -> dict:
        """下载单个资料文件。

        尝试顺序（2026-10-12 依据**真实资料页 DOM**（data/debug_coursefilesdl_*
        .html）+ 真事故日志重排）：
          1. **清单里的 downloadData 直链**（新皮肤每行自带「下载」锚点，最稳）；
          2. **dataId → getFileDownloadUrl / 按站点规律构造下载地址** + Referer 请求；
          3. 找到行/元素后 **先隐藏遮罩再点击**（点击只作兜底）；
          4. 仍不行 → 报失败并留 dump 现场。

        旧实现的三处硬伤（都被真实日志咬过，别改回去）：
          * JS 侧的名字规范化与 Python 不一致 → 带全角括号的文件名"未取到 dataId"；
          * `force_fallback=real_href` 把语义写反了 → 有直链反而跳过直连，直奔点击；
          * 点击兜底用 Playwright 元素句柄，换一次 iframe 就 "Frame was detached"。

        注意 **force=True 并不能绕过遮挡**（实测：遮罩在时 force 点击同样超时，
        因为指针事件仍被遮罩吃掉、点击根本到不了链接）。真正管用的是先把遮罩
        `display:none`（见 _clear_masks）——实测隐藏遮罩后 force=False 也能点到。
        force 保留只为顺带跳掉"位置稳定/可见"这类等待，不是遮挡的解药。
        """
        last_err = ""
        ref = self._referer(frame)

        # 尝试1：清单直链（downloadData?…）→ 带 Referer 请求
        real_href = bool(href) and not str(href).strip().lower().startswith("javascript:")
        if real_href and not force_fallback:
            r = self._download_by_href(href, name, save_dir, log, referer=ref)
            if r.get("ok"):
                return r
            last_err = str(r.get("error") or "")[:80]
            self._log(log, "[资料] 直链失败(%s: %s)，改用 dataId/点击"
                      % (name, last_err))

        # 尝试2（主路径）：dataId → 真下载地址 → 带 Referer 请求
        if not force_fallback:
            did = str(data_id or "")
            if not did:
                # 必须"等"列表渲染完：懒加载下立刻查会漏掉后面的文件（真实事故第 2 个
                # 文件失败的原因），进而掉进点击兜底并触发 Frame was detached。
                did, fr = self._file_data_id_wait(name)
                if fr is not None:
                    frame = fr
            if did:
                r = self._download_via_data_id(did, name, save_dir, log, frame)
                if r.get("ok"):
                    return r
                last_err = str(r.get("error") or "")[:80]
                # 主路径为何失败要说清楚，否则被兜底的错顶掉（真实教训）
                self._log(log, "[资料] 主路径失败(%s: %s)，改用点击"
                          % (name, last_err))
            elif not real_href:
                self._log(log, "[资料] 未取到 dataId(%s)，改用点击" % name)

        # 尝试3：点击兜底（必须先隐藏遮罩——force 绕不过遮挡，实测）
        for _attempt in (1, 2):
            try:
                self._clear_masks(log)
            except Exception as e:
                self._log(log, "[资料] 清遮罩失败(忽略): " + str(e)[:60])
            row = self._row_for(name, data_id)
            mode = ""
            if row is not None:
                # 行内 JS 点击（不吃元素句柄失效），并同时等下载事件
                try:
                    with self.page.expect_download(timeout=10000) as dl:
                        mode = self._click_download_entry(row)
                    if mode:
                        d = dl.value
                        path = str(pathlib.Path(str(save_dir)) /
                                   self._safe_name(d.suggested_filename or name, name))
                        d.save_as(path)
                        self._log(log, "[资料] 已下载(行内点击:%s): %s" % (mode, name))
                        return {"name": name, "ok": True, "path": path}
                except Exception as e:
                    last_err = str(e)[:80]
                    if not mode:
                        self._log(log, "[资料] 行内点击没产生下载(%s)" % name)
            # 老皮肤/夹具：按文本找 <a>，用元素句柄点
            try:
                el, frm = self._find_file_element(name)
            except Exception as e:
                # 切标签/导航会让旧 Frame 句柄失效（"Frame was detached"）→ 重找一次
                last_err = "查找元素失败: " + str(e)[:60]
                self._log(log, "[资料] " + last_err)
                time.sleep(0.8)
                continue
            if el is None:
                if row is None:
                    return {"name": name, "ok": False, "error": "资料列表里没找到该文件"}
                continue
            try:
                # 关键：expect_download 只在 Page 上有，Frame 上没有！
                # 旧代码写 frm.expect_download(...) → AttributeError:
                # 'Frame' object has no attribute 'expect_download'，
                # 于是点击兜底**从来没成功过**（被 except 吞成"下载失败"）。
                with self.page.expect_download(timeout=10000) as dl:
                    el.click(timeout=4000, force=True)
                d = dl.value
                path = str(pathlib.Path(str(save_dir)) /
                           self._safe_name(d.suggested_filename or name, name))
                d.save_as(path)
                self._log(log, "[资料] 已下载: " + name)
                return {"name": name, "ok": True, "path": path}
            except Exception as e:
                last_err = str(e)[:80]
            # 尝试3b：点开详情页找『下载』按钮（同样先清遮罩）
            try:
                self._clear_masks(log)
                el.click(timeout=4000, force=True)
                time.sleep(1.5)
                for fr in self._frames():
                    for sel in ("a.download", ".downBtn a", ".download a",
                                "a[onclick*='down']", "text=下载"):
                        try:
                            btn = fr.query_selector(sel)
                            if btn and btn.is_visible():
                                with self.page.expect_download(timeout=15000) as dl2:
                                    btn.click(timeout=4000, force=True)
                                d = dl2.value
                                path = str(pathlib.Path(str(save_dir)) /
                                           self._safe_name(d.suggested_filename or name, name))
                                d.save_as(path)
                                self._log(log, "[资料] 已下载(经详情页): " + name)
                                return {"name": name, "ok": True, "path": path}
                        except Exception as e2:
                            last_err = str(e2)[:80]
            except Exception as e2:
                last_err = str(e2)[:80]
        return {"name": name, "ok": False, "error": "下载失败: " + (last_err or "未知原因")}

    def _find_file_element(self, name: str):
        """按文件名找 <a>（返回 (element, frame)）。名称做规范化后比较，
        避免列表阶段的 name 与下载阶段的 inner_text 因空白/换行不一致而错配。"""
        want = self._norm_name(name)
        for fr in self._frames():
            try:
                els = fr.query_selector_all("a")
            except Exception:
                continue
            for a in els:
                try:
                    txt = (a.inner_text() or "").strip()
                    if not txt:
                        continue
                    cand = [x.strip() for x in txt.splitlines() if x.strip()]
                    if any(self._norm_name(c) == want for c in cand) or \
                       self._norm_name(txt) == want:
                        return a, fr
                except Exception:
                    continue
        return None, None

    @staticmethod
    def _norm_name(s: str) -> str:
        """名称规范化：去空白、全角转半角、小写，便于稳健比对。"""
        t = str(s or "").strip().lower()
        t = "".join(chr(ord(c) - 0xFEE0) if 0xFF01 <= ord(c) <= 0xFF5E else c
                    for c in t)
        return re.sub(r"\s+", "", t)