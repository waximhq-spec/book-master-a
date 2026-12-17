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
  source TEXT NOT NULL,            -- pdf | epub | text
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
  status TEXT NOT NULL DEFAULT 'ok',   -- ok | matter (contents, index...: not narrated first)
  error TEXT, analysis TEXT   -- unused, kept so older databases still match
);
CREATE TABLE IF NOT EXISTS positions (
  book_id INTEGER PRIMARY KEY, sentence INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0,
  updated DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS bookmarks (
  id INTEGER PRIMARY KEY, book_id INTEGER NOT NULL, sentence INTEGER NOT NULL, text TEXT NOT NULL,
  chapter TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', created DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS passages (
  book_id INTEGER NOT NULL, ord INTEGER NOT NULL, part INTEGER NOT NULL, text TEXT NOT NULL,
  kept INTEGER NOT NULL DEFAULT 0,          -- 1: Gemini changed words, the book's own text is kept; 2: Gemini failed
  PRIMARY KEY (book_id, ord, part)
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);   -- also holds the legacy LLM settings
CREATE TABLE IF NOT EXISTS definitions (        -- cached answers for tap-to-define: word + language + the sentence it sat in
  key TEXT PRIMARY KEY, word TEXT NOT NULL, lang TEXT NOT NULL DEFAULT 'en', data TEXT NOT NULL, created DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_ch_book ON chapters(book_id, ord);
CREATE INDEX IF NOT EXISTS ix_bm_book ON bookmarks(book_id, sentence);
"""
# After the added columns exist: no two highlights of the same words, and the cache table closed to the public API.
POST_SCHEMA = ["CREATE UNIQUE INDEX IF NOT EXISTS ux_bm_dedup ON bookmarks(book_id, sentence, end_sentence, start_off)"]
PG_POST_SCHEMA = ["ALTER TABLE definitions ENABLE ROW LEVEL SECURITY"]
# Columns added after a table first shipped: (table, column, definition). Added on start-up if missing.
MIGRATIONS = [("positions", "info", "TEXT NOT NULL DEFAULT '{}'"),
              ("passages", "reason", "TEXT"),                       # why a chunk kept the original text
              ("passages", "tries", "INTEGER NOT NULL DEFAULT 0"),  # Gemini attempts so far
              # a bookmark became a highlight: a sentence, or several, or a part of one
              ("bookmarks", "end_sentence", "INTEGER NOT NULL DEFAULT -1"),   # -1: just the one sentence
              ("bookmarks", "ch", "INTEGER NOT NULL DEFAULT -1"),             # chapter number in the reader
              ("bookmarks", "start_off", "INTEGER NOT NULL DEFAULT 0"),       # character offsets into the first / last sentence
              ("bookmarks", "end_off", "INTEGER NOT NULL DEFAULT -1")]

ID_TABLES = {"books", "chapters", "bookmarks"}
_lock = threading.RLock()
_ready = False
# Postgres connections kept for the next request. Opening one (TCP, TLS, login) costs several round
# trips to the database, which is most of the time a request takes; a warm instance reuses these.
POOL_MAX = 4
PING_AFTER = 10          # seconds idle before a kept connection is tested again
_pool: list = []
_pool_lock = threading.Lock()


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
        self.since = time.time()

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
        """Hand the connection back for the next request instead of closing it."""
        try:
            if self.raw.closed or self.raw.broken:
                raise ConnectionError("connection is gone")
            self.raw.rollback()          # whatever the request left open must not leak into the next one
            with _pool_lock:
                if len(_pool) < POOL_MAX:
                    self.since = time.time()
                    _pool.append(self)
                    return
        except Exception:  # noqa: BLE001
            pass
        self.discard()

    def discard(self):
        try:
            self.raw.close()
        except Exception:  # noqa: BLE001
            pass


def _pg_take():
    """A kept connection that still works, or None."""
    while True:
        with _pool_lock:
            c = _pool.pop() if _pool else None
        if c is None:
            return None
        if c.raw.closed or c.raw.broken:
            continue
        if time.time() - c.since > PING_AFTER:   # the instance may have been frozen; the server may have hung up
            try:
                c.raw.execute("SELECT 1")
                c.raw.rollback()
            except Exception:  # noqa: BLE001
                c.discard()
                continue
        return c


def _pg_schema() -> str:
    return re.sub(r"(?<![\w])id INTEGER PRIMARY KEY", "id BIGSERIAL PRIMARY KEY", SCHEMA)


def _raw_connect():
    if is_postgres():
        kept = _pg_take()
        if kept:
            return kept
        import psycopg
        # tcp_user_timeout: a connection that went dead while frozen fails in seconds, not minutes
        return PgConn(psycopg.connect(database_url(), row_factory=_row_factory, prepare_threshold=None,
                                      connect_timeout=15, tcp_user_timeout=5000))
    con = sqlite3.connect(config.db_path(), timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    return con


def _schema_current(con) -> bool:
    """True when every table, index and added column is already in the Postgres database."""
    pairs = ", ".join(f"('{t}','{c}')" for t, c, _ in MIGRATIONS)
    try:
        r = con.execute("SELECT (SELECT count(*) FROM information_schema.columns WHERE table_schema=current_schema() "
                        f"AND (table_name, column_name) IN ({pairs})), to_regclass('ux_bm_dedup') IS NOT NULL AND to_regclass('definitions') IS NOT NULL").fetchone()
        return bool(r) and r[0] == len(MIGRATIONS) and bool(r[1])
    except Exception:  # noqa: BLE001
        con.rollback()
        return False


def _ensure_schema() -> None:
    global _ready
    with _lock:
        if _ready:
            return
        con = _raw_connect()
        try:
            if is_postgres() and _schema_current(con):
                _ready = True            # the usual cold start: one query instead of a dozen
                return
            if is_postgres():
                # one cold start at a time creates the tables
                con.execute("SELECT pg_advisory_xact_lock(727274)")
                con.executescript(_pg_schema())
                for table, col, kind in MIGRATIONS:
                    con.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} {kind}")
                for q in POST_SCHEMA + PG_POST_SCHEMA:
                    con.execute(q)
            else:
                con.executescript(SCHEMA)
                for table, col, kind in MIGRATIONS:
                    if col not in [r[1] for r in con.execute(f"PRAGMA table_info({table})")]:
                        con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {kind}")
                for q in POST_SCHEMA:
                    con.execute(q)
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
    for table in ("pages", "chapters", "positions", "bookmarks", "passages"):
        con.execute(f"DELETE FROM {table} WHERE book_id=?", (book_id,))
    con.execute("DELETE FROM books WHERE id=?", (book_id,))
    con.commit()
