# Book Master

A minimal audiobook reader. Add a book (PDF, EPUB or plain text) and listen. The current sentence is shown large in the middle of a black screen and changes exactly when the voice moves on, like subtitles.

Black screen. White text. Audio playing. Text following the voice.

## Using it

- **Add a book**: click *Add a book* or drop a file on the page. The file is read in your browser; only its text is stored.
- **Library**: *Continue listening* at the top takes you back to the last book. Every book shows a thin progress line. Hover a book to edit its title and author, or remove it. A search box appears once you have six or more books.
- **Player**: play/pause, back and forward 15 seconds, the progress line to jump anywhere, speed (0.75× to 2×), the sleep timer, the voice (with text size), and the bookmark button.
- **Contents**: tap the chapter name at the top, or *Contents*. Every chapter shows its progress line, a check mark when finished, and its length. The *Bookmarks* tab lists saved sentences; tap one to jump there, or add a note.
- **Time left**: in this chapter, in the whole book, and when you'll finish at the current speed. It is measured from the real length of the audio you've heard, not just a word count.
- **Sleep timer**: 5 to 60 minutes, or the end of the chapter. The button shows the countdown.
- **Keys**: Space play/pause · ← → sentence · Shift ← → chapter · J / L back/forward 15 s · B bookmark · C contents · Esc back.
- Speed and voice are remembered per book. There is a short pause between chapters.
- Your place is saved on this device and on the server. When you come back to a tab after listening on another device, it moves to where you stopped there, and a device that was only left open never overwrites newer progress.
- If something else pauses the audio (a phone call, headphones unplugged), the player shows it as paused and continues from the same point.

## Install on your phone

Open the site in Chrome (Android) or Safari (iPhone), then Add to Home Screen (Chrome: menu, Install app;
Safari: Share, Add to Home Screen). It opens full screen with its own icon. A copy of the app is kept on the
phone, so it opens at once and checks for a newer version in the background; the new version is used the
next time you return to the library, never while a book is playing. The book list is also kept, so the library
appears immediately. Books and narration still need the internet.

## Clean narration for PDFs

Text taken out of a PDF has a line break after every printed line, words split across lines and pages, running headers and page numbers. Two things make it read like an audiobook instead of disconnected bits:

- **Always:** each chapter is read as one continuous text, so a sentence that runs onto the next page stays whole ("…there is / no longer a need…" is one sentence), hyphenated words are rejoined, short lines between sentences are read as headings, and a chapter number is read with its title ("Chapter 3: How to Build…").
- **Gemini tidy-up:** after a PDF is added, Gemini rebuilds its real paragraphs and headings chapter by chapter, in the background, and removes page junk. It is told to keep every word; each answer is compared with the original, and if words were changed, dropped or added, that part keeps the book's own text. The library shows the progress ("Tidying the text with Gemini · 40%"), and the tidied text is used the next time you open the book, at the same place in the same chapter. It uses the Gemini key saved by the earlier version of the app, or the `GEMINI_API_KEY` environment variable (optional `GEMINI_MODEL`, default `gemini-3.5-flash-lite`). The book's text is sent to Google for this.

## Voices

| Voice | What it is | Cost |
|---|---|---|
| **Storytellers** (Andrew, Ava, Brian, Emma, Christopher, Thomas, Libby) | Microsoft's most expressive Edge neural voices, read a little slower and lower, like an audiobook narrator. **Andrew is the default.** | Free, no account or key |
| **Clear voices** (Ava, Andrew, Emma, Brian, Sonia, Ryan, Neerja, Prabhat) | Even, neutral Edge neural voices at normal pace. | Free |
| **Device voice** | The voices built into your operating system (Web Speech API). Works offline. | Free |

The server fetches the audio with the [edge-tts](https://github.com/rany2/edge-tts) library (LGPL-3.0/MIT, used unmodified). These voices are not an official developer service: Microsoft can change or block them at any time. If they stop answering, the device voice takes over automatically and a short note says so.

**How it sounds natural and stays in sync:** each paragraph is spoken in one go, so the intonation flows across sentences the way a narrator reads, with a short breath between paragraphs. Microsoft reports when every word is spoken; from that the server works out when each sentence starts, and the player changes the text on screen at exactly those moments. The next paragraphs are fetched while one is playing, so there is no gap.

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

## Chapter pause, word meanings, highlights

- **Between chapters** (voice menu): continue immediately (default), pause 2/3/5 seconds, or stop after every chapter. Synced across devices through `/api/prefs`.
- **Tap a word** to see what it means in its sentence (select up to six words for a phrase). Gemini is called by the server only (`/api/define`), with the word and its sentence, and every answer is cached in the `definitions` table.
- **Highlights** replace bookmarks: the highlight button keeps the sentence being read, selecting words keeps just those words. Everything is listed under Contents → Highlights, and across all books on the `#/highlights` page, where tapping one opens the book there and listens on.
