"""Narration with Microsoft's Edge "Read aloud" neural voices, through the edge-tts library.

Free and needs no account or key, but it is not an official developer service: Microsoft can change
or block it at any time. If it fails, the browser falls back to the device's own voice.
"""

from __future__ import annotations

import asyncio

MAX_CHARS = 1000
DEFAULT_VOICE = "en-US-AvaNeural"
# A short list of the most natural English voices.
VOICES = {
    "en-US-AvaNeural": {"name": "Ava", "accent": "US", "gender": "Female"},
    "en-US-AndrewNeural": {"name": "Andrew", "accent": "US", "gender": "Male"},
    "en-US-EmmaNeural": {"name": "Emma", "accent": "US", "gender": "Female"},
    "en-US-BrianNeural": {"name": "Brian", "accent": "US", "gender": "Male"},
    "en-GB-SoniaNeural": {"name": "Sonia", "accent": "UK", "gender": "Female"},
    "en-GB-RyanNeural": {"name": "Ryan", "accent": "UK", "gender": "Male"},
    "en-IN-NeerjaNeural": {"name": "Neerja", "accent": "India", "gender": "Female"},
    "en-IN-PrabhatNeural": {"name": "Prabhat", "accent": "India", "gender": "Male"},
}


class TTSError(RuntimeError):
    pass


async def synthesize(text: str, voice: str = DEFAULT_VOICE) -> bytes:
    """MP3 bytes for one sentence. Tries twice before giving up."""
    import edge_tts  # imported here so the rest of the app works without it

    last = None
    for attempt in range(2):
        try:
            out = bytearray()
            stream = edge_tts.Communicate(text, voice, connect_timeout=8, receive_timeout=25, max_retries=1).stream()
            async for chunk in stream:
                if chunk["type"] == "audio":
                    out += chunk["data"]
            if out:
                return bytes(out)
            last = TTSError("the voice service returned no audio")
        except Exception as exc:  # noqa: BLE001 - network, protocol or service errors
            last = exc
        await asyncio.sleep(0.4 * (attempt + 1))
    raise TTSError(f"The Microsoft voice is not answering right now ({type(last).__name__}).") from last
