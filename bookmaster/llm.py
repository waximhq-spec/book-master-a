"""One configurable model. Adapted from StudyLoop's llm.py (MIT, Copyright (c) 2026 Muhammad Hammas):
same standard-library clients, plus larger output budgets, a JSON helper with one repair retry,
and a deterministic offline ``mock`` provider used by the tests and for trying the UI without a key.

    BOOKMASTER_LLM=anthropic  ANTHROPIC_API_KEY=...  BOOKMASTER_MODEL=claude-haiku-5-5
    BOOKMASTER_LLM=openai     OPENAI_API_KEY=...     OPENAI_BASE_URL=https://api.openai.com/v1
    BOOKMASTER_LLM=ollama     BOOKMASTER_MODEL=qwen2.5:7b   OLLAMA_HOST=http://localhost:11434
    BOOKMASTER_LLM=mock       (no network; fake output, for testing only)

Any OpenAI-compatible endpoint (OpenRouter, Groq, Gemini's OpenAI endpoint, LM Studio...) works
through ``openai`` with OPENAI_BASE_URL.
"""

from __future__ import annotations

import json
import os
import re
import threading
import urllib.error
import urllib.request

from . import config  # noqa: F401  (loads .env)


class LLMError(RuntimeError):
    pass


class NotConfigured(LLMError):
    pass


USAGE = {"calls": 0, "in_chars": 0, "out_chars": 0}
_usage_lock = threading.Lock()


def _count(prompt: str, out: str) -> None:
    with _usage_lock:
        USAGE["calls"] += 1
        USAGE["in_chars"] += len(prompt)
        USAGE["out_chars"] += len(out)


def _post(url: str, body: dict, headers: dict, timeout: float) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", **headers}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise LLMError(f"model API returned HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise LLMError(f"could not reach the model: {exc}") from exc


class Anthropic:
    name = "anthropic"

    def __init__(self, model: str, key: str, timeout: float = 240.0):
        self.model, self.key, self.timeout = model, key, timeout

    def complete(self, prompt: str, system: str = "", max_tokens: int = 1500) -> str:
        body = {"model": self.model, "max_tokens": max_tokens, "system": system,
                "messages": [{"role": "user", "content": prompt}], "temperature": 0.2}
        h = {"x-api-key": self.key, "anthropic-version": "2023-06-01"}
        data = _post("https://api.anthropic.com/v1/messages", body, h, self.timeout)
        return "".join(b.get("text", "") for b in data.get("content", []))


class OpenAICompatible:
    name = "openai"

    def __init__(self, model: str, key: str, base: str, timeout: float = 240.0):
        self.model, self.key, self.base, self.timeout = model, key, base.rstrip("/"), timeout

    def complete(self, prompt: str, system: str = "", max_tokens: int = 1500) -> str:
        msgs = ([{"role": "system", "content": system}] if system else []) + [
            {"role": "user", "content": prompt}]
        body = {"model": self.model, "messages": msgs, "max_tokens": max_tokens, "temperature": 0.2}
        data = _post(self.base + "/chat/completions", body,
                     {"Authorization": f"Bearer {self.key}"}, self.timeout)
        return data["choices"][0]["message"]["content"] or ""


class Ollama:
    name = "ollama"

    def __init__(self, model: str, host: str, timeout: float = 600.0):
        self.model, self.host, self.timeout = model, host.rstrip("/"), timeout

    def complete(self, prompt: str, system: str = "", max_tokens: int = 1500) -> str:
        body = {"model": self.model, "prompt": prompt, "system": system, "stream": False,
                "options": {"temperature": 0.2, "num_predict": max_tokens, "num_ctx": 16384}}
        return _post(self.host + "/api/generate", body, {}, self.timeout).get("response", "")


def get_client():
    kind = config.setting("BOOKMASTER_LLM").lower()
    model = config.setting("BOOKMASTER_MODEL")
    if kind == "anthropic" and config.setting("ANTHROPIC_API_KEY"):
        return Anthropic(model or "claude-haiku-5-5", config.setting("ANTHROPIC_API_KEY"))
    if kind == "openai" and config.setting("OPENAI_API_KEY"):
        base = config.setting("OPENAI_BASE_URL", "https://api.openai.com/v1")
        return OpenAICompatible(model or "gpt-4o-mini", config.setting("OPENAI_API_KEY"), base)
    if kind == "ollama":
        return Ollama(model or "qwen2.5:7b", config.setting("OLLAMA_HOST", "http://localhost:11434"))
    if kind == "mock":
        from .mock_llm import Mock
        return Mock()
    return None


def status() -> dict:
    c = get_client()
    kind = config.setting("BOOKMASTER_LLM").lower()
    note = None
    if not c:
        note = (f"No API key found for {kind}. Open Settings (top right) and paste your key" if kind
                else "No AI model set. Open Settings (top right), pick a provider and paste your key")
    elif c.name == "mock":
        note = "Mock model: output is placeholder text for testing, not a real analysis"
    return {"configured": c is not None, "provider": c.name if c else None,
            "model": c.model if c else None, "note": note, "usage": dict(USAGE)}


def complete(prompt: str, system: str, max_tokens: int) -> str:
    c = get_client()
    if c is None:
        raise NotConfigured(status()["note"])
    out = c.complete(prompt, system=system, max_tokens=max_tokens)
    _count(prompt + system, out)
    return out


def parse_json(text: str):
    """First JSON object or array in a model reply, or None."""
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M)
    for opener, closer in (("{", "}"), ("[", "]")):
        a, b = text.find(opener), text.rfind(closer)
        if a != -1 and b > a:
            try:
                return json.loads(text[a: b + 1])
            except json.JSONDecodeError:
                continue
    return None


def complete_json(prompt: str, system: str, max_tokens: int) -> dict:
    """Ask for JSON; on a malformed reply, retry once asking only for the repair."""
    out = complete(prompt, system, max_tokens)
    data = parse_json(out)
    if isinstance(data, dict):
        return data
    fix = complete("Return ONLY valid JSON for the object below, fixing any syntax errors or "
                   "truncation (close open strings, arrays and objects). No commentary.\n\n"
                   + out[-12000:], "You repair JSON.", max_tokens)
    data = parse_json(fix)
    if isinstance(data, dict):
        return data
    raise LLMError("the model did not return valid JSON; try again or use a stronger model")
