"""Run the app for browser_check.py with a stand-in for Gemini (no network, no key needed).

The stand-in joins the lines of each chunk into one paragraph under a "## Tidied" heading,
keeping every word, the way the real tidy-up should.
"""
import os
import re
import sys
import time

import uvicorn

os.environ.setdefault("GEMINI_API_KEY", "test-key")
from bookmaster import polish  # noqa: E402


def fake_gemini(key, model, text):
    time.sleep(0.05)
    return "## Tidied\n\n" + re.sub(r"\s*\n\s*", " ", text).strip()


polish.ask_gemini = fake_gemini
uvicorn.run("bookmaster.app:app", host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
