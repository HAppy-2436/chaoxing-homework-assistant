# -*- coding: utf-8 -*-
"""个人信息与课表（data/profile.yaml）：姓名/学号/班级 + 课程→任课教师映射。

用途：
- 生成报告自动署名（姓名/学号/学院/班级）；
- 按任务课程名自动带出任课教师（来自课表）。
课表解析：粘贴文本/CSV 启发式 + 文件导入（.txt/.csv/.tsv，.xlsx 尝试 openpyxl）。
解析不出的行如实报错，不瞎猜。

由 plugins/profile/service.py 承载实现；app/services/profile.py 为再导出 shim。
"""
from __future__ import annotations
import os
import re
import csv
import io
from dataclasses import dataclass, asdict
from pathlib import Path
from kernel.paths import BASE_DIR

PROFILE_PATH = Path(BASE_DIR) / "data" / "profile.yaml"

_WEEK_RE = re.compile(r"周[一二三四五六日天1-7]|星期[一二三四五六日天1-7]|mon|tue|wed|thu|fri|sat|sun", re.I)
_PERIOD_RE = re.compile(r"第?\d+[-~—、,，]\d+节?|\d+节")
_FULLWEEKS_RE = re.compile(r"\d+([-~—]\d+)?周|单周|双周|全周")
_ROOM_RE = re.compile(r"^[A-Za-z]?\d{1,4}[A-Za-z]?$|^[A-Za-z]{1,3}\d{2,4}$")
_TEACHER_HINT_RE = re.compile(r"(教师|老师|任课|导师)[:：\s]*([\u4e00-\u9fa5]{2,4})")
_NAME_LIKE_RE = re.compile(r"^[\u4e00-\u9fa5]{2,4}$")
# 校区/楼宇/状态类词：绝不是教师（曾把"东校区"误认成老师）
_NON_TEACHER_RE = re.compile(
    r"校区|本部|分部|分校|线上|线下|待定|暂无|未定|必修|选修|考查|考试|上机|机房|"
    r"另行通知|课程|教学|实践|实验|实训|作业|答疑|辅导")
_CAMPUS_RE = re.compile(r"^[\u4e00-\u9fa5]{1,4}(校区|本部|分部|分校|教学区)$")
_ROOM_LIKE_RE = re.compile(r"^[A-Za-z\u4e00-\u9fa5]{1,8}[A-Za-z]?\d{1,4}[A-Za-z]?$")
_NON_TEACHER_END = re.compile(r"[区楼馆部场园室厅线校]$")


@dataclass
class Course:
    name: str = ""
    teacher: str = ""
    classroom: str = ""
    weeks: str = ""
    day: str = ""
    period: str = ""


def _norm(s: str) -> str:
    """归一化课程名：去空格/括号内容/全半角小写。"""
    s = re.sub(r"[\s\u3000]+", "", str(s or ""))
    s = re.sub(r"[（(][^）)]*[）)]", "", s)
    return s.lower()


class Profile:
    """个人信息 + 课表（YAML 持久化在 data/profile.yaml）。"""

    def __init__(self, path=None):
        self.path = Path(path) if path else PROFILE_PATH
        self.name = ""
        self.student_id = ""
        self.college = ""
        self.major = ""
        self.klass = ""
        self.grade = ""
        self.phone = ""
        self.courses: list[Course] = []
        self.load()

    # ---------- 存取 ----------
    def load(self):
        try:
            if self.path.exists():
                import yaml
                d = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
                self.name = str(d.get("name") or "")
                self.student_id = str(d.get("student_id") or "")
                self.college = str(d.get("college") or "")
                self.major = str(d.get("major") or "")
                self.klass = str(d.get("klass") or "")
                self.grade = str(d.get("grade") or "")
                self.phone = str(d.get("phone") or "")
                self.courses = [Course(**{k: str(v or "") for k, v in c.items()})
                                for c in (d.get("courses") or []) if isinstance(c, dict)]
        except Exception:
            pass
        return self

    def save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            import yaml
            d = {"name": self.name, "student_id": self.student_id,
                 "college": self.college, "major": self.major,
                 "klass": self.klass, "grade": self.grade,
                 "phone": self.phone,
                 "courses": [asdict(c) for c in self.courses]}
            self.path.write_text(yaml.safe_dump(d, allow_unicode=True),
                                 encoding="utf-8")
            return True
        except Exception:
            return False

    # ---------- 课程→教师 ----------
    def teacher_for(self, course_name: str) -> str:
        """按课程名找任课教师（归一化匹配：相等/互相包含）。"""
        target = _norm(course_name)
        if not target:
            return ""
        best = ""
        for c in self.courses:
            cn = _norm(c.name)
            if not cn or not c.teacher:
                continue
            if cn == target:
                return c.teacher
            if cn in target or target in cn:
                if not best or len(cn) > len(_norm(best)):
                    best = c.teacher
        return best

    def identity_block(self, course_name: str = "") -> str:
        """报告署名块：有个人信息才出现，任课教师来自课表。"""
        if not any((self.name, self.student_id, self.college, self.major, self.klass)):
            return ""   # 没填个人信息就不贴署名块
        lines = []
        ident = "  ".join(x for x in (
            ("姓名：" + self.name) if self.name else "",
            ("学号：" + self.student_id) if self.student_id else "",
        ) if x)
        if ident:
            lines.append(ident)
        org = "  ".join(x for x in (
            ("学院：" + self.college) if self.college else "",
            ("专业：" + self.major) if self.major else "",
            ("班级：" + self.klass) if self.klass else "",
        ) if x)
        if org:
            lines.append(org)
        teacher = self.teacher_for(course_name) if course_name else ""
        if course_name or teacher:
            lines.append("  ".join(x for x in (
                ("课程：" + course_name) if course_name else "",
                ("任课教师：" + teacher) if teacher else "",
            ) if x))
        if not lines:
            return ""
        return "【报告署名】\n" + "\n".join(lines)

    # ---------- 课表解析 ----------
    def merge_courses(self, new_courses: list) -> int:
        """去重合并（课程名+教师 相同视为重复）。返回新增数。"""
        seen = {_norm(c.name) + "|" + _norm(c.teacher) for c in self.courses}
        added = 0
        for c in new_courses:
            key = _norm(c.name) + "|" + _norm(c.teacher)
            if key not in seen and (_norm(c.name) or c.teacher):
                self.courses.append(c)
                seen.add(key)
                added += 1
        return added

    @classmethod
    def parse_schedule_text(cls, text: str) -> tuple:
        """解析课表文本 → (courses, errors)。

        支持：带表头的 CSV/制表符表格（最准）；逐行课表行（启发式）。
        """
        text = str(text or "")
        if not text.strip():
            return [], ["内容为空"]
        lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
        # 1) 表头行 → 列映射（精确）
        header_idx = None
        for i, ln in enumerate(lines[:3]):
            if re.search(r"课程|科目", ln) and re.search(r"教师|老师|任课", ln):
                header_idx = i
                break
        if header_idx is not None:
            courses, errs = cls._parse_table(lines[header_idx:])
            if courses or errs:
                return courses, errs
        # 2) 逐行启发式
        courses, errs = [], []
        for ln in lines:
            c = cls._parse_line(ln)
            if c is not None:
                courses.append(c)
            else:
                errs.append("无法解析：%s" % ln.strip()[:60])
        return courses, errs

    @classmethod
    def _parse_table(cls, lines: list) -> tuple:
        """表头 CSV/TSV/多空格表格 → 列映射解析。"""
        delim = ","
        if "\t" in lines[0]:
            delim = "\t"
        elif re.search(r"\s{2,}", lines[0]) and "," not in lines[0]:
            delim = None   # 多空格列
        rows = []
        for ln in lines:
            if delim:
                rows.append(next(csv.reader(io.StringIO(ln), delimiter=delim)))
            else:
                rows.append(re.split(r"\s{2,}", ln.strip()))
        header = [h.strip() for h in rows[0]]

        def find(*pats):
            for i, h in enumerate(header):
                for p in pats:
                    if re.search(p, h):
                        return i
            return -1
        i_name = find(r"课程|科目")
        i_teacher = find(r"教师|老师|任课")
        i_room = find(r"教室|地点")
        i_campus = find(r"校区")
        i_weeks = find(r"周次|周")
        i_day = find(r"星期|天次")
        i_period = find(r"节次|时间|节")
        courses, errs = [], []
        for row in rows[1:]:
            def cell(i):
                return str(row[i]).strip() if 0 <= i < len(row) else ""
            name = cell(i_name)
            if not name:
                continue
            room = " ".join(x for x in (cell(i_campus), cell(i_room)) if x)
            courses.append(Course(name=name, teacher=cell(i_teacher),
                                  classroom=room, weeks=cell(i_weeks),
                                  day=cell(i_day), period=cell(i_period)))
        return courses, errs

    @classmethod
    def _parse_line(cls, line: str) -> "Course | None":
        """单行课表启发式：显式"教师：X"优先，否则 课程名=最长中文段、教师=其余人名段。

        校区/楼宇词进 classroom（绝不当教师）。
        """
        s = line.strip()
        teacher = ""
        m = _TEACHER_HINT_RE.search(s)
        if m:
            teacher = m.group(2)
            s = s[:m.start()] + " " + s[m.end():]
        day, period, weeks, room = "", "", "", ""
        skip = set()
        for tok in re.split(r"[\s,，、|；;]+", s):
            t = tok.strip()
            if not t:
                continue
            if _WEEK_RE.fullmatch(t) and not day:
                day = t
                skip.add(t)
            elif _FULLWEEKS_RE.search(t) and not weeks and not _PERIOD_RE.fullmatch(t):
                weeks = t
                skip.add(t)
            elif _PERIOD_RE.search(t) and not period:
                period = t
                skip.add(t)
            elif _CAMPUS_RE.match(t):
                # 校区词：归教室信息（"东校区 实验楼B201"）
                room = (t + (" " + room if room else ""))
                skip.add(t)
            elif _ROOM_LIKE_RE.match(t) and re.search(r"\d", t):
                room = (room + " " + t) if room else t
                skip.add(t)
        # 中文段：最长=课程名，其余短段（2-4字）候选教师（校区/楼宇类排除）
        segs = [x for x in re.split(r"[\s,，、|；;()（）\[\]【】]+", s)
                if re.fullmatch(r"[\u4e00-\u9fa5]{2,12}", x or "")
                and not _WEEK_RE.fullmatch(x) and x not in skip]
        name, cands = "", []
        for seg in segs:
            if len(seg) > len(name):
                name, cands = seg, ([name] if name else []) + cands
            else:
                cands.append(seg)
        if not teacher:
            for c in cands:
                if (2 <= len(c) <= 4 and not _NON_TEACHER_RE.search(c)
                        and not _NON_TEACHER_END.search(c)):
                    teacher = c
                    break
        if not name:
            return None
        return Course(name=name, teacher=teacher, classroom=room,
                      weeks=weeks, day=day, period=period)

    def import_schedule_file(self, path: str) -> tuple:
        """导入课表文件：.txt/.csv/.tsv 直读；.docx 表格（含网格课表）；
        .doc 老格式文本级提取；图片走 OCR；.xlsx 尝试 openpyxl。"""
        p = Path(path)
        if not p.exists():
            return [], ["文件不存在: " + str(path)]
        ext = p.suffix.lower()
        try:
            if ext == ".docx":
                return self._docx_schedule(p)
            if ext == ".doc":
                from plugins.document.service import extract_file_cached
                r = extract_file_cached(str(p))
                if not (r.ok and (r.text or "").strip()):
                    return [], [r.error or "老版 .doc 未能提取到文本（可另存为 .docx）"]
                return self.parse_schedule_text(r.text)
            if ext in (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp"):
                from plugins.document.service import ocr_image, ocr_available
                if not ocr_available():
                    return [], ["未安装 OCR 组件，无法识别图片课表（可粘贴文本或导入 Word/CSV）"]
                txt = ocr_image(str(p))
                if not (txt or "").strip():
                    return [], ["图片中未识别到文字"]
                return self.parse_schedule_text(txt)
            if ext == ".xlsx":
                try:
                    import openpyxl
                except Exception:
                    return [], [".xlsx 需要 openpyxl（可另存为 .csv 再导入）"]
                wb = openpyxl.load_workbook(str(p), read_only=True, data_only=True)
                lines = []
                for ws in wb.worksheets:
                    for row in ws.iter_rows(values_only=True):
                        cells = [str(x).strip() for x in row if x is not None and str(x).strip()]
                        if cells:
                            lines.append(",".join(cells))
                text = "\n".join(lines)
            else:
                for enc in ("utf-8-sig", "utf-8", "gb18030"):
                    try:
                        text = p.read_text(encoding=enc)
                        break
                    except Exception:
                        continue
                else:
                    return [], ["无法识别文件编码"]
        except Exception as e:
            return [], ["读取失败: " + str(e)[:80]]
        return self.parse_schedule_text(text)

    # ---------- Word 课表 ----------
    @staticmethod
    def _docx_schedule(p: Path) -> tuple:
        """Word 课表：优先按表格解析（表头列映射/网格课表/逐行），段落文本兜底。"""
        try:
            from docx import Document
        except Exception:
            return [], ["缺少 python-docx 组件"]
        try:
            doc = Document(str(p))
        except Exception as e:
            return [], ["打开失败: " + str(e)[:60]]
        courses, errs = [], []
        for tbl in doc.tables:
            grid = [[c.text.strip().replace("\r", " ")
                     for c in row.cells] for row in tbl.rows]   # 保留换行（课表单元格分层）
            cs, es = Profile._parse_table_grid(grid)
            courses += cs
            errs += es
        if not courses:
            paras = [pp.text.strip() for pp in doc.paragraphs if pp.text.strip()]
            if paras:
                cs, es = Profile.parse_schedule_text("\n".join(paras))
                courses += cs
                errs += es
        return courses, errs

    @classmethod
    def _parse_table_grid(cls, grid: list) -> tuple:
        """表格矩阵：表头列映射 > 网格课表（首行星期、首列节次）> 逐行启发式。"""
        if not grid or not grid[0]:
            return [], []
        header = [str(h or "") for h in grid[0]]
        # a) 表头模式（首行含 课程+教师）→ 转 CSV 复用列映射
        if (any(re.search(r"课程|科目", h) for h in header)
                and any(re.search(r"教师|老师|任课", h) for h in header)):
            text = "\n".join(",".join(x.replace("\n", " ") for x in row)
                             for row in grid)
            return cls.parse_schedule_text(text)
        # b) 网格课表：首行=星期（列）、首列=时段（行）。
        #    按【先列后行】遍历：一整天的课连续出（周一各节→周二各节…）。
        day_cols = [cls._cell_day(h) for h in header]
        if any(day_cols):
            courses, seen = [], set()
            for i in range(1, len(header)):
                day = day_cols[i] if i < len(day_cols) else ""
                if not day:
                    continue
                for row in grid[1:]:
                    period = cls._cell_period(str(row[0] or "")) if row else ""
                    cell = str(row[i] if i < len(row) else "").strip()
                    if not cell:
                        continue
                    c = cls._parse_course_cell(cell)   # 教务课表专用解析
                    if c is None:
                        continue
                    if not c.day:
                        c.day = day
                    if not c.period:
                        c.period = period
                    key = (c.day, c.name, c.teacher, c.period)
                    if key in seen:
                        continue   # 合并单元格展开导致的同课重复
                    seen.add(key)
                    courses.append(c)
            return courses, []
        # c) 无表头：整行拼接逐行启发式（标题/信息表不产课）
        courses = []
        for row in grid:
            flat = " ".join(x.replace("\n", " ") for x in row if x)
            c = cls._parse_line(flat)
            if c is not None and (c.teacher or c.day or c.period):
                courses.append(c)
        return courses, []

    @classmethod
    def _parse_course_cell(cls, cell: str):
        """教务课表单元格专用解析：
        行0=课名；行1=教学班代码（忽略）；
        行2=(教学周) (节次 时间) 校区 教室  教师。
        教学周不识别（与作业无关）；周次括号组直接丢弃。"""
        lines = [l.strip().replace("\xa0", " ")
                 for l in (cell or "").splitlines() if l.strip()]
        if not lines:
            return None
        if len(lines) == 1:
            return cls._parse_line(lines[0])   # 单行「课名 教师」启发式兼容
        name = lines[0]
        if re.match(r"教学班代码|^周?期?$", name) or not name:
            return None
        info = " ".join(lines[1:])
        info = re.sub(r"教学班代码[:：]\S*", "", info)
        info = re.sub(r"\([^)]*周[^)]*\)", " ", info)   # 教学周组丢弃
        # 节次：只认含「节」的括号组，如 (3-5节 9:50-12:15) → 3-5节
        period = ""
        m = re.search(r"\((\d[\d\s,、~\-]*节)", info)
        if m:
            period = m.group(1).strip()
        info_wo = re.sub(r"\([^)]*\)", " ", info)       # 剩余括号组（时间）丢
        toks = [tk for tk in re.split(r"\s+", info_wo) if tk]
        teacher = ""
        # 教师：末尾的中文姓名 token（2~4 字；只排地点/数字——不排姓氏，
        # 姓周/楼等正常教师不能误杀）
        for tk in reversed(toks):
            if (re.fullmatch(r"[\u4e00-\u9fa5]{2,4}", tk)
                    and not re.search(r"\d", tk)
                    and not re.search(r"(校区|楼|室|馆|场|中心|操场|机房|阶梯)", tk)):
                teacher = tk
                break
        room = ""
        campus = ""
        for tk in toks:
            if tk.endswith("校区"):
                campus = tk
            elif (tk != teacher
                  and (re.search(r"(楼|室|馆|场|中心|操场|机房|阶梯)", tk)
                       or re.search(r"\d", tk))
                  and not re.search(r"(校区|节|周)", tk)):
                room = (room + " " + tk).strip() if room else tk
        classroom = (campus + " " + room).strip()
        try:
            return Course(name=name, teacher=teacher, classroom=classroom,
                          day="", period=period)
        except Exception:
            return None

    @staticmethod
    def _cell_day(s: str) -> str:
        m = re.search(r"周[一二三四五六日天1-7]|星期[一二三四五六日天1-7]", str(s or ""))
        return m.group(0) if m else ""

    @staticmethod
    def _cell_period(s: str) -> str:
        m = _PERIOD_RE.search(str(s or ""))
        return m.group(0) if m else (str(s or "").strip() if re.search(r"上午|下午|晚上", str(s or "")) else "")