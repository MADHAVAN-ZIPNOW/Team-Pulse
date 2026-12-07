"""The product launch checklist: a "Launch Checklist" tab in the same Excel workbook as the Discussion Log.

One row per checklist item, one column per product. The person types in the chat ("DoseCircle checklist: logo designed, brand colors done");
Claude matches that to the items and the cells are filled with the person's own Microsoft sign-in. A "Launch Stages" tab holds the 10-stage overview.
"""
from __future__ import annotations

import base64
import json
import re
from typing import Any
from urllib.parse import quote

from .graph_teams import GraphError
from .meeting_log import ExcelLog, _col

TAB = "Launch Checklist"
STAGES_TAB = "Launch Stages"
STATUSES = ("Done", "In Progress", "Not Started", "N/A")

SECTIONS: list[tuple[str, list[str]]] = [
    ("Product Foundation", ["Product name finalized", "Product tagline / one-line description", "Problem statement documented", "Target audience identified",
                            "Product category defined", "Unique selling proposition (USP) defined", "Competitor research completed", "Pricing strategy finalized"]),
    ("Branding & Identity", ["Logo designed", "Brand colors selected", "Typography / fonts finalized", "Brand guidelines documented", "Product icon / app icon created",
                             "Product images / mockups created", "Brand name availability checked", "Domain name finalized"]),
    ("Product Assets & Content", ["Product description written", "Key features documented", "Benefits documented", "Screenshots prepared", "Demo video recorded",
                                  "Product explainer video created", "Product presentation / pitch deck ready", "FAQ prepared", "User testimonials / reviews collected (if available)"]),
    ("Product Development", ["Core features completed", "UI / UX finalized", "Mobile responsiveness tested", "Cross-browser testing completed", "Bug testing completed",
                             "Performance testing completed", "Security testing completed", "Accessibility checked", "Backup and recovery tested"]),
    ("Platform & Technical Setup", ["Website / landing page ready", "App / web app URL finalized", "Domain connected", "SSL certificate enabled", "Hosting / deployment configured",
                                    "Database configured", "Login / signup tested", "Payment gateway integrated (if needed)", "Analytics installed", "Error monitoring configured"]),
    ("Legal & Documentation", ["Privacy policy prepared", "Terms and conditions prepared", "Refund / cancellation policy prepared", "Cookie policy (if applicable)",
                               "Copyright / trademark requirements checked", "Software licenses and third-party permissions checked", "Data protection requirements reviewed",
                               "Business registration / tax requirements reviewed where applicable"]),
    ("Marketing & Launch Preparation", ["Launch strategy documented", "Target audience list prepared", "Social media accounts ready", "Social media creatives prepared",
                                        "Launch announcement written", "Email campaign prepared", "Product demo / walkthrough ready", "Early-access / beta users identified",
                                        "Influencer / partner outreach planned", "Launch offer / discount decided"]),
    ("Official Launch Day", ["Final product QA completed", "Production URL verified", "Website and app accessible", "All payment flows verified", "Launch announcement published",
                             "Social media posts published", "Launch emails sent", "Team notified", "Analytics and traffic monitored", "Customer support monitored"]),
]
ITEMS: list[tuple[str, str]] = [(sec, item) for sec, items in SECTIONS for item in items]
STAGES = [["Stage", "Market", "Deliverables"],
          ["1. Research", "Market research", "Competitor analysis, audience research"], ["2. Branding", "Product identity", "Name, logo, tagline"],
          ["3. Design", "Product visuals", "Images, mockups, app icon"], ["4. Development", "Product build", "App, website, software"],
          ["5. Testing", "Quality check", "QA report, bug report"], ["6. Documentation", "Documents", "User guide, policies"],
          ["7. Marketing", "Promotion setup", "Demo video, landing page, ads"], ["8. Pre-launch", "Launch preparation", "Beta testing, email campaign"],
          ["9. Launch", "Public release", "Live URL, launch announcement"], ["10. Post-launch", "Improvement", "Feedback, analytics, updates"]]

SYSTEM = "You update a product launch checklist from a short note. Answer with one JSON object only, no other text."
PROMPT = """The checklist has these items (number: section / item):
{items}

Products (columns) already in the sheet: {products}

{talk}The person wrote:
\"\"\"{note}\"\"\"

The person gives VALUES for the checklist; each value is written into that product's cell for that item. Work out which items the note gives a value for. Answer ONE JSON object:
{{"add_products": ["<new product name>", ...],
  "updates": [{{"product": "<product name>", "item": <item number>, "value": "<what goes in the cell>"}}, ...],
  "ask": "<one short question to the person, or empty>"}}
Rules:
- "value" is the content the person gave, in their own words, short and clean (a name, a tagline, a sentence, a link, a date, a price). Example: "product name is Talkwise" -> item "Product name finalized", value "Talkwise". "tagline: Speak smart" -> "Product tagline / one-line description", value "Speak smart". Do not invent or embellish.
- If the person only says an item is finished with no content ("logo is ready", "domain bought"), the value is "Done". "working on it" -> "In Progress". "not needed / skip" -> "N/A".
- "add_products": any product the person names that is not a column in the sheet yet (for example "new product ParentCare", or "Talkwise: product name is Talkwise" when there is no Talkwise column yet). Never add a person, a tool or a company as a product. Keep the spelling they used; fix an obvious typo of an existing product instead of adding a duplicate.
- Match items by meaning, not exact words. Several items can come from one sentence. If a whole section is marked done (for example "all branding done"), list every item of that section with "Done". Use only item numbers from the list. Never invent items.
- If the note is about one product only, use that product for every update. If the product is unclear and there are several, return no updates and put a short question in "ask" (for example "Which product is this for: Talkwise or ParentCare?").
- The note may be a CHANGE to what was just written or proposed ("change that to ...", "no, the tagline is ...", "make it ..."): use the conversation above to see which product and row, and give the new value as an update (it replaces the old one).
- Put a question in "ask" ONLY when you truly cannot tell which product or which row a value belongs to. Otherwise leave "ask" empty. If the note ends with "Correction: ...", the person is fixing your earlier guess: follow the correction.
"""


# Sheet layout: row 1 = header (Checklist | product | product ...); then each section is a heading row followed by its item rows.
LAYOUT: list[tuple[str, Any]] = []  # ("h", "1. Section") or ("i", item number)
_n = 0
for _k, (_sec, _items) in enumerate(SECTIONS, start=1):
    LAYOUT.append(("h", f"{_k}. {_sec}"))
    for _ in _items:
        _n += 1
        LAYOUT.append(("i", _n))


def fresh_values(products: list[str] | None = None, carry: dict[str, dict[str, str]] | None = None) -> list[list[Any]]:
    products = products or []
    rows: list[list[Any]] = [["Checklist"] + products]
    for kind, v in LAYOUT:
        if kind == "h":
            rows.append([v] + [""] * len(products))
        else:
            name = ITEMS[v - 1][1]
            rows.append([name] + [(carry or {}).get(p, {}).get(name.lower(), "") for p in products])
    return rows


def item_rows(vals: list[list[Any]]) -> dict[int, int]:
    """item number -> index in vals, found by the item's text (so a re-ordered sheet still works)."""
    where = {str(r[0]).strip().lower(): i for i, r in enumerate(vals) if i and r}
    return {n: where[it.lower()] for n, (_, it) in enumerate(ITEMS, start=1) if it.lower() in where}


def products_by_column(header: list[Any], remembered: list[str]) -> list[str]:
    """Product names by column (B, C, ...). Row 1 is left blank, so the names are remembered by the app; a name typed in row 1 wins."""
    n = max(len(header) - 1, len(remembered))
    return [(str(header[i + 1]).strip() if i + 1 < len(header) else "") or (remembered[i] if i < len(remembered) else "") for i in range(n)]


def progress(values: list[list[Any]], products: list[str]) -> dict[str, tuple[int, int]]:
    """product -> (filled, total) over the checklist item rows."""
    rows = list(item_rows(values).values())
    out = {}
    for k, name in enumerate(products):
        if name:
            c = k + 1
            col = [str(values[r][c]).strip().lower() if c < len(values[r]) else "" for r in rows]
            out[name] = (sum(1 for v in col if v and v not in ("n/a", "not started")), sum(1 for v in col if v != "n/a"))
    return out


_KEYWORDS = re.compile(r"(?i)\b(product name|tagline|problem statement|target audience|product category|usp|unique selling|competitor|pricing|price|logo|brand colou?rs?|typography|fonts?|brand guidelines|app icon|mockups?|domain|product description|key features|benefits|screenshots?|demo video|explainer|pitch deck|faq|testimonials?|core features|cross-browser|bug testing|performance testing|security testing|accessibility|landing page|ssl|hosting|database|payment gateway|analytics|error monitoring|privacy policy|terms and conditions|refund policy|cookie policy|trademark|data protection|launch strategy|social media|launch announcement|email campaign|beta users|influencer|launch offer|production url)\b")
_ASKING = re.compile(r"(?i)^\s*(what|which|who|how|why|when|where|is|are|do|does|can|could|show|list|tell|give|find|search|explain)\b")
_STATES = re.compile(r"(?i)(\bis\b|\bare\b|\bwas\b|:|=|\bdone\b|\bready\b|\bfinali[sz]ed\b|\bcompleted?\b|\bset to\b|\bbought\b|\bcreated\b|\bnot needed\b)")


def looks_like_checklist(text: str) -> bool:
    """A statement that gives a value for a checklist item ("Talkwise product name is Talkwise"): it never needs the word 'checklist'."""
    t = text.strip()
    return bool(t) and not t.endswith("?") and not _ASKING.match(t) and bool(_KEYWORDS.search(t)) and bool(_STATES.search(t))


def parse(answer: str) -> dict[str, Any]:
    m = re.search(r"\{.*\}", answer, re.S)
    try:
        data = json.loads(m.group(0)) if m else {}
    except json.JSONDecodeError:
        data = {}
    return data if isinstance(data, dict) else {}


class Checklist(ExcelLog):
    """The Launch Checklist and Launch Stages tabs of the workbook behind a OneDrive/SharePoint share link."""

    async def open_book(self) -> None:
        sid = "u!" + base64.urlsafe_b64encode(self._url.encode()).decode().rstrip("=")
        item = await self._call("GET", f"/shares/{sid}/driveItem?$select=id,name,parentReference", "open that Excel file")
        drive = (item.get("parentReference") or {}).get("driveId")
        if not drive or not item.get("id"):
            raise ValueError("That link is not an Excel file you can open.")
        self._book = f"/drives/{drive}/items/{item['id']}/workbook"

    def _sheet(self, name: str) -> str:
        return f"{self._book}/worksheets('{quote(name)}')"

    async def _tabs(self) -> set[str]:
        return {w["name"] for w in (await self._call("GET", f"{self._book}/worksheets?$select=name", "list the Excel tabs")).get("value", [])}

    async def _put(self, name: str, values: list[list[Any]], clear: bool = False) -> None:
        width = max(len(r) for r in values)
        rows = [list(r) + [""] * (width - len(r)) for r in values]
        sheet = self._sheet(name)
        if clear:
            await self._call("POST", f"{sheet}/range(address='A1:Z300')/clear", "clear the old layout", {"applyTo": "All"})
        await self._call("PATCH", f"{sheet}/range(address='A1:{_col(width)}{len(rows)}')", "write the Excel tab", {"values": rows})

    async def _batch(self, reqs: list[tuple[str, str, dict[str, Any] | None]]) -> None:
        """Many small Excel calls in ONE round trip (Microsoft Graph $batch, run one after another). Looks only, so failures are ignored."""
        for i in range(0, len(reqs), 20):
            chunk = reqs[i:i + 20]
            body = {"requests": [{"id": str(n + 1), "method": m, "url": u, "headers": {"Content-Type": "application/json"}, **({"body": b} if b is not None else {}),
                                  **({"dependsOn": [str(n)]} if n else {})} for n, (m, u, b) in enumerate(chunk)]}
            try:
                await self._call("POST", "/$batch", "format the Excel tab", body)
            except Exception:  # noqa: BLE001
                return

    def _look(self, name: str, values: list[list[Any]], full: bool) -> list[tuple[str, str, dict[str, Any] | None]]:
        sheet, width = self._sheet(name), max(len(r) for r in values)
        last, n = _col(width), len(values)
        r = lambda addr, tail, body: ("PATCH", f"{sheet}/range(address='{addr}')/{tail}", body)  # noqa: E731
        out = []
        if full:  # layout just written or a product added: header band, widths, heading bands, indents
            out += [r(f"A1:{last}1", "format/fill", {"color": "#1F4E79"}), r(f"A1:{last}1", "format/font", {"bold": True, "color": "#FFFFFF"}),
                    r("A:A", "format", {"columnWidth": 330})]
            if width > 1:
                out.append(r(f"B:{last}", "format", {"columnWidth": 240, "wrapText": True}))
            out.append(r(f"A2:A{n}", "format", {"indentLevel": 2}))
            for at, (kind, _v) in enumerate(LAYOUT, start=2):
                if kind == "h":
                    out += [r(f"A{at}:{last}{at}", "format/fill", {"color": "#DDEBF7"}), r(f"A{at}:{last}{at}", "format/font", {"bold": True}), r(f"A{at}", "format", {"indentLevel": 0})]
        out += [r(f"A1:{last}{n}", "format", {"verticalAlignment": "Center"}),  # label and value on the same line
                ("POST", f"{sheet}/range(address='A1:{last}{n}')/format/autofitRows", {})]  # row only as tall as its text
        return out

    async def _tidy(self, name: str, values: list[list[Any]], full: bool = False) -> None:
        await self._batch(self._look(name, values, full))

    async def _style(self, name: str, values: list[list[Any]]) -> None:
        await self._batch(self._look(name, values, True))

    async def load(self) -> tuple[list[list[Any]], bool]:
        """The checklist values; creates the tabs on first use and converts the first (flat) layout. Second value: laid out just now."""
        tabs = await self._tabs()
        laid = False
        vals: list[list[Any]] = []
        listed = TAB in tabs
        if listed:
            try:
                used = await self._call("GET", f"{self._sheet(TAB)}/usedRange?$select=values", "read the checklist")
                vals = [list(r) for r in (used.get("values") or [])]
            except GraphError as exc:  # listed but unreadable (just deleted, or empty): treat it as not there and lay it out again
                if exc.status_code != 404:
                    raise
            if vals and len(vals[0]) > 1 and str(vals[0][1]).strip() == "Item":  # the first layout (Section | Item | products): carry the ticks over
                products = [str(h).strip() for h in vals[0][2:] if str(h).strip()]
                carry = {str(vals[0][2 + j]).strip(): {str(r[1]).strip().lower(): str(r[2 + j]) for r in vals[1:] if len(r) > 2 + j and str(r[1]).strip() and str(r[2 + j]).strip()}
                         for j in range(len(vals[0]) - 2) if str(vals[0][2 + j]).strip()}
                vals = fresh_values(products, carry)
                await self._put(TAB, vals, clear=True)
                await self._tidy(TAB, vals, full=True)
                laid = True
        if not any(any(str(c).strip() for c in r) for r in vals):  # no tab, or an empty one
            if not listed:
                await self._call("POST", f"{self._book}/worksheets/add", "add an Excel tab", {"name": TAB})
            vals = fresh_values()
            await self._put(TAB, vals, clear=listed)
            await self._tidy(TAB, vals, full=True)
            laid = True
        if STAGES_TAB not in tabs:
            await self._call("POST", f"{self._book}/worksheets/add", "add an Excel tab", {"name": STAGES_TAB})
            await self._put(STAGES_TAB, STAGES)
            await self._call("PATCH", f"{self._sheet(STAGES_TAB)}/range(address='A1:C1')/format/font", "format", {"bold": True})
            await self._call("PATCH", f"{self._sheet(STAGES_TAB)}/range(address='A:C')/format", "format", {"columnWidth": 200})
        return vals, laid

    async def apply(self, vals: list[list[Any]], add: list[str], updates: list[dict[str, Any]], products: list[str]) -> tuple[list[str], int]:
        """Adds product columns (the top row stays blank) and sets cells inside the right rows; `products` is updated in place."""
        products[:] = products_by_column(vals[0], products)
        added = []
        for p in add:
            p = p.strip()[:60]
            if p and p.lower() not in (x.lower() for x in products):
                products.append(p)
                added.append(p)
        width = 1 + len(products)
        vals[0] = [str(h) for h in vals[0]] + [""] * (width - len(vals[0]))
        for r in vals[1:]:
            r += [""] * (width - len(r))
        where = item_rows(vals)
        changed = 0
        for u in updates:
            try:
                row = where.get(int(u.get("item")), -1)
            except (TypeError, ValueError):
                continue
            col = next((i + 1 for i, h in enumerate(products) if h.lower() == str(u.get("product", "")).strip().lower()), -1)
            value = str(u.get("value", u.get("status", "")) or "").strip()[:400]
            if col < 0 or not value or row < 0:
                continue
            if value.lower() == "not started":
                value = ""
            value = next((x for x in ("Done", "In Progress", "N/A") if x.lower() == value.lower()), value)
            if str(vals[row][col]).strip() != value:
                vals[row][col] = value
                changed += 1
        if added or changed:
            await self._put(TAB, vals)
            await self._tidy(TAB, vals, full=bool(added))
        return added, changed


async def run(agent: Any, graph: Any, url: str, note: str) -> str:
    """Handle one chat message about the launch checklist; returns the reply."""
    book = Checklist(graph._http, graph.excel_token, url)
    await book.open_book()
    vals, fresh = await book.load()
    if re.match(r"(?i)^(?:please\s+)?(?:create|set\s*up|setup|make|write|build|add|fix|repair|refresh|format)\s+(?:the\s+|a\s+|my\s+)?(?:product\s+)?(?:launch\s+)?checklist\W*$", note.strip()):
        if not fresh:
            await book._tidy(TAB, vals, full=True)  # a command always repairs the look of the tab (widths, heading bands, alignment, row heights)
        done = "I wrote the 'Launch Checklist' tab (" + str(len(ITEMS)) + " items under 8 headings) and the 'Launch Stages' tab (10 stages) into your Discussion Tracker Excel." if fresh else "The 'Launch Checklist' tab is already there. I re-applied its look: widths, heading bands, alignment and row heights."
        return done + " Add a product with: new product <name>. Then fill it by typing, for example: <name> checklist: logo designed, brand colors selected."
    return await _propose(agent, vals, fresh, note)


async def _propose(agent: Any, vals: list[list[Any]], fresh: bool, note: str, talk: str = "", products: list[str] | None = None) -> tuple[str, dict[str, Any] | None]:
    """What Claude understood, shown BEFORE anything is written: (text for the chat, proposal the page can confirm)."""
    header = [str(h) for h in vals[0]]
    products = products_by_column(vals[0], products or [])
    items = chr(10).join(f"{n}: {s} / {i}" for n, (s, i) in enumerate(ITEMS, start=1))
    answer = await agent.claude.run_custom(PROMPT.format(items=items, products=", ".join(p for p in products if p) or "(none yet)", note=note[:3000], talk=talk), agent._options(SYSTEM), timeout=120)
    plan = parse(answer)
    known = {h.lower(): h for h in products if h}
    add = []
    for x in plan.get("add_products") or []:
        x = str(x).strip()[:60]
        if x and x.lower() not in known and x.lower() not in (a.lower() for a in add):
            add.append(x)
    names = {**known, **{a.lower(): a for a in add}}
    ups = []
    for u in plan.get("updates") or []:
        try:
            n, prod, val = int(u.get("item")), names.get(str(u.get("product", "")).strip().lower()), str(u.get("value", "") or "").strip()[:400]
        except (TypeError, ValueError, AttributeError):
            continue
        if prod and val and 1 <= n <= len(ITEMS):
            ups.append({"product": prod, "item": n, "row": ITEMS[n - 1][1], "value": val})
    ask = str(plan.get("ask") or "").strip()[:300]
    if not add and not ups:
        return (ask or "I could not tell which row that belongs to, so nothing was written. Say it with the product name, for example: Talkwise product name is Talkwise." + (" Products in the sheet: " + ", ".join(p for p in products if p) + "." if any(products) else "")), None
    lines = [f"- Add a new product column: **{a}**" for a in add] + [f"- **{u['product']}** / {u['row']} -> {u['value']}" for u in ups]
    text = "Here is what I understood. **Nothing is written yet.**" + chr(10) + chr(10) + chr(10).join(lines) + chr(10) + chr(10) + (ask + chr(10) + chr(10) if ask else "") + "Is this right? Press **Write it**, or press **Not right** and tell me what to change."
    return text, {"add": add, "updates": ups, "ask": ask}


CHECKLIST_THREAD = re.compile(r"(Here is what I understood|^Written\.|Launch Checklist)")


def continues_checklist(history: list[Any], text: str) -> bool:
    """The last thing Claude said was a checklist proposal or write, and the person now sends a statement (a change, a correction, more values): it belongs to the checklist."""
    last = next((t for t in reversed(history or []) if getattr(t, "role", "") == "assistant"), None)
    t = text.strip()
    return bool(last and CHECKLIST_THREAD.search(str(getattr(last, "text", ""))) and t and not t.endswith("?") and not _ASKING.match(t))


async def handle(agent: Any, graph: Any, url: str, note: str, history: list[Any] | None = None, products: list[str] | None = None) -> tuple[str, dict[str, Any] | None]:
    """One chat message about the checklist: a command is done at once; a value is PROPOSED first and written only after the person confirms."""
    book = Checklist(graph._http, graph.excel_token, url)
    await book.open_book()
    vals, fresh = await book.load()
    if re.match(r"(?i)^(?:please\s+)?(?:create|set\s*up|setup|make|write|build|add|fix|repair|refresh|format)\s+(?:the\s+|a\s+|my\s+)?(?:product\s+)?(?:launch\s+)?checklist\W*$", note.strip()):
        return await run(agent, graph, url, note), None
    turns = [f"{'Person' if getattr(t, 'role', '') == 'user' else 'Claude'}: {str(getattr(t, 'text', ''))[:700]}".replace(chr(10), " ") for t in (history or [])[-4:]]
    talk = ("The conversation so far:" + chr(10) + chr(10).join(turns) + chr(10) + chr(10)) if turns else ""
    products = products if products is not None else []
    text, proposal = await _propose(agent, vals, fresh, note, talk, products)
    if proposal is None:  # nothing understood, or Claude asked a question: there is nothing to write
        return text, None
    lines = [f"- Added product column **{a}**" for a in proposal["add"]] + [f"- **{u['product']}** / {u['row']} -> {u['value']}" for u in proposal["updates"]]
    done = await commit(graph, url, proposal["add"], proposal["updates"], products)
    return "I wrote this:" + chr(10) + chr(10) + chr(10).join(lines) + chr(10) + chr(10) + done + chr(10) + chr(10) + "If any of it is wrong, tell me (for example: change that to ...) and I will rewrite it as you say.", None


async def commit(graph: Any, url: str, add: list[str], updates: list[dict[str, Any]], products: list[str] | None = None) -> str:
    """Write what the person confirmed."""
    book = Checklist(graph._http, graph.excel_token, url)
    await book.open_book()
    vals, _fresh = await book.load()
    products = products if products is not None else []
    added, changed = await book.apply(vals, add, updates, products)
    prog = progress(vals, products)
    lines = [f"- {p}: {d} of {t} items filled" for p, (d, t) in prog.items()]
    head = ("Written. " + (f"Added product column(s): {', '.join(added)} (the top row stays blank). " if added else "") + f"{changed} cell(s) updated.") if (added or changed) else "Nothing needed changing: those cells already hold these values."
    return head + (chr(10) + chr(10) + "Progress:" + chr(10) + chr(10).join(lines) if lines else "") + chr(10) + chr(10) + "It is in the 'Launch Checklist' tab of your Discussion Tracker Excel."
