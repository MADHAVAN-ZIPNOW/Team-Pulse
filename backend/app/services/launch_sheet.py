"""The launch checklist written cell by cell, exactly: through the Excel workbook on SharePoint (Microsoft Graph, the person's own sign-in)
or through a Google Apps Script web app (see Deliverables/LaunchChecklist.gs).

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

PRODUCT_KEY = re.compile(r"(?i)^\s*(?:product\s+name\b|name\s+of\s+(?:the\s+)?product\b|product\s*:?\s*$)")  # NOT "Product tagline", "Product category" ... : those are ordinary items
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

    async def write(self, cells: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return (await self.call("write", cells=cells)).get("written", [])


def _same(a: Any, b: Any) -> bool:
    return " ".join(str(a or "").split()).lower() == " ".join(str(b or "").split()).lower()


class Excel:
    """The tab in the SharePoint/OneDrive workbook, read and written with the person's own Microsoft sign-in."""

    RANGE = "A1:AN300"

    def __init__(self, graph: Any, url: str, tab: str | None = None) -> None:
        from .launch_checklist import Checklist
        self.book = Checklist(graph._http, graph.excel_token, url)
        self.tab = tab or os.getenv("LAUNCH_SHEET_TAB", "Launch Checklist").strip() or "Launch Checklist"
        self._open = False

    async def _sheet(self) -> str:
        if not self._open:
            await self.book.open_book()
            self._open = True
        return self.book._sheet(self.tab)

    async def _cells(self, addr: str) -> list[list[str]]:
        sheet = await self._sheet()
        try:
            got = await self.book._call("GET", f"{sheet}/range(address='{addr}')?$select=text", "read the checklist")
        except Exception as exc:  # noqa: BLE001
            if getattr(exc, "status_code", 0) == 404:
                raise SheetError(f'There is no tab named "{self.tab}" in the Excel file. Create it (column A = the keys), or tell me the tab name.') from None
            raise
        return [[str(c) for c in r] for r in got.get("text") or []]

    async def read(self) -> Sheet:
        sheet = Sheet(await self._cells(self.RANGE))
        _cache.update(t=time.time(), keys=[k for _r, k, _s in sheet.items], products=list(sheet.products))
        return sheet

    async def write(self, cells: list[dict[str, Any]]) -> list[dict[str, Any]]:
        sheet = await self._sheet()
        for c in cells:  # check every target row first: nothing is written if one is not the key we meant
            if c["col"] < 2:
                raise SheetError("Column A (the keys) is never written.")
            if c.get("expectKey") is not None:
                key = (await self._cells(f"A{c['row']}"))[0][0]
                if not _same(key, c["expectKey"]):
                    raise SheetError(f'Row {c["row"]} holds "{key}", not "{c["expectKey"]}". Nothing was written.')
        out = []
        for c in cells:
            addr = f"{col_letter(c['col'])}{c['row']}"
            await self.book._call("PATCH", f"{sheet}/range(address='{addr}')", "write the cell", {"numberFormat": [["@"]], "values": [[str(c["value"])]]})
            await self.book._batch([("PATCH", f"{sheet}/range(address='{addr}')/format", {"horizontalAlignment": "Center", "verticalAlignment": "Center", "wrapText": True}),
                                    ("POST", f"{sheet}/range(address='{c['row']}:{c['row']}')/format/autofitRows", {})])  # looks only
            out.append({"row": c["row"], "col": c["col"], "value": (await self._cells(addr))[0][0]})
        return out


_GAP_WORDS = re.compile(r"(?i)\b(blank|empty|left|remain(?:ing)?|missing|pending|unfilled|not\s+filled|yet\s+to|still\s+to)\b")
_GAP_SUBJECT = re.compile(r"(?i)\b(rows?|columns?|items?|checklist|sheet)\b")


def asks_gaps(text: str) -> bool:
    """A question like "which rows are blank in all three columns?" (about the checklist, not a value to write)."""
    t = text.strip()
    return 0 < len(t) <= 400 and bool(_GAP_WORDS.search(t)) and bool(_GAP_SUBJECT.search(t)) and "->" not in t


def _blank(v: str) -> bool:
    return not v.strip() or v.strip().lower() == "not started"


def gaps_report(sheet: Sheet, text: str) -> str:
    """Which rows are still blank, read from the real sheet: blank in every product, and what is left for each product."""
    low = text.lower()
    named = [p for p in sheet.products if p.lower() in low]
    prods = named or list(sheet.products)
    if not prods:
        return "I can't see any product columns in the sheet yet, so every row is still blank. Add a product first, for example: new product Dhisai."
    rows = [(r, k) for r, k, _s in sheet.items if not PRODUCT_KEY.match(k) and not all(sheet.cell(r, sheet.products[p]).lower() == "n/a" for p in prods)]
    gaps = {p: [(r, k) for r, k in rows if _blank(sheet.cell(r, sheet.products[p])) ] for p in prods}
    every = [(r, k) for r, k in rows if all(_blank(sheet.cell(r, sheet.products[p])) for p in prods)]
    show = lambda items, n=40: chr(10).join(f"- row {r}: {k}" for r, k in items[:n]) + (f"{chr(10)}- ... and {len(items) - n} more" if len(items) > n else "")  # noqa: E731
    who = ", ".join(prods)
    out = [f"Checked the sheet now ({len(rows)} items, columns: {who})."]
    if len(prods) > 1:
        out.append(f"**Blank in all {len(prods)} columns: {len(every)} row(s)**" + (chr(10) + show(every) if every else " (every item is filled in at least one column)"))
    for p in prods:
        left = [g for g in gaps[p] if g not in every] if len(prods) > 1 else gaps[p]
        out.append(f"**{p}: {len(gaps[p])} blank of {len(rows)}**" + (f" ({len(left)} of them filled for another product)" if len(prods) > 1 else "") + (chr(10) + show(left, 25) if left and len(prods) > 1 else (chr(10) + show(left) if left else "")))
    return (chr(10) + chr(10)).join(out)


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2 and w not in _STOP}


async def looks_like(text: str, transport: Any = None) -> bool:
    """A statement (not a question) that gives a value for one of the sheet's keys or names one of its products."""
    from .launch_checklist import _ASKING, _STATES
    t = text.strip()
    gap = asks_gaps(t)
    if transport is None or not t or (not gap and (t.endswith("?") or _ASKING.match(t) or not _STATES.search(t))):
        return False
    transport = transport() if callable(transport) else transport   # built only for statements and gap questions, never for plain questions
    if transport is None:
        return False
    if gap:
        return True
    if time.time() - _cache["t"] > 300:
        try:
            await transport.read()
        except Exception:  # noqa: BLE001
            return False
    low = t.lower()
    if any(p.lower() in low for p in _cache["products"]):
        return True
    mine = _words(t)
    return any(len(_words(k) & mine) >= max(1, min(2, len(_words(k)))) for k in _cache["keys"])


EXTRA = """- The numbers are the sheet's own row numbers; use ONLY them. Column A of the sheet is the key.
- The key row named like "Product name" holds each product's name. If the person RENAMES a product (for example "change the product name to X"), give ONE update for that row with "product" = the OLD name and "value" = the NEW name.
- When the person pasted a longer text under a heading that matches a key (a description, a policy, a list), copy that text COMPLETE as the value (up to 3500 characters, line breaks allowed); do not summarise it. Short facts stay short.
- Never invent a key. If nothing listed matches what the person gave a value for, return no updates and put a short question in "ask".
"""


async def _plan(agent: Any, sheet: Sheet, note: str, talk: str, extra_products: list[str] | None = None) -> tuple[list[str], list[dict[str, Any]], str]:
    items = chr(10).join(f"{r}: {s or '-'} / {k}" for r, k, s in sheet.items)
    answer = await agent.claude.run_custom(
        PROMPT.format(items=items, products=", ".join(list(sheet.products) + [x for x in (extra_products or []) if x not in sheet.products]) or "(none yet)", note=note[:9000], talk=talk) + EXTRA, agent._options(SYSTEM), timeout=120)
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
            row, prod, val = int(u.get("item")), names.get(str(u.get("product", "")).strip().lower()), str(u.get("value", "") or "").strip()[:4000]
        except (TypeError, ValueError, AttributeError):
            continue
        key = sheet.key_at(row)
        if prod and val and key:
            ups.append({"product": prod, "item": row, "row": key, "value": val})
    return add, ups, str(plan.get("ask") or "").strip()[:300]


def _parts(note: str, size: int = 5500) -> list[str]:
    """A long message cut at blank lines into parts a planner can read in one go."""
    out: list[str] = []
    cur = ""
    for para in re.split(r"\n\s*\n", note.strip()):
        if cur and len(cur) + len(para) + 2 > size:
            out.append(cur)
            cur = ""
        cur += ("\n\n" if cur else "") + para
        while len(cur) > size * 2:
            out.append(cur[:size])
            cur = cur[size:]
    if cur:
        out.append(cur)
    return out


async def _plan_all(agent: Any, sheet: Sheet, note: str, talk: str) -> tuple[list[str], list[dict[str, Any]], str]:
    """One note, or a long pasted document in parts: every part keeps the section heading and the product of the parts before it."""
    parts = _parts(note)
    if len(parts) == 1:
        return await _plan(agent, sheet, note, talk)
    add, ups, asks = await _plan(agent, sheet, parts[0], talk)
    products = [u["product"] for u in ups] + add
    product = max(set(products), key=products.count) if products else ""
    heading = ""
    for h in re.findall(r"(?m)^\s*(\d+[.)]\s+[^\n]{3,80})$", parts[0]):
        heading = h
    for k, part in enumerate(parts[1:], start=2):
        context = (f"This is part {k} of {len(parts)} of ONE long message about the product {product}. Use that product for every update. " if product else
                   f"This is part {k} of {len(parts)} of ONE long message. ") + (f"The section this part continues from: {heading}. " if heading else "")
        a2, u2, q2 = await _plan(agent, sheet, part, talk + context + chr(10) + chr(10), [product] if product else None)
        for x in a2:
            if x.lower() not in (y.lower() for y in add):
                add.append(x)
        ups += u2
        asks = asks or q2
        for h in re.findall(r"(?m)^\s*(\d+[.)]\s+[^\n]{3,80})$", part):
            heading = h
    merged: dict[tuple[str, int], dict[str, Any]] = {}
    for u in ups:
        merged[(u["product"].lower(), u["item"])] = u   # the later part wins when two parts give the same cell
    return add, list(merged.values()), asks


async def handle(agent: Any, note: str, history: list[Any] | None = None, transport: Any = None) -> tuple[str, dict[str, Any] | None]:
    transport = transport or Script()
    sheet = await transport.read()
    if asks_gaps(note):
        return gaps_report(sheet, note), None
    turns = [f"{'Person' if getattr(t, 'role', '') == 'user' else 'Claude'}: {str(getattr(t, 'text', ''))[:700]}".replace(chr(10), " ") for t in (history or [])[-4:]]
    talk = ("The conversation so far:" + chr(10) + chr(10).join(turns) + chr(10) + chr(10)) if turns else ""
    add, ups, ask = await _plan_all(agent, sheet, note, talk)
    if not add and not ups:
        keys = ", ".join(k for _r, k, _s in sheet.items[:12])
        return (ask or "I could not match that to a row in the sheet, so nothing was written. Say it with the product name and the item, for example: "
                "Talkwise product name is Talkwise. Rows I can see start with: " + keys + "."), None
    done = await commit(add, ups, sheet, transport)
    short = lambda v: v if len(v) <= 90 else v[:87].replace(chr(10), " ") + "..."  # noqa: E731  (the full text is in the sheet)
    lines = [f"- Added product column **{a}**" for a in add] + [f"- **{u['product']}** / {u['row']} -> {short(u['value'])}" for u in ups]
    return ("I wrote this:" + chr(10) + chr(10) + chr(10).join(lines) + chr(10) + chr(10) + done + chr(10) + chr(10) +
            "If any of it is wrong, tell me (for example: change that to ...) and I will rewrite exactly that cell."), None


async def commit(add: list[str], updates: list[dict[str, Any]], sheet: Sheet | None = None, transport: Any = None) -> str:
    """Write exact cells, then read the sheet again and report what it really holds."""
    script = transport or Script()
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
    written = await script.write(list(cells.values()))
    got = {(w["row"], w["col"]): str(w.get("value", "")).strip() for w in written}
    bad = [f"{col_letter(c['col'])}{c['row']} should be '{c['value']}' but the sheet shows '{got.get((c['row'], c['col']), '')}'" for c in cells.values() if got.get((c["row"], c["col"]), "").strip() != str(c["value"]).strip()]
    fresh = await script.read()
    prog = [f"- {p}: {d} of {t} items filled" for p, (d, t) in fresh.progress().items()]
    head = f"Written and checked in the sheet: {len(cells)} cell(s)." if not bad else "I wrote it but the check found a difference: " + "; ".join(bad)
    return head + (chr(10) + chr(10) + "Progress:" + chr(10) + chr(10).join(prog) if prog else "") + chr(10) + chr(10) + "It is in the 'Launch Checklist' tab of your sheet."
