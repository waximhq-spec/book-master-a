"""Book Master: a minimal audiobook reader. FastAPI JSON API + the single-page player in static/.

The server stores books (text, chapters) and where you stopped listening, and fetches the narration
for one sentence at a time from Microsoft's Edge "Read aloud" voices (free, no key; see tts.py).
The file itself is read in the browser.
"""

from __future__ import annotations

import base64
import hmac
import json
import mimetypes
import os
from contextlib import contextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import db, define, ingest, polish, tts

mimetypes.add_type("application/manifest+json", ".webmanifest")
STATIC = Path(__file__).parent / "static"
# What a phone fetches when installing the app, before it can send the password. Nothing private in them.
OPEN_PATHS = {"/manifest.webmanifest", "/icon-192.png", "/icon-512.png", "/icon-maskable-512.png", "/apple-touch-icon.png"}
app = FastAPI(title="Book Master")
app.add_middleware(GZipMiddleware, minimum_size=1000)


def on_vercel() -> bool:
    return bool(os.environ.get("VERCEL"))


def _password() -> str:
    return os.environ.get("APP_PASSWORD", "").strip()


@app.middleware("http")
async def gate(request: Request, call_next):
    """One shared password for the whole site (HTTP Basic). Required when deployed, optional locally."""
    pw = _password()
    if on_vercel() and not pw:
        return JSONResponse({"detail": "Set the APP_PASSWORD environment variable in Vercel, then redeploy."},
                            status_code=503)
    if pw and request.url.path not in OPEN_PATHS:
        ok = False
        header = request.headers.get("authorization", "")
        if header.lower().startswith("basic "):
            try:
                given = base64.b64decode(header[6:]).decode("utf-8", "replace").partition(":")[2]
                ok = hmac.compare_digest(given.encode(), pw.encode())
            except Exception:  # noqa: BLE001
                ok = False
        if not ok:
            return JSONResponse({"detail": "Password required"}, status_code=401,
                                headers={"WWW-Authenticate": 'Basic realm="Book Master", charset="UTF-8"'})
    response = await call_next(request)
    # Pages and scripts are re-checked on every visit, so a new version shows up straight away.
    if not request.url.path.startswith(("/api/", "/vendor/")):
        response.headers["Cache-Control"] = "no-cache"
    return response


db.init()


@contextmanager
def conn():
    c = db.connect()
    try:
        yield c
    except ingest.IngestError as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        c.close()


def get_book(c, book_id: int) -> dict:
    b = db.row(c.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone())
    if not b or db.loads(b["meta"], {}).get("incomplete"):
        raise HTTPException(404, "book not found")
    return b


def polish_state(b: dict) -> dict:
    meta = db.loads(b["meta"], {})
    state = meta.get("polish") or ("pending" if b["source"] == "pdf" else "none")
    return {"state": state, "done": meta.get("polish_done", 0), "total": meta.get("polish_total", 0)}


def position(c, book_id: int) -> dict | None:
    r = c.execute("SELECT sentence, total, updated, info FROM positions WHERE book_id=?", (book_id,)).fetchone()
    if not r:
        return None
    return {"sentence": r["sentence"], "total": r["total"], "updated": r["updated"], **db.loads(r["info"], {})}


# ---------------------------------------------------------------- library

@app.get("/api/books")
def books():
    with conn() as c:
        out = []
        for r in c.execute("SELECT b.id, b.title, b.author, b.source, b.meta, p.sentence, p.total, p.updated, p.info "
                           "FROM books b LEFT JOIN positions p ON p.book_id = b.id "
                           "WHERE b.full_text=1 ORDER BY b.added DESC"):
            b = dict(r)
            meta = db.loads(b["meta"], {})
            if meta.get("incomplete"):
                continue
            has = b["updated"] is not None
            info = db.loads(b["info"], {}) if has else {}
            out.append({"id": b["id"], "title": b["title"], "author": b["author"], "kind": b["source"],
                        "words": meta.get("words"), "listened": b["updated"] if has else None,
                        "chapter": info.get("chapter", ""), "left": info.get("left"),
                        "progress": round(b["sentence"] / b["total"], 4) if has and b["total"] else 0,
                        "polish": polish_state(b)})
        return out


@app.get("/api/books/{book_id}")
def book(book_id: int):
    """Everything the player needs: the text page by page, where chapters start, and the saved position."""
    with conn() as c:
        b = get_book(c, book_id)
        pages = [r["text"] for r in c.execute("SELECT text FROM pages WHERE book_id=? ORDER BY idx", (book_id,))]
        chapters = [{"title": r["title"], "first": r["first_idx"], "ord": r["ord"],
                     "matter": r["status"] in ("matter", "skipped")}
                    for r in c.execute("SELECT title, first_idx, status, ord FROM chapters WHERE book_id=? ORDER BY ord",
                                       (book_id,))]
        return {"id": b["id"], "title": b["title"], "author": b["author"], "kind": b["source"],
                "pages": pages, "chapters": chapters, "position": position(c, book_id),
                "polished": polish.polished(c, book_id) if b["source"] == "pdf" else {},
                "polish": polish_state(b)}


class PositionReq(BaseModel):
    sentence: int = Field(ge=0)
    total: int = Field(ge=0)
    chapter: str = Field("", max_length=200)   # shown under "Continue listening"
    ch: int | None = Field(None, ge=0)         # chapter number and how far into it (0..1): keeps the place
    frac: float | None = Field(None, ge=0, le=1)  # when the text is tidied later and sentences shift
    v: str = Field("", max_length=400)         # which version of the text the sentence number refers to
    left: float | None = Field(None, ge=0)     # seconds of narration left, at normal speed
    session: str = Field("", max_length=40)    # which open tab/device saved it


@app.get("/api/books/{book_id}/position")
def get_position(book_id: int):
    with conn() as c:
        get_book(c, book_id)
        return {"position": position(c, book_id)}


@app.put("/api/books/{book_id}/position")
def save_position(book_id: int, req: PositionReq):
    info = json.dumps({"chapter": req.chapter, "left": req.left, "session": req.session, "ch": req.ch, "frac": req.frac, "v": req.v})
    with conn() as c:
        get_book(c, book_id)
        now = db.now()
        with db._lock:
            c.execute("DELETE FROM positions WHERE book_id=?", (book_id,))
            c.execute("INSERT INTO positions(book_id, sentence, total, updated, info) VALUES (?,?,?,?,?)",
                      (book_id, req.sentence, req.total, now, info))
            c.commit()
        return {"ok": True, "updated": now}


class BookEdit(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    author: str = Field("", max_length=200)


@app.patch("/api/books/{book_id}")
def edit_book(book_id: int, req: BookEdit):
    with conn() as c:
        get_book(c, book_id)
        c.execute("UPDATE books SET title=?, author=? WHERE id=?", (req.title.strip(), req.author.strip(), book_id))
        c.commit()
        return {"ok": True}


# ---------------------------------------------------------------- bookmarks

class BookmarkReq(BaseModel):
    """A highlight: one sentence, several, or part of one. Offsets are characters into the first / last sentence."""
    sentence: int = Field(ge=0)
    end_sentence: int = Field(-1, ge=-1)            # -1: just the one sentence
    text: str = Field(min_length=1, max_length=4000)
    chapter: str = Field("", max_length=200)
    ch: int = Field(-1, ge=-1)
    start_off: int = Field(0, ge=0)
    end_off: int = Field(-1, ge=-1)
    note: str = Field("", max_length=1000)


HL_COLS = "id, book_id, sentence, end_sentence, text, chapter, ch, start_off, end_off, note, created"


def bookmark_rows(c, book_id: int) -> list[dict]:
    return [dict(r) for r in c.execute(f"SELECT {HL_COLS} FROM bookmarks WHERE book_id=? ORDER BY created, id", (book_id,))]


@app.get("/api/books/{book_id}/bookmarks")
def bookmarks(book_id: int):
    with conn() as c:
        get_book(c, book_id)
        return bookmark_rows(c, book_id)


@app.get("/api/highlights")
def all_highlights():
    """Every highlight in every book, oldest first, with the book each belongs to."""
    with conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT h.id, h.book_id, b.title AS book, h.sentence, h.end_sentence, h.text, h.chapter, h.ch, h.note, h.created "
            "FROM bookmarks h JOIN books b ON b.id=h.book_id ORDER BY h.created, h.id")]


@app.post("/api/books/{book_id}/bookmarks")
def add_bookmark(book_id: int, req: BookmarkReq):
    if req.end_sentence != -1 and req.end_sentence < req.sentence:
        raise HTTPException(422, "a highlight can't end before it starts")
    if req.end_sentence in (-1, req.sentence) and req.end_off != -1 and req.end_off <= req.start_off:
        raise HTTPException(422, "a highlight can't end before it starts")
    with conn() as c:
        get_book(c, book_id)
        where = "book_id=? AND sentence=? AND end_sentence=? AND start_off=?"
        key = (book_id, req.sentence, req.end_sentence, req.start_off)
        old = c.execute(f"SELECT id FROM bookmarks WHERE {where}", key).fetchone()
        if old:
            return {"id": old["id"], "duplicate": True}
        try:
            cur = c.execute("INSERT INTO bookmarks(book_id, sentence, end_sentence, text, chapter, ch, start_off, end_off, note, created) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (book_id, req.sentence, req.end_sentence, req.text, req.chapter, req.ch, req.start_off, req.end_off,
                             req.note.strip(), db.now()))
            c.commit()
        except Exception:  # noqa: BLE001  two taps at once: the unique index let one through
            c.rollback()
            old = c.execute(f"SELECT id FROM bookmarks WHERE {where}", key).fetchone()
            if old:
                return {"id": old["id"], "duplicate": True}
            raise
        return {"id": cur.lastrowid, "duplicate": False}


class NoteReq(BaseModel):
    note: str = Field("", max_length=1000)


@app.patch("/api/bookmarks/{bookmark_id}")
def edit_bookmark(bookmark_id: int, req: NoteReq):
    with conn() as c:
        if not c.execute("SELECT id FROM bookmarks WHERE id=?", (bookmark_id,)).fetchone():
            raise HTTPException(404, "bookmark not found")
        c.execute("UPDATE bookmarks SET note=? WHERE id=?", (req.note.strip(), bookmark_id))
        c.commit()
        return {"ok": True}


@app.delete("/api/bookmarks/{bookmark_id}")
def delete_bookmark(bookmark_id: int):
    with conn() as c:
        c.execute("DELETE FROM bookmarks WHERE id=?", (bookmark_id,))
        c.commit()
        return {"ok": True}


PREF_CHOICES = {"transition": {"now", "2", "3", "5", "stop"}}


class PrefsReq(BaseModel):
    transition: str | None = None
    t: float = 0


def _read_prefs(c) -> dict:
    r = c.execute("SELECT value FROM settings WHERE key='PREFS'").fetchone()
    return db.loads(r["value"], {}) if r else {}


@app.get("/api/prefs")
def get_prefs():
    """Listening settings kept on the server so every device agrees. Only the keys above, never the other settings rows."""
    with conn() as c:
        p = _read_prefs(c)
    return {k: p[k] for k in (*PREF_CHOICES, "t") if k in p}


@app.put("/api/prefs")
def put_prefs(req: PrefsReq):
    if req.transition is not None and req.transition not in PREF_CHOICES["transition"]:
        raise HTTPException(422, "unknown chapter transition")
    with conn() as c:
        p = _read_prefs(c)
        if req.transition is not None:
            p["transition"] = req.transition
        p["t"] = req.t or db.now()
        value = json.dumps(p)
        if c.execute("SELECT 1 FROM settings WHERE key='PREFS'").fetchone():
            c.execute("UPDATE settings SET value=? WHERE key='PREFS'", (value,))
        else:
            c.execute("INSERT INTO settings(key, value) VALUES ('PREFS', ?)", (value,))
        c.commit()
    return {k: p[k] for k in (*PREF_CHOICES, "t") if k in p}


class DefineReq(BaseModel):
    word: str = Field(min_length=1, max_length=120)
    sentence: str = Field("", max_length=1200)
    lang: str = Field("en", max_length=12)


@app.post("/api/define")
def define_word(req: DefineReq):
    word = define.normalize(req.word)
    if not word or len(word.split()) > define.MAX_WORDS:
        raise HTTPException(422, f"tap a word or a phrase of up to {define.MAX_WORDS} words")
    key = define.cache_key(word, req.lang, req.sentence)
    with conn() as c:                      # let go of the connection before the slow call to Gemini
        hit = c.execute("SELECT data FROM definitions WHERE key=?", (key,)).fetchone()
        creds = None if hit else polish.credentials(c)
    if hit:
        return {**db.loads(hit["data"], {}), "cached": True}
    if not creds:
        raise HTTPException(503, "Gemini isn't set up for this app yet")
    try:
        out = define.ask(creds[0], creds[1], req.word.strip(), req.sentence.strip())
    except define.DefineError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    with conn() as c:
        if not c.execute("SELECT 1 FROM definitions WHERE key=?", (key,)).fetchone():
            try:
                c.execute("INSERT INTO definitions(key, word, lang, data, created) VALUES (?,?,?,?,?)",
                          (key, word, req.lang, json.dumps(out), db.now()))
                c.commit()
            except Exception:  # noqa: BLE001  the cache is a convenience; a lost race or write is no reason to fail
                c.rollback()
    return {**out, "cached": False}


@app.delete("/api/books/{book_id}")
def delete(book_id: int):
    with conn() as c:
        get_book(c, book_id)
        db.delete_book(c, book_id)
        return {"ok": True}


@app.post("/api/books/{book_id}/polish")
def polish_step(book_id: int):
    """Tidy the next chunk of a PDF book with Gemini. The browser calls this until 'finished'."""
    with conn() as c:
        b = get_book(c, book_id)
        if b["source"] != "pdf":
            return {"done": 0, "total": 0, "finished": True}
        try:
            return polish.step(c, book_id)
        except polish.RateLimited as exc:
            return {"wait": min(exc.wait, 60), "finished": False}


# ---------------------------------------------------------------- narration

class SpeakReq(BaseModel):
    sentences: list[str] = Field(min_length=1, max_length=tts.MAX_SENTENCES)
    voice: str = Field(default=tts.DEFAULT_VOICE, max_length=80)


@app.post("/api/tts")
async def speak(req: SpeakReq):
    """MP3 of a passage (usually one paragraph). The header X-Starts lists, in seconds, when each
    of its sentences starts, so the player can move the text on screen with the voice."""
    if req.voice not in tts.VOICES:
        raise HTTPException(400, "unknown voice")
    sentences = [s.strip() for s in req.sentences]
    if not all(sentences) or sum(len(s) for s in sentences) > tts.MAX_CHARS:
        raise HTTPException(422, "each sentence needs text, and the passage is limited in length")
    try:
        audio, starts = await tts.synthesize(sentences, req.voice)
    except tts.TTSError as exc:
        raise HTTPException(502, str(exc)) from exc
    return Response(audio, media_type="audio/mpeg",
                    headers={"Cache-Control": "private, max-age=604800", "X-Starts": ",".join(map(str, starts))})


@app.get("/api/voices")
def voices():
    return {"default": tts.DEFAULT_VOICE, "voices": [{"id": k, **v} for k, v in tts.VOICES.items()]}


# ---------------------------------------------------------------- adding a book (read in the browser)

class IngestStart(BaseModel):
    digest: str = Field(min_length=64, max_length=64)
    filename: str = Field(max_length=300)
    kind: str = "pdf"
    n_pages: int
    title: str = Field("", max_length=300)
    author: str = Field("", max_length=200)


@app.post("/api/ingest/start")
def ingest_start(req: IngestStart):
    with conn() as c:
        bid, dup = ingest.start(c, digest=req.digest.lower(), filename=req.filename, kind=req.kind,
                                n_pages=req.n_pages, info={"title": req.title, "author": req.author})
        return {"id": bid, "duplicate": dup}


class IngestPages(BaseModel):
    first: int = Field(ge=0)
    pages: list[dict] = Field(max_length=200)


@app.post("/api/ingest/{book_id}/pages")
def ingest_pages(book_id: int, req: IngestPages):
    with conn() as c:
        return {"stored": ingest.add_pages(c, book_id, req.first, req.pages)}


class IngestFinish(BaseModel):
    outline: list[dict] = Field(default=[], max_length=5000)


@app.post("/api/ingest/{book_id}/finish")
def ingest_finish(book_id: int, req: IngestFinish):
    with conn() as c:
        return {"id": ingest.finish(c, book_id, req.outline)}


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
