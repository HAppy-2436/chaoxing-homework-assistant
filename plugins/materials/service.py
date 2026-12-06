# -*- coding: utf-8 -*-
"""材料库：把每份实验材料（PPT/Word/PDF…）提前存好，生成报告时自动匹配绑定。

用户的典型用法：手头有十几个 PPT，一个 PPT 对应一个实验——一次性全部加入材料库，
之后每个任务（实验）自动绑定对应那份材料，不用每次手工『关联材料』。

匹配依据（一个实验一份材料，序号+关键词都确定）：
- 实验序号：实验一/第1次/lab2/exp3/二、… 中英文序号一致强加分，冲突强降权；
- 关键词：标题与文件名的拉丁词/中文词互相包含（ProtocolLayer ↔ protocol layer 等）。
歧义（同分/低分）时不乱绑，留给用户确认。
"""
from __future__ import annotations
import os
import re
import json

_CNUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
         "七": 7, "八": 8, "九": 9, "十": 10, "十一": 11, "十二": 12,
         "十三": 13, "十四": 14, "十五": 15, "十六": 16}

_NO_RE = re.compile(r"(?:实验|实驗|實驗|第)[\s\-_\.]*([0-9]{1,2}|[一二三四五六七八九十]{1,2})")
_NO_RE_LATIN = re.compile(r"\b(?:lab|exp|experiment)[\s\-_\.]*([0-9]{1,2})\b", re.I)
_LAT_RE = re.compile(r"[a-z][a-z0-9]{2,}")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_SQUASH_RE = re.compile(r"[^a-z0-9\u4e00-\u9fff]+")

MATCH_MIN_SCORE = 5      # 低于此分不自动绑（宁缺毋滥）
MATCH_MIN_GAP = 2        # 与第二名差距太小=歧义，不绑


def _exp_no(s) -> int | None:
    """提取实验/作业序号：实验一 / 第一次 / 第2次 / lab2 / exp3 …"""
    s = str(s or "")
    m = _NO_RE.search(s)
    if m:
        tok = m.group(1)
        return int(tok) if tok.isdigit() else _CNUM.get(tok)
    m = _NO_RE_LATIN.search(s)
    if m:
        return int(m.group(1))
    return None


def _squash(s) -> str:
    return _SQUASH_RE.sub("", str(s or "").lower())


def match_score(title: str, course: str, name: str) -> int:
    """任务（标题+课程）与材料文件名的匹配分。分越高越像『这一份』。"""
    full = "%s %s" % (title or "", course or "")
    stem = os.path.splitext(os.path.basename(str(name or "")))[0]
    score = 0
    nt, nn = _exp_no(full), _exp_no(stem)
    if nt is not None and nn is not None:
        if nt == nn:
            score += 5
        else:
            score -= 3        # 序号冲突：基本不是这份
    t_sq, n_sq = _squash(full), _squash(stem)
    for w in set(_LAT_RE.findall(str(full).lower())):
        if _squash(w) and _squash(w) in n_sq:
            score += 2
    for w in set(_LAT_RE.findall(stem.lower())):
        if _squash(w) and _squash(w) in t_sq:
            score += 2
    for w in set(_CJK_RE.findall(str(full))):
        if w in stem:
            score += 2
    for w in set(_CJK_RE.findall(stem)):
        if w in str(full):
            score += 2
    return score


class MaterialLibrary:
    """材料库（存 kv 表）三档归属：

    - 实验材料（一个实验一份，PPT 等）：按实验序号+关键词匹配到对应任务；
    - **课程材料**（这门课每次作业都该带：课程手册、课程模板）：按 course_id 归属；
    - 通用材料（每门课每次实验都复用的 Word/模板等）：所有任务都自动带上。

    中间这档就是"两门课各有一套资料、每门课还有多次作业"需要的那一层：
    以前只有"一份"和"全体"两档，课程级的复用无处安放。
    """

    KEY = "matlib_files"          # 实验材料（一个实验一份）
    SHARED_KEY = "matlib_shared"  # 通用材料（每次实验都用）
    COURSE_PREFIX = "matlib_course:"   # 课程材料（这门课都用）

    def __init__(self, db):
        self.db = db

    # ---------- 库管理 ----------
    def _get(self, key) -> list:
        try:
            v = self.db.kv_get(key, default=[])
        except Exception:
            v = []
        return [str(x) for x in (v or [])]

    def files(self) -> list:
        """实验材料（一个实验一份）。"""
        return self._get(self.KEY)

    def shared(self) -> list:
        """通用材料（每次实验复用）。"""
        return self._get(self.SHARED_KEY)

    def course_key(self, course_id) -> str:
        return "%s%s" % (self.COURSE_PREFIX, str(course_id or ""))

    def course_files(self, course_id) -> list:
        """某个课程的材料。"""
        if not course_id:
            return []
        return self._get(self.course_key(course_id))

    def course_ids(self) -> list:
        """有哪些课程存了材料。"""
        try:
            rows = self.db.conn.execute(
                "SELECT key FROM kv WHERE key LIKE ?",
                (self.COURSE_PREFIX + "%",)).fetchall()
        except Exception:
            return []
        return sorted(str(r[0])[len(self.COURSE_PREFIX):] for r in rows)

    def shared_for(self, course_id="") -> list:
        """某任务实际会带的"公共材料"：课程材料 + 通用材料（去重，先课程后通用）。"""
        out, seen = [], set()
        for f in list(self.course_files(course_id)) + list(self.shared()):
            n = os.path.basename(str(f)).lower()
            if n in seen:
                continue
            seen.add(n)
            out.append(f)
        return out

    def _all_keys(self) -> list:
        return [self.KEY, self.SHARED_KEY] + [self.course_key(c) for c in self.course_ids()]

    def add(self, paths, shared: bool = False, course_id: str = "") -> dict:
        if course_id:
            key = self.course_key(course_id)
        else:
            key = self.SHARED_KEY if shared else self.KEY
        cur = self._get(key)
        all_names = {os.path.basename(x).lower() for k in self._all_keys()
                     for x in self._get(k)}
        added, skipped = [], []
        for p in (paths or []):
            p = str(p)
            if not os.path.exists(p):
                skipped.append((p, "文件不存在"))
                continue
            if os.path.basename(p).lower() in all_names:
                skipped.append((p, "已存在（同名）"))
                continue
            cur.append(p)
            all_names.add(os.path.basename(p).lower())
            added.append(p)
        try:
            self.db.kv_set(key, cur)
        except Exception:
            pass
        return {"added": added, "skipped": skipped,
                "files": self.files(), "shared": self.shared(),
                "course_id": str(course_id or ""),
                "course_files": self.course_files(course_id) if course_id else []}

    def remove(self, names) -> dict:
        want = {os.path.basename(str(x)).lower() for x in (names or [])}
        for key in self._all_keys():
            cur = [x for x in self._get(key) if os.path.basename(x).lower() not in want]
            try:
                self.db.kv_set(key, cur)
            except Exception:
                pass
        return {"files": self.files(), "shared": self.shared(), "removed": len(want)}

    def set_shared(self, names, shared: bool = True, course_id: str = "") -> dict:
        """切换归属：实验材料 ↔ 课程材料 ↔ 通用材料。

        - `course_id` 非空 → 移进该课程；
        - `shared=True` → 移进通用；
        - 否则 → 移回"一个实验一份"。
        """
        want = {os.path.basename(str(x)).lower() for x in (names or [])}
        if course_id:
            dst_key = self.course_key(course_id)
        else:
            dst_key = self.SHARED_KEY if shared else self.KEY
        moved = []
        for key in self._all_keys():
            if key == dst_key:
                continue
            cur = self._get(key)
            take = [x for x in cur if os.path.basename(x).lower() in want]
            if not take:
                continue
            cur = [x for x in cur if os.path.basename(x).lower() not in want]
            try:
                self.db.kv_set(key, cur)
            except Exception:
                pass
            moved += take
        dst = self._get(dst_key)
        have = {os.path.basename(x).lower() for x in dst}
        dst += [x for x in moved if os.path.basename(x).lower() not in have]
        try:
            self.db.kv_set(dst_key, dst)
        except Exception:
            pass
        return {"files": self.files(), "shared": self.shared(), "moved": moved,
                "course_id": str(course_id or ""),
                "course_files": self.course_files(course_id) if course_id else []}

    def clear(self):
        try:
            self.db.kv_set(self.KEY, [])
            self.db.kv_set(self.SHARED_KEY, [])
            for c in self.course_ids():
                self.db.kv_set(self.course_key(c), [])
        except Exception:
            pass

    # ---------- 匹配 ----------
    def best_match(self, title: str, course: str = ""):
        """返回 (score, path) 或 None（低分/歧义 → None，不乱绑）。"""
        scored = []
        for f in self.files():
            scored.append((match_score(title, course, f), f))
        scored.sort(key=lambda x: (-x[0], x[1]))
        if not scored:
            return None
        top, second = scored[0], (scored[1] if len(scored) > 1 else (0, ""))
        if top[0] < MATCH_MIN_SCORE:
            return None
        if top[0] - second[0] < MATCH_MIN_GAP:
            return None
        return (top[0], top[1])

    def rank(self, title: str, course: str = "", top_n: int = 3) -> list:
        scored = sorted(((match_score(title, course, f), f) for f in self.files()),
                        key=lambda x: (-x[0], x[1]))
        return scored[:top_n]
