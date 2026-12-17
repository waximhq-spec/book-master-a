"""Store a book's text, read in the browser, as pages and chapters.

The browser opens the file itself (PDF with pdf.js, EPUB with its own small zip reader, plain text
as is) and sends the text in batches, because hosting limits the size of one request. A "page" is
a PDF page, an EPUB spine section, or a slice of a text file.

Chapters come from, in order of trust:
  1. the book's own table of contents (PDF bookmarks, EPUB nav/NCX),
  2. "Chapter 7" / "Part II" style headings at the top of pages,
  3. fixed page ranges (PDF and text) or one chapter per section (EPUB).
A file already in the library (same SHA-256) is never stored twice.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter

from . import db


class IngestError(ValueError):
    pass


KINDS = {"pdf", "epub", "text"}
NUM_WORDS = ("one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
             "fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty")
HEAD_RE = re.compile(rf"^\s*(chapter|part|book|lesson|section)\s+([0-9]{{1,3}}|[ivxlc]{{1,7}}|{NUM_WORDS})\b"
                     r"[\s.:\-–—]*(.*)$", re.I)
MATTER_RE = re.compile(r"^\s*(contents|table of contents|index|bibliography|references|notes|"
                       r"acknowledg|copyright|about the author|also by|praise for|endnotes|"
                       r"further reading|permissions|dedication|title page|cover)", re.I)


def words(text: str) -> int:
    return len(re.findall(r"\w+", text))


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def clean_title(t: str) -> str:
    """Drop file extensions, download-site tags and escape backslashes from a title."""
    t = re.sub(r"\\(?=[()\[\]])", "", t or "")
    t = re.sub(r"\.(pdf|epub|txt|md)$", "", t.strip(), flags=re.I)
    t = re.sub(r"[\s_-]*[(\[][^)\]]*\b(pdfdrive|z-lib|zlibrary|libgen|ebook3000|www\.)[^)\]]*[)\]]", "", t, flags=re.I)
    t = re.sub(r"\s+", " ", t.replace("_", " ")).strip(" -_")
    return t[:1].upper() + t[1:] if t else t


def is_matter(title: str) -> bool:
    return bool(MATTER_RE.match(title or ""))


def clean(text: str) -> str:
    text = text.replace("\u00ad", "").replace("\x00", "")
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)        # re-join hyphenated line breaks
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# ---------------------------------------------------------------- running headers, page numbers

_PAGE_NO = re.compile(r"^(page\s+)?([0-9]{1,4}|[ivxlcdm]{1,7})$", re.I)


def _shape(line: str) -> str:
    """A line with its digits masked, so 'Chapter 3 · 47' matches on every page of the chapter."""
    return re.sub(r"\d+", "#", line.strip().lower())


def strip_running(texts: list[str]) -> list[str]:
    """Remove page numbers and the headers/footers that repeat on many PDF pages.

    Narration would otherwise read "The Brand Gap, 47" in the middle of a sentence.
    """
    n = len(texts)
    edge = Counter()
    for t in texts:
        lines = [ln for ln in t.splitlines() if ln.strip()]
        for ln in set(lines[:2] + lines[-2:]):
            if len(ln) <= 90:
                edge[_shape(ln)] += 1
    common = {s for s, k in edge.items() if n >= 6 and k >= max(3, n * 0.15)}
    out = []
    for t in texts:
        lines = t.splitlines()
        idx = [i for i, ln in enumerate(lines) if ln.strip()]
        drop = set()
        for i in idx[:2] + idx[-2:]:
            s = lines[i].strip()
            if _PAGE_NO.match(s) or _shape(s) in common:
                drop.add(i)
        out.append("\n".join(ln for i, ln in enumerate(lines) if i not in drop))
    return out


# ---------------------------------------------------------------- chapters

def _from_outline(entries, n_pages) -> list[tuple[str, int]]:
    top = [e for e in entries if e[0] == 0]
    chosen = top if len(top) >= 3 else [e for e in entries if e[0] <= 1]
    seen, starts = set(), []
    for _, title, page in sorted(chosen, key=lambda e: e[2]):
        if page in seen or page >= n_pages:
            continue
        seen.add(page)
        starts.append((title[:150], page))
    return starts if len(starts) >= 2 else []


def _from_headings(pages: list[str]) -> list[tuple[str, int]]:
    starts = []
    for i, text in enumerate(pages):
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if sum(1 for ln in lines[:40] if HEAD_RE.match(ln)) >= 3:
            continue  # a contents page lists many chapters
        for j, ln in enumerate(lines[:3]):
            m = HEAD_RE.match(ln)
            if not m or len(ln) > 90:
                continue
            title = ln
            nxt = lines[j + 1] if j + 1 < len(lines) else ""
            if not m.group(3).strip() and nxt and len(nxt) < 80 and not nxt.endswith("."):
                title = f"{ln}: {nxt}"
            elif nxt and len(nxt) < 40 and not nxt.endswith((".", ",", ";", ":")) and not HEAD_RE.match(nxt):
                title = f"{ln} {nxt}"  # a heading wrapped onto a second line
            starts.append((title[:150], i))
            break
    return starts if len(starts) >= 2 else []


def _fallback(kind: str, texts: list[str], labels: list[str]) -> list[tuple[str, int]]:
    n = len(texts)
    if kind == "epub":
        starts = [(f"Part {k + 1}", i) for k, i in enumerate(i for i in range(n) if words(texts[i]) >= 40)]
        return starts or [("Start", 0)]
    size = 20
    return [(f"Pages {labels[i]}–{labels[min(i + size, n) - 1]}" if kind == "pdf" else f"Part {i // size + 1}", i)
            for i in range(0, n, size)]


def plan_chapters(texts: list[str], labels: list[str], entries, kind: str = "pdf") -> tuple[list[tuple[str, int]], str]:
    """Pick chapter starts: table of contents, then 'Chapter N' headings, then a fallback."""
    starts, method = _from_outline(entries, len(texts)), "contents"
    if not starts:
        starts, method = _from_headings(texts), "headings"
    if not starts:
        starts, method = _fallback(kind, texts, labels), "fallback"
    elif starts[0][1] > 0 and sum(words(t) for t in texts[: starts[0][1]]) > 300:
        starts.insert(0, ("Front matter", 0))
    return starts, method


def make_chapters(con, bid: int, texts: list[str], starts) -> None:
    rows = []
    for k, (ctitle, first) in enumerate(starts):
        last = (starts[k + 1][1] - 1) if k + 1 < len(starts) else len(texts) - 1
        last = max(first, last)
        n = sum(words(texts[i]) for i in range(first, last + 1))
        status = "matter" if (is_matter(ctitle) or n < 60) else "ok"
        rows.append((bid, k, ctitle, first, last, n, status))
    con.executemany("INSERT INTO chapters(book_id, ord, title, first_idx, last_idx, n_words, status)"
                    " VALUES (?,?,?,?,?,?,?)", rows)   # one round trip, not one per chapter


# ---------------------------------------------------------------- upload, in three steps

def start(con, *, digest: str, filename: str, kind: str, n_pages: int, info: dict) -> tuple[int, bool]:
    """Returns (book id, already in the library). An unfinished earlier upload is replaced."""
    if kind not in KINDS:
        raise IngestError("only PDF, EPUB and text files can be added")
    if not 1 <= n_pages <= 5000:
        raise IngestError("this book has an unusual number of pages")
    old = con.execute("SELECT id, meta FROM books WHERE sha256=?", (digest,)).fetchone()
    if old:
        if not db.loads(old["meta"], {}).get("incomplete"):
            return old["id"], True
        db.delete_book(con, old["id"])
    name = re.sub(r"\.[A-Za-z0-9]+$", "", filename or "Untitled").replace("_", " ").strip()
    given = (info.get("title") or "").strip()
    title = clean_title(given if len(given) > 3 else name) or "Untitled"
    meta = {"incomplete": True, "pages": n_pages}
    cur = con.execute("INSERT INTO books(title, author, source, sha256, full_text, ref_kind, meta, added) "
                      "VALUES (?,?,?,?,1,?,?,?)",
                      (title[:300], (info.get("author") or "").strip()[:200], kind, digest,
                       "p." if kind == "pdf" else "loc", json.dumps(meta), db.now()))
    con.commit()
    return cur.lastrowid, False


def add_pages(con, book_id: int, first: int, pages: list[dict]) -> int:
    b = con.execute("SELECT meta FROM books WHERE id=?", (book_id,)).fetchone()
    if not b or not db.loads(b["meta"], {}).get("incomplete"):
        raise IngestError("this upload is not open any more; start it again")
    rows = [(book_id, first + i, str(p.get("label") or first + i + 1)[:40], clean(str(p.get("text") or "")))
            for i, p in enumerate(pages)]
    with db._lock:
        con.executemany("DELETE FROM pages WHERE book_id=? AND idx=?", [(r[0], r[1]) for r in rows])
        con.executemany("INSERT INTO pages(book_id, idx, label, text) VALUES (?,?,?,?)", rows)
        con.commit()
    return len(rows)


def finish(con, book_id: int, outline: list[dict]) -> int:
    b = db.row(con.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone())
    meta = db.loads(b["meta"], {}) if b else {}
    if not b or not meta.get("incomplete"):
        raise IngestError("this upload is not open any more; start it again")
    rows = con.execute("SELECT idx, label, text FROM pages WHERE book_id=? ORDER BY idx", (book_id,)).fetchall()
    n = int(meta.get("pages", 0))
    if len(rows) != n:
        raise IngestError(f"only {len(rows)} of {n} pages arrived; try the upload again")
    labels, texts = [r["label"] for r in rows], [r["text"] for r in rows]
    kind = b["source"]
    if kind == "pdf":
        cleaned = strip_running(texts)
        if cleaned != texts:
            with db._lock:
                con.executemany("UPDATE pages SET text=? WHERE book_id=? AND idx=?",
                                [(t, book_id, i) for i, (t, old) in enumerate(zip(cleaned, texts)) if t != old])
            texts = cleaned
    total = sum(words(t) for t in texts)
    if total < 50 * max(1, n // 20):
        db.delete_book(con, book_id)
        raise IngestError("this book has almost no readable text (a scanned PDF is only pictures of pages). "
                          "Run it through OCR first (e.g. ocrmypdf), then add the result.")
    entries = []
    for e in outline[:5000]:
        try:
            entries.append((int(e["depth"]), str(e["title"]).strip(), int(e["page"])))
        except (KeyError, TypeError, ValueError):
            continue
    entries = [e for e in entries if e[1] and 0 <= e[2] < n]
    starts, method = plan_chapters(texts, labels, entries, kind)
    meta.pop("incomplete", None)
    meta.update(chapter_method=method, words=total)
    if kind == "pdf":
        meta["polish"] = "pending"   # Gemini tidies the text next (polish.py), if a key is set
    with db._lock:
        con.execute("DELETE FROM chapters WHERE book_id=?", (book_id,))
        make_chapters(con, book_id, texts, starts)
        con.execute("UPDATE books SET meta=? WHERE id=?", (json.dumps(meta), book_id))
        con.commit()
    return book_id
