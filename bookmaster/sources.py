"""Title + author lookup in legitimate open sources.

* Project Gutenberg via the Gutendex API: public-domain books with full text, imported whole.
* Open Library: public metadata (description, subjects, year). No book text.
A book added from Open Library alone is "metadata-only" and the app says so everywhere.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

UA = {"User-Agent": "BookMasterAI/0.1 (personal study app)"}


class SourceError(RuntimeError):
    pass


def _get(url: str, timeout: float = 20.0) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise SourceError(f"could not reach {urllib.parse.urlsplit(url).netloc}: {exc}") from exc


def gutenberg_search(query: str) -> list[dict]:
    data = json.loads(_get("https://gutendex.com/books?search=" + urllib.parse.quote(query)))
    out = []
    for b in data.get("results", [])[:5]:
        fmts = b.get("formats", {})
        txt = next((u for k, u in fmts.items() if k.startswith("text/plain") and not u.endswith(".zip")), None)
        if not txt:
            continue
        out.append({"source": "gutenberg", "id": b["id"], "title": b.get("title", ""),
                    "author": "; ".join(a.get("name", "") for a in b.get("authors", [])),
                    "text_url": txt, "full_text": True})
    return out


def openlibrary_search(title: str, author: str) -> list[dict]:
    q = {"title": title, "limit": "5", "fields": "key,title,author_name,first_publish_year,subject,cover_i"}
    if author:
        q["author"] = author
    data = json.loads(_get("https://openlibrary.org/search.json?" + urllib.parse.urlencode(q)))
    return [{"source": "openlibrary", "key": d.get("key", ""), "title": d.get("title", ""),
             "author": ", ".join(d.get("author_name", [])[:3]), "year": d.get("first_publish_year"),
             "subjects": d.get("subject", [])[:12], "full_text": False}
            for d in data.get("docs", [])[:5]]


def lookup(title: str, author: str = "") -> dict:
    results, errors = [], []
    for fn in (lambda: gutenberg_search(f"{title} {author}".strip()),
               lambda: openlibrary_search(title, author)):
        try:
            results += fn()
        except (SourceError, ValueError) as exc:
            errors.append(str(exc))
    return {"results": results, "errors": errors}


def gutenberg_text(text_url: str) -> str:
    if not text_url.startswith(("https://www.gutenberg.org/", "http://www.gutenberg.org/",
                                "https://gutenberg.org/")):
        raise SourceError("not a Project Gutenberg address")
    raw = _get(text_url, timeout=60)
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def openlibrary_work(key: str) -> dict:
    if not key.startswith("/works/"):
        return {}
    try:
        d = json.loads(_get(f"https://openlibrary.org{key}.json"))
    except (SourceError, ValueError):
        return {}
    desc = d.get("description", "")
    if isinstance(desc, dict):
        desc = desc.get("value", "")
    return {"description": str(desc)[:4000], "subjects": d.get("subjects", [])[:15]}
