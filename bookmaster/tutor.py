"""AI book tutor: BM25 retrieval over page-tagged passages (StudyLoop's vendored BM25), then one
model call that must answer from those passages, cite locations and label what is the author's,
what is implied and what is the tutor's own interpretation."""

from __future__ import annotations

import json
import re
import threading

from . import db, llm
from ._vendor.bm25 import BM25

STOP = set("""a an the and or but if of to in on at by for with from as is are was were be been being
it its this that these those i you he she we they what which who whom whose why how when where do does
did can could should would will shall may might must about into than then so not no yes there here
book author chapter says say said mean means explain tell me please""".split())
PASSAGE_CHARS = 1600
TOP_K = 6

SYSTEM = """TASK=tutor. You are a patient expert tutor helping someone learn one specific book.
Rules:
- Base your answer on the BOOK EXCERPTS. Cite locations like ({ref} 12) after the statements they support.
- Label claims: start sentences or bullets with [Book] when the author explicitly says it, [Implied] when the text implies it, [Interpretation] for your own explanation, analogy or outside knowledge.
- If the excerpts do not answer the question, say "The excerpts I found don't cover this" and then, only if useful, give a clearly labelled [Interpretation]. Never invent quotes or page numbers.
- Be clear and well structured (short paragraphs or bullets, markdown allowed)."""

SYSTEM_META = """TASK=tutor. You are a tutor. The user's book is NOT available as text: you only know it from general knowledge.
Start with: "Note: I don't have this book's text, so this is from general knowledge." Never invent quotes, page numbers or chapter details you are unsure of; say when you are unsure."""

_cache: dict[int, tuple[list[dict], BM25]] = {}
_cache_lock = threading.Lock()


def tokens(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        if w in STOP or len(w) < 2:
            continue
        if len(w) > 4 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.append(w)
    return out


def invalidate(book_id: int) -> None:
    with _cache_lock:
        _cache.pop(book_id, None)


def index(con: object, book_id: int) -> tuple[list[dict], BM25]:
    with _cache_lock:
        if book_id in _cache:
            return _cache[book_id]
    passages = []
    for p in con.execute("SELECT idx, label, text FROM pages WHERE book_id=? ORDER BY idx", (book_id,)):
        text = p["text"]
        for k in range(0, max(1, len(text)), PASSAGE_CHARS):
            piece = text[k:k + PASSAGE_CHARS + 200]  # small overlap
            if piece.strip():
                passages.append({"idx": p["idx"], "label": p["label"], "text": piece})
    bm = BM25([tokens(x["text"]) for x in passages])
    with _cache_lock:
        _cache[book_id] = (passages, bm)
    return passages, bm


def retrieve(con, book_id: int, question: str, chapter: dict | None) -> list[dict]:
    passages, bm = index(con, book_id)
    scores = bm.scores(tokens(question))
    if chapter:
        for i, p in enumerate(passages):
            if chapter["first_idx"] <= p["idx"] <= chapter["last_idx"]:
                scores[i] = scores[i] * 1.6 + 0.01
    order = sorted(range(len(passages)), key=lambda i: -scores[i])
    hits = [passages[i] | {"score": round(scores[i], 2)} for i in order[:TOP_K] if scores[i] > 0]
    return hits


def ask(con: object, book_id: int, question: str, chapter_id: int | None = None,
        simple: bool = False) -> dict:
    book = db.row(con.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone())
    ref = "loc" if book["ref_kind"] == "loc" else "p."
    chapter = db.row(con.execute("SELECT * FROM chapters WHERE id=? AND book_id=?",
                                 (chapter_id, book_id)).fetchone()) if chapter_id else None
    history = con.execute("SELECT question, answer FROM qa WHERE book_id=? ORDER BY id DESC LIMIT 2",
                          (book_id,)).fetchall()
    hist = "".join(f"Earlier Q: {h['question']}\nEarlier A (abridged): {h['answer'][:500]}\n\n"
                   for h in reversed(history))
    style = ("Explain in very simple language, as to a curious 14-year-old, with one everyday analogy "
             "marked [Interpretation]. Keep all the book's key points.\n" if simple else "")
    title = f'"{book["title"]}"' + (f' by {book["author"]}' if book["author"] else "")
    if not book["full_text"]:
        ov = db.loads(book["overview"], {}) or {}
        prompt = (f"Book: {title}\nWhat is known (general knowledge, not the text): "
                  f"{ov.get('central_thesis', '')}\n\n{hist}{style}Question: {question}")
        answer, sources = llm.complete(prompt, SYSTEM_META, 1200), []
    else:
        hits = retrieve(con, book_id, question, chapter)
        ctx = ""
        ov = db.loads(book["overview"], {}) or {}
        if ov.get("central_thesis"):
            ctx += f"Book's central thesis (from earlier analysis): {ov['central_thesis']}\n"
        if chapter:
            a = db.loads(chapter["analysis"], {}) or {}
            ctx += f'The reader is studying the chapter "{chapter["title"]}".'
            ctx += f" Its thesis: {a.get('thesis', '')}\n" if a.get("thesis") else "\n"
        excerpts = "\n\n".join(f"[{ref} {h['label']}]\n{h['text']}" for h in hits) or "(no matching passages)"
        prompt = (f"Book: {title}\n{ctx}\n{hist}{style}BOOK EXCERPTS:\n{excerpts}\n\nQuestion: {question}")
        answer = llm.complete(prompt, SYSTEM.replace("{ref}", ref), 1400)
        sources = [{"ref": f"{ref} {h['label']}", "snippet": re.sub(r"\s+", " ", h["text"][:240])} for h in hits]
    con.execute("INSERT INTO qa(book_id, chapter_id, question, answer, sources, ts) VALUES (?,?,?,?,?,?)",
                (book_id, chapter_id, question, answer, json.dumps(sources), db.now()))
    con.commit()
    return {"answer": answer, "sources": sources, "full_text": bool(book["full_text"])}
