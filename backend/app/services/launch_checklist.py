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

The person wrote:
\"\"\"{note}\"\"\"

Work out what they want. Answer ONE JSON object:
{{"add_products": ["<new product name>", ...],
  "updates": [{{"product": "<product name>", "item": <item number>, "status": "Done|In Progress|Not Started|N/A"}}, ...]}}
Rules:
- "add_products": any product the person names that is not a column in the sheet yet (for example "new product ParentCare", or "DoseCircle logo is done" when there is no DoseCircle column yet). Never add a person, a tool or a company as a product. Keep the spelling they used; fix an obvious typo of an existing product instead of adding a duplicate.
- "updates": one entry per item the note says something about. "done / completed / finished / ready" = Done; "working on / started / in progress" = In Progress; "not needed / skip / not applicable" = N/A; "not started / pending" = Not Started.
- If they say a whole section is done (for example "all branding"), list every item of that section.
- Match items by meaning, not exact words ("logo ready" = Logo designed). Use only item numbers from the list. Never invent items.
- If the note is about one product only and names no other, use that product for every update. If the product is unclear, return no updates.
"""


def progress(values: list[list[Any]]) -> dict[str, tuple[int, int]]:
    """product -> (done, total) over the checklist rows (columns after Item)."""
    if not values or len(values[0]) < 3:
        return {}
    out = {}
    for c in range(2, len(values[0])):
        name = str(values[0][c]).strip()
        if name:
            col = [str(r[c]).strip().lower() if c < len(r) else "" for r in values[1:]]
            out[name] = (sum(1 for v in col if v == "done"), sum(1 for v in col if v != "n/a"))
    return out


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

    async def _ensure(self, name: str, values: list[list[Any]]) -> bool:
        tabs = {w["name"] for w in (await self._call("GET", f"{self._book}/worksheets?$select=name", "list the Excel tabs")).get("value", [])}
        if name in tabs:
            return False
        await self._call("POST", f"{self._book}/worksheets/add", "add an Excel tab", {"name": name})
        await self._put(name, values)
        return True

    async def _put(self, name: str, values: list[list[Any]]) -> None:
        width = max(len(r) for r in values)
        rows = [list(r) + [""] * (width - len(r)) for r in values]
        addr = f"A1:{_col(width)}{len(rows)}"
        sheet = f"{self._book}/worksheets('{quote(name)}')"
        await self._call("PATCH", f"{sheet}/range(address='{addr}')", "write the Excel tab", {"values": rows})
        try:  # header row in bold, columns wide enough to read
            await self._call("PATCH", f"{sheet}/range(address='A1:{_col(width)}1')/format/font", "format the header", {"bold": True})
            await self._call("PATCH", f"{sheet}/range(address='A:{_col(width)}')/format", "size the columns", {"columnWidth": 150})
        except Exception:  # noqa: BLE001 - looks only
            pass

    async def load(self) -> tuple[list[list[Any]], bool]:
        """The checklist values (header + one row per item); creates the tabs on first use. Second value: tabs were just created."""
        fresh = await self._ensure(TAB, [["Section", "Item"]] + [[s, i] for s, i in ITEMS])
        await self._ensure(STAGES_TAB, STAGES)
        used = await self._call("GET", f"{self._book}/worksheets('{quote(TAB)}')/usedRange?$select=values", "read the checklist")
        vals = [list(r) for r in (used.get("values") or [])]
        return vals, fresh

    async def apply(self, vals: list[list[Any]], add: list[str], updates: list[dict[str, Any]]) -> tuple[list[str], int]:
        """Adds product columns and sets cells; returns (products added, cells changed)."""
        header = [str(h) for h in vals[0]]
        added = []
        for p in add:
            p = p.strip()[:60]
            if p and p.lower() not in (h.lower() for h in header):
                header.append(p)
                added.append(p)
        width = len(header)
        vals[0] = header
        for r in vals[1:]:
            r += [""] * (width - len(r))
        changed = 0
        for u in updates:
            try:
                row = int(u.get("item"))
            except (TypeError, ValueError):
                continue
            col = next((i for i, h in enumerate(header) if i >= 2 and h.lower() == str(u.get("product", "")).strip().lower()), -1)
            status = next((s for s in STATUSES if s.lower() == str(u.get("status", "")).strip().lower()), "")
            if col < 0 or not status or not 1 <= row <= len(ITEMS):
                continue
            new = "" if status == "Not Started" else status
            if str(vals[row][col]).strip() != new:
                vals[row][col] = new
                changed += 1
        if added or changed:
            await self._put(TAB, vals)
        return added, changed


async def run(agent: Any, graph: Any, url: str, note: str) -> str:
    """Handle one chat message about the launch checklist; returns the reply."""
    book = Checklist(graph._http, graph.excel_token, url)
    await book.open_book()
    vals, fresh = await book.load()
    if re.match(r"(?i)^(?:please\s+)?(?:create|set\s*up|setup|make|write|build|add)\s+(?:the\s+|a\s+|my\s+)?(?:product\s+)?(?:launch\s+)?checklist\W*$", note.strip()):
        done = "I wrote the 'Launch Checklist' tab (" + str(len(ITEMS)) + " items in 8 sections) and the 'Launch Stages' tab (10 stages) into your Discussion Tracker Excel." if fresh else "The 'Launch Checklist' and 'Launch Stages' tabs are already in your Excel."
        return done + " Add a product with: new product <name>. Then fill it by typing, for example: <name> checklist: logo designed, brand colors selected."
    header = [str(h) for h in vals[0]]
    items = "\n".join(f"{n}: {s} / {i}" for n, (s, i) in enumerate(ITEMS, start=1))
    answer = await agent.claude.run_custom(PROMPT.format(items=items, products=", ".join(header[2:]) or "(none yet)", note=note[:3000]), agent._options(SYSTEM), timeout=120)
    plan = parse(answer)
    add = [str(x) for x in plan.get("add_products") or [] if str(x).strip()][:10]
    ups = [u for u in plan.get("updates") or [] if isinstance(u, dict)][:200]
    added, changed = await book.apply(vals, add, ups)
    prog = progress(vals)
    lines = [f"- {p}: {d} of {t} items done" for p, (d, t) in prog.items()]
    head = ("I created the 'Launch Checklist' and 'Launch Stages' tabs. " if fresh else "") + (f"Added product column(s): {', '.join(added)}. " if added else "") + f"{changed} cell(s) updated."
    return head + (chr(10) + chr(10) + "Progress:" + chr(10) + chr(10).join(lines) if lines else "") + chr(10) + chr(10) + "It is in the 'Launch Checklist' tab of your Discussion Tracker Excel."
