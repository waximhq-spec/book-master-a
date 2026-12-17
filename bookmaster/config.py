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
