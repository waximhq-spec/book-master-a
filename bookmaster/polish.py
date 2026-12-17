"""Gemini tidy-up for PDF books, so they read aloud like an audiobook.

Text taken out of a PDF has a line break at the end of every printed line, words hyphenated across
lines and pages, running headers, page numbers and footnote markers. Gemini rebuilds the real
paragraphs and headings, one chunk of a chapter at a time, under strict instructions to keep every
word. Each answer is checked against the original: if words were changed, dropped or added, that
chunk keeps the original text. Nothing is summarised.

The browser drives the work one step (one chunk) at a time, so no single request runs long.
Uses the Gemini key saved by the earlier version of the app (settings table) or GEMINI_API_KEY.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import urllib.error
import urllib.request

from . import db, ingest

CHUNK_CHARS = 7000
DEFAULT_MODEL = "gemini-3.5-flash-lite"
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/openai/"
STRICT = ("Your previous answer changed or left out words. This time copy every sentence of the text word for word; "
          "only join the broken lines, rejoin split words, mark headings and drop page numbers and running headers.")
PROMPT = """You prepare text extracted from a PDF book so it can be read aloud as an audiobook.

Rules:
- Join the broken lines back into proper paragraphs. Separate paragraphs with one blank line.
- Rejoin words that were split by a hyphen at the end of a line or page.
- Put each heading or chapter title on its own line starting with "## ".
- Remove page numbers, running headers and footers, and footnote reference numbers attached to words.
- Keep every other word exactly as written and in the same order. Do not summarise, shorten, explain,
  translate, correct, modernise or add anything. Do not add quotation marks or commentary.
- Output only the cleaned text."""


class PolishError(RuntimeError):
    pass


class Declined(PolishError):
    """Gemini would not return the text (for example its recitation filter). Not worth retrying."""


class RateLimited(PolishError):
    def __init__(self, wait: float):
        super().__init__("Gemini asked to slow down")
        self.wait = wait


def _settings(con) -> dict:
    try:
        return {r["key"]: r["value"] for r in con.execute("SELECT key, value FROM settings")}
    except Exception:  # noqa: BLE001 - the table only exists in databases made by the earlier version
        try:
            con.rollback()
        except Exception:  # noqa: BLE001
            pass
        return {}


def credentials(con) -> tuple[str, str] | None:
    """(api key, model) for Gemini, or None when no key is set."""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    s = _settings(con)
    if not key and "generativelanguage" in s.get("OPENAI_BASE_URL", ""):
        key = s.get("OPENAI_API_KEY", "").strip()
    if not key:
        return None
    model = os.environ.get("GEMINI_MODEL", "").strip() or s.get("BOOKMASTER_MODEL", "")
    return key, model if model.startswith("gemini") else DEFAULT_MODEL


def raw_text(pages: list[str]) -> str:
    """A chapter's PDF pages as one text (the same joining the player does)."""
    text = "\n".join(re.sub(r"\n\s*\n", "\n", p or "").strip() for p in pages)
    return re.sub(r"(\w)-\n([a-z])", r"\1\2", text)


def _chunks(text: str, size: int = CHUNK_CHARS) -> list[str]:
    out, cur = [], ""
    for line in text.split("\n"):
        if cur and len(cur) + len(line) + 1 > size:
            out.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur.strip():
        out.append(cur)
    return out


def plan(con, book_id: int) -> list[tuple[int, int, str]]:
    """Every (chapter ord, part, text) to tidy. Very short chapters are left as they are."""
    pages = [r["text"] for r in con.execute("SELECT text FROM pages WHERE book_id=? ORDER BY idx", (book_id,))]
    out = []
    for c in con.execute("SELECT ord, first_idx, last_idx FROM chapters WHERE book_id=? ORDER BY ord", (book_id,)):
        text = raw_text(pages[c["first_idx"]: c["last_idx"] + 1])
        if ingest.words(text) < 30:
            continue
        out += [(c["ord"], k, part) for k, part in enumerate(_chunks(text))]
    return out


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower().replace("\u2019", "'").replace("'", ""))


def compare(original: str, cleaned: str) -> tuple[float, float]:
    """(share of the original's words kept, share of the cleaned text's words that are the original's)."""
    original = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", original)   # "per-\nson" is one word
    a, b = _words(original), _words(cleaned)
    if not a or not b:
        return 0.0, 0.0
    same = sum(m.size for m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks())
    return same / len(a), same / len(b)


def faithful(original: str, cleaned: str) -> bool:
    """True when the cleaned text keeps the original's words: nearly all of them, nothing added.
    Headers, page numbers and footnote markers may go; real words may not, and nothing may be added."""
    kept, own = compare(original, cleaned)
    return kept >= 0.9 and own >= 0.97


def ask_gemini(key: str, model: str, text: str, strict: bool = False) -> str:
    system = PROMPT + ("\n\n" + STRICT if strict else "")
    body = json.dumps({"model": model, "temperature": 0, "max_tokens": 16000,
                       "messages": [{"role": "system", "content": system}, {"role": "user", "content": text}]}).encode()
    req = urllib.request.Request(GEMINI_BASE + "chat/completions", data=body, method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            data = json.loads(r.read().decode())
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise RateLimited(float(exc.headers.get("Retry-After") or 20)) from exc
        detail = exc.read().decode(errors="replace")[:300]
        raise PolishError(f"Gemini answered {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise PolishError(f"Gemini could not be reached ({exc})") from exc
    try:
        choice = data["choices"][0]
        content = choice["message"].get("content") or ""
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise PolishError("Gemini returned an unexpected answer") from exc
    reason = str(choice.get("finish_reason") or "").lower()
    if not content.strip() or reason in ("recitation", "content_filter", "safety"):
        # Gemini declined, usually because it won't repeat a well-known copyrighted text word for word
        raise Declined(reason or "empty answer")
    return content


def _meta(con, book_id: int) -> dict:
    r = con.execute("SELECT meta FROM books WHERE id=?", (book_id,)).fetchone()
    return db.loads(r["meta"], {}) if r else {}


def _set_meta(con, book_id: int, **kw) -> None:
    meta = _meta(con, book_id)
    meta.update(kw)
    con.execute("UPDATE books SET meta=? WHERE id=?", (json.dumps(meta), book_id))
    con.commit()


MAX_TRIES = 3


def _finished(row) -> bool:
    """A chunk is settled when Gemini's text was accepted, rejected for changing words (with the
    reason recorded), or Gemini failed MAX_TRIES times."""
    if row["kept"] == 0:
        return True
    if row["kept"] == 1:
        return row["reason"] is not None   # rows from before reasons were kept are tried again
    return (row["tries"] or 0) >= MAX_TRIES


def step(con, book_id: int) -> dict:
    """Tidy the next chunk. Returns progress; 'finished' once every chunk is settled."""
    items = plan(con, book_id)
    rows = {(r["ord"], r["part"]): r for r in
            con.execute("SELECT ord, part, kept, reason, tries FROM passages WHERE book_id=?", (book_id,))}
    todo = [it for it in items if not ((it[0], it[1]) in rows and _finished(rows[(it[0], it[1])]))]
    total = len(items)
    if not todo:
        _set_meta(con, book_id, polish="done", polish_done=total, polish_total=total)
        return {"done": total, "total": total, "finished": True}
    creds = credentials(con)
    if not creds:
        _set_meta(con, book_id, polish="off")
        return {"done": total - len(todo), "total": total, "finished": True, "off": True}
    ord_, part, text = todo[0]
    prev = rows.get((ord_, part))
    tries = (prev["tries"] or 0) + 1 if prev is not None and prev["kept"] == 2 else 1
    result = {}
    try:
        cleaned = ask_gemini(*creds, text)
        if not faithful(text, cleaned):
            cleaned = ask_gemini(*creds, text, strict=True)   # one more go, told exactly what went wrong
        kept_share, own_share = compare(text, cleaned)
        if kept_share >= 0.9 and own_share >= 0.97:
            kept, reason = 0, None
        else:
            said = re.sub(r"\s+", " ", cleaned)[:160]
            kept, reason = 1, f"changed words: kept {kept_share:.0%} of the original, {1 - own_share:.0%} new. Gemini said: {said}"
    except RateLimited:
        raise
    except Declined as exc:
        kept, reason = 1, f"declined by Gemini ({exc})"
    except PolishError as exc:
        kept, reason = 2, f"error: {exc}"[:500]
        result = {"wait": 15 if tries < MAX_TRIES else 0}
    with db._lock:
        con.execute("DELETE FROM passages WHERE book_id=? AND ord=? AND part=?", (book_id, ord_, part))
        con.execute("INSERT INTO passages(book_id, ord, part, text, kept, reason, tries) VALUES (?,?,?,?,?,?,?)",
                    (book_id, ord_, part, (cleaned if kept == 0 else text).strip(), kept, reason, tries))
        con.commit()
    n = total - len(todo) + (1 if kept != 2 or tries >= MAX_TRIES else 0)
    _set_meta(con, book_id, polish="done" if n == total else "pending", polish_done=n, polish_total=total)
    return {"done": n, "total": total, "finished": n == total, "kept": kept != 0, **result}


def polished(con, book_id: int) -> dict[int, str]:
    """{chapter ord: tidied text} for chapters whose every chunk is done."""
    rows = con.execute("SELECT ord, part, text, kept, reason, tries FROM passages WHERE book_id=? ORDER BY ord, part", (book_id,)).fetchall()
    rows = [r for r in rows if _finished(r)]
    if not rows:
        return {}
    need: dict[int, int] = {}
    for o, k, _ in plan(con, book_id):
        need[o] = need.get(o, 0) + 1
    by: dict[int, list] = {}
    for r in rows:
        by.setdefault(r["ord"], []).append(r)
    out = {}
    for o, parts in by.items():
        if len(parts) == need.get(o) and not all(p["kept"] for p in parts):
            out[o] = "\n\n".join(p["text"] if not p["kept"] else _as_paragraph(p["text"]) for p in parts)
    return out


def _as_paragraph(text: str) -> str:
    """A chunk kept as extracted: its lines joined, so the player still reads it as running text."""
    return re.sub(r"\s*\n\s*", " ", text).strip()
