"""Google Sheets that Team Pulse chat can answer questions from.

The sheet is read through Google's own export link (no paid service, no extra key). That works when the sheet's sharing is
"Anyone with the link can view". A private sheet answers 401 and the chat says so plainly instead of guessing.
Everything read from a sheet is DATA for the chat to quote from; it is never treated as instructions.
"""
from __future__ import annotations

import asyncio
import io
import json
import re
import time
from pathlib import Path
from typing import Any

import httpx

CACHE_SECONDS = 120
MAX_CHARS = 60000
ID_RE = re.compile(r"/spreadsheets/d/([A-Za-z0-9_-]{20,})")
WORD = re.compile(r"[a-z0-9]{3,}")


def sheet_id(url: str) -> str | None:
    m = ID_RE.search(url or "")
    return m.group(1) if m else None


class SheetSource:
    def __init__(self, http: httpx.AsyncClient, path: str, default_urls: list[tuple[str, str]] | None = None) -> None:
        self.http, self.path = http, Path(path)
        self.items: list[dict[str, Any]] = []
        self.cache: dict[str, dict[str, Any]] = {}
        try:
            self.items = json.loads(self.path.read_text(encoding="utf-8")).get("sheets", [])
        except Exception:  # noqa: BLE001
            self.items = []
        for name, url in default_urls or []:
            sid = sheet_id(url)
            if sid and not any(i["id"] == sid for i in self.items):
                self.items.append({"id": sid, "name": name, "url": url})
        self._save()

    def _save(self) -> None:
        try:  # a folder that cannot be written (some hosts) must never stop the app from starting
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"sheets": self.items}, indent=1), encoding="utf-8")
        except OSError:
            pass

    def add(self, url: str, name: str = "") -> dict[str, Any]:
        sid = sheet_id(url)
        if not sid:
            raise ValueError("That is not a Google Sheets link (it should contain /spreadsheets/d/<id>).")
        self.items = [i for i in self.items if i["id"] != sid]
        item = {"id": sid, "name": (name or "Team sheet").strip()[:60], "url": url.strip()}
        self.items.append(item)
        self.cache.pop(sid, None)
        self._save()
        return item

    def remove(self, key: str) -> int:
        before = len(self.items)
        self.items = [i for i in self.items if key.lower() not in (i["id"].lower(), i["name"].lower())]
        self._save()
        return before - len(self.items)

    async def _download(self, sid: str) -> dict[str, list[list[str]]]:
        r = await self.http.get(f"https://docs.google.com/spreadsheets/d/{sid}/export?format=xlsx", follow_redirects=True, timeout=60)
        if r.status_code in (401, 403) or "text/html" in r.headers.get("content-type", ""):
            raise PermissionError("The sheet is private. Set its sharing to 'Anyone with the link can view' so Team Pulse can read it.")
        if r.status_code >= 400:
            raise RuntimeError(f"Google answered {r.status_code}.")

        def parse(raw: bytes) -> dict[str, list[list[str]]]:
            from openpyxl import load_workbook
            wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
            out: dict[str, list[list[str]]] = {}
            for ws in wb.worksheets:
                rows = []
                for row in ws.iter_rows(values_only=True):
                    cells = ["" if v is None else str(v).strip() for v in row]
                    if any(cells):
                        rows.append(cells)
                out[ws.title] = rows
            return out
        return await asyncio.to_thread(parse, r.content)

    async def read(self, item: dict[str, Any], force: bool = False) -> dict[str, Any]:
        c = self.cache.get(item["id"])
        if c and not force and time.time() - c["ts"] < CACHE_SECONDS:
            return c
        try:
            c = {"ts": time.time(), "tabs": await self._download(item["id"]), "error": ""}
        except Exception as exc:  # noqa: BLE001
            c = {"ts": time.time(), "tabs": (c or {}).get("tabs", {}), "error": str(exc)[:200]}
        self.cache[item["id"]] = c
        return c

    async def status(self) -> list[dict[str, Any]]:
        out = []
        for i in self.items:
            c = await self.read(i, force=True)
            out.append({"name": i["name"], "id": i["id"], "tabs": {t: len(r) for t, r in c["tabs"].items()}, "error": c["error"]})
        return out

    async def digest(self) -> str:
        """A few lines about what the sheets hold (column names and the people in them), so a misspelled question can be matched to the right sheet and name."""
        out = []
        for i in self.items:
            c = await self.read(i)
            for tab, rows in c["tabs"].items():
                if not rows:
                    continue
                head = [h for h in rows[0] if h and h != ".0."]
                names = sorted({r[1] for r in rows[1:] if len(r) > 1 and r[1].strip()})[:40] if any(h.lower() == "name" for h in rows[0]) else []
                out.append(f"Sheet '{i['name']}', tab '{tab}': {len(rows) - 1} rows; columns: {', '.join(head)}" + (f"; people: {', '.join(names)}" if names else ""))
        return "\n".join(out)

    async def context(self, question: str) -> str | None:
        """The sheet text for the chat: everything when it fits, otherwise the header rows plus the rows that match the question."""
        blocks, problems = [], []
        words = set(WORD.findall(question.lower()))
        for i in self.items:
            c = await self.read(i)
            if c["error"] and not c["tabs"]:
                problems.append(f"Sheet '{i['name']}' could not be read: {c['error']}")
                continue
            for tab, rows in c["tabs"].items():
                if not rows:
                    continue
                lines = [" | ".join(r) for r in rows]
                blocks.append((i["name"], tab, lines))
        if not blocks and not problems:
            return None
        total = sum(len(x) + 1 for _, _, ls in blocks for x in ls)
        out = []
        for name, tab, lines in blocks:
            if total > MAX_CHARS:  # too big: keep the header and the best-matching rows
                scored = sorted(range(1, len(lines)), key=lambda k: -len(words & set(WORD.findall(lines[k].lower()))))
                keep = sorted(scored[:max(20, MAX_CHARS // max(1, 160 * len(blocks)))])
                lines = [lines[0]] + [lines[k] for k in keep] + [f"(only the rows that best match the question are shown; the tab has {len(lines) - 1} data rows)"]
            out.append(f"### Sheet '{name}', tab '{tab}'\n" + "\n".join(lines))
        return ("\n\n".join(out) + ("\n\n" + "\n".join(problems) if problems else ""))[:MAX_CHARS + 2000]
