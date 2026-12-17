# Book Master AI

Upload a book PDF and learn it properly. Each chapter is explained in depth: concepts and definitions, the author's arguments and reasoning, examples and evidence, critical details, practical applications, and takeaways. Page references are kept throughout. Everything is labelled by where it comes from:

- **Book**: the author says it explicitly.
- **Implied**: the text implies it.
- **Interpretation**: the AI's own view, always kept separate.

On top of that you get a tutor that answers from the book's own passages, flashcards with spaced repetition, quizzes with per-chapter mastery, concept connections across chapters, and revision notes you can export.

## Quick start

Requires Python 3.10+.

```bash
# macOS / Linux
./run.sh
# Windows
run.bat
```

On the first run, the script creates `.venv`, installs four packages (fastapi, uvicorn, python-multipart, pypdf), copies `.env.example` to `.env`, and opens http://127.0.0.1:8000.

Before analysing a book, open `.env` and set **one** provider:

| Variable | What to put |
|---|---|
| `BOOKMASTER_LLM` | `anthropic`, `openai`, `ollama`, or `mock` |
| `ANTHROPIC_API_KEY` | your key, if you use `anthropic` |
| `OPENAI_API_KEY` + `OPENAI_BASE_URL` | for OpenAI, or any OpenAI-compatible service (OpenRouter, Groq, Gemini, LM Studio) |
| `BOOKMASTER_MODEL` | optional; e.g. `claude-sonnet-5-5` for deeper analysis, `claude-haiku-5-5` for the cheapest |

Restart after editing `.env`. Without a model you can still upload and read books; analysis and the tutor need one. `mock` produces placeholder text so you can try the interface without a key.

Manual start: `pip install -r requirements.txt` then `python run.py` (`--port`, `--no-browser`).

## Using it

1. **Upload a PDF.** Chapters are found from the PDF's bookmarks. If it has none, the app looks for "Chapter 3" / "Part II" headings. As a last resort it uses page ranges. Printed page numbers are used for references. Scanned PDFs without a text layer are refused, with a hint to OCR them first.
2. **Analyse the whole book**, or open a single chapter and analyse just that one. The overview, which covers the central thesis, how the argument unfolds, big ideas and the AI's assessment, is written last, from the chapter analyses.
3. **Study.** The chapter tabs cover Explanation, Concepts, Arguments, Evidence & examples, Critical details, Applications, Takeaways and Source text. Then use **Ask the tutor**, **Flashcards**, **Quiz**, **Concept connections** and **Revision notes**. Flashcards export to Anki as CSV; notes export as Markdown.

**Title + author only.** The search checks Project Gutenberg first. Public-domain books found there are imported with their full text and cited by location ("loc 12"). Anything else can be added from Open Library as *metadata-only*. The app marks such books everywhere: answers come from the model's general knowledge, no chapter breakdown is invented, and the model rates how well it knows the book.

## Token and time efficiency

- Each chapter is sent to the model **once**, in one call that returns the analysis, flashcards and quiz together. The result is cached in SQLite.
- Uploading the same file again is detected by SHA-256 and never re-processed.
- Chapters longer than `BOOKMASTER_CHUNK_CHARS` (default 36,000 characters, about 9k tokens) are split at page boundaries and the parts are merged. Text is never truncated to fit.
- Contents pages, indexes, notes, acknowledgements and very short sections are skipped automatically. You can still analyse any of them on demand.
- The overview is built from the compact chapter notes, not by re-reading the book.
- The tutor sends only the ~6 most relevant passages (BM25 search, no embedding model).
- Flashcards, quizzes, revision notes and concept connections cost no further AI calls.

A 300-page book is roughly 15–25 chapter calls plus one overview call.

## What was reused

| Repo | Licence | Used |
|---|---|---|
| [StudyLoop](https://github.com/hammasbuilds/studyloop) | MIT | Foundation: same stack (FastAPI + SQLite + no-build JS). Reused its LLM client (adapted), BM25 retrieval (unmodified) and BKT mastery update. Its own PDF import depends on two unpublished sibling packages, so PDF ingest was written fresh with pypdf. |
| [BookBrain](https://github.com/babneek/BookBrain) | none | No code copied (no licence). Ideas only: per-chapter generation, JSON MCQs with retry. |
| [DeepTutor](https://github.com/HKUDS/DeepTutor) | Apache-2.0 | Not used: a 235 MB multi-agent platform, against the brief's single-model, lightweight goal. |

Details are in `bookmaster/_vendor/NOTICE`.

## Layout

```
run.py / run.sh / run.bat   start the app
bookmaster/
  ingest.py     PDF/text → pages + chapters (bookmarks → headings → page ranges)
  analysis.py   chapter analysis, overview, background jobs, caching
  tutor.py      retrieval + grounded answers with provenance labels
  retention.py  SM-2 flashcards, quizzes + BKT mastery, notes, exports
  sources.py    Project Gutenberg / Open Library lookup
  llm.py        one configurable model (anthropic | openai-compatible | ollama | mock)
  app.py        JSON API;  static/  the UI
tests/          end-to-end tests (offline, mock model):  pip install -r requirements-dev.txt && pytest
```

Data lives in `data/bookmaster.sqlite3`. Delete it to start fresh.

## Known limits

- Scanned PDFs need OCR first.
- Analysis quality depends on the model you choose. Small local models may return weaker or malformed JSON; the app retries once.
- The book stays on your machine, but chapter text is sent to whichever model API you configure.
