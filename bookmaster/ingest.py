"""Turn a PDF or a plain-text book into pages and chapters, once.

Chapters come from, in order of trust:
  1. the PDF's own bookmarks (outline),
  2. "Chapter 7" / "Part II" style headings at the top of pages,
  3. fixed page ranges, labelled honestly as page ranges.
Page references use the PDF's printed page labels when it has them. Plain text has no pages, so
it is cut into numbered locations ("loc 12") and cited that way. A file already in the library
(same SHA-256) is never processed twice.
"""

from __future__ import annotations

import hashlib
import io
import json
import re

from . import db


class IngestError(ValueError):
    pass


NUM_WORDS = ("one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
             "fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty")
HEAD_RE = re.compile(rf"^\s*(chapter|part|book|lesson|section)\s+([0-9]{{1,3}}|[ivxlc]{{1,7}}|{NUM_WORDS})\b"
                     r"[\s.:\-–—]*(.*)$", re.I)
MATTER_RE = re.compile(r"^\s*(contents|table of contents|index|bibliography|references|notes|"
                       r"acknowledg|copyright|about the author|also by|praise for|endnotes|"
                       r"further reading|permissions|dedication|title page|cover)", re.I)
LOC_CHARS = 2500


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


# ---------------------------------------------------------------- PDF

def _clean(text: str) -> str:
    text = text.replace("\u00ad", "").replace("\x00", "")
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)        # re-join hyphenated line breaks
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _outline(reader) -> list[tuple[int, str, int]]:
    out: list[tuple[int, str, int]] = []

    def walk(items, depth):
        for it in items:
            if isinstance(it, list):
                walk(it, depth + 1)
                continue
            try:
                page = reader.get_destination_page_number(it)
                title = str(it.title).strip()
            except Exception:
                continue
            if title and page is not None and page >= 0:
                out.append((depth, title, page))

    try:
        walk(reader.outline, 0)
    except Exception:
        return []
    return out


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


def _page_ranges(n_pages: int, labels: list[str], size: int = 20) -> list[tuple[str, int]]:
    return [(f"Pages {labels[i]}–{labels[min(i + size, n_pages) - 1]}", i)
            for i in range(0, n_pages, size)]


def plan_chapters(texts: list[str], labels: list[str], entries) -> tuple[list[tuple[str, int]], str]:
    """Pick chapter starts: bookmarks, then 'Chapter N' headings, then page ranges."""
    n = len(texts)
    starts, method = _from_outline(entries, n), "bookmarks"
    if not starts:
        starts, method = _from_headings(texts), "headings"
    if not starts:
        starts, method = _page_ranges(n, labels), "page ranges"
    elif starts[0][1] > 0 and sum(words(t) for t in texts[: starts[0][1]]) > 300:
        starts.insert(0, ("Front matter", 0))
    return starts, method


def extract_pdf(data: bytes) -> tuple[list[tuple[str, str]], list[tuple[str, int]], dict]:
    """(pages as (label, text), chapter starts as (title, page index), metadata)."""
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception as exc:
                raise IngestError("this PDF is password-protected") from exc
        n = len(reader.pages)
    except PdfReadError as exc:
        raise IngestError(f"could not read this PDF: {exc}") from exc
    if n == 0:
        raise IngestError("this PDF has no pages")
    try:
        labels = list(reader.page_labels)
    except Exception:
        labels = []
    if len(labels) != n:
        labels = [str(i + 1) for i in range(n)]
    texts = []
    for p in reader.pages:
        try:
            texts.append(_clean(p.extract_text() or ""))
        except Exception:
            texts.append("")
    total = sum(words(t) for t in texts)
    if total < 50 * max(1, n // 20):
        raise IngestError("this PDF has almost no selectable text (it is probably scanned images). "
                          "Run it through OCR first (e.g. ocrmypdf), then upload the result.")
    meta = {}
    try:
        info = reader.metadata or {}
        meta = {"title": (info.title or "").strip(), "author": (info.author or "").strip()}
    except Exception:
        pass
    starts, method = plan_chapters(texts, labels, _outline(reader))
    meta.update(pages=n, chapter_method=method, words=total)
    return list(zip(labels, texts)), starts, meta


# ---------------------------------------------------------------- plain text

GUT_START = re.compile(r"\*\*\*\s*START OF (THE|THIS) PROJECT GUTENBERG.*?\*\*\*", re.I | re.S)
GUT_END = re.compile(r"\*\*\*\s*END OF (THE|THIS) PROJECT GUTENBERG", re.I)


def strip_gutenberg(text: str) -> str:
    m = GUT_START.search(text)
    if m:
        text = text[m.end():]
    m = GUT_END.search(text)
    if m:
        text = text[: m.start()]
    return text.strip()


def _locs(text: str) -> list[str]:
    """Cut text into ~LOC_CHARS pieces at paragraph boundaries."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    out, cur = [], ""
    for p in paras:
        if cur and len(cur) + len(p) > LOC_CHARS:
            out.append(cur)
            cur = ""
        cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        out.append(cur)
    return out


def extract_text(text: str) -> tuple[list[tuple[str, str]], list[tuple[str, int]], dict]:
    text = text.replace("\r\n", "\n")
    lines = text.split("\n")
    heads = []  # (line index, title)
    for i, ln in enumerate(lines):
        s = ln.strip()
        md = re.match(r"^#{1,2}\s+(.+)$", s)
        if md:
            heads.append((i, md.group(1).strip()))
        elif HEAD_RE.match(s) and len(s) < 90:
            nxt = next((x.strip() for x in lines[i + 1:i + 4] if x.strip()), "")
            title = s if HEAD_RE.match(s).group(3).strip() or not nxt or len(nxt) > 80 else f"{s}: {nxt}"
            heads.append((i, title))
    # drop contents-list headings: keep a heading only if real text follows it
    sections: list[tuple[str, str]] = []
    bounds = heads + [(len(lines), "")]
    if heads and heads[0][0] > 0:
        front = "\n".join(lines[: heads[0][0]]).strip()
        if words(front) > 150:
            sections.append(("Opening", front))
    for (a, title), (b, _) in zip(bounds, bounds[1:]):
        body = "\n".join(lines[a + 1: b]).strip()
        if words(body) < 60 and sections:
            continue
        sections.append((title, body))
    if len(sections) < 2:
        sections = [("Full text", text.strip())]
    pages, starts = [], []
    for title, body in sections:
        chunks = _locs(body) or [body]
        starts.append((title[:150], len(pages)))
        for c in chunks:
            pages.append((str(len(pages) + 1), c))
    if words(text) < 200:
        raise IngestError("this text is too short to be a book")
    return pages, starts, {"chapter_method": "headings" if len(sections) > 1 else "none",
                           "words": words(text), "pages": len(pages)}


# ---------------------------------------------------------------- store

def store(con, *, title: str, author: str, source: str, digest: str | None,
          pages, starts, meta: dict, ref_kind: str) -> int:
    with db._lock:
        cur = con.execute(
            "INSERT INTO books(title, author, source, sha256, full_text, ref_kind, meta, added) "
            "VALUES (?,?,?,?,1,?,?,?)",
            (title[:300], author[:200], source, digest, ref_kind, json.dumps(meta), db.now()))
        bid = cur.lastrowid
        con.executemany("INSERT INTO pages(book_id, idx, label, text) VALUES (?,?,?,?)",
                        [(bid, i, lab, txt) for i, (lab, txt) in enumerate(pages)])
        make_chapters(con, bid, [t for _, t in pages], starts)
        con.commit()
    return bid


def make_chapters(con, bid: int, texts: list[str], starts) -> None:
    """Insert chapter rows. Pages before the first start (cover, contents...) stay searchable only."""
    for k, (ctitle, first) in enumerate(starts):
        last = (starts[k + 1][1] - 1) if k + 1 < len(starts) else len(texts) - 1
        last = max(first, last)
        n = sum(words(texts[i]) for i in range(first, last + 1))
        status = "skipped" if (is_matter(ctitle) or n < 120) else "pending"
        con.execute("INSERT INTO chapters(book_id, ord, title, first_idx, last_idx, n_words, status)"
                    " VALUES (?,?,?,?,?,?,?)", (bid, k, ctitle, first, last, n, status))


def existing(con, digest: str) -> int | None:
    r = con.execute("SELECT id FROM books WHERE sha256=?", (digest,)).fetchone()
    return r["id"] if r else None


def add_file(con, filename: str, data: bytes) -> tuple[int, bool]:
    """Returns (book id, was it already in the library)."""
    digest = sha256(data)
    old = existing(con, digest)
    if old:
        return old, True
    name = re.sub(r"\.[A-Za-z0-9]+$", "", filename or "Untitled").replace("_", " ").strip()
    if data[:5] == b"%PDF-":
        pages, starts, meta = extract_pdf(data)
        title = clean_title(meta.get("title") if len(meta.get("title") or "") > 3 else name) or "Untitled"
        return store(con, title=title, author=meta.get("author", ""), source="pdf", digest=digest,
                     pages=pages, starts=starts, meta=meta, ref_kind="p."), False
    if filename.lower().endswith((".txt", ".md", ".markdown")):
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", errors="replace")
        text = strip_gutenberg(text)
        pages, starts, meta = extract_text(text)
        return store(con, title=clean_title(name) or "Untitled", author="", source="text", digest=digest, pages=pages,
                     starts=starts, meta=meta, ref_kind="loc"), False
    raise IngestError("upload a PDF (or a .txt / .md file)")


# ---------------------------------------------------------------- PDFs read in the browser
# Vercel caps a request body at ~4.5 MB, so the browser reads the PDF itself (pdf.js) and sends the
# text in small batches: start -> pages (repeat) -> finish.

def start_client_pdf(con, *, digest: str, filename: str, n_pages: int, info: dict) -> tuple[int, bool]:
    """Returns (book id, already in the library). An unfinished earlier upload is replaced."""
    if not 1 <= n_pages <= 3000:
        raise IngestError("this PDF has an unusual number of pages")
    old = con.execute("SELECT id, meta FROM books WHERE sha256=?", (digest,)).fetchone()
    if old:
        if not db.loads(old["meta"], {}).get("incomplete"):
            return old["id"], True
        db.delete_book(con, old["id"])
    name = re.sub(r"\.[A-Za-z0-9]+$", "", filename or "Untitled").replace("_", " ").strip()
    given = (info.get("title") or "").strip()
    title = clean_title(given if len(given) > 3 else name) or "Untitled"
    meta = {"incomplete": True, "pages": n_pages, "origin": "pdf read in the browser"}
    cur = con.execute("INSERT INTO books(title, author, source, sha256, full_text, ref_kind, meta, added) "
                      "VALUES (?,?,?,?,1,'p.',?,?)",
                      (title[:300], (info.get("author") or "").strip()[:200], "pdf", digest, json.dumps(meta), db.now()))
    con.commit()
    return cur.lastrowid, False


def add_client_pages(con, book_id: int, first: int, pages: list[dict]) -> int:
    b = con.execute("SELECT meta FROM books WHERE id=?", (book_id,)).fetchone()
    if not b or not db.loads(b["meta"], {}).get("incomplete"):
        raise IngestError("this upload is not open any more; start it again")
    rows = [(book_id, first + i, str(p.get("label") or first + i + 1)[:40], _clean(str(p.get("text") or "")))
            for i, p in enumerate(pages)]
    with db._lock:
        con.executemany("DELETE FROM pages WHERE book_id=? AND idx=?", [(r[0], r[1]) for r in rows])
        con.executemany("INSERT INTO pages(book_id, idx, label, text) VALUES (?,?,?,?)", rows)
        con.commit()
    return len(rows)


def finish_client_pdf(con, book_id: int, outline: list[dict]) -> int:
    b = db.row(con.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone())
    meta = db.loads(b["meta"], {}) if b else {}
    if not b or not meta.get("incomplete"):
        raise IngestError("this upload is not open any more; start it again")
    rows = con.execute("SELECT label, text FROM pages WHERE book_id=? ORDER BY idx", (book_id,)).fetchall()
    n = int(meta.get("pages", 0))
    if len(rows) != n:
        raise IngestError(f"only {len(rows)} of {n} pages arrived; try the upload again")
    labels, texts = [r["label"] for r in rows], [r["text"] for r in rows]
    total = sum(words(t) for t in texts)
    if total < 50 * max(1, n // 20):
        db.delete_book(con, book_id)
        raise IngestError("this PDF has almost no selectable text (it is probably scanned images). "
                          "Run it through OCR first (e.g. ocrmypdf), then upload the result.")
    entries = []
    for e in outline[:5000]:
        try:
            entries.append((int(e["depth"]), str(e["title"]).strip(), int(e["page"])))
        except (KeyError, TypeError, ValueError):
            continue
    entries = [e for e in entries if e[1] and 0 <= e[2] < n]
    starts, method = plan_chapters(texts, labels, entries)
    meta.pop("incomplete", None)
    meta.update(chapter_method=method, words=total)
    with db._lock:
        con.execute("DELETE FROM chapters WHERE book_id=?", (book_id,))
        make_chapters(con, book_id, texts, starts)
        con.execute("UPDATE books SET meta=? WHERE id=?", (json.dumps(meta), book_id))
        con.commit()
    return book_id
