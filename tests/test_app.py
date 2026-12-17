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

from bookmaster import db, ingest, tts  # noqa: E402

if os.environ.get("DATABASE_URL"):  # start from empty tables
    _c = db.connect()
    for _t in ("positions", "chapters", "pages", "books"):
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


def test_tts_returns_audio(monkeypatch):
    calls = []

    async def fake(text, voice):
        calls.append((text, voice))
        return b"ID3fake-mp3"
    monkeypatch.setattr(tts, "synthesize", fake)
    r = client.post("/api/tts", json={"text": "It is what they say it is.", "voice": "en-GB-SoniaNeural"})
    assert r.status_code == 200 and r.content == b"ID3fake-mp3"
    assert r.headers["content-type"] == "audio/mpeg" and "private" in r.headers["cache-control"]
    assert calls == [("It is what they say it is.", "en-GB-SoniaNeural")]
    assert client.post("/api/tts", json={"text": "Hi."}).status_code == 200          # default voice
    assert calls[-1][1] == tts.DEFAULT_VOICE
    assert client.post("/api/tts", json={"text": "Hi.", "voice": "evil"}).status_code == 400
    assert client.post("/api/tts", json={"text": "x" * 1001}).status_code == 422
    assert client.post("/api/tts", json={"text": ""}).status_code == 422


def test_tts_failure_is_reported(monkeypatch):
    async def down(text, voice):
        raise tts.TTSError("The Microsoft voice is not answering right now (ClientConnectorError).")
    monkeypatch.setattr(tts, "synthesize", down)
    r = client.post("/api/tts", json={"text": "Hello."})
    assert r.status_code == 502 and "not answering" in r.json()["detail"]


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
    assert [b["sentence"] for b in rows] == [2, 7] and rows[1]["chapter"] == "Part 1"
    assert client.patch(f"/api/bookmarks/{bid}", json={"note": "  great line "}).status_code == 200
    assert next(b for b in client.get(url).json() if b["id"] == bid)["note"] == "great line"
    assert client.delete(f"/api/bookmarks/{bid}").status_code == 200
    assert [b["sentence"] for b in client.get(url).json()] == [2]
    client.delete(f"/api/books/{j['id']}")
    assert client.get(url).status_code == 404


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
