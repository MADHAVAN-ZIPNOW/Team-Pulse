"""Claude's voice for the talking orb: neural Tamil and English speech, free and without a key (the read-aloud service of Microsoft Edge, through the
`edge-tts` package). The text of Claude's reply is sent to that service to be turned into sound; nothing else is. Nothing is stored.
"""
from __future__ import annotations

from collections import OrderedDict

VOICES = {"ta": "ta-IN-PallaviNeural", "en": "en-IN-NeerjaNeural"}
MAX_CHARS = 500
_cache: "OrderedDict[tuple[str, str], bytes]" = OrderedDict()   # the same short sentence ("Okay.") is not fetched twice


def available() -> bool:
    try:
        import edge_tts  # noqa: F401
        return True
    except ImportError:
        return False


async def speak(text: str, lang: str) -> bytes:
    """MP3 audio of `text` spoken in Tamil ("ta") or English ("en")."""
    import edge_tts

    text = " ".join(text.split())[:MAX_CHARS]
    lang = "ta" if lang == "ta" else "en"
    key = (lang, text)
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]
    data = b""
    async for chunk in edge_tts.Communicate(text, VOICES[lang], rate="+10%").stream():
        if chunk["type"] == "audio":
            data += chunk["data"]
    if not data:
        raise RuntimeError("The voice service returned no sound.")
    _cache[key] = data
    while len(_cache) > 40:
        _cache.popitem(last=False)
    return data
