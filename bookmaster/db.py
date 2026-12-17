"""Storage. SQLite file locally; Postgres (Supabase, Neon...) when DATABASE_URL is set.

The rest of the app writes plain SQL with ``?`` placeholders and reads rows by name or position.
``connect()`` returns a connection with that same interface for both backends, so only this file
knows which database is underneath.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS books (
  id INTEGER PRIMARY KEY, title TEXT NOT NULL, author TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL,            -- pdf | text | gutenberg | metadata
  sha256 TEXT UNIQUE, full_text INTEGER NOT NULL DEFAULT 1,
  ref_kind TEXT NOT NULL DEFAULT 'p.',  -- how locations are cited: 'p.' for PDF pages, 'loc' for text
  meta TEXT NOT NULL DEFAULT '{}', overview TEXT, added DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS pages (
  book_id INTEGER NOT NULL, idx INTEGER NOT NULL, label TEXT NOT NULL, text TEXT NOT NULL,
  PRIMARY KEY (book_id, idx)
);
CREATE TABLE IF NOT EXISTS chapters (
  id INTEGER PRIMARY KEY, book_id INTEGER NOT NULL, ord INTEGER NOT NULL, title TEXT NOT NULL,
  first_idx INTEGER NOT NULL, last_idx INTEGER NOT NULL, n_words INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'pending',   -- pending | done | skipped | error
  error TEXT, analysis TEXT
);
CREATE TABLE IF NOT EXISTS qa (
  id INTEGER PRIMARY KEY, book_id INTEGER NOT NULL, chapter_id INTEGER, question TEXT NOT NULL,
  answer TEXT NOT NULL, sources TEXT NOT NULL DEFAULT '[]', ts DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS cards (
  id INTEGER PRIMARY KEY, book_id INTEGER NOT NULL, chapter_id INTEGER, front TEXT NOT NULL,
  back TEXT NOT NULL, ref TEXT NOT NULL DEFAULT '', ease DOUBLE PRECISION NOT NULL DEFAULT 2.5,
  interval DOUBLE PRECISION NOT NULL DEFAULT 0, reps INTEGER NOT NULL DEFAULT 0,
  due DOUBLE PRECISION NOT NULL, lapses INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS questions (
  id INTEGER PRIMARY KEY, book_id INTEGER NOT NULL, chapter_id INTEGER, question TEXT NOT NULL,
  options TEXT NOT NULL, answer INTEGER NOT NULL, explanation TEXT NOT NULL DEFAULT '',
  ref TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'recall'
);
CREATE TABLE IF NOT EXISTS attempts (
  id INTEGER PRIMARY KEY, question_id INTEGER NOT NULL, book_id INTEGER NOT NULL,
  chapter_id INTEGER, correct INTEGER NOT NULL, ts DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS mastery (
  chapter_id INTEGER PRIMARY KEY, book_id INTEGER NOT NULL, p_known DOUBLE PRECISION NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0, correct INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_ch_book ON chapters(book_id, ord);
CREATE INDEX IF NOT EXISTS ix_cards_due ON cards(book_id, due);
CREATE INDEX IF NOT EXISTS ix_q_ch ON questions(book_id, chapter_id);
CREATE INDEX IF NOT EXISTS ix_att_q ON attempts(question_id, ts);
"""

ID_TABLES = {"books", "chapters", "qa", "cards", "questions", "attempts"}
_lock = threading.RLock()
_ready = False


def database_url() -> str:
    url = (os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL")
           or os.environ.get("POSTGRES_URL_NON_POOLING") or "").strip()
    if not url:
        return ""
    parts = urlsplit(url.replace("postgres://", "postgresql://", 1))
    query = [(k, v) for k, v in parse_qsl(parts.query) if k not in ("supa", "pgbouncer")]
    return urlunsplit(parts._replace(query=urlencode(query)))


def is_postgres() -> bool:
    return bool(database_url())


# ---------------------------------------------------------------- rows + Postgres adapter

class Row:
    """A result row readable by column name or position, and convertible with dict()."""
    __slots__ = ("_d", "_v")

    def __init__(self, names, values):
        self._v = tuple(values)
        self._d = dict(zip(names, self._v))

    def __getitem__(self, k):
        return self._v[k] if isinstance(k, int) else self._d[k]

    def keys(self):
        return list(self._d)

    def __iter__(self):
        return iter(self._v)

    def __len__(self):
        return len(self._v)


def _row_factory(cursor):
    names = [c.name for c in (cursor.description or [])]
    return lambda values: Row(names, values)


class _Cursor:
    def __init__(self, cur, lastrowid=None):
        self._cur, self.lastrowid = cur, lastrowid

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()

    def __iter__(self):
        return iter(self._cur.fetchall())


_INSERT = re.compile(r"^\s*INSERT\s+INTO\s+(\w+)", re.I)


class PgConn:
    """The few sqlite3.Connection methods this app uses, on top of psycopg."""

    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql: str, params=()):
        sql = sql.replace("?", "%s")
        m = _INSERT.match(sql)
        want_id = bool(m and m.group(1).lower() in ID_TABLES and "returning" not in sql.lower())
        if want_id:
            sql += " RETURNING id"
        cur = self.raw.cursor()
        cur.execute(sql, tuple(params) if params else None)
        return _Cursor(cur, cur.fetchone()[0] if want_id else None)

    def executemany(self, sql: str, seq):
        cur = self.raw.cursor()
        cur.executemany(sql.replace("?", "%s"), seq)
        return _Cursor(cur)

    def executescript(self, script: str):
        self.raw.execute(script)

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        self.raw.close()


def _pg_schema() -> str:
    return re.sub(r"(?<![\w])id INTEGER PRIMARY KEY", "id BIGSERIAL PRIMARY KEY", SCHEMA)


def _raw_connect():
    if is_postgres():
        import psycopg
        return PgConn(psycopg.connect(database_url(), row_factory=_row_factory, prepare_threshold=None,
                                      connect_timeout=15))
    con = sqlite3.connect(config.db_path(), timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    return con


def _ensure_schema() -> None:
    global _ready
    with _lock:
        if _ready:
            return
        con = _raw_connect()
        try:
            if is_postgres():
                # one cold start at a time creates the tables
                con.execute("SELECT pg_advisory_xact_lock(727274)")
                con.executescript(_pg_schema())
            else:
                con.executescript(SCHEMA)
            con.commit()
        finally:
            con.close()
        _ready = True


def connect():
    _ensure_schema()
    return _raw_connect()


def init() -> None:
    _ensure_schema()


def now() -> float:
    return time.time()


def row(r) -> dict | None:
    return dict(r) if r is not None else None


def loads(s: str | None, default=None):
    if not s:
        return default
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        return default


def delete_book(con, book_id: int) -> None:
    for table in ("pages", "chapters", "qa", "cards", "questions", "attempts", "mastery"):
        con.execute(f"DELETE FROM {table} WHERE book_id=?", (book_id,))
    con.execute("DELETE FROM books WHERE id=?", (book_id,))
    con.commit()
