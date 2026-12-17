"""End-to-end API tests with the offline mock model. Run: python -m pytest -q
Set TEST_DATABASE_URL=postgresql://... to run the same tests against Postgres (the tables are wiped first).
"""

import os
import tempfile
from pathlib import Path

os.environ["BOOKMASTER_DATA"] = tempfile.mkdtemp()
os.environ["BOOKMASTER_LLM"] = "mock"
for _k in ("APP_PASSWORD", "VERCEL", "DATABASE_URL", "POSTGRES_URL", "POSTGRES_URL_NON_POOLING"):
    os.environ.pop(_k, None)
if os.environ.get("TEST_DATABASE_URL"):
    os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]

from fastapi.testclient import TestClient  # noqa: E402

from bookmaster import config, db, ingest  # noqa: E402

if os.environ.get("DATABASE_URL"):  # start from empty tables
    _c = db.connect()
    for _t in ("attempts", "mastery", "questions", "cards", "qa", "chapters", "pages", "books", "settings"):
        _c.execute(f"DELETE FROM {_t}")
    _c.commit()
    _c.close()

from bookmaster.app import app  # noqa: E402

HERE = Path(__file__).parent
client = TestClient(app)


def run_analysis(book_id, overview=True):
    """What the browser does: ask for one chapter at a time until none are left, then the overview."""
    steps = 0
    while client.get(f"/api/books/{book_id}").json()["full_text"]:
        r = client.post(f"/api/books/{book_id}/step", json={})
        assert r.status_code == 200, r.text
        j = r.json()
        if j["chapter"] is None:
            break
        assert j["error"] is None, j
        steps += 1
        assert steps < 50
    if overview:
        assert client.post(f"/api/books/{book_id}/overview").status_code == 200
    return client.get(f"/api/books/{book_id}").json()


def upload(name):
    with open(HERE / name, "rb") as f:
        return client.post("/api/books/upload", files={"file": (name, f, "application/pdf")})


def test_full_flow():
    r = upload("sample-bookmarks.pdf")
    assert r.status_code == 200, r.text
    bid = r.json()["id"]
    assert upload("sample-bookmarks.pdf").json() == {"id": bid, "duplicate": True}  # cached, not re-processed

    b = client.get(f"/api/books/{bid}").json()
    assert [c["title"] for c in b["chapters"]][0].startswith("Chapter 1")
    assert len(b["chapters"]) == 4 and b["chapters"][0]["from"] == "2"

    assert b["remaining"] == 4
    b = run_analysis(bid)
    assert b["remaining"] == 0
    assert all(c["status"] == "done" for c in b["chapters"])
    assert b["overview"]["central_thesis"] and b["overview"]["based_on"] == "4 of 4 chapters analysed"

    ch = client.get(f"/api/chapters/{b['chapters'][1]['id']}?text=true").json()
    a = ch["analysis"]
    assert a["thesis"] and a["concepts"] and a["arguments"][0]["basis"] in ("explicit", "implied")
    assert ch["pages"] and ch["pages"][0]["label"] == "4"

    # chapter already analysed: cached, no new model call
    r = client.post(f"/api/books/{bid}/step", json={"chapter_id": ch["id"]}).json()
    assert r == {"chapter": None, "remaining": 0}

    ans = client.post(f"/api/books/{bid}/ask", json={"question": "What did Maria replace the pastry with?"}).json()
    assert "p. " in ans["answer"] and ans["sources"]
    assert any("Maria" in s["snippet"] or "pastry" in s["snippet"] for s in ans["sources"])

    cards = client.get(f"/api/books/{bid}/cards").json()
    assert cards
    assert client.post(f"/api/cards/{cards[0]['id']}/review", json={"grade": 2}).json()["interval_days"] == 1
    assert len(client.get(f"/api/books/{bid}/cards").json()) == len(cards) - 1

    qs = client.get(f"/api/books/{bid}/quiz?n=5").json()
    assert len(qs) == 5 and "answer" not in qs[0]
    res = client.post(f"/api/questions/{qs[0]['id']}/answer", json={"choice": 0}).json()
    assert res["correct"] is True and res["mastery"] > 0.3

    notes = client.get(f"/api/books/{bid}/notes.md").text
    assert "## Chapter 1" in notes and "Key concepts" in notes
    assert "Chapter" in client.get(f"/api/books/{bid}/cards.csv").text
    assert client.delete(f"/api/books/{bid}").json() == {"ok": True}


def test_headings_without_bookmarks():
    bid = upload("sample-plain.pdf").json()["id"]
    titles = [c["title"] for c in client.get(f"/api/books/{bid}").json()["chapters"]]
    assert titles == ["Chapter 1: Why Small Steps Win", "Chapter 2: The Habit Loop",
                      "Chapter 3: Designing Your Environment", "Chapter 4: Identity and Long-Term Change"]


def test_text_book_and_refusals():
    text = "\n\n".join(f"CHAPTER {r}\n\n" + ("This is a sentence about idea number %s in the book. " % r) * 40
                       for r in ("I", "II", "III"))
    pages, starts, meta = ingest.extract_text(text)
    assert [s[0] for s in starts] == ["CHAPTER I", "CHAPTER II", "CHAPTER III"]
    r = client.post("/api/books/upload", files={"file": ("x.exe", b"MZ\x00\x01", "application/octet-stream")})
    assert r.status_code == 400
    r = client.post("/api/books/upload", files={"file": ("scan.pdf", b"%PDF-1.4 garbage", "application/pdf")})
    assert r.status_code == 400


def test_static_ui():
    r = client.get("/")
    assert r.status_code == 200 and "Book Master" in r.text


def test_metadata_only_book_is_labelled(monkeypatch):
    from bookmaster import sources
    monkeypatch.setattr(sources, "openlibrary_work", lambda key: {"description": "A book about habits."})
    bid = client.post("/api/books/from-title", json={"source": "openlibrary", "title": "Some Book",
                                                      "author": "Someone", "key": "/works/OL1W"}).json()["id"]
    b = client.get(f"/api/books/{bid}").json()
    assert b["full_text"] == 0 and b["chapters"] == []
    assert client.post(f"/api/books/{bid}/step", json={}).status_code == 400   # nothing to analyse chapter by chapter
    b = run_analysis(bid)
    assert b["overview"]["metadata_only"] is True
    assert "Metadata-only" in client.get(f"/api/books/{bid}/notes.md").text


def test_no_model_configured(monkeypatch):
    monkeypatch.setenv("BOOKMASTER_LLM", "")
    bid = upload("sample-plain.pdf").json()["id"]
    r = client.post(f"/api/books/{bid}/step", json={})
    assert r.status_code == 400 and "Settings" in r.json()["detail"]
    r = client.post(f"/api/books/{bid}/ask", json={"question": "What is the habit loop?"})
    assert r.status_code == 400


def _browser_upload(name):
    """Mimic the browser: read pages + outline itself, then send them to the server in batches."""
    from pypdf import PdfReader
    data = (HERE / name).read_bytes()
    r = PdfReader(str(HERE / name))
    labels = list(r.page_labels)
    texts = [p.extract_text() or "" for p in r.pages]
    outline = []

    def walk(items, depth):
        for it in items:
            if isinstance(it, list):
                walk(it, depth + 1)
            else:
                outline.append({"depth": depth, "title": str(it.title), "page": r.get_destination_page_number(it)})
    walk(r.outline, 0)
    st = client.post("/api/ingest/start", json={"digest": ingest.sha256(data), "filename": name,
                                                "n_pages": len(texts), "title": "", "author": ""})
    assert st.status_code == 200, st.text
    j = st.json()
    if j["duplicate"]:
        return j["id"], True
    for i in range(0, len(texts), 3):
        pages = [{"label": labels[k], "text": texts[k]} for k in range(i, min(i + 3, len(texts)))]
        assert client.post(f"/api/ingest/{j['id']}/pages", json={"first": i, "pages": pages}).status_code == 200
    r = client.post(f"/api/ingest/{j['id']}/finish", json={"outline": outline})
    assert r.status_code == 200, r.text
    return j["id"], False


def test_browser_side_pdf_ingest():
    bid, dup = _browser_upload("sample-bookmarks.pdf")
    b = client.get(f"/api/books/{bid}").json()
    assert not dup and b["meta"].get("chapter_method") == "bookmarks" and "incomplete" not in b["meta"]
    assert len(b["chapters"]) == 4 and b["chapters"][0]["from"] == "2"
    assert _browser_upload("sample-bookmarks.pdf") == (bid, True)
    assert any(x["id"] == bid for x in client.get("/api/books").json())
    ans = client.post(f"/api/books/{bid}/ask", json={"question": "What did Maria replace the pastry with?"}).json()
    assert ans["sources"]


def test_unfinished_upload_is_hidden_and_restartable():
    data = b"%PDF-fake-but-hashable"
    digest = ingest.sha256(data)
    first = client.post("/api/ingest/start", json={"digest": digest, "filename": "half.pdf", "n_pages": 5}).json()
    assert first["duplicate"] is False
    assert all(b["id"] != first["id"] for b in client.get("/api/books").json())
    r = client.post(f"/api/ingest/{first['id']}/finish", json={"outline": []})
    assert r.status_code == 400 and "pages arrived" in r.json()["detail"]
    again = client.post("/api/ingest/start", json={"digest": digest, "filename": "half.pdf", "n_pages": 5}).json()
    assert again["duplicate"] is False


def test_password_gate(monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "s3cret-pass")
    assert client.get("/api/books").status_code == 401
    assert client.get("/").status_code == 401
    assert client.get("/api/books", auth=("me", "wrong")).status_code == 401
    assert client.get("/api/books", auth=("anyone", "s3cret-pass")).status_code == 200
    assert client.get("/", auth=("anyone", "s3cret-pass")).status_code == 200


def test_hosted_without_password_stays_closed(monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    r = client.get("/api/books")
    assert r.status_code == 503 and "APP_PASSWORD" in r.json()["detail"]


def test_settings_saved_in_database_and_applied(monkeypatch):
    for k in ("BOOKMASTER_LLM", "OPENAI_API_KEY", "OPENAI_BASE_URL", "BOOKMASTER_MODEL"):
        monkeypatch.delenv(k, raising=False)
    config._cache["t"] = 0.0
    con = db.connect()
    con.execute("DELETE FROM settings")
    con.commit()
    con.close()
    config._cache["t"] = 0.0
    r = client.post("/api/settings", json={"preset": "gemini", "api_key": ""})
    assert r.status_code == 400
    r = client.post("/api/settings", json={"preset": "gemini", "api_key": "AIza-test-key-1234"}).json()
    assert r["llm"]["configured"] and r["llm"]["model"] == "gemini-3.5-flash-lite"
    s = client.get("/api/settings").json()
    assert s["preset"] == "gemini" and s["key_hint"] == "…1234" and "AIza" not in str(s)
    # saving again without a new key keeps the stored one
    assert client.post("/api/settings", json={"preset": "gemini", "api_key": "", "model": "gemini-2.5-pro"}).status_code == 200
    assert client.get("/api/settings").json()["model"] == "gemini-2.5-pro"
