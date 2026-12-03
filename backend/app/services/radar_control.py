"""The Problem Radar's control panel: what an admin sets on the page, kept until the next time somebody changes it.

- the three times of day the report is e-mailed (morning < afternoon < night),
- who gets the e-mail, and whether e-mail is on,
- the language the report is written in,
- "kinds of problem to find": a short description and/or a picture the admin uploaded (the picture is read once by Claude and turned into
  words; the picture itself is never kept). The radar then looks for problems of those kinds, human and everyday ones as well as technical.

Nothing in here is personal data: it is the team's own radar settings.
"""
from __future__ import annotations

import re
import time
import uuid
from typing import Any

from .radar_store import FileStore, PgStore

KEY = "control"
EMAIL_RE = re.compile(r"[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+")
MAX_KINDS = 20
MAX_MAILS = 30
LANGUAGES = ("English", "Tamil and English")


def valid_hours(hours: Any) -> tuple[int, int, int] | None:
    try:
        h = tuple(int(x) for x in hours)
    except (TypeError, ValueError):
        return None
    return h if len(h) == 3 and all(0 <= x <= 23 for x in h) and h[0] < h[1] < h[2] else None  # type: ignore[return-value]


def clean_mails(items: Any) -> list[str]:
    out: list[str] = []
    for a in items or []:
        a = str(a).strip().lower()
        if EMAIL_RE.fullmatch(a) and a not in out:
            out.append(a)
    return out[:MAX_MAILS]


class RadarControl:
    def __init__(self, store: FileStore | PgStore, default_hours: tuple[int, int, int], default_mail_to: list[str]) -> None:
        self.store, self.default_hours, self.default_mail_to = store, default_hours, list(default_mail_to)
        self._cache: tuple[float, dict[str, Any]] | None = None

    # ---- reading --------------------------------------------------------------------------------
    def data(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._cache and now - self._cache[0] < 5:
            return self._cache[1]
        try:
            saved = self.store.get(KEY) or {}
        except Exception:  # noqa: BLE001 - a sleeping database must not stop the radar: use the last known settings
            saved = self._cache[1] if self._cache else {}
        d = {
            "hours": list(valid_hours(saved.get("hours")) or self.default_hours),
            "mail_on": bool(saved.get("mail_on", True)),
            "mail_to": clean_mails(saved["mail_to"]) if "mail_to" in saved else list(self.default_mail_to),
            "language": saved.get("language") if saved.get("language") in LANGUAGES else LANGUAGES[0],
            "kinds": [k for k in saved.get("kinds", []) if isinstance(k, dict) and k.get("id") and k.get("pattern")][:MAX_KINDS],
        }
        self._cache = (now, d)
        return d

    def hours(self) -> tuple[int, int, int]:
        return tuple(self.data()["hours"])  # type: ignore[return-value]

    def mail_to(self) -> list[str]:
        return list(self.data()["mail_to"])

    def mail_on(self) -> bool:
        return bool(self.data()["mail_on"])

    def language(self) -> str:
        return str(self.data()["language"])

    def kinds(self) -> list[dict[str, Any]]:
        return list(self.data()["kinds"])

    # ---- changing -------------------------------------------------------------------------------
    def _save(self, d: dict[str, Any]) -> None:
        self.store.put(KEY, d)
        self._cache = (time.monotonic(), d)

    def update(self, hours: Any = None, mail_to: Any = None, mail_on: bool | None = None, language: str | None = None) -> dict[str, Any]:
        d = dict(self.data())
        if hours is not None:
            h = valid_hours(hours)
            if h is None:
                raise ValueError("The three times must be hours from 0 to 23 and rise through the day (morning, then afternoon, then night).")
            d["hours"] = list(h)
        if mail_to is not None:
            d["mail_to"] = clean_mails(mail_to)
        if mail_on is not None:
            d["mail_on"] = bool(mail_on)
        if language is not None:
            if language not in LANGUAGES:
                raise ValueError("Choose English or Tamil and English.")
            d["language"] = language
        self._save(d)
        return d

    def add_kind(self, name: str, note: str, pattern: str, where: str = "", app: str = "", has_image: bool = False, extra: dict[str, str] | None = None) -> dict[str, Any]:
        d = dict(self.data())
        if len(d["kinds"]) >= MAX_KINDS:
            raise ValueError(f"You can keep up to {MAX_KINDS} kinds of problem. Delete one first.")
        kind = {
            "id": uuid.uuid4().hex[:10], "name": name.strip()[:80] or "Problem kind", "note": note.strip()[:1500], "pattern": pattern.strip()[:1500],
            "where": where.strip()[:300], "app": app.strip()[:300], "image": has_image, "added": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        for key in ("incident", "affected", "app_plan"):
            kind[key] = ((extra or {}).get(key) or "").strip()[:1200]
        d["kinds"] = [*d["kinds"], kind]
        self._save(d)
        return kind

    def delete_kind(self, kind_id: str) -> bool:
        d = dict(self.data())
        keep = [k for k in d["kinds"] if k["id"] != kind_id]
        if len(keep) == len(d["kinds"]):
            return False
        d["kinds"] = keep
        self._save(d)
        return True
