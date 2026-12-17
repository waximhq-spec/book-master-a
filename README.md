# Book Master

A minimal audiobook reader. Add a book (PDF, EPUB or plain text) and listen. The current sentence is shown large in the middle of a black screen and changes exactly when the voice moves on, like subtitles.

Black screen. White text. Audio playing. Text following the voice.

## Using it

- **Add a book**: click *Add a book* or drop a file on the page. The file is read in your browser; only its text is stored.
- **Listen**: play/pause, the progress line to jump anywhere, the speed button (0.75× to 2×), and the voice button.
- **Keys**: Space = play/pause, ← → = previous/next sentence, Shift + ← → = previous/next chapter, Esc = back to your books.
- Controls fade away while the book is playing. Move the mouse (or tap, on a phone) to bring them back.
- Your place is remembered on this device and on the server, so you can continue on another device.
- The first time you open a book it starts at the first real chapter, after the cover, contents and other front matter.

## Voices

| Voice | What it is | Cost |
|---|---|---|
| **Microsoft voices** (Ava, Andrew, Emma, Brian, Sonia, Ryan, Neerja, Prabhat) | Microsoft Edge's "Read aloud" neural voices. The server fetches each sentence's audio with the [edge-tts](https://github.com/rany2/edge-tts) library (LGPL-3.0/MIT, used unmodified). | Free, no account or key |
| **Device voice** | The voices built into your operating system (Web Speech API). Works offline. | Free |

The Microsoft voices are the default. They are not an official developer service: Microsoft can change or block them at any time. If they stop answering, the device voice takes over automatically and a short note says so.

**How the text stays in sync:** the book is split into sentences (long ones are split at a comma or semicolon so they fit on screen), and every sentence is spoken as its own clip. The screen changes when a clip starts, so text and voice can't drift apart. The next few sentences are fetched while one is playing, so there is no gap between them.

## Run it locally

Requires Python 3.10+.

```bash
./run.sh        # macOS / Linux
run.bat         # Windows
```

It creates `.venv`, installs four packages (fastapi, uvicorn, psycopg, edge-tts) and opens http://127.0.0.1:8000. Books are kept in `data/bookmaster.sqlite3`.

Deploying online (Vercel + Supabase): see [DEPLOY.md](DEPLOY.md).

## Layout

```
bookmaster/
  app.py        JSON API: library, book text, reading position, upload in three steps
  tts.py        Microsoft Edge voices: one sentence → MP3
  ingest.py     pages → chapters (table of contents → "Chapter N" headings → fallback),
                running headers and page numbers removed from PDFs
  db.py         SQLite locally, Postgres when DATABASE_URL is set
  static/
    app.js        the reader: PDF (pdf.js) / EPUB (built-in zip reader) / text import,
                  sentence splitting, the two voices, the player
    vendor/       pdf.js (Apache-2.0)
tests/
  test_app.py       server tests:  pip install -r requirements-dev.txt && pytest
  browser_check.py  drives the real player in headless Chrome (needs Playwright)
```

## Open-source projects reviewed

| Project | Licence | Decision |
|---|---|---|
| [Audiobook Project](https://github.com/jphilleo/audiobookproject) | AGPL-3.0 | **No code used.** Running a modified copy as a website would oblige publishing this whole app's source. It also needs a server with ffmpeg, which Vercel doesn't offer. |
| [BookStudio](https://github.com/thenauan/book-studio) | MIT | No code used. Its choice of Microsoft Edge's neural voices is what this app now uses, through the edge-tts library. |
| [OpenReader](https://github.com/richardr1126/openreader) | MIT | Not used: needs Docker, NATS and compute workers for its word-level alignment. Far heavier than this reader needs. |

## Known limits

- Scanned PDFs (pictures of pages) have no text; run them through OCR first (for example `ocrmypdf`).
- DRM-protected EPUBs can't be read.
- Sync is per sentence, not per word.
- The Microsoft voices offered are English. Device voices follow your operating system's languages.
- The Microsoft voices need an internet connection and depend on a service Microsoft doesn't officially offer to developers.
