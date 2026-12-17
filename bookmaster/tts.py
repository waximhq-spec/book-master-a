"""Narration with Microsoft's Edge "Read aloud" neural voices, through the edge-tts library.

A whole paragraph is spoken in one request, so the intonation flows like a narrator's instead of
resetting at every sentence. Microsoft reports when each word starts; from that we work out when
each of the paragraph's sentences starts, and the player changes the text on screen at those times.

Free and needs no account or key, but it is not an official developer service: Microsoft can change
or block it at any time. If it fails, the browser falls back to the device's own voice.
"""

from __future__ import annotations

import asyncio

MAX_CHARS = 2500          # one request: a paragraph or a few short ones
MAX_SENTENCES = 30
DEFAULT_VOICE = "en-US-AndrewMultilingualNeural"
STORY = {"rate": "-6%", "pitch": "-2Hz"}   # a slightly slower, lower, warmer narrator
CLEAR = {"rate": "+0%", "pitch": "+0Hz"}
# Storytellers first: Microsoft's most expressive voices, read at a narrator's pace.
VOICES = {
    "en-US-AndrewMultilingualNeural": {"name": "Andrew", "accent": "US", "gender": "Male", "story": True},
    "en-US-AvaMultilingualNeural": {"name": "Ava", "accent": "US", "gender": "Female", "story": True},
    "en-US-BrianMultilingualNeural": {"name": "Brian", "accent": "US", "gender": "Male", "story": True},
    "en-US-EmmaMultilingualNeural": {"name": "Emma", "accent": "US", "gender": "Female", "story": True},
    "en-US-ChristopherNeural": {"name": "Christopher", "accent": "US", "gender": "Male", "story": True},
    "en-GB-ThomasNeural": {"name": "Thomas", "accent": "UK", "gender": "Male", "story": True},
    "en-GB-LibbyNeural": {"name": "Libby", "accent": "UK", "gender": "Female", "story": True},
    # Clear, even voices at normal pace.
    "en-US-AvaNeural": {"name": "Ava", "accent": "US", "gender": "Female", "story": False},
    "en-US-AndrewNeural": {"name": "Andrew", "accent": "US", "gender": "Male", "story": False},
    "en-US-EmmaNeural": {"name": "Emma", "accent": "US", "gender": "Female", "story": False},
    "en-US-BrianNeural": {"name": "Brian", "accent": "US", "gender": "Male", "story": False},
    "en-GB-SoniaNeural": {"name": "Sonia", "accent": "UK", "gender": "Female", "story": False},
    "en-GB-RyanNeural": {"name": "Ryan", "accent": "UK", "gender": "Male", "story": False},
    "en-IN-NeerjaNeural": {"name": "Neerja", "accent": "India", "gender": "Female", "story": False},
    "en-IN-PrabhatNeural": {"name": "Prabhat", "accent": "India", "gender": "Male", "story": False},
}


class TTSError(RuntimeError):
    pass


def sentence_starts(sentences: list[str], words: list[tuple[str, float]]) -> list[float]:
    """Seconds at which each sentence starts, from the spoken words' (text, start seconds).

    The words are found one after another in the joined text, so a sentence starts at the first
    word whose position is at or after the sentence's first character. Sentences with no matched
    word (rare: numbers spoken differently) get a time in proportion to their characters.
    """
    joined, char_starts, pos = "", [], 0
    for k, s in enumerate(sentences):
        if k:
            joined += " "
        char_starts.append(len(joined))
        joined += s
    located, cursor = [], 0
    for text, t in words:
        at = joined.find(text, cursor) if text else -1
        if at >= 0:
            located.append((at, t))
            cursor = at + len(text)
    starts: list[float | None] = []
    for k, cs in enumerate(char_starts):
        end = char_starts[k + 1] if k + 1 < len(char_starts) else len(joined)
        first = next((t for at, t in located if cs <= at < end), None)
        starts.append(0.0 if k == 0 else first)
    # fill gaps by interpolating on character position, and keep the times in order
    total = words[-1][1] if words else 0.0
    for k in range(len(starts)):
        if starts[k] is None:
            prev = max(k - 1, 0)
            nxt = next((j for j in range(k + 1, len(starts)) if starts[j] is not None), None)
            t0, c0 = starts[prev] or 0.0, char_starts[prev]
            t1, c1 = (starts[nxt], char_starts[nxt]) if nxt is not None else (total, len(joined))
            starts[k] = t0 + (t1 - t0) * ((char_starts[k] - c0) / max(1, c1 - c0))
        if k and starts[k] < starts[k - 1]:
            starts[k] = starts[k - 1]
        pos = starts[k]
    return [round(float(s), 3) for s in starts]


async def synthesize(sentences: list[str], voice: str = DEFAULT_VOICE) -> tuple[bytes, list[float]]:
    """MP3 bytes for the sentences spoken as one passage, and when each sentence starts (seconds)."""
    import edge_tts  # imported here so the rest of the app works without it

    style = STORY if VOICES.get(voice, {}).get("story") else CLEAR
    text = " ".join(sentences)
    last = None
    for attempt in range(2):
        try:
            out, words = bytearray(), []
            stream = edge_tts.Communicate(text, voice, rate=style["rate"], pitch=style["pitch"], boundary="WordBoundary",
                                          connect_timeout=8, receive_timeout=30, max_retries=1).stream()
            async for chunk in stream:
                if chunk["type"] == "audio":
                    out += chunk["data"]
                elif chunk["type"] == "WordBoundary":
                    words.append((chunk["text"], chunk["offset"] / 10_000_000))
            if out:
                return bytes(out), sentence_starts(sentences, words)
            last = TTSError("the voice service returned no audio")
        except Exception as exc:  # noqa: BLE001 - network, protocol or service errors
            last = exc
        await asyncio.sleep(0.4 * (attempt + 1))
    raise TTSError(f"The Microsoft voice is not answering right now ({type(last).__name__}).") from last
