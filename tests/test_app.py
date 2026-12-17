"""API tests for the audiobook reader's server. Run: python -m pytest -q
Set TEST_DATABASE_URL=postgresql://... to run the same tests against Postgres (the tables are wiped first).
The player itself (sentences, voices, sync) runs in the browser: see tests/browser_check.py.
"""

import base64
import hashlib
import os
import tempfile

os.environ["BOOKMASTER_DATA"] = tempfile.mkdtemp()
for _k in ("APP_PASSWORD", "VERCEL", "DATABASE_URL", "POSTGRES_URL", "POSTGRES_URL_NON_POOLING"):
    os.environ.pop(_k, None)
if os.environ.get("TEST_DATABASE_URL"):
    os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]

from fastapi.testclient import TestClient  # noqa: E402

from bookmaster import db, define, ingest, polish, tts  # noqa: E402

if os.environ.get("DATABASE_URL"):  # start from empty tables
    _c = db.connect()
    for _t in ("passages", "bookmarks", "positions", "chapters", "pages", "books"):
        _c.execute(f"DELETE FROM {_t}")
    _c.commit()
    _c.close()

from bookmaster.app import app  # noqa: E402

client = TestClient(app)
PROSE = ("The brand is not what you say it is. It is what they say it is. A good name is short, distinct and "
         "easy to spell, and it should work across every channel the company uses. ")


def digest(seed: str) -> str:
    return hashlib.sha256(seed.encode()).hexdigest()


def add(seed, kind, pages, outline=(), title="", author=""):
    r = client.post("/api/ingest/start", json={"digest": digest(seed), "filename": f"{seed}.{kind}", "kind": kind,
                                               "n_pages": len(pages), "title": title, "author": author})
    assert r.status_code == 200, r.text
    j = r.json()
    if j["duplicate"]:
        return j
    r = client.post(f"/api/ingest/{j['id']}/pages", json={"first": 0, "pages": pages})
    assert r.status_code == 200, r.text
    r = client.post(f"/api/ingest/{j['id']}/finish", json={"outline": list(outline)})
    assert r.status_code == 200, r.text
    return j


def pdf_pages(n=12):
    out = []
    for i in range(n):
        body = f"Chapter {i // 4 + 1}\n" if i % 4 == 0 else ""
        out.append({"label": str(i + 1), "text": f"THE BRAND GAP\n{body}{PROSE * 3}\n{i + 1}"})
    return out


def test_pdf_book_end_to_end():
    j = add("pdf-1", "pdf", pdf_pages(), outline=[{"depth": 0, "title": "Chapter 1", "page": 0},
                                                  {"depth": 0, "title": "Chapter 2", "page": 4},
                                                  {"depth": 0, "title": "Chapter 3", "page": 8}],
            title="The Brand Gap", author="Marty Neumeier")
    assert j["duplicate"] is False
    assert add("pdf-1", "pdf", pdf_pages()) == {"id": j["id"], "duplicate": True}   # never stored twice

    b = client.get(f"/api/books/{j['id']}").json()
    assert b["title"] == "The Brand Gap" and b["author"] == "Marty Neumeier" and b["kind"] == "pdf"
    assert [c["title"] for c in b["chapters"]] == ["Chapter 1", "Chapter 2", "Chapter 3"]
    assert [c["first"] for c in b["chapters"]] == [0, 4, 8]
    assert len(b["pages"]) == 12 and b["position"] is None
    # the running header and the page numbers are not read aloud
    assert all("THE BRAND GAP" not in p for p in b["pages"])
    assert all(not p.rstrip().split("\n")[-1].strip().isdigit() for p in b["pages"])
    assert "The brand is not what you say it is." in b["pages"][1]


def test_position_is_saved_and_listed():
    j = add("pdf-2", "pdf", pdf_pages(8))
    bid = j["id"]
    assert client.put(f"/api/books/{bid}/position", json={"sentence": 25, "total": 100}).status_code == 200
    assert client.put(f"/api/books/{bid}/position", json={"sentence": 40, "total": 100}).status_code == 200
    pos = client.get(f"/api/books/{bid}").json()["position"]
    assert pos["sentence"] == 40 and pos["total"] == 100 and pos["updated"] > 0
    row = next(b for b in client.get("/api/books").json() if b["id"] == bid)
    assert row["progress"] == 0.4 and row["kind"] == "pdf" and row["words"] > 100
    assert client.put(f"/api/books/{bid}/position", json={"sentence": -1, "total": 1}).status_code == 422


def test_epub_chapters_from_contents_and_fallback():
    pages = [{"label": str(i + 1), "text": f"Heading {i}\n\n{PROSE * 2}"} for i in range(5)]
    j = add("epub-1", "epub", pages, outline=[{"depth": 0, "title": "One", "page": 1}, {"depth": 0, "title": "Two", "page": 3},
                                              {"depth": 1, "title": "Two, part b", "page": 4}])
    b = client.get(f"/api/books/{j['id']}").json()
    assert b["kind"] == "epub"
    assert [(c["title"], c["first"]) for c in b["chapters"]] == [("One", 1), ("Two", 3), ("Two, part b", 4)]   # <3 top-level: sub-entries count
    # no table of contents: each section becomes a part
    j2 = add("epub-2", "epub", pages)
    titles = [c["title"] for c in client.get(f"/api/books/{j2['id']}").json()["chapters"]]
    assert titles == ["Part 1", "Part 2", "Part 3", "Part 4", "Part 5"]


def test_front_matter_is_marked():
    pages = [{"label": "i", "text": "Contents\nOne 1\nTwo 9"}] + [{"label": str(i), "text": PROSE * 3} for i in range(1, 7)]
    j = add("epub-3", "epub", pages, outline=[{"depth": 0, "title": "Contents", "page": 0},
                                              {"depth": 0, "title": "One", "page": 1}, {"depth": 0, "title": "Two", "page": 4}])
    ch = client.get(f"/api/books/{j['id']}").json()["chapters"]
    assert [c["matter"] for c in ch] == [True, False, False]


def test_text_book_and_refusals():
    j = add("txt-1", "text", [{"label": "1", "text": PROSE * 10}, {"label": "2", "text": PROSE * 10}])
    assert client.get(f"/api/books/{j['id']}").json()["chapters"][0]["title"] == "Part 1"
    # a scanned PDF: pages but no text
    r = client.post("/api/ingest/start", json={"digest": digest("scan"), "filename": "scan.pdf", "kind": "pdf", "n_pages": 3})
    bid = r.json()["id"]
    client.post(f"/api/ingest/{bid}/pages", json={"first": 0, "pages": [{"label": str(i), "text": ""} for i in range(3)]})
    r = client.post(f"/api/ingest/{bid}/finish", json={"outline": []})
    assert r.status_code == 400 and "OCR" in r.json()["detail"]
    r = client.post("/api/ingest/start", json={"digest": digest("x"), "filename": "x.docx", "kind": "docx", "n_pages": 1})
    assert r.status_code == 400


def test_unfinished_upload_is_hidden_and_restartable():
    r = client.post("/api/ingest/start", json={"digest": digest("half"), "filename": "half.pdf", "kind": "pdf", "n_pages": 4})
    bid = r.json()["id"]
    client.post(f"/api/ingest/{bid}/pages", json={"first": 0, "pages": [{"label": "1", "text": PROSE}]})
    assert bid not in [b["id"] for b in client.get("/api/books").json()]
    assert client.get(f"/api/books/{bid}").status_code == 404
    r = client.post(f"/api/ingest/{bid}/finish", json={"outline": []})
    assert r.status_code == 400 and "1 of 4" in r.json()["detail"]
    r = client.post("/api/ingest/start", json={"digest": digest("half"), "filename": "half.pdf", "kind": "pdf", "n_pages": 4})
    assert r.json()["duplicate"] is False


def test_delete():
    j = add("txt-del", "text", [{"label": "1", "text": PROSE * 10}])
    client.put(f"/api/books/{j['id']}/position", json={"sentence": 3, "total": 9})
    assert client.delete(f"/api/books/{j['id']}").status_code == 200
    assert client.get(f"/api/books/{j['id']}").status_code == 404
    assert j["id"] not in [b["id"] for b in client.get("/api/books").json()]


def test_strip_running_keeps_body_text():
    pages = [f"Brand Gap · {i}\n{PROSE}\nPage {i}" for i in range(1, 11)]
    out = ingest.strip_running(pages)
    assert all(o.strip() == PROSE.strip() for o in out)
    assert ingest.strip_running(["Short book\nhello."]) == ["Short book\nhello."]   # too few pages to judge


def test_static_player():
    r = client.get("/")
    assert r.status_code == 200 and '<div id="app">' in r.text
    assert r.headers["cache-control"] == "no-cache" and client.get("/app.js").headers["cache-control"] == "no-cache"
    for f in ("/app.js", "/style.css", "/vendor/pdf.min.mjs"):
        assert client.get(f).status_code == 200, f
    # the old study features are gone
    assert client.get("/api/settings").status_code in (404, 405)
    assert client.post("/api/books/1/step", json={}).status_code in (404, 405)


def test_password_gate(monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "s3cret-pass")
    assert client.get("/api/books").status_code == 401
    bad = base64.b64encode(b"me:wrong").decode()
    assert client.get("/api/books", headers={"Authorization": f"Basic {bad}"}).status_code == 401
    good = base64.b64encode(b"me:s3cret-pass").decode()
    assert client.get("/api/books", headers={"Authorization": f"Basic {good}"}).status_code == 200


def test_hosted_without_password_stays_closed(monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    r = client.get("/api/books")
    assert r.status_code == 503 and "APP_PASSWORD" in r.json()["detail"]


def test_tts_returns_audio_and_sentence_times(monkeypatch):
    calls = []

    async def fake(sentences, voice):
        calls.append((sentences, voice))
        return b"ID3fake-mp3", [0.0, 2.5][: len(sentences)]
    monkeypatch.setattr(tts, "synthesize", fake)
    r = client.post("/api/tts", json={"sentences": ["It is not what you say it is.", "It is what they say it is."],
                                      "voice": "en-GB-ThomasNeural"})
    assert r.status_code == 200 and r.content == b"ID3fake-mp3"
    assert r.headers["content-type"] == "audio/mpeg" and r.headers["x-starts"] == "0.0,2.5"
    assert calls[0] == (["It is not what you say it is.", "It is what they say it is."], "en-GB-ThomasNeural")
    assert client.post("/api/tts", json={"sentences": ["Hi."]}).status_code == 200          # default voice
    assert calls[-1][1] == tts.DEFAULT_VOICE and tts.VOICES[tts.DEFAULT_VOICE]["story"]
    assert client.post("/api/tts", json={"sentences": ["Hi."], "voice": "evil"}).status_code == 400
    assert client.post("/api/tts", json={"sentences": ["x" * 2600]}).status_code == 422
    assert client.post("/api/tts", json={"sentences": ["  "]}).status_code == 422
    assert client.post("/api/tts", json={"sentences": []}).status_code == 422


def test_tts_failure_is_reported(monkeypatch):
    async def down(sentences, voice):
        raise tts.TTSError("The Microsoft voice is not answering right now (ClientConnectorError).")
    monkeypatch.setattr(tts, "synthesize", down)
    r = client.post("/api/tts", json={"sentences": ["Hello."]})
    assert r.status_code == 502 and "not answering" in r.json()["detail"]


def test_sentence_starts_from_word_times():
    sents = ["A brand is a gut feeling.", "It is not what you say it is.", "It's what they say, 100%."]
    words = [("A", 0.1), ("brand", 0.3), ("is", 0.6), ("a", 0.7), ("gut", 0.8), ("feeling", 1.0),
             ("It", 2.0), ("is", 2.2), ("not", 2.3), ("what", 2.5), ("you", 2.6), ("say", 2.8), ("it", 3.0), ("is", 3.1),
             ("It's", 4.0), ("what", 4.3), ("they", 4.5), ("say", 4.7), ("one hundred percent", 5.0)]
    assert tts.sentence_starts(sents, words) == [0.0, 2.0, 4.0]
    # a sentence whose words weren't matched gets a time in proportion, never out of order
    st = tts.sentence_starts(["One.", "1999", "Three."], [("One", 0.1), ("nineteen ninety nine", 1.0), ("Three", 3.0)])
    assert st[0] == 0.0 and 0.0 < st[1] < 3.0 and st[2] == 3.0


def test_synthesize_reads_word_boundaries(monkeypatch):
    """With a stand-in for edge-tts: audio is collected and word offsets (100 ns ticks) become seconds."""
    import sys
    import types

    class FakeCommunicate:
        def __init__(self, text, voice, **kw):
            self.text, self.kw = text, kw
            FakeCommunicate.last = self

        async def stream(self):
            yield {"type": "audio", "data": b"ab"}
            t = 0
            for w in self.text.replace(".", "").split():
                yield {"type": "WordBoundary", "offset": t, "duration": 1, "text": w}
                t += 5_000_000
            yield {"type": "audio", "data": b"cd"}
    monkeypatch.setitem(sys.modules, "edge_tts", types.SimpleNamespace(Communicate=FakeCommunicate))
    import asyncio
    audio, starts = asyncio.run(tts.synthesize(["One two.", "Three four five.", "Six."], "en-GB-ThomasNeural"))
    assert audio == b"abcd" and starts == [0.0, 1.0, 2.5]
    assert FakeCommunicate.last.kw["rate"] == "-6%" and FakeCommunicate.last.kw["boundary"] == "WordBoundary"
    asyncio.run(tts.synthesize(["Plain."], "en-GB-SoniaNeural"))
    assert FakeCommunicate.last.kw["rate"] == "+0%"


def test_voice_lists_match():
    """The player (app.js) and the server (tts.py) must offer the same voices."""
    import re
    from pathlib import Path
    js = (Path(__file__).parent.parent / "bookmaster/static/app.js").read_text()
    in_js = re.findall(r'\["(en-[A-Z]{2}-\w+Neural)"', js)
    assert in_js == list(tts.VOICES) and in_js[0] == tts.DEFAULT_VOICE
    assert client.get("/api/voices").json()["default"] == tts.DEFAULT_VOICE


def test_bookmarks_crud():
    j = add("bm-1", "text", [{"label": "1", "text": PROSE * 10}])
    url = f"/api/books/{j['id']}/bookmarks"
    r = client.post(url, json={"sentence": 7, "text": "It is what they say it is.", "chapter": "Part 1"})
    assert r.status_code == 200 and r.json()["duplicate"] is False
    bid = r.json()["id"]
    assert client.post(url, json={"sentence": 7, "text": "again"}).json() == {"id": bid, "duplicate": True}
    client.post(url, json={"sentence": 2, "text": "Earlier one."})
    rows = client.get(url).json()
    assert [b["sentence"] for b in rows] == [7, 2] and rows[0]["chapter"] == "Part 1"   # oldest first
    assert client.patch(f"/api/bookmarks/{bid}", json={"note": "  great line "}).status_code == 200
    assert next(b for b in client.get(url).json() if b["id"] == bid)["note"] == "great line"
    assert client.delete(f"/api/bookmarks/{bid}").status_code == 200
    assert [b["sentence"] for b in client.get(url).json()] == [2]
    client.delete(f"/api/books/{j['id']}")
    assert client.get(url).status_code == 404


def test_highlights_parts_of_sentences_and_cleanup():
    j = add("hl-1", "text", [{"label": "1", "text": PROSE * 10}], title="HL Book")
    url = f"/api/books/{j['id']}/bookmarks"
    whole = client.post(url, json={"sentence": 3, "text": "A whole sentence.", "ch": 0, "chapter": "One"}).json()
    part = client.post(url, json={"sentence": 3, "text": "whole", "ch": 0, "start_off": 2, "end_off": 7}).json()
    assert not whole["duplicate"] and not part["duplicate"] and whole["id"] != part["id"]
    assert client.post(url, json={"sentence": 3, "text": "whole", "start_off": 2, "end_off": 7}).json()["duplicate"] is True
    span = client.post(url, json={"sentence": 4, "end_sentence": 5, "text": "Two sentences."}).json()
    assert not span["duplicate"]
    assert client.post(url, json={"sentence": 6, "end_sentence": 5, "text": "x"}).status_code == 422     # ends before it starts
    assert client.post(url, json={"sentence": 6, "text": "x", "start_off": 5, "end_off": 2}).status_code == 422
    assert client.post(url, json={"sentence": -1, "text": "x"}).status_code == 422
    assert client.post(url, json={"sentence": 1, "text": ""}).status_code == 422
    rows = client.get(url).json()
    assert [(r["sentence"], r["start_off"], r["end_off"]) for r in rows][:2] == [(3, 0, -1), (3, 2, 7)] and rows[0]["ch"] == 0
    everything = client.get("/api/highlights").json()
    assert {r["book"] for r in everything if r["book_id"] == j["id"]} == {"HL Book"} and len(everything) >= 3
    assert client.post("/api/books/999999/bookmarks", json={"sentence": 1, "text": "x"}).status_code == 404
    client.delete(f"/api/books/{j['id']}")
    assert not [r for r in client.get("/api/highlights").json() if r["book_id"] == j["id"]]   # they go with the book


def test_chapter_pause_setting_is_shared_between_devices():
    assert client.put("/api/prefs", json={"transition": "soon"}).status_code == 422
    assert client.put("/api/prefs", json={"transition": "3", "t": 123.5}).json() == {"transition": "3", "t": 123.5}
    assert client.get("/api/prefs").json() == {"transition": "3", "t": 123.5}
    assert client.put("/api/prefs", json={"transition": "stop", "t": 200}).json()["transition"] == "stop"
    # only the listening settings come back: the legacy settings rows (with the Gemini key) never do
    c = db.connect()
    c.execute("INSERT INTO settings(key, value) VALUES ('OPENAI_API_KEY', 'sekrit') ON CONFLICT (key) DO NOTHING") if db.is_postgres() \
        else c.execute("INSERT OR IGNORE INTO settings(key, value) VALUES ('OPENAI_API_KEY', 'sekrit')")
    c.commit(); c.close()
    assert "sekrit" not in client.get("/api/prefs").text


def test_define_asks_gemini_once_and_caches(monkeypatch):
    calls = []

    def fake(key, model, word, sentence):
        calls.append((word, sentence))
        return {"word": word, "pronunciation": "/x/", "part_of_speech": "noun", "definition": "a thing",
                "contextual_meaning": "the thing here", "example": "An example."}

    monkeypatch.setattr(define, "ask", fake)
    monkeypatch.setattr(polish, "credentials", lambda con: ("k", "m"))
    body = {"word": "Brand,", "sentence": "The brand is not what you say it is."}
    first = client.post("/api/define", json=body).json()
    assert first["cached"] is False and first["definition"] == "a thing" and first["pronunciation"] == "/x/"
    again = client.post("/api/define", json={**body, "word": "brand"}).json()    # punctuation and case don't matter
    assert again["cached"] is True and len(calls) == 1
    assert calls[0] == ("Brand,", "The brand is not what you say it is.")        # only the word and its sentence are sent
    other = client.post("/api/define", json={"word": "brand", "sentence": "A different sentence about a brand."}).json()
    assert other["cached"] is False and len(calls) == 2                          # another context: asked again
    assert client.post("/api/define", json={"word": "one two three four five six seven", "sentence": "s"}).status_code == 422
    assert client.post("/api/define", json={"word": "...", "sentence": "s"}).status_code == 422
    assert client.post("/api/define", json={"word": "", "sentence": "s"}).status_code == 422


def test_define_failures_are_reported(monkeypatch):
    monkeypatch.setattr(polish, "credentials", lambda con: ("k", "m"))

    def down(*a):
        raise define.DefineError("Gemini could not be reached")

    monkeypatch.setattr(define, "ask", down)
    r = client.post("/api/define", json={"word": "zzfail", "sentence": "A sentence."})
    assert r.status_code == 502 and "could not be reached" in r.json()["detail"]
    monkeypatch.setattr(polish, "credentials", lambda con: None)
    assert client.post("/api/define", json={"word": "zzother", "sentence": "A sentence."}).status_code == 503


def test_define_answers_are_cleaned():
    got = define.clean({"word": "run", "definition": "to move fast", "example": 5, "evil": "<script>"}, "ran")
    assert set(got) == set(define.FIELDS) and got["example"] == "5" and got["pronunciation"] == ""
    for bad in ("text", None, [], {}, {"definition": "", "contextual_meaning": ""}):
        try:
            define.clean(bad, "x")
        except define.DefineError:
            continue
        raise AssertionError(f"accepted {bad!r}")
    assert define.normalize("  \u201cDon\u2019t!\u201d ") == "don't" and define.normalize("Well  known,") == "well known"


def test_define_reads_gemini_json(monkeypatch):
    import io
    import json as _json

    class Resp(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False

    seen = {}

    def fake_open(req, timeout=0):
        seen["body"] = _json.loads(req.data)
        seen["auth"] = req.headers.get("Authorization")
        reply = '```json\n{"word": "brand", "definition": "a name", "contextual_meaning": "reputation"}\n```'
        return Resp(_json.dumps({"choices": [{"message": {"content": reply}}]}).encode())

    monkeypatch.setattr(define.urllib.request, "urlopen", fake_open)
    out = define.ask("KEY", "model-x", "brand", "The brand is what they say.")
    assert out["definition"] == "a name" and out["pronunciation"] == "" and seen["auth"] == "Bearer KEY"
    assert _json.loads(seen["body"]["messages"][1]["content"]) == {"tapped": "brand", "sentence": "The brand is what they say."}
    monkeypatch.setattr(define.urllib.request, "urlopen", lambda req, timeout=0: Resp(b'{"choices": [{"message": {"content": "not json"}}]}'))
    try:
        define.ask("K", "m", "w", "s")
        raise AssertionError("accepted a malformed answer")
    except define.DefineError as exc:
        assert "unexpected" in str(exc)


def test_position_details_and_continue_listening():
    a = add("cl-a", "text", [{"label": "1", "text": PROSE * 10}], title="Book A")
    b = add("cl-b", "text", [{"label": "1", "text": PROSE * 10}], title="Book B")
    client.put(f"/api/books/{a['id']}/position", json={"sentence": 3, "total": 10, "chapter": "Part 1", "left": 600, "session": "s1"})
    r = client.put(f"/api/books/{b['id']}/position", json={"sentence": 5, "total": 10, "chapter": "Part 1", "left": 300, "session": "s2"})
    assert r.json()["updated"] > 0
    pos = client.get(f"/api/books/{b['id']}/position").json()["position"]
    assert pos["sentence"] == 5 and pos["session"] == "s2" and pos["left"] == 300
    books = {x["id"]: x for x in client.get("/api/books").json()}
    assert books[b["id"]]["listened"] >= books[a["id"]]["listened"]
    assert books[b["id"]]["chapter"] == "Part 1" and books[b["id"]]["left"] == 300


def test_edit_title_and_author():
    j = add("edit-1", "text", [{"label": "1", "text": PROSE * 10}], title="wrong_title")
    assert client.patch(f"/api/books/{j['id']}", json={"title": " Zag ", "author": "Marty Neumeier"}).status_code == 200
    b = client.get(f"/api/books/{j['id']}").json()
    assert (b["title"], b["author"]) == ("Zag", "Marty Neumeier")
    assert client.patch(f"/api/books/{j['id']}", json={"title": ""}).status_code == 422


def test_old_database_gets_new_column(tmp_path, monkeypatch):
    """A library created before positions had an info column (like the live one) is upgraded on start."""
    import sqlite3
    path = tmp_path / "old.sqlite3"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE positions (book_id INTEGER PRIMARY KEY, sentence INTEGER NOT NULL DEFAULT 0, "
                "total INTEGER NOT NULL DEFAULT 0, updated DOUBLE PRECISION NOT NULL)")
    con.execute("INSERT INTO positions VALUES (1, 4, 10, 1.0)")
    con.commit()
    con.close()
    if db.is_postgres():
        return
    monkeypatch.setattr(db.config, "db_path", lambda: path)
    monkeypatch.setattr(db, "_ready", False)
    c = db.connect()
    cols = [r[1] for r in c.execute("PRAGMA table_info(positions)")]
    assert "info" in cols and c.execute("SELECT info FROM positions").fetchone()[0] == "{}"
    c.close()
    monkeypatch.setattr(db, "_ready", False)


def _pdf_book(seed):
    pages = []
    for i in range(8):
        head = "Chapter 1\n" if i == 0 else "Chapter 2\n" if i == 4 else ""
        pages.append({"label": str(i + 1), "text": f"THE BRAND GAP\n{head}A brand is a person's gut feel-\ning about a product. "
                      f"It is not what you say it is, it is what they say it is. There is\n{i + 1}"})
    return add(seed, "pdf", pages, outline=[{"depth": 0, "title": "Chapter 1", "page": 0},
                                            {"depth": 0, "title": "Chapter 2", "page": 4},
                                            {"depth": 0, "title": "Chapter 3", "page": 6}])


def test_faithful_check():
    orig = "A brand is a per-\nson's gut feeling about a\nproduct. 47\nIt is what they say it is."
    assert polish.faithful(orig, "A brand is a person's gut feeling about a product.\n\nIt is what they say it is.")
    assert not polish.faithful(orig, "Brands are feelings people have about products.")            # paraphrased
    assert not polish.faithful(orig, orig + " And that is why you should buy our course today now.")  # added words
    assert not polish.faithful(orig, "")


def test_gemini_polish_flow(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    calls = []

    def fake(key, model, text, strict=False):
        calls.append((key, model))
        body = polish._as_paragraph(text).replace("THE BRAND GAP ", "")
        return "## Heading\n\n" + body
    monkeypatch.setattr(polish, "ask_gemini", fake)
    j = _pdf_book("polish-1")
    b = client.get(f"/api/books/{j['id']}").json()
    assert b["polish"]["state"] == "pending" and b["polished"] == {}
    steps = 0
    while True:
        r = client.post(f"/api/books/{j['id']}/polish").json()
        steps += 1
        assert steps < 20
        if r["finished"]:
            break
    assert r["done"] == r["total"] >= 3 and calls[0] == ("test-key", polish.DEFAULT_MODEL)
    b = client.get(f"/api/books/{j['id']}").json()
    assert b["polish"] == {"state": "done", "done": r["total"], "total": r["total"]}
    assert set(b["polished"]) == {str(c["ord"]) for c in b["chapters"]}
    assert b["polished"]["0"].startswith("## Heading\n\n") and "There is" in b["polished"]["0"]
    assert all(c["ord"] is not None for c in b["chapters"])
    row = next(x for x in client.get("/api/books").json() if x["id"] == j["id"])
    assert row["polish"]["state"] == "done"


def test_gemini_rewrite_is_rejected(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    asked = []

    def summary(k, m, t, strict=False):
        asked.append(strict)
        return "A short summary of the chapter about brands."
    monkeypatch.setattr(polish, "ask_gemini", summary)
    j = _pdf_book("polish-2")
    while not client.post(f"/api/books/{j['id']}/polish").json()["finished"]:
        pass
    b = client.get(f"/api/books/{j['id']}").json()
    assert b["polished"] == {}          # every chunk kept the book's own words, so the player uses the original
    assert asked[:2] == [False, True]   # a second, stricter try before giving up
    c = db.connect()
    reasons = [r["reason"] for r in c.execute("SELECT reason FROM passages WHERE book_id=?", (j["id"],))]
    c.close()
    assert reasons and all(r.startswith("changed words: kept ") for r in reasons)


def test_gemini_rate_limit_and_no_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")

    def limited(k, m, t, strict=False):
        raise polish.RateLimited(12)
    monkeypatch.setattr(polish, "ask_gemini", limited)
    j = _pdf_book("polish-3")
    assert client.post(f"/api/books/{j['id']}/polish").json() == {"wait": 12, "finished": False}
    monkeypatch.delenv("GEMINI_API_KEY")
    r = client.post(f"/api/books/{j['id']}/polish").json()
    assert r["finished"] and r["off"]
    assert client.get(f"/api/books/{j['id']}").json()["polish"]["state"] == "off"
    t = add("polish-txt", "text", [{"label": "1", "text": PROSE * 10}])
    assert client.post(f"/api/books/{t['id']}/polish").json()["finished"]   # only PDFs are tidied


def test_position_keeps_chapter_and_version():
    j = add("posv", "text", [{"label": "1", "text": PROSE * 10}])
    client.put(f"/api/books/{j['id']}/position", json={"sentence": 5, "total": 10, "ch": 2, "frac": 0.25, "v": "0,1"})
    p = client.get(f"/api/books/{j['id']}/position").json()["position"]
    assert (p["ch"], p["frac"], p["v"]) == (2, 0.25, "0,1")


def test_gemini_errors_are_retried_then_skipped(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    state = {"fail": True, "n": 0}

    def flaky(k, m, t, strict=False):
        state["n"] += 1
        if state["fail"]:
            raise polish.PolishError("Gemini answered 503: overloaded")
        return polish._as_paragraph(t)
    monkeypatch.setattr(polish, "ask_gemini", flaky)
    j = _pdf_book("polish-4")
    r = client.post(f"/api/books/{j['id']}/polish").json()
    assert r["wait"] == 15 and r["done"] == 0 and not r["finished"]      # not settled: tried again later
    state["fail"] = False
    while not client.post(f"/api/books/{j['id']}/polish").json()["finished"]:
        pass
    assert client.get(f"/api/books/{j['id']}").json()["polished"]          # the retry succeeded
    # a chunk that keeps failing is left with the book's own text after three tries
    state["fail"] = True
    k = _pdf_book("polish-5")
    results = [client.post(f"/api/books/{k['id']}/polish").json() for _ in range(3)]
    assert [x["done"] for x in results] == [0, 0, 1] and results[2]["wait"] == 0


def test_old_rejections_without_reason_are_redone(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(polish, "ask_gemini", lambda k, m, t, strict=False: polish._as_paragraph(t))
    j = _pdf_book("polish-6")
    first = polish.plan(db.connect(), j["id"])[0]
    c = db.connect()
    c.execute("INSERT INTO passages(book_id, ord, part, text, kept) VALUES (?,?,?,?,1)", (j["id"], first[0], first[1], first[2]))
    c.commit()
    c.close()
    while not client.post(f"/api/books/{j['id']}/polish").json()["finished"]:
        pass
    c = db.connect()
    kept = c.execute("SELECT kept FROM passages WHERE book_id=? AND ord=? AND part=?", (j["id"], first[0], first[1])).fetchone()["kept"]
    c.close()
    assert kept == 0


def test_gemini_declining_is_recorded(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")

    def declined(k, m, t, strict=False):
        raise polish.Declined("recitation")
    monkeypatch.setattr(polish, "ask_gemini", declined)
    j = _pdf_book("polish-7")
    r = client.post(f"/api/books/{j['id']}/polish").json()
    assert r["done"] == 1 and "wait" not in r          # settled at once, not retried
    c = db.connect()
    assert c.execute("SELECT reason FROM passages WHERE book_id=?", (j["id"],)).fetchone()["reason"] == "declined by Gemini (recitation)"
    c.close()


# ---------------------------------------------------------------- install files and speed

def test_install_files_open_without_password_but_the_app_is_not(monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "s3cret-pass")
    for path in ("/manifest.webmanifest", "/icon-192.png", "/icon-512.png", "/icon-maskable-512.png", "/apple-touch-icon.png"):
        assert client.get(path).status_code == 200, path
    assert client.get("/sw.js").status_code == 401 and client.get("/").status_code == 401
    good = {"Authorization": "Basic " + base64.b64encode(b"me:s3cret-pass").decode()}
    sw = client.get("/sw.js", headers=good)
    assert sw.status_code == 200 and "javascript" in sw.headers["content-type"]
    assert sw.headers["cache-control"] == "no-cache"   # a new worker is always noticed


def test_manifest_makes_an_installable_app():
    r = client.get("/manifest.webmanifest")
    assert "json" in r.headers["content-type"]
    m = r.json()
    assert m["display"] == "standalone" and m["start_url"] == "/" and m["background_color"] == "#000000"
    sizes = {(i["sizes"], i["purpose"]) for i in m["icons"]}
    assert ("192x192", "any") in sizes and ("512x512", "any") in sizes and ("512x512", "maskable") in sizes
    for i in m["icons"]:
        png = client.get(i["src"])
        assert png.status_code == 200 and png.content[:4] == b"\x89PNG"
    page = client.get("/").text
    assert 'rel="manifest"' in page and "apple-touch-icon" in page


def test_library_list_matches_positions():
    a = add("lib-a", "text", [{"label": "1", "text": PROSE * 30}])["id"]
    b = add("lib-b", "text", [{"label": "1", "text": PROSE * 30 + " More."}])["id"]
    client.put(f"/api/books/{a}/position", json={"sentence": 5, "total": 20, "chapter": "One", "left": 90})
    rows = {r["id"]: r for r in client.get("/api/books").json()}
    assert rows[a]["progress"] == 0.25 and rows[a]["chapter"] == "One" and rows[a]["left"] == 90 and rows[a]["listened"]
    assert rows[b]["progress"] == 0 and rows[b]["listened"] is None and rows[b]["chapter"] == ""


class FakeRaw:
    """Stands in for a psycopg connection so the connection reuse can be tested without a server."""
    made = 0

    def __init__(self, current=True):
        FakeRaw.made += 1
        self.closed = self.broken = False
        self.rollbacks = 0
        self.executed = []
        self.current = current
        self.dead = False

    def cursor(self):
        raw = self

        class Cur:
            def execute(self, sql, params=None):
                raw.executed.append(sql)

            def fetchone(self):
                return (len(db.MIGRATIONS), True) if raw.current else (0, False)

        return Cur()

    def execute(self, sql):
        if self.dead:
            raise OSError("server closed the connection")
        self.executed.append(sql)

    def rollback(self):
        self.rollbacks += 1

    def commit(self):
        pass

    def close(self):
        self.closed = True


def fake_postgres(monkeypatch, **kw):
    import sys
    import types
    raws = []

    def connect(url, **kwargs):
        raw = FakeRaw(**kw)
        raws.append(raw)
        return raw

    monkeypatch.setitem(sys.modules, "psycopg", types.SimpleNamespace(connect=connect))
    monkeypatch.setattr(db, "is_postgres", lambda: True)
    monkeypatch.setattr(db, "database_url", lambda: "postgresql://fake")
    monkeypatch.setattr(db, "_ready", True)
    monkeypatch.setattr(db, "_pool", [])
    return raws


def test_postgres_connection_is_reused(monkeypatch):
    raws = fake_postgres(monkeypatch)
    a = db.connect()
    a.close()
    b = db.connect()
    assert b is a and len(raws) == 1          # no second login
    assert raws[0].rollbacks == 1             # what the first request left open is rolled back
    b.close()


def test_postgres_stale_connection_is_replaced(monkeypatch):
    raws = fake_postgres(monkeypatch)
    a = db.connect()
    a.close()
    raws[0].closed = True                     # the server hung up while idle
    b = db.connect()
    assert b.raw is raws[1] and len(raws) == 2
    b.close()
    raws[1].dead = True                       # went quiet for a while, then turned out to be dead
    b.since -= db.PING_AFTER + 1
    c = db.connect()
    assert c.raw is raws[2] and raws[1].closed
    c.close()


def test_postgres_pool_is_capped(monkeypatch):
    raws = fake_postgres(monkeypatch)
    held = [db.connect() for _ in range(db.POOL_MAX + 2)]
    for c in held:
        c.close()
    assert len(db._pool) == db.POOL_MAX
    assert sum(r.closed for r in raws) == 2   # the extras are closed, not leaked


def test_postgres_schema_is_checked_once_not_rebuilt(monkeypatch):
    raws = fake_postgres(monkeypatch)
    monkeypatch.setattr(db, "_ready", False)
    db._ensure_schema()
    ran = [q for r in raws for q in r.executed]
    assert len(ran) == 1 and "information_schema" in ran[0]   # up to date: one query, no CREATE or ALTER
    raws[:] = []
    monkeypatch.setattr(db, "_ready", False)
    monkeypatch.setattr(db, "_pool", [])
    import sys
    sys.modules["psycopg"].connect = lambda url, **kw: (raws.append(FakeRaw(current=False)) or raws[-1])
    db._ensure_schema()
    ran = [q for r in raws for q in r.executed]
    assert any("CREATE TABLE" in q for q in ran) and any("ADD COLUMN IF NOT EXISTS" in q for q in ran)
