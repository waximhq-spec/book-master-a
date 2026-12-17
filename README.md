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
| **Natural** (Heart, Bella, Michael, Emma, George) | [Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M), an open neural voice model, running **inside your browser** via [kokoro-js](https://www.npmjs.com/package/kokoro-js). The first use downloads the model once (about 90 MB, or about 330 MB on computers with WebGPU) and the browser keeps it. | Free, private, no server work |
| **Device voice** | The voices built into your operating system (Web Speech API). Instant and works offline. Quality depends on the device. | Free |

Computers start with a natural voice, phones with the device voice (running the model on a phone uses a lot of battery). You can switch any time. If the natural voice can't load, the device voice takes over automatically.

**How the text stays in sync:** the book is split into sentences (long ones are split at a comma or semicolon so they fit on screen), and every sentence is spoken as its own clip. The screen changes when a clip starts, so text and voice can't drift apart. The natural voice prepares the next few sentences ahead while one is playing.

## Run it locally

Requires Python 3.10+.

```bash
./run.sh        # macOS / Linux
run.bat         # Windows
```

It creates `.venv`, installs three packages (fastapi, uvicorn, psycopg) and opens http://127.0.0.1:8000. Books are kept in `data/bookmaster.sqlite3`.

Deploying online (Vercel + Supabase): see [DEPLOY.md](DEPLOY.md).

## Layout

```
bookmaster/
  app.py        JSON API: library, book text, reading position, upload in three steps
  ingest.py     pages → chapters (table of contents → "Chapter N" headings → fallback),
                running headers and page numbers removed from PDFs
  db.py         SQLite locally, Postgres when DATABASE_URL is set
  static/
    app.js        the reader: PDF (pdf.js) / EPUB (built-in zip reader) / text import,
                  sentence splitting, the two voices, the player
    tts-worker.js runs Kokoro in a background thread
    vendor/       pdf.js (Apache-2.0), kokoro-js (Apache-2.0)
tests/
  test_app.py       server tests:  pip install -r requirements-dev.txt && pytest
  browser_check.py  drives the real player in headless Chrome (needs Playwright)
```

## Open-source projects reviewed

| Project | Licence | Decision |
|---|---|---|
| [Audiobook Project](https://github.com/jphilleo/audiobookproject) | AGPL-3.0 | **No code used.** Running a modified copy as a website would oblige publishing this whole app's source. Its approach (Kokoro for narration) is used, through the separately licensed kokoro-js (Apache-2.0). It also needs a server with ffmpeg, which Vercel doesn't offer. |
| [BookStudio](https://github.com/thenauan/book-studio) | MIT | Not used: a desktop app built on Microsoft Edge's online voices, which a website can't call reliably. |
| [OpenReader](https://github.com/richardr1126/openreader) | MIT | Not used: needs Docker, NATS and compute workers for its word-level alignment. Far heavier than this reader needs. |

## Known limits

- Scanned PDFs (pictures of pages) have no text; run them through OCR first (for example `ocrmypdf`).
- DRM-protected EPUBs can't be read.
- Sync is per sentence, not per word.
- The natural voices are English. Device voices follow your operating system's languages.
- On slower computers without WebGPU the natural voice may pause briefly between sentences while it catches up; the device voice never does.
