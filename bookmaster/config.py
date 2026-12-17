"""Settings, read from the environment and an optional .env file in the project folder.

The .env parser is a dozen lines so no extra dependency is needed. Values already present in the
environment win over the file. Keys are never printed or logged.
"""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_env(path: Path = ROOT / ".env") -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


load_env()


def data_dir() -> Path:
    d = Path(os.environ.get("BOOKMASTER_DATA") or ROOT / "data")
    d.mkdir(parents=True, exist_ok=True)
    return d


def db_path() -> Path:
    return data_dir() / "bookmaster.sqlite3"


MAX_UPLOAD_MB = int(os.environ.get("BOOKMASTER_MAX_UPLOAD_MB", "4" if os.environ.get("VERCEL") else "120"))
# Characters of book text sent in one analysis call (~4 chars per token). Longer chapters are
# split at page boundaries and analysed part by part, so nothing is dropped to fit.
CHUNK_CHARS = int(os.environ.get("BOOKMASTER_CHUNK_CHARS", "36000"))


SETTINGS_KEYS = ("BOOKMASTER_LLM", "BOOKMASTER_MODEL", "ANTHROPIC_API_KEY", "OPENAI_API_KEY",
                 "OPENAI_BASE_URL", "OLLAMA_HOST")
_cache: dict = {"t": 0.0, "v": {}}


def _stored() -> dict:
    """Settings saved from the Settings screen (database), cached for a few seconds."""
    import time
    if time.time() - _cache["t"] < 5:
        return _cache["v"]
    try:
        from . import db
        con = db.connect()
        try:
            vals = {r["key"]: r["value"] for r in con.execute("SELECT key, value FROM settings")}
        finally:
            con.close()
    except Exception:  # noqa: BLE001 - settings must never take the app down
        vals = _cache["v"]
    _cache.update(t=time.time(), v=vals)
    return vals


def setting(name: str, default: str = "") -> str:
    """A saved setting wins over an environment variable of the same name."""
    return (_stored().get(name) or os.environ.get(name) or default).strip()


def save_settings(updates: dict) -> None:
    from . import db
    clean = {k: str(v).strip().replace("\n", "") for k, v in updates.items() if k in SETTINGS_KEYS}
    con = db.connect()
    try:
        for k, v in clean.items():
            con.execute("INSERT INTO settings(key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))
        con.commit()
    finally:
        con.close()
    _cache["t"] = 0.0
