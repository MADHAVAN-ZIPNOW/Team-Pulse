"""The launch checklist written through a Google Apps Script web app (see Deliverables/LaunchChecklist.gs).

Column A of the tab is the KEY (one row per item); every other column is one product. TeamPulse reads the tab as it really is,
asks Claude which exact rows a note gives values for, then sends only exact cells ({row, col, expectKey, value}). The script
refuses a cell when column A of that row is not the key we meant, and returns what the sheet really holds afterwards, which is
checked and shown to the person. A product's name lives in the cell beside the "Product name" key, so renaming a product is just
writing a new value there.
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any

import httpx

from .launch_checklist import SYSTEM, PROMPT, parse

PRODUCT_KEY = re.compile(r"(?i)^\s*(?:product\s+name|name\s+of\s+(?:the\s+)?product|product)\b")
HEADING = re.compile(r"^\s*\d+[.)]\s+\S")
MAX_COLS = 40
_STOP = {"the", "a", "an", "of", "to", "and", "or", "is", "are", "if", "for", "in", "on", "we", "our", "it", "needed", "applicable"}
_cache: dict[str, Any] = {"t": 0.0, "keys": [], "products": []}


def configured() -> bool:
    return bool(os.getenv("LAUNCH_SHEET_SCRIPT_URL", "").strip() and os.getenv("LAUNCH_SHEET_SECRET", "").strip())


def col_letter(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


class SheetError(Exception):
    pass


class Sheet:
    """One tab, read exactly as it is."""

    def __init__(self, values: list[list[Any]]) -> None:
        self.values = [[str(c) if c is not None else "" for c in r] for r in values]
        self.name_row = next((i for i, r in enumerate(self.values, 1) if r and PRODUCT_KEY.match(r[0])), 0)
        self.items: list[tuple[int, str, str]] = []  # (sheet row, key, section it sits under)
        section = ""
        for i, r in enumerate(self.values, 1):
            a = (r[0] if r else "").strip()
            if not a or (i == 1 and i != self.name_row):  # row 1 is the header unless it is itself the product-name key
                continue
            if HEADING.match(a) and not any(c.strip() for c in r[1:]):
                section = a
                continue
            self.items.append((i, a, section))
        head = self.values[(self.name_row or 1) - 1] if self.values else []
        self.products: dict[str, int] = {}
        for c, v in enumerate(head, 1):
            if c >= 2 and v.strip() and v.strip() not in self.products:
                self.products[v.strip()] = c

    def key_at(self, row: int) -> str:
        return next((k for r, k, _s in self.items if r == row), "")

    def cell(self, row: int, col: int) -> str:
        return self.values[row - 1][col - 1].strip() if row <= len(self.values) and col <= len(self.values[row - 1]) else ""

    def free_col(self) -> int:
        used = max((i for r in self.values for i, c in enumerate(r, 1) if c.strip()), default=1)
        return min(max(used, 1) + 1, MAX_COLS)

    def progress(self) -> dict[str, tuple[int, int]]:
        out = {}
        for p, c in self.products.items():
            vals = [self.cell(r, c).lower() for r, k, _s in self.items if not PRODUCT_KEY.match(k)]
            out[p] = (sum(1 for v in vals if v and v not in ("n/a", "not started")), sum(1 for v in vals if v != "n/a"))
        return out


class Script:
    def __init__(self, url: str | None = None, secret: str | None = None) -> None:
        self.url = url or os.getenv("LAUNCH_SHEET_SCRIPT_URL", "").strip()
        self.secret = secret or os.getenv("LAUNCH_SHEET_SECRET", "").strip()

    async def call(self, action: str, **data: Any) -> dict[str, Any]:
        async with httpx.AsyncClient(follow_redirects=True, timeout=60) as http:
            r = await http.post(self.url, content=json.dumps({"token": self.secret, "action": action, **data}), headers={"Content-Type": "text/plain;charset=utf-8"})
        try:
            body = r.json()
        except ValueError:
            raise SheetError("The Google script did not answer with data (is it deployed as a web app open to 'Anyone'?).") from None
        if not body.get("ok"):
            raise SheetError(str(body.get("error") or "The Google script refused the request.")[:300])
        return body

    async def read(self) -> Sheet:
        sheet = Sheet((await self.call("read")).get("values") or [])
        _cache.update(t=time.time(), keys=[k for _r, k, _s in sheet.items], products=list(sheet.products))
        return sheet


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2 and w not in _STOP}


async def looks_like(text: str) -> bool:
    """A statement (not a question) that gives a value for one of the sheet's keys or names one of its products."""
    from .launch_checklist import _ASKING, _STATES
    t = text.strip()
    if not configured() or not t or t.endswith("?") or _ASKING.match(t) or not _STATES.search(t):
        return False
    if time.time() - _cache["t"] > 300:
        try:
            await Script().read()
        except Exception:  # noqa: BLE001
            return False
    low = t.lower()
    if any(p.lower() in low for p in _cache["products"]):
        return True
    mine = _words(t)
    return any(len(_words(k) & mine) >= max(1, min(2, len(_words(k)))) for k in _cache["keys"])


EXTRA = """- The numbers are the sheet's own row numbers; use ONLY them. Column A of the sheet is the key.
- The key row named like "Product name" holds each product's name. If the person RENAMES a product (for example "change the product name to X"), give ONE update for that row with "product" = the OLD name and "value" = the NEW name.
- Never invent a key. If nothing listed matches what the person gave a value for, return no updates and put a short question in "ask".
"""


async def _plan(agent: Any, sheet: Sheet, note: str, talk: str) -> tuple[list[str], list[dict[str, Any]], str]:
    items = chr(10).join(f"{r}: {s or '-'} / {k}" for r, k, s in sheet.items)
    answer = await agent.claude.run_custom(
        PROMPT.format(items=items, products=", ".join(sheet.products) or "(none yet)", note=note[:3000], talk=talk) + EXTRA, agent._options(SYSTEM), timeout=120)
    plan = parse(answer)
    known = {p.lower(): p for p in sheet.products}
    add: list[str] = []
    for x in plan.get("add_products") or []:
        x = str(x).strip()[:60]
        if x and x.lower() not in known and x.lower() not in (a.lower() for a in add):
            add.append(x)
    names = {**known, **{a.lower(): a for a in add}}
    ups = []
    for u in plan.get("updates") or []:
        try:
            row, prod, val = int(u.get("item")), names.get(str(u.get("product", "")).strip().lower()), str(u.get("value", "") or "").strip()[:400]
        except (TypeError, ValueError, AttributeError):
            continue
        key = sheet.key_at(row)
        if prod and val and key:
            ups.append({"product": prod, "item": row, "row": key, "value": val})
    return add, ups, str(plan.get("ask") or "").strip()[:300]


async def handle(agent: Any, note: str, history: list[Any] | None = None) -> tuple[str, dict[str, Any] | None]:
    script = Script()
    sheet = await script.read()
    turns = [f"{'Person' if getattr(t, 'role', '') == 'user' else 'Claude'}: {str(getattr(t, 'text', ''))[:700]}".replace(chr(10), " ") for t in (history or [])[-4:]]
    talk = ("The conversation so far:" + chr(10) + chr(10).join(turns) + chr(10) + chr(10)) if turns else ""
    add, ups, ask = await _plan(agent, sheet, note, talk)
    if not add and not ups:
        keys = ", ".join(k for _r, k, _s in sheet.items[:12])
        return (ask or "I could not match that to a row in the sheet, so nothing was written. Say it with the product name and the item, for example: "
                "Talkwise product name is Talkwise. Rows I can see start with: " + keys + "."), None
    done = await commit(add, ups, sheet)
    lines = [f"- Added product column **{a}**" for a in add] + [f"- **{u['product']}** / {u['row']} -> {u['value']}" for u in ups]
    return ("I wrote this:" + chr(10) + chr(10) + chr(10).join(lines) + chr(10) + chr(10) + done + chr(10) + chr(10) +
            "If any of it is wrong, tell me (for example: change that to ...) and I will rewrite exactly that cell."), None


async def commit(add: list[str], updates: list[dict[str, Any]], sheet: Sheet | None = None) -> str:
    """Write exact cells, then read the sheet again and report what it really holds."""
    script = Script()
    sheet = sheet or await script.read()
    cols = dict(sheet.products)
    cells: dict[tuple[int, int], dict[str, Any]] = {}
    free = sheet.free_col()
    for a in add:
        if a.lower() in (p.lower() for p in cols):
            continue
        if free > MAX_COLS:
            raise SheetError("The sheet has no free column left for a new product.")
        cols[a] = free
        row = sheet.name_row or 1
        cells[(row, free)] = {"row": row, "col": free, "expectKey": sheet.key_at(row) if sheet.name_row else None, "value": a}
        free += 1
    for u in updates:
        col = next((c for p, c in cols.items() if p.lower() == str(u.get("product", "")).strip().lower()), 0)
        row, value = int(u.get("item", 0)), str(u.get("value", "")).strip()
        key = sheet.key_at(row)
        if not col or not key or not value:
            continue
        if value.lower() == "not started":
            value = ""
        cells[(row, col)] = {"row": row, "col": col, "expectKey": key, "value": value}
    if not cells:
        return "Nothing needed changing."
    res = await script.call("write", cells=list(cells.values()))
    got = {(w["row"], w["col"]): str(w.get("value", "")).strip() for w in res.get("written", [])}
    bad = [f"{col_letter(c['col'])}{c['row']} should be '{c['value']}' but the sheet shows '{got.get((c['row'], c['col']), '')}'" for c in cells.values() if got.get((c["row"], c["col"]), "").strip() != str(c["value"]).strip()]
    fresh = await script.read()
    prog = [f"- {p}: {d} of {t} items filled" for p, (d, t) in fresh.progress().items()]
    head = f"Written and checked in the sheet: {len(cells)} cell(s)." if not bad else "I wrote it but the check found a difference: " + "; ".join(bad)
    return head + (chr(10) + chr(10) + "Progress:" + chr(10) + chr(10).join(prog) if prog else "") + chr(10) + chr(10) + "It is in the 'Launch Checklist' tab of your sheet."
