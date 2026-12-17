"""Chapter-by-chapter deep analysis and the whole-book overview.

Token budget: each chapter's text is sent once (split at page boundaries only when it is longer
than CHUNK_CHARS) and the result is cached in SQLite, so re-opening a book costs nothing. The
overview is built from the cached chapter analyses, never from the full text again. Front and
back matter (contents, index, notes...) and near-empty sections are skipped.
"""

from __future__ import annotations

import json

from . import config, db, llm, retention

SYSTEM_CHAPTER = """TASK=chapter. You are an expert tutor writing a faithful, detailed study breakdown of ONE part of a book.
Rules:
- Use ONLY the supplied text. Never invent ideas, quotes, examples, numbers or locations.
- Do NOT oversummarize. Keep every important idea, step of reasoning, example, case study, study, statistic, definition and nuance. Simplify the language, never the knowledge.
- Cite locations exactly as written in the [{ref} X] markers, e.g. "{ref} 41".
- basis = "explicit" when the author states it, "implied" when clearly implied but unstated. Your own views go ONLY in ai_interpretation.
- Plain, clear English for an intelligent non-expert. Output one JSON object only."""

SCHEMA_CHAPTER = """Return JSON with exactly these keys:
{
 "thesis": "the chapter's core claim or purpose in 1-3 sentences",
 "explanation": "a detailed walkthrough in the author's order, about one short paragraph per 1-2 source pages; separate paragraphs with \\n\\n; cite locations inline like ({ref} 12)",
 "concepts": [{"term": "", "definition": "as the author uses it", "ref": "{ref} X"}],
 "arguments": [{"claim": "", "reasoning": "how the author supports it", "basis": "explicit|implied", "ref": ""}],
 "evidence": [{"kind": "example|case study|research|data|story|analogy", "description": "specific enough to remember: who, what, result", "supports": "which claim it supports", "ref": ""}],
 "details": ["critical nuances, caveats, exceptions, distinctions the author draws (with ref)"],
 "applications": [{"action": "practical use", "basis": "author|interpretation"}],
 "takeaways": ["EVERY important point a reader must remember, in the author's order, each one plain sentence (the reader may read only this list, so leave nothing important out)"],
 "ai_interpretation": "your own brief commentary: significance, tensions, how it connects to wider ideas. Clearly your view, not the author's.",
 "flashcards": [{"front": "question testing an important idea", "back": "concise accurate answer", "ref": ""}],
 "quiz": [{"question": "", "options": ["", "", "", ""], "answer": 0, "explanation": "why, with the author's reasoning", "ref": "", "kind": "recall|understanding|application"}]
}
Coverage: include ALL substantive concepts, arguments and evidence in this text (no fixed limit). 6-12 flashcards and 4-8 quiz questions focused on what matters most; quiz distractors must be plausible; mix recall, understanding and application."""

SYSTEM_OVERVIEW = """TASK=overview. You are an expert tutor. From the chapter-by-chapter notes of a book (written from its full text), write the whole-book overview.
Use only what the notes contain. Distinguish the author's claims from your interpretation. Output one JSON object only."""

SCHEMA_OVERVIEW = """Return JSON:
{
 "central_thesis": "the book's central thesis in 2-4 sentences",
 "overview": "4-8 paragraphs: the problem the book addresses, its main line of argument chapter to chapter, its key evidence, and its conclusions (\\n\\n between paragraphs)",
 "structure": [{"chapter": "chapter title", "role": "what this chapter contributes to the whole argument"}],
 "big_ideas": [{"idea": "", "explanation": "", "chapters": ["titles"]}],
 "connections": [{"from": "concept or chapter", "to": "concept or chapter", "relationship": "how they connect"}],
 "practical_applications": ["how a reader can use the book"],
 "ai_interpretation": "your own assessment: strengths, limits, open questions. Clearly labelled as your view."
}"""

SYSTEM_METADATA = """TASK=metadata. You do NOT have this book's text. You have only public catalogue metadata and your general knowledge.
Be honest: if you do not know the book well, say so plainly and keep it short. Never invent chapter contents, quotes, statistics or page numbers.
Output one JSON object only."""

SCHEMA_METADATA = """Return JSON:
{
 "familiarity": "high|medium|low - how well you genuinely know this book",
 "central_thesis": "as generally understood, or 'unknown'",
 "overview": "what the book is generally known to cover (\\n\\n between paragraphs)",
 "big_ideas": [{"idea": "", "explanation": ""}],
 "practical_applications": [""],
 "caveats": "what you cannot verify without the text",
 "ai_interpretation": ""
}"""



def _ref(book: dict) -> str:
    return "loc" if book["ref_kind"] == "loc" else "p."


def _segments(pages: list, ref: str) -> list[str]:
    """Marked-up text, split at page boundaries into pieces of at most CHUNK_CHARS."""
    segs, cur = [], ""
    for p in pages:
        block = f"[{ref} {p['label']}]\n{p['text']}\n"
        if cur and len(cur) + len(block) > config.CHUNK_CHARS:
            segs.append(cur)
            cur = ""
        cur += block
    if cur:
        segs.append(cur)
    return segs


LIST_KEYS = ("concepts", "arguments", "evidence", "details", "applications", "takeaways",
             "flashcards", "quiz")


def _merge(parts: list[dict]) -> dict:
    if len(parts) == 1:
        return parts[0]
    out = {k: [] for k in LIST_KEYS}
    out["thesis"] = " ".join(p.get("thesis", "") for p in parts).strip()
    out["explanation"] = "\n\n".join(p.get("explanation", "") for p in parts).strip()
    out["ai_interpretation"] = "\n\n".join(p.get("ai_interpretation", "") for p in parts).strip()
    for p in parts:
        for k in LIST_KEYS:
            if isinstance(p.get(k), list):
                out[k] += p[k]
    return out


_TEXT_KEYS = ("text", "point", "takeaway", "detail", "content", "statement", "description", "summary", "claim")


def _text(x) -> str:
    """Turn a model value into one plain sentence, keeping any page/location ref."""
    if x is None:
        return ""
    if isinstance(x, str):
        return x.strip()
    if isinstance(x, dict):
        body = next((str(x[k]).strip() for k in _TEXT_KEYS if x.get(k)), "")
        if not body:
            body = " ".join(str(v).strip() for k, v in x.items() if k not in ("ref", "basis") and isinstance(v, str))
        r = str(x.get("ref") or "").strip()
        return f"{body} ({r})" if body and r and r not in body else body
    if isinstance(x, list):
        return " ".join(_text(v) for v in x).strip()
    return str(x).strip()


def _clean(a: dict) -> dict:
    for k in LIST_KEYS:
        if not isinstance(a.get(k), list):
            a[k] = []
    for k in ("thesis", "explanation", "ai_interpretation"):
        a[k] = _text(a.get(k))
    # These lists should hold plain sentences, but models sometimes return objects.
    for k in ("takeaways", "details"):
        a[k] = [t for t in (_text(x) for x in a[k]) if t]
    good = []
    for q in a["quiz"]:
        try:
            opts = [str(o) for o in q["options"]]
            ans = int(q["answer"])
            if len(opts) >= 2 and 0 <= ans < len(opts) and q.get("question"):
                good.append({**q, "options": opts, "answer": ans})
        except (KeyError, TypeError, ValueError):
            continue
    a["quiz"] = good
    a["flashcards"] = [c for c in a["flashcards"] if isinstance(c, dict) and c.get("front") and c.get("back")]
    return a


def analyze_chapter(con: object, chapter_id: int) -> dict:
    ch = db.row(con.execute("SELECT * FROM chapters WHERE id=?", (chapter_id,)).fetchone())
    book = db.row(con.execute("SELECT * FROM books WHERE id=?", (ch["book_id"],)).fetchone())
    ref = _ref(book)
    pages = con.execute("SELECT label, text FROM pages WHERE book_id=? AND idx BETWEEN ? AND ? ORDER BY idx",
                        (book["id"], ch["first_idx"], ch["last_idx"])).fetchall()
    segs = _segments(pages, ref)
    con.execute("UPDATE chapters SET status='running', error=NULL WHERE id=?", (chapter_id,))
    con.commit()
    try:
        parts = []
        for i, seg in enumerate(segs):
            where = f" (part {i + 1} of {len(segs)} of this chapter)" if len(segs) > 1 else ""
            prompt = (f'Book: "{book["title"]}"{" by " + book["author"] if book["author"] else ""}\n'
                      f'Chapter: "{ch["title"]}"{where}\n\n'
                      + SCHEMA_CHAPTER.replace("{ref}", ref) + "\n\nBOOK TEXT:\n" + seg)
            parts.append(llm.complete_json(prompt, SYSTEM_CHAPTER.replace("{ref}", ref), 8000))
        a = _clean(_merge(parts))
    except llm.LLMError as exc:
        con.execute("UPDATE chapters SET status='error', error=? WHERE id=?", (str(exc)[:500], chapter_id))
        con.commit()
        raise
    with db._lock:
        con.execute("UPDATE chapters SET status='done', analysis=?, error=NULL WHERE id=?",
                    (json.dumps(a), chapter_id))
        retention.load_from_analysis(con, book["id"], chapter_id, a)
        con.commit()
    return a


def build_overview(con: object, book_id: int) -> dict:
    book = db.row(con.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone())
    if not book["full_text"]:
        meta = db.loads(book["meta"], {})
        prompt = (f'Book: "{book["title"]}" by {book["author"] or "unknown author"}\n'
                  f"Public metadata (Open Library): {json.dumps(meta)[:4000]}\n\n" + SCHEMA_METADATA)
        ov = llm.complete_json(prompt, SYSTEM_METADATA, 3000)
        ov["metadata_only"] = True
    else:
        rows = con.execute("SELECT title, analysis FROM chapters WHERE book_id=? AND status='done' ORDER BY ord",
                           (book_id,)).fetchall()
        if not rows:
            raise llm.LLMError("analyse at least one chapter first")
        notes = []
        for r in rows:
            a = db.loads(r["analysis"], {})
            notes.append({"chapter": r["title"], "thesis": a.get("thesis", ""),
                          "concepts": [c.get("term") for c in a.get("concepts", [])][:15],
                          "arguments": [x.get("claim") for x in a.get("arguments", [])][:8],
                          "evidence": [x.get("description", "")[:160] for x in a.get("evidence", [])][:6],
                          "takeaways": a.get("takeaways", [])[:8]})
        prompt = (f'Book: "{book["title"]}"{" by " + book["author"] if book["author"] else ""}\n'
                  f"{SCHEMA_OVERVIEW}\n\nCHAPTER NOTES:\n{json.dumps(notes, ensure_ascii=False)}")
        ov = llm.complete_json(prompt, SYSTEM_OVERVIEW, 6000)
        total = con.execute("SELECT COUNT(*) FROM chapters WHERE book_id=? AND status!='skipped'",
                            (book_id,)).fetchone()[0]
        ov["based_on"] = f"{len(rows)} of {total} chapters analysed"
    con.execute("UPDATE books SET overview=? WHERE id=?", (json.dumps(ov), book_id))
    con.commit()
    return ov


# ---------------------------------------------------------------- one step per request
# Vercel functions cannot keep a background thread alive, so the browser drives the work: it asks
# for the next step, shows progress, and asks again. Each step is one chapter (or the overview).

def next_chapter(con, book_id: int, force_id: int | None = None) -> dict | None:
    """The next chapter that still needs analysing (or the one asked for)."""
    if force_id is not None:
        return db.row(con.execute("SELECT id, title FROM chapters WHERE id=? AND book_id=?",
                                  (force_id, book_id)).fetchone())
    # a 'running' chapter whose request died is picked up again
    return db.row(con.execute("SELECT id, title FROM chapters WHERE book_id=? AND status IN ('pending','error','running') "
                              "ORDER BY ord LIMIT 1", (book_id,)).fetchone())


def remaining(con, book_id: int) -> int:
    return con.execute("SELECT COUNT(*) FROM chapters WHERE book_id=? AND status IN ('pending','error','running')",
                       (book_id,)).fetchone()[0]
