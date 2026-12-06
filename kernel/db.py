"""SQLite 存储：课程、任务、题目、答案、提醒记录、配置。

并发安全（P0-4）：WAL + busy_timeout + 全局写锁（GUI/提醒/监视线程共用连接不丢写）；
replace_questions 单事务（失败回滚不落半套题）；启动轮转备份防数据全丢。

本文件从 app/storage/db.py 迁入内核，作为共享存储；插件如需独立命名空间，
用 `kv_` 前缀或另建表（表名加插件 id 前缀），不互相覆盖。
"""
from __future__ import annotations
import json
import shutil
import threading
import time
import sqlite3
from pathlib import Path
from typing import Any, Optional

from kernel.paths import DATA_DIR, guard_db_path

DEFAULT_DB = DATA_DIR / "app.db"


class Database:
    def __init__(self, path: Path | str = DEFAULT_DB):
        # 唯一收口点：测试进程若指向生产库，guard_db_path 会换成临时库并告警。
        # （真实事故：测试把夹具任务写进了用户真实库，列表里出现"没课程的作业"。）
        self.path = Path(guard_db_path(path))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()   # 所有写操作串行化，避免 database is locked
        self._init_tables()
        self._backup_if_due()

    def _init_tables(self):
        with self._lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA busy_timeout=5000")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            cur = self.conn.cursor()
            cur.executescript("""
        CREATE TABLE IF NOT EXISTS courses (
            course_id TEXT PRIMARY KEY,
            class_id TEXT, cpi TEXT, name TEXT, teacher TEXT, enc TEXT, url TEXT,
            raw TEXT
        );
        CREATE TABLE IF NOT EXISTS tasks (
            task_id TEXT PRIMARY KEY,
            title TEXT, course_id TEXT, course_name TEXT, class_id TEXT, cpi TEXT,
            enc TEXT, url TEXT, task_type TEXT, status TEXT, stage TEXT, deadline TEXT,
            deadline_ts REAL, is_exam INTEGER, extra TEXT, updated_at REAL
        );
        CREATE TABLE IF NOT EXISTS questions (
            task_id TEXT, qid TEXT,
            content TEXT, qtype INTEGER, options TEXT,
            blanks INTEGER, score REAL, raw TEXT,
            PRIMARY KEY (task_id, qid)
        );
        CREATE TABLE IF NOT EXISTS answers (
            task_id TEXT, qid TEXT,
            value TEXT, confidence REAL, source TEXT, rationale TEXT,
            raw TEXT,
            reliability TEXT,
            true_value TEXT,
            created_at REAL,
            PRIMARY KEY (task_id, qid)
        );
        CREATE TABLE IF NOT EXISTS reminders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT, rule_name TEXT, fire_at REAL, notified INTEGER DEFAULT 0,
            created_at REAL
        );
        CREATE TABLE IF NOT EXISTS kv (
            key TEXT PRIMARY KEY, value TEXT
        );
        """)
        self.conn.commit()
        self._migrate()

    def _backup_if_due(self, keep: int = 5):
        """启动时轮转备份 app.db（每天最多一份，保留 keep 份），防单文件损坏全丢。"""
        try:
            if not self.path.exists() or self.path.stat().st_size == 0:
                return
            bdir = self.path.parent / "backups"
            bdir.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d")
            dst = bdir / (self.path.stem + "_" + stamp + ".db")
            if not dst.exists():
                shutil.copy2(str(self.path), str(dst))
            olds = sorted(bdir.glob(self.path.stem + "_*.db"))
            for p in olds[:-keep]:
                try:
                    p.unlink()
                except Exception:
                    pass
        except Exception:
            pass

    def _migrate(self):
        """旧版 questions/answers 以 qid 单列为主键（题号索引跨任务会互相覆盖），
        迁移为 (task_id, qid) 复合主键。"""
        for tbl in ("questions", "answers"):
            try:
                cols = self.conn.execute("PRAGMA table_info(%s)" % tbl).fetchall()
                pk = [r["name"] for r in cols if r["pk"]]
                if pk == ["qid"]:
                    self.conn.execute("""
                        CREATE TABLE %s_new AS SELECT * FROM %s WHERE 0
                    """ % (tbl, tbl))
                    self.conn.execute("""
                        INSERT OR REPLACE INTO %s_new SELECT * FROM %s
                    """ % (tbl, tbl))
                    self.conn.execute("DROP TABLE %s" % tbl)
                    self.conn.execute("ALTER TABLE %s_new RENAME TO %s" % (tbl, tbl))
                    self.conn.execute(
                        "CREATE UNIQUE INDEX IF NOT EXISTS ux_%s ON %s(task_id, qid)" % (tbl, tbl))
                    self.conn.commit()
            except Exception:
                pass
        for tbl, col, typ in (("answers", "raw", "TEXT"), ("tasks", "stage", "TEXT"),
                              ("answers", "reliability", "TEXT"),
                              ("answers", "true_value", "TEXT"),
                              ("reminders", "hours", "REAL"),
                              ("reminders", "attempts", "INTEGER DEFAULT 0")):
            try:
                cols = [r["name"] for r in
                        self.conn.execute("PRAGMA table_info(%s)" % tbl).fetchall()]
                if col not in cols:
                    self.conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (tbl, col, typ))
                    self.conn.commit()
            except Exception:
                pass

    # ---------- 课程 ----------
    def upsert_course(self, c: dict):
        with self._lock:
            self.conn.execute("""
                INSERT OR REPLACE INTO courses
                (course_id, class_id, cpi, name, teacher, enc, url, raw)
                VALUES (?,?,?,?,?,?,?,?)
            """, (c.get("course_id"), c.get("class_id"), c.get("cpi"), c.get("name"),
                  c.get("teacher"), c.get("enc"), c.get("url"), json.dumps(c, ensure_ascii=False)))
            self.conn.commit()

    def list_courses(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM courses")]

    # ---------- 任务 ----------
    def upsert_task(self, t: dict, only: tuple | None = None):
        """写任务行。only=('status',) 时只更新指定列，避免扫描落库把监视器刚写的
        状态用旧内存数据整行覆盖（P0-4：三方状态不一致）。"""
        cols_full = ("title", "course_id", "course_name", "class_id", "cpi", "enc", "url",
                     "task_type", "status", "stage", "deadline", "deadline_ts", "is_exam", "extra")
        cols = tuple(c for c in cols_full if only is None or c in only)
        if not cols:
            return
        sets = ", ".join("%s=?" % c for c in cols)
        vals = []
        for c in cols:
            v = t.get(c)
            if c == "is_exam":
                v = 1 if v else 0
            elif c == "extra":
                v = json.dumps(v or {}, ensure_ascii=False)
            vals.append(v)
        with self._lock:
            self.conn.execute("""
                INSERT INTO tasks (task_id, updated_at) VALUES (?,?)
                ON CONFLICT(task_id) DO NOTHING
            """, (t.get("task_id"), time.time()))
            self.conn.execute(
                "UPDATE tasks SET %s, updated_at=? WHERE task_id=?" % sets,
                vals + [time.time(), t.get("task_id")])
            self.conn.commit()

    def list_tasks(self, only_open: bool = False) -> list[dict]:
        sql = "SELECT * FROM tasks"
        if only_open:
            sql += " WHERE status IN ('not_started','in_progress','overdue')"
        sql += " ORDER BY deadline_ts ASC"
        return [dict(r) for r in self.conn.execute(sql)]

    def get_task(self, task_id: str) -> Optional[dict]:
        r = self.conn.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
        return dict(r) if r else None

    def delete_task(self, task_id: str):
        with self._lock:
            for tbl in ("tasks", "questions", "answers"):
                self.conn.execute("DELETE FROM %s WHERE task_id=?" % tbl, (task_id,))
            self.conn.commit()

    def replace_questions(self, task_id: str, questions: list[dict]):
        """单事务替换题目：失败整体回滚，绝不落"删了旧题+半套新题"。"""
        with self._lock:
            try:
                self.conn.execute("BEGIN")
                self.conn.execute("DELETE FROM questions WHERE task_id=?", (task_id,))
                for q in questions:
                    self.conn.execute("""
                        INSERT OR REPLACE INTO questions
                        (qid, task_id, content, qtype, options, blanks, score, raw)
                        VALUES (?,?,?,?,?,?,?,?)
                    """, (q.get("qid"), task_id, q.get("content"), q.get("qtype"),
                          json.dumps(q.get("options", []), ensure_ascii=False),
                          q.get("blanks", 0), q.get("score", 0),
                          json.dumps(q.get("raw", {}), ensure_ascii=False)))
                self.conn.commit()
            except Exception:
                try:
                    self.conn.rollback()
                except Exception:
                    pass
                raise

    def list_questions(self, task_id: str) -> list[dict]:
        """读题目行。options/raw 是 JSON 列：**统一在这里解析成 list/dict**，
        绝不让字符串形态漏到上层（曾经漏出去 → 核对界面抛
        `'str' object has no attribute 'get'`）。"""
        from kernel.jsonutil import load_json_dict, load_json_list
        out = []
        for r in self.conn.execute("SELECT * FROM questions WHERE task_id=?", (task_id,)):
            d = dict(r)
            d["options"] = load_json_list(d.get("options"))
            d["raw"] = load_json_dict(d.get("raw"))
            out.append(d)
        return out

    # ---------- 答案 ----------
    def save_answer(self, task_id: str, a: dict):
        raw = a.get("raw")
        try:
            # raw 是"净化前原文"（通常是 str）——直接原样存，
            # 不要再 json.dumps 一层（那会把文本存成 "…" 带引号，读回来语义就变了）
            raw_txt = None if raw is None else (raw if isinstance(raw, str)
                                                else json.dumps(raw, ensure_ascii=False))
        except Exception:
            raw_txt = None
        # 可靠度记录单独一列（P0-11 的 raw 保持原样：净化前原文，供对照/追溯）
        rel = a.get("reliability")
        try:
            rel_txt = json.dumps(rel, ensure_ascii=False) if rel else None
        except Exception:
            rel_txt = None
        # 「故意答错」前的真答案（None 表示从未被改错）
        tv = a.get("true_value")
        try:
            tv_txt = None if tv is None else json.dumps(tv, ensure_ascii=False)
        except Exception:
            tv_txt = None
        with self._lock:
            self.conn.execute("""
                INSERT OR REPLACE INTO answers
                (qid, task_id, value, confidence, source, rationale, raw, reliability,
                 true_value, created_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)
            """, (a.get("qid"), task_id, json.dumps(a.get("value"), ensure_ascii=False),
                  a.get("confidence", 0), a.get("source", "llm"),
                  a.get("rationale", ""), raw_txt, rel_txt, tv_txt, time.time()))
            self.conn.commit()

    def list_answers(self, task_id: str) -> list[dict]:
        """读答案行。value/raw/reliability 是 JSON 列：**统一在这里解析**，
        不让字符串形态漏到上层（老库里这三列都可能是未解析的 JSON 文本）。"""
        from kernel.jsonutil import load_json_dict, load_json_list
        rows = self.conn.execute("SELECT * FROM answers WHERE task_id=?", (task_id,))
        out = []
        for r in rows:
            d = dict(r)
            # value 是 JSON 列：既可能是 JSON 文本（'[1,2]' / '"A"' / 'null'），
            # 也可能是历史行里直接写的裸字符串。真正的值不能被当字符串留着——
            # 曾经 value='null'（字符串）漏到核对界面，把"未作答"显示成"答案不匹配"。
            try:
                if isinstance(d.get("value"), str):
                    v = d["value"].strip()
                    if v == "null":
                        d["value"] = None
                    elif v[:1] in ('{', '[', '"'):
                        d["value"] = json.loads(v)
            except Exception:
                pass
            raw = d.get("raw")
            if isinstance(raw, str) and raw.strip()[:1] in ("{", "["):
                parsed = load_json_dict(raw) if raw.strip().startswith("{") else load_json_list(raw)
                d["raw"] = parsed if parsed else raw
            if not isinstance(d.get("raw"), (dict, list)):
                d["raw"] = raw      # raw 语义特殊："净化前原文"字符串要原样保留
            d["reliability"] = load_json_dict(d.get("reliability"))
            # true_value（真答案）：与 value 同口径解析
            try:
                if isinstance(d.get("true_value"), str):
                    tv = d["true_value"].strip()
                    d["true_value"] = None if tv == "null" else (
                        json.loads(tv) if tv[:1] in ('{', '[', '"') else d["true_value"])
                elif "true_value" not in d:
                    d["true_value"] = None
            except Exception:
                pass
            out.append(d)
        return out

    # ---------- 提醒 ----------
    def add_reminder(self, task_id: str, rule_name: str, fire_at: float):
        with self._lock:
            self.conn.execute("""
                INSERT INTO reminders (task_id, rule_name, fire_at, notified, created_at)
                VALUES (?,?,?,0,?)
            """, (task_id, rule_name, fire_at, time.time()))
            self.conn.commit()

    def pending_reminders(self, now: float) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM reminders WHERE notified=0 AND fire_at<=?", (now,))]

    def drop_pending_reminders(self, task_id: str) -> int:
        """把一个任务所有未发的提醒直接作废（已交任务不再催）。返回条数。"""
        with self._lock:
            cur = self.conn.execute(
                "UPDATE reminders SET notified=1 WHERE task_id=? AND notified=0",
                (str(task_id),))
            self.conn.commit()
            return int(cur.rowcount or 0)

    def mark_reminder(self, rid: int):
        with self._lock:
            self.conn.execute("UPDATE reminders SET notified=1 WHERE id=?", (rid,))
            self.conn.commit()

    def has_reminder(self, task_id: str, rule_name: str, fire_at: float) -> bool:
        r = self.conn.execute(
            "SELECT 1 FROM reminders WHERE task_id=? AND rule_name=? AND fire_at=?",
            (task_id, rule_name, fire_at)).fetchone()
        return r is not None

    def upsert_reminder(self, task_id: str, rule_name: str, hours, fire_at: float) -> bool:
        """P2-1：去重键 (task_id, rule, hours) + UPSERT。
        - 同 key 已有行：±10 分钟漂移内不重复；漂移大则更新 fire_at；
        - 已通知（notified=1）的同 key 永不再排（防重复轰炸）；
        - 返回是否实际写入/更新。"""
        with self._lock:
            row = self.conn.execute(
                "SELECT id, fire_at, notified FROM reminders "
                "WHERE task_id=? AND rule_name=? AND hours=?",
                (task_id, rule_name, hours)).fetchone()
            if row:
                if row["notified"]:
                    return False
                if abs(float(row["fire_at"]) - float(fire_at)) <= 600:
                    return False
                self.conn.execute("UPDATE reminders SET fire_at=?, attempts=0 WHERE id=?",
                                  (fire_at, row["id"]))
                self.conn.commit()
                return True
            self.conn.execute("""
                INSERT INTO reminders (task_id, rule_name, hours, fire_at, notified, created_at)
                VALUES (?,?,?,?,0,?)
            """, (task_id, rule_name, hours, fire_at, time.time()))
            self.conn.commit()
            return True

    def has_any_reminder(self, task_id: str) -> bool:
        r = self.conn.execute(
            "SELECT 1 FROM reminders WHERE task_id=? LIMIT 1", (task_id,)).fetchone()
        return r is not None

    def bump_reminder_attempt(self, rid: int) -> int:
        """P2-1：通知失败重试计数，返回当前次数。"""
        with self._lock:
            self.conn.execute("UPDATE reminders SET attempts=attempts+1 WHERE id=?", (rid,))
            self.conn.commit()
            row = self.conn.execute("SELECT attempts FROM reminders WHERE id=?",
                                    (rid,)).fetchone()
            return int(row["attempts"]) if row else 0

    # ---------- KV ----------
    def kv_set(self, key: str, value: Any):
        with self._lock:
            self.conn.execute("INSERT OR REPLACE INTO kv (key,value) VALUES (?,?)",
                              (key, json.dumps(value, ensure_ascii=False)))
            self.conn.commit()

    def kv_get(self, key: str, default: Any = None) -> Any:
        r = self.conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        if not r:
            return default
        try:
            return json.loads(r[0])
        except Exception:
            return default

    def close(self):
        self.conn.close()