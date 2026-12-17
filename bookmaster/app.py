"""Book Master AI web app: FastAPI JSON API + the single-page UI in static/."""

from __future__ import annotations

import base64
import hmac
import json
import os
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import analysis, config, db, ingest, llm, retention, sources, tutor

STATIC = Path(__file__).parent / "static"
app = FastAPI(title="Book Master AI")
LOCAL_HOSTS = ("127.0.0.1", "localhost", "testserver", "[::1]")


def on_vercel() -> bool:
    return bool(os.environ.get("VERCEL"))


def _password() -> str:
    return os.environ.get("APP_PASSWORD", "").strip()


@app.middleware("http")
async def gate(request: Request, call_next):
    """One shared password for the whole site (HTTP Basic). Required when deployed, optional locally."""
    pw = _password()
    if on_vercel() and not pw:
        return JSONResponse({"detail": "Set the APP_PASSWORD environment variable in Vercel, then redeploy. "
                                       "Until then the site stays closed so nobody else can spend your API key."},
                            status_code=503)
    if pw:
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
                                headers={"WWW-Authenticate": 'Basic realm="Book Master AI", charset="UTF-8"'})
    return await call_next(request)


db.init()


def con():
    return db.connect()


def get_book(c, book_id: int) -> dict:
    b = db.row(c.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone())
    if not b:
        raise HTTPException(404, "book not found")
    return b


def book_public(c, b: dict) -> dict:
    chapters = [dict(r) for r in c.execute(
        "SELECT id, ord, title, first_idx, last_idx, n_words, status, error FROM chapters WHERE book_id=? ORDER BY ord",
        (b["id"],))]
    labels = {r["idx"]: r["label"] for r in c.execute("SELECT idx, label FROM pages WHERE book_id=?", (b["id"],))}
    for ch in chapters:
        ch["from"], ch["to"] = labels.get(ch["first_idx"], ""), labels.get(ch["last_idx"], "")
    return {**{k: b[k] for k in ("id", "title", "author", "source", "full_text", "ref_kind", "added")},
            "remaining": analysis.remaining(c, b["id"]), "meta": db.loads(b["meta"], {}),
            "overview": db.loads(b["overview"]), "chapters": chapters,
            "stats": retention.book_stats(c, b["id"])}


@app.exception_handler(llm.NotConfigured)
async def _nc(_: Request, exc: llm.NotConfigured):
    from fastapi.responses import JSONResponse
    return JSONResponse({"detail": str(exc)}, status_code=400)


@app.exception_handler(llm.LLMError)
async def _le(_: Request, exc: llm.LLMError):
    from fastapi.responses import JSONResponse
    return JSONResponse({"detail": str(exc)}, status_code=502)


@app.get("/api/status")
def status():
    return {"llm": llm.status()}


PRESETS = {
    "gemini": {"BOOKMASTER_LLM": "openai", "OPENAI_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai/",
               "default_model": "gemini-3.5-flash-lite", "key": "OPENAI_API_KEY"},
    "anthropic": {"BOOKMASTER_LLM": "anthropic", "default_model": "claude-haiku-5-5", "key": "ANTHROPIC_API_KEY"},
    "openai": {"BOOKMASTER_LLM": "openai", "OPENAI_BASE_URL": "https://api.openai.com/v1",
               "default_model": "gpt-4o-mini", "key": "OPENAI_API_KEY"},
    "ollama": {"BOOKMASTER_LLM": "ollama", "default_model": "qwen2.5:7b", "key": None},
}


@app.get("/api/settings")
def get_settings():
    kind, base = config.setting("BOOKMASTER_LLM"), config.setting("OPENAI_BASE_URL")
    preset = "gemini" if kind == "openai" and "generativelanguage" in base else kind or "gemini"
    key = config.setting(PRESETS.get(preset, {}).get("key") or "")
    return {"preset": preset, "model": config.setting("BOOKMASTER_MODEL"),
            "key_set": bool(key), "key_hint": ("…" + key[-4:]) if len(key) > 8 else "",
            "defaults": {k: v["default_model"] for k, v in PRESETS.items()},
            "hosted": on_vercel(), "database": "postgres" if db.is_postgres() else "sqlite"}


class SettingsReq(BaseModel):
    preset: str
    api_key: str = Field("", max_length=400)
    model: str = Field("", max_length=120)


@app.post("/api/settings")
def save_settings(req: SettingsReq):
    p = PRESETS.get(req.preset)
    if not p:
        raise HTTPException(400, "unknown provider")
    upd = {k: v for k, v in p.items() if k.isupper()}
    upd["BOOKMASTER_MODEL"] = req.model.strip() or p["default_model"]
    if p["key"]:
        if req.api_key.strip():
            upd[p["key"]] = req.api_key.strip()
        elif not config.setting(p["key"]):
            raise HTTPException(400, "paste your API key first")
    config.save_settings(upd)
    return {"llm": llm.status()}


@app.get("/api/books")
def books():
    c = con()
    try:
        out = []
        for b in c.execute("SELECT * FROM books ORDER BY added DESC"):
            if db.loads(b["meta"], {}).get("incomplete"):
                continue
            s = retention.book_stats(c, b["id"])
            out.append({"id": b["id"], "title": b["title"], "author": b["author"], "source": b["source"],
                        "full_text": b["full_text"], "remaining": analysis.remaining(c, b["id"]),
                        "pages": db.loads(b["meta"], {}).get("pages"),
                        **{k: s[k] for k in ("chapters_total", "chapters_done", "cards_due", "answered", "correct")}})
        return out
    finally:
        c.close()


@app.post("/api/books/upload")
async def upload(file: UploadFile = File(...)):
    """Plain-text books, and PDFs when running locally. On Vercel the browser reads PDFs (see /ingest)."""
    data = await file.read(config.MAX_UPLOAD_MB * 1024 * 1024 + 1)
    if len(data) > config.MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(413, f"file is larger than {config.MAX_UPLOAD_MB} MB")
    c = con()
    try:
        bid, dup = ingest.add_file(c, file.filename or "book", data)
        return {"id": bid, "duplicate": dup}
    except ingest.IngestError as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        c.close()


class IngestStart(BaseModel):
    digest: str = Field(min_length=64, max_length=64)
    filename: str = Field(max_length=300)
    n_pages: int
    title: str = Field("", max_length=300)
    author: str = Field("", max_length=200)


@app.post("/api/ingest/start")
def ingest_start(req: IngestStart):
    c = con()
    try:
        bid, dup = ingest.start_client_pdf(c, digest=req.digest.lower(), filename=req.filename,
                                           n_pages=req.n_pages, info={"title": req.title, "author": req.author})
        return {"id": bid, "duplicate": dup}
    except ingest.IngestError as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        c.close()


class IngestPages(BaseModel):
    first: int = Field(ge=0)
    pages: list[dict] = Field(max_length=200)


@app.post("/api/ingest/{book_id}/pages")
def ingest_pages(book_id: int, req: IngestPages):
    c = con()
    try:
        return {"stored": ingest.add_client_pages(c, book_id, req.first, req.pages)}
    except ingest.IngestError as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        c.close()


class IngestFinish(BaseModel):
    outline: list[dict] = Field(default=[], max_length=5000)


@app.post("/api/ingest/{book_id}/finish")
def ingest_finish(book_id: int, req: IngestFinish):
    c = con()
    try:
        return {"id": ingest.finish_client_pdf(c, book_id, req.outline)}
    except ingest.IngestError as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        c.close()


@app.get("/api/lookup")
def lookup(title: str, author: str = ""):
    if len(title.strip()) < 2:
        raise HTTPException(400, "enter a title")
    return sources.lookup(title.strip()[:200], author.strip()[:120])


class FromTitle(BaseModel):
    source: str
    title: str = Field(max_length=300)
    author: str = Field("", max_length=200)
    text_url: str = ""
    key: str = ""
    year: int | None = None
    subjects: list[str] = []


@app.post("/api/books/from-title")
def from_title(req: FromTitle):
    c = con()
    try:
        if req.source == "gutenberg":
            try:
                text = sources.gutenberg_text(req.text_url)
            except sources.SourceError as exc:
                raise HTTPException(502, str(exc)) from exc
            digest = ingest.sha256(text.encode())
            old = ingest.existing(c, digest)
            if old:
                return {"id": old, "duplicate": True}
            pages, starts, meta = ingest.extract_text(ingest.strip_gutenberg(text))
            meta["origin"] = "Project Gutenberg (public domain)"
            bid = ingest.store(c, title=req.title, author=req.author, source="gutenberg", digest=digest,
                               pages=pages, starts=starts, meta=meta, ref_kind="loc")
            return {"id": bid, "duplicate": False}
        meta = {"year": req.year, "subjects": req.subjects, "openlibrary_key": req.key,
                **sources.openlibrary_work(req.key)}
        cur = c.execute("INSERT INTO books(title, author, source, full_text, ref_kind, meta, added) "
                        "VALUES (?,?,'metadata',0,'p.',?,?)", (req.title, req.author, json.dumps(meta), db.now()))
        c.commit()
        return {"id": cur.lastrowid, "duplicate": False}
    except ingest.IngestError as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        c.close()


@app.get("/api/books/{book_id}")
def book(book_id: int):
    c = con()
    try:
        return book_public(c, get_book(c, book_id))
    finally:
        c.close()


@app.delete("/api/books/{book_id}")
def delete(book_id: int):
    c = con()
    try:
        get_book(c, book_id)
        db.delete_book(c, book_id)
        tutor.invalidate(book_id)
        return {"ok": True}
    finally:
        c.close()


class StepReq(BaseModel):
    chapter_id: int | None = None   # a specific chapter (with force to redo it); default: the next one waiting
    force: bool = False


@app.post("/api/books/{book_id}/step")
def step(book_id: int, req: StepReq):
    """Analyse ONE chapter and return. The browser calls this in a loop and shows the progress."""
    if llm.get_client() is None:
        raise llm.NotConfigured(llm.status()["note"])
    c = con()
    try:
        book = get_book(c, book_id)
        if not book["full_text"]:
            raise HTTPException(400, "this book has no text to analyse; build its overview instead")
        if req.chapter_id is not None:
            ch = c.execute("SELECT id, title, status FROM chapters WHERE id=? AND book_id=?",
                           (req.chapter_id, book_id)).fetchone()
            if not ch:
                raise HTTPException(404, "chapter not found")
            if ch["status"] == "done" and not req.force:
                return {"chapter": None, "remaining": analysis.remaining(c, book_id)}
            target = {"id": ch["id"], "title": ch["title"]}
        else:
            target = analysis.next_chapter(c, book_id)
        if not target:
            return {"chapter": None, "remaining": 0}
        try:
            analysis.analyze_chapter(c, target["id"])
            err = None
        except llm.NotConfigured:
            raise
        except llm.LLMError as exc:
            err = str(exc)
        return {"chapter": target["title"], "chapter_id": target["id"], "error": err,
                "remaining": analysis.remaining(c, book_id)}
    finally:
        c.close()


@app.post("/api/books/{book_id}/overview")
def overview(book_id: int):
    if llm.get_client() is None:
        raise llm.NotConfigured(llm.status()["note"])
    c = con()
    try:
        get_book(c, book_id)
        return analysis.build_overview(c, book_id)
    finally:
        c.close()


@app.get("/api/chapters/{chapter_id}")
def chapter(chapter_id: int, text: bool = False):
    c = con()
    try:
        ch = db.row(c.execute("SELECT * FROM chapters WHERE id=?", (chapter_id,)).fetchone())
        if not ch:
            raise HTTPException(404, "chapter not found")
        ch["analysis"] = db.loads(ch["analysis"])
        if text:
            ch["pages"] = [dict(r) for r in c.execute(
                "SELECT label, text FROM pages WHERE book_id=? AND idx BETWEEN ? AND ? ORDER BY idx",
                (ch["book_id"], ch["first_idx"], ch["last_idx"]))]
        m = c.execute("SELECT * FROM mastery WHERE chapter_id=?", (chapter_id,)).fetchone()
        ch["mastery"] = dict(m) if m else None
        return ch
    finally:
        c.close()


class AskReq(BaseModel):
    question: str = Field(min_length=2, max_length=2000)
    chapter_id: int | None = None
    simple: bool = False


@app.post("/api/books/{book_id}/ask")
def ask(book_id: int, req: AskReq):
    c = con()
    try:
        get_book(c, book_id)
        return tutor.ask(c, book_id, req.question.strip(), req.chapter_id, req.simple)
    finally:
        c.close()


@app.get("/api/books/{book_id}/qa")
def qa(book_id: int):
    c = con()
    try:
        return [{**dict(r), "sources": db.loads(r["sources"], [])} for r in c.execute(
            "SELECT * FROM qa WHERE book_id=? ORDER BY id DESC LIMIT 50", (book_id,))]
    finally:
        c.close()


@app.get("/api/books/{book_id}/cards")
def cards(book_id: int, chapter_id: int | None = None, due: bool = True):
    c = con()
    try:
        return retention.due_cards(c, book_id, chapter_id) if due else retention.all_cards(c, book_id)
    finally:
        c.close()


class ReviewReq(BaseModel):
    grade: int = Field(ge=0, le=3)


@app.post("/api/cards/{card_id}/review")
def review(card_id: int, req: ReviewReq):
    c = con()
    try:
        return retention.review(c, card_id, req.grade)
    except KeyError as exc:
        raise HTTPException(404, "card not found") from exc
    finally:
        c.close()


@app.get("/api/books/{book_id}/quiz")
def quiz(book_id: int, chapter_id: int | None = None, n: int = 8):
    c = con()
    try:
        return retention.quiz(c, book_id, chapter_id, max(1, min(n, 30)))
    finally:
        c.close()


class AnswerReq(BaseModel):
    choice: int


@app.post("/api/questions/{question_id}/answer")
def answer(question_id: int, req: AnswerReq):
    c = con()
    try:
        return retention.answer(c, question_id, req.choice)
    except KeyError as exc:
        raise HTTPException(404, "question not found") from exc
    finally:
        c.close()


@app.get("/api/books/{book_id}/notes.md", response_class=PlainTextResponse)
def notes(book_id: int):
    c = con()
    try:
        get_book(c, book_id)
        return retention.revision_notes(c, book_id)
    finally:
        c.close()


@app.get("/api/books/{book_id}/cards.csv", response_class=PlainTextResponse)
def cards_csv(book_id: int):
    c = con()
    try:
        return PlainTextResponse(retention.cards_csv(c, book_id), media_type="text/csv",
                                 headers={"Content-Disposition": f'attachment; filename="flashcards-{book_id}.csv"'})
    finally:
        c.close()


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
