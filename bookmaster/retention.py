"""Flashcards (SM-2 spaced repetition), quizzes with per-chapter mastery, and revision notes.

Cards and questions come from the cached chapter analysis, so none of this costs an AI call.
bkt_update() is StudyLoop's Bayesian Knowledge Tracing forward filter (mastery.py, MIT).
"""

from __future__ import annotations

import csv
import io
import json
import random

from . import db

DAY = 86400.0
PRIOR, LEARN, SLIP, GUESS = 0.30, 0.10, 0.20, 0.25


def bkt_update(p_known: float, correct: bool, guess: float = GUESS, slip: float = SLIP,
               learn: float = LEARN) -> float:
    if correct:
        num = p_known * (1 - slip)
        den = num + (1 - p_known) * guess
    else:
        num = p_known * slip
        den = num + (1 - p_known) * (1 - guess)
    post = num / den if den else p_known
    return post + (1 - post) * learn


def load_from_analysis(con, book_id: int, chapter_id: int, a: dict) -> None:
    """Replace this chapter's cards and questions with the ones in its analysis."""
    con.execute("DELETE FROM cards WHERE chapter_id=?", (chapter_id,))
    old = [r[0] for r in con.execute("SELECT id FROM questions WHERE chapter_id=?", (chapter_id,))]
    if old:
        con.execute(f"DELETE FROM attempts WHERE question_id IN ({','.join('?' * len(old))})", old)
    con.execute("DELETE FROM questions WHERE chapter_id=?", (chapter_id,))
    t = db.now()
    for c in a.get("flashcards", []):
        con.execute("INSERT INTO cards(book_id, chapter_id, front, back, ref, due) VALUES (?,?,?,?,?,?)",
                    (book_id, chapter_id, str(c["front"]), str(c["back"]), str(c.get("ref", "")), t))
    for q in a.get("quiz", []):
        con.execute("INSERT INTO questions(book_id, chapter_id, question, options, answer, explanation, ref, kind)"
                    " VALUES (?,?,?,?,?,?,?,?)",
                    (book_id, chapter_id, str(q["question"]), json.dumps(q["options"]), int(q["answer"]),
                     str(q.get("explanation", "")), str(q.get("ref", "")), str(q.get("kind", "recall"))))


# ---------------------------------------------------------------- flashcards

def due_cards(con, book_id: int, chapter_id: int | None = None, limit: int = 30) -> list[dict]:
    sql = ("SELECT cards.*, chapters.title AS chapter FROM cards LEFT JOIN chapters ON chapters.id=cards.chapter_id "
           "WHERE cards.book_id=? AND due<=?")
    args: list = [book_id, db.now()]
    if chapter_id:
        sql += " AND cards.chapter_id=?"
        args.append(chapter_id)
    sql += " ORDER BY reps>0 DESC, due LIMIT ?"
    args.append(limit)
    return [dict(r) for r in con.execute(sql, args)]


def all_cards(con, book_id: int) -> list[dict]:
    return [dict(r) for r in con.execute(
        "SELECT cards.*, chapters.title AS chapter FROM cards LEFT JOIN chapters ON chapters.id=cards.chapter_id "
        "WHERE cards.book_id=? ORDER BY chapters.ord, cards.id", (book_id,))]


def review(con, card_id: int, grade: int) -> dict:
    """grade: 0 again, 1 hard, 2 good, 3 easy (SM-2 with q = 2,3,4,5)."""
    c = con.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
    if not c:
        raise KeyError(card_id)
    q = {0: 2, 1: 3, 2: 4, 3: 5}[max(0, min(3, grade))]
    ease = max(1.3, c["ease"] + 0.1 - (5 - q) * (0.08 + (5 - q) * 0.02))
    if q < 3:
        reps, interval, lapses = 0, 10 / 1440, c["lapses"] + 1   # again: ten minutes
    else:
        reps = c["reps"] + 1
        interval = 1 if reps == 1 else 3 if reps == 2 else c["interval"] * ease
        if q == 3:
            interval = max(1, interval * 0.6)
        lapses = c["lapses"]
    con.execute("UPDATE cards SET ease=?, interval=?, reps=?, due=?, lapses=? WHERE id=?",
                (ease, interval, reps, db.now() + interval * DAY, lapses, card_id))
    con.commit()
    return {"id": card_id, "interval_days": round(interval, 2)}


# ---------------------------------------------------------------- quizzes

def quiz(con, book_id: int, chapter_id: int | None = None, n: int = 8) -> list[dict]:
    """Questions answered wrongly or never come first, then the rest, shuffled."""
    sql = ("SELECT q.*, c.title AS chapter, "
           "(SELECT correct FROM attempts a WHERE a.question_id=q.id ORDER BY ts DESC LIMIT 1) AS last "
           "FROM questions q LEFT JOIN chapters c ON c.id=q.chapter_id WHERE q.book_id=?")
    args: list = [book_id]
    if chapter_id:
        sql += " AND q.chapter_id=?"
        args.append(chapter_id)
    rows = [dict(r) for r in con.execute(sql, args)]
    random.shuffle(rows)
    rows.sort(key=lambda r: {0: 0, None: 1, 1: 2}[r["last"]])
    return [{"id": r["id"], "question": r["question"], "options": json.loads(r["options"]),
             "chapter": r["chapter"], "kind": r["kind"]} for r in rows[:n]]


def answer(con, question_id: int, choice: int) -> dict:
    q = con.execute("SELECT * FROM questions WHERE id=?", (question_id,)).fetchone()
    if not q:
        raise KeyError(question_id)
    ok = int(choice) == q["answer"]
    con.execute("INSERT INTO attempts(question_id, book_id, chapter_id, correct, ts) VALUES (?,?,?,?,?)",
                (question_id, q["book_id"], q["chapter_id"], int(ok), db.now()))
    m = con.execute("SELECT * FROM mastery WHERE chapter_id=?", (q["chapter_id"],)).fetchone()
    p = bkt_update(m["p_known"] if m else PRIOR, ok)
    con.execute("INSERT INTO mastery(chapter_id, book_id, p_known, attempts, correct) VALUES (?,?,?,1,?) "
                "ON CONFLICT(chapter_id) DO UPDATE SET p_known=excluded.p_known, attempts=mastery.attempts+1, "
                "correct=mastery.correct+excluded.correct", (q["chapter_id"], q["book_id"], p, int(ok)))
    con.commit()
    return {"correct": ok, "answer": q["answer"], "explanation": q["explanation"], "ref": q["ref"],
            "mastery": round(p, 2)}


# ---------------------------------------------------------------- notes, exports, stats

def revision_notes(con, book_id: int) -> str:
    """Condensed notes compiled from the cached analysis, as markdown."""
    from .analysis import _text as _txt
    b = con.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone()
    ov = db.loads(b["overview"], {}) or {}
    out = [f"# {b['title']}" + (f" — {b['author']}" if b["author"] else ""), ""]
    if not b["full_text"]:
        out += ["> Metadata-only: these notes are NOT based on the book's text.", ""]
    if ov.get("central_thesis"):
        out += ["## Central thesis", ov["central_thesis"], ""]
    if ov.get("big_ideas"):
        out += ["## Big ideas"] + [f"- **{i.get('idea', '')}**: {i.get('explanation', '')}" for i in ov["big_ideas"]] + [""]
    for ch in con.execute("SELECT * FROM chapters WHERE book_id=? AND status='done' ORDER BY ord", (book_id,)):
        a = db.loads(ch["analysis"], {})
        out += [f"## {ch['title']}", f"*{a.get('thesis', '')}*", ""]
        if a.get("concepts"):
            out += ["**Key concepts**"] + [f"- **{c.get('term', '')}** — {c.get('definition', '')} ({c.get('ref', '')})"
                                          for c in a["concepts"]] + [""]
        if a.get("arguments"):
            out += ["**Arguments**"] + [f"- {x.get('claim', '')} _[{x.get('basis', '')}, {x.get('ref', '')}]_"
                                       for x in a["arguments"]] + [""]
        if a.get("evidence"):
            out += ["**Evidence & examples**"] + [f"- ({x.get('kind', '')}) {x.get('description', '')} ({x.get('ref', '')})"
                                                 for x in a["evidence"]] + [""]
        if a.get("takeaways"):
            out += ["**Takeaways**"] + [f"- {_txt(t)}" for t in a["takeaways"]] + [""]
    return "\n".join(out)


def cards_csv(con, book_id: int) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    for c in all_cards(con, book_id):
        w.writerow([c["front"], f"{c['back']} ({c['ref']})" if c["ref"] else c["back"], c["chapter"] or ""])
    return buf.getvalue()


def book_stats(con, book_id: int) -> dict:
    one = lambda sql, *a: con.execute(sql, a).fetchone()[0]  # noqa: E731
    att = con.execute("SELECT COUNT(*), COALESCE(SUM(correct),0) FROM attempts WHERE book_id=?", (book_id,)).fetchone()
    mastery = [dict(r) for r in con.execute(
        "SELECT c.id, c.title, c.status, m.p_known, m.attempts, m.correct FROM chapters c "
        "LEFT JOIN mastery m ON m.chapter_id=c.id WHERE c.book_id=? AND c.status!='skipped' ORDER BY c.ord", (book_id,))]
    return {"chapters_total": one("SELECT COUNT(*) FROM chapters WHERE book_id=? AND status!='skipped'", book_id),
            "chapters_done": one("SELECT COUNT(*) FROM chapters WHERE book_id=? AND status='done'", book_id),
            "cards_total": one("SELECT COUNT(*) FROM cards WHERE book_id=?", book_id),
            "cards_due": one("SELECT COUNT(*) FROM cards WHERE book_id=? AND due<=?", book_id, db.now()),
            "questions": one("SELECT COUNT(*) FROM questions WHERE book_id=?", book_id),
            "answered": att[0], "correct": att[1],
            "asked": one("SELECT COUNT(*) FROM qa WHERE book_id=?", book_id),
            "mastery": mastery}
