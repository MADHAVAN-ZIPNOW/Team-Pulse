"""Speech to text for the talking orb, with Whisper on this server (free, no key). Unlike the browser's own recognition it understands Tamil, English and
Tamil mixed with English, and it works out the language by itself.

Two models: a FAST one (base, about 2 seconds) reads everything first; the ACCURATE one (small, about 7 seconds) is used only when the speech is Tamil or the
fast one was unsure. The first use downloads each model once (base 0.15 GB, small 0.5 GB). Set VOICE_WHISPER_FAST / VOICE_WHISPER_ACCURATE to change them.
"""
from __future__ import annotations

import logging
import os
import re
import threading
from collections import Counter
from typing import Any

logger = logging.getLogger("pr_assistant.voice_stt")

FAST = os.getenv("VOICE_WHISPER_FAST", "base").strip() or "base"
ACCURATE = os.getenv("VOICE_WHISPER_ACCURATE", "small").strip() or "small"
UNSURE = -0.9   # an average confidence below this means the fast model was not sure
LANGS = ("ta", "en")
# only a list of the team's words (no sentence: Whisper repeats a sentence from the hint when it hears noise)
HINT = "PBI, sub-task, repo, Lawyer AI, WeCare4U, Team Pulse, Azure DevOps."
_lock = threading.Lock()
_models: dict[str, Any] = {}


def enabled() -> bool:
    """Whisper runs on a PC with room for it. On Render's free server (RENDER is set) it is off, because the models would not fit: the page then
    uses the browser's own recognition. VOICE_STT=1 forces it on, VOICE_STT=0 forces it off."""
    flag = os.getenv("VOICE_STT", "").strip().lower()
    if flag in ("0", "false", "no"):
        return False
    if flag in ("1", "true", "yes"):
        return True
    return not os.getenv("RENDER")


# Groq's free Whisper (large): much better Tamil and English than the small models, and it needs no memory here, so it also works on Render's free server.
# The hint is only a list of the team's words, so that names and tickets are spelled right.
GROQ_HINT = ("PBI, sub-task, repo, pull request, localhost, Lawyer AI, WeCare4U, Team Pulse, Azure DevOps, Azure, GitHub, Render, Claude, "
             "Madhavan, Ezhumalai, Dhamu, assign, calculator, deploy, branch, sprint, backlog, login page, dashboard")


def _groq_key() -> str:
    from . import speech_groq

    return "" if os.getenv("VOICE_GROQ", "").strip().lower() in ("0", "false", "no") else speech_groq.api_key()


def groq_transcribe(path: str) -> dict[str, Any]:
    """The words in a short recording, by Groq's Whisper large (free). The language is detected by Whisper itself ("ta" or "en")."""
    import httpx

    key = _groq_key()
    if not key:
        raise RuntimeError("no Groq key")
    model = os.getenv("VOICE_GROQ_MODEL", "whisper-large-v3").strip() or "whisper-large-v3"
    with open(path, "rb") as f:
        audio = f.read()
    res = httpx.post("https://api.groq.com/openai/v1/audio/transcriptions", headers={"Authorization": f"Bearer {key}"},
                     data={"model": model, "response_format": "verbose_json", "temperature": "0", "prompt": GROQ_HINT},
                     files={"file": (os.path.basename(path), audio, "audio/webm")}, timeout=30)
    if res.status_code != 200:
        raise RuntimeError(f"Groq said {res.status_code}")
    body = res.json()
    segs = [x for x in (body.get("segments") or []) if float(x.get("no_speech_prob", 0)) < 0.7 and float(x.get("compression_ratio", 0)) < 2.4]
    text = _clean(" ".join(str(x.get("text", "")).strip() for x in segs).strip() if segs else str(body.get("text", "")).strip())
    if _echoes_hint(text) or text.lower().strip(" .") in ("thank you", "thanks for watching", "you"):   # what Whisper invents from silence
        text = ""
    lang = str(body.get("language", "")).lower()
    return {"text": text, "language": "ta" if lang in ("ta", "tamil") else "en"}


def available() -> bool:
    if _groq_key():
        return True
    if not enabled():
        return False
    try:
        import faster_whisper  # noqa: F401
        return True
    except ImportError:
        return False


def _load(name: str = "") -> Any:
    name = name or FAST
    if name not in _models:
        from faster_whisper import WhisperModel

        threads = max(4, (os.cpu_count() or 4) - 2)   # this server is a PC: use most of its cores for a fast answer
        logger.info("Loading the voice model %s", name)
        _models[name] = WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=threads)
    return _models[name]


def warm() -> None:
    """Loads (and, the first time, downloads) the models so that the first spoken request is fast."""
    if not enabled():          # Render's free server: Groq reads the speech, the local models are never loaded
        return
    with _lock:
        _load(FAST)
        if ACCURATE != FAST:
            _load(ACCURATE)


def _echoes_hint(text: str) -> bool:
    words = re.findall(r"\w+", text.lower())
    known = set(re.findall(r"\w+", HINT.lower()))
    return len(words) >= 5 and sum(1 for w in words if w in known) / len(words) >= 0.85


def _clean(text: str) -> str:
    """Whisper sometimes invents one sentence and repeats it again and again when it hears noise or silence. A sentence heard 3 or more times is
    such a loop, so the whole text is thrown away ("nothing was said"). A sentence that only follows itself once is collapsed."""
    sentences = [x.strip() for x in re.split(r"(?<=[.!?।])\s+|\n+", text) if x.strip()]
    if sentences and max(Counter(x.lower() for x in sentences).values()) >= 3:
        logger.warning("Whisper looped on the same sentence; treated as silence")
        return ""
    out: list[str] = []
    for x in sentences:
        if not out or out[-1].lower() != x.lower():
            out.append(x)
    return " ".join(out)


def _pass(model: Any, path: str, language: str | None) -> tuple[str, float, str, float]:
    """(text, quality, language heard, how sure) for one run. Quality is the average confidence of the parts that were speech (higher is better)."""
    segments, info = model.transcribe(path, language=language, task="transcribe", vad_filter=True, beam_size=1, temperature=0.0,
                                      condition_on_previous_text=False, initial_prompt=HINT, no_speech_threshold=0.6,
                                      compression_ratio_threshold=2.0, log_prob_threshold=-1.0, repetition_penalty=1.15)
    parts, logps = [], []
    for s in segments:
        text = s.text.strip()
        if not text or getattr(s, "no_speech_prob", 0) > 0.7 or getattr(s, "compression_ratio", 0) > 2.2 or _echoes_hint(text):
            continue
        parts.append(text)
        logps.append(float(s.avg_logprob))
    quality = sum(logps) / len(logps) if logps else -9.0
    return _clean(" ".join(parts).strip()), quality, info.language, float(info.language_probability)


def _best(model: Any, path: str) -> tuple[str, float, str]:
    """(text, quality, language "ta" or "en") from one model. Whisper's own language guess is used; if it guesses another language, Tamil and English are both tried."""
    text, quality, lang, sure = _pass(model, path, None)
    if lang not in LANGS or sure < 0.55:
        best = (text, quality, lang)
        for forced in LANGS:
            t, q, _, _ = _pass(model, path, forced)
            if t and q > best[1]:
                best = (t, q, forced)
        text, quality, lang = best
    return text, quality, lang if lang in LANGS else "en"


def transcribe_file(path: str) -> dict[str, Any]:
    """The words in an audio file and the language ("ta" or "en"). {"text": ""} when nobody spoke."""
    if _groq_key():
        try:
            return groq_transcribe(path)
        except Exception:  # noqa: BLE001 - Groq is busy or unreachable: the Whisper on this PC (if any) reads it instead
            logger.warning("Groq could not read the recording", exc_info=True)
            if not enabled():
                raise
    with _lock:
        text, quality, lang = _best(_load(FAST), path)
        if ACCURATE != FAST and text and (lang == "ta" or quality < UNSURE):   # Tamil, or unsure: read it again with the accurate model
            t2, q2, l2 = _best(_load(ACCURATE), path)
            if t2 and q2 >= quality - 0.05:
                text, quality, lang = t2, q2, l2
        return {"text": text, "language": lang}
