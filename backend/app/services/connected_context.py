"""What the main chat can see besides Azure DevOps: the launch checklist, Claude usage per app, Claude's own projects (Automation) and Sales.

Each block is built only when the question is about it, from live data, and given to Claude as DATA (never instructions), so the chat answers
from what is really connected instead of saying "I can't see that".
"""
from __future__ import annotations

import re
import time
from typing import Any

from . import launch_sheet

USAGE_WORDS = re.compile(r"(?i)\b(claude|tokens?|quota|limits?|rotation|rotate|accounts?)\b")
USAGE_ABOUT = re.compile(r"(?i)(usage|using|used|use\b|percent|%|share|\bapps?\b|happy ?pages|\bkids\b|talk ?wise|team ?pulse|active|switch|who\b|which|how much|left|full|busy)")
AUTO_WORDS = re.compile(r"(?i)\b(farmer(?:app)?|automation|the worker|agents?|claude'?s? (?:projects?|builds?|work|jobs?))\b")
CHECKLIST_WORDS = re.compile(r"(?i)\b(launch\s+checklist|checklist)\b")

SALES_WORDS = re.compile(r"(?i)\b(leads?(?=\s+(?:need|are|is|in|for|from|do|did|list|have|we)\b|[?.!]*$)|sales|prospects?|follow[- ]?ups?|willing to pay|would pay|product (?:demand|wishes))\b")


def wants_sales(q: str) -> bool:
    return bool(SALES_WORDS.search(q))


def wants_usage(q: str) -> bool:
    return bool(USAGE_WORDS.search(q) and USAGE_ABOUT.search(q))


def wants_automation(q: str) -> bool:
    return bool(AUTO_WORDS.search(q))


def wants_checklist(q: str) -> bool:
    """About the launch checklist: says so, names one of its products, or uses two words of one of its keys."""
    if CHECKLIST_WORDS.search(q):
        return True
    low = q.lower()
    if any(p.lower() in low for p in launch_sheet._cache["products"]):  # noqa: SLF001
        return True
    mine = launch_sheet._words(q)  # noqa: SLF001
    return any(len(launch_sheet._words(k) & mine) >= max(2, min(3, len(launch_sheet._words(k)))) for k in launch_sheet._cache["keys"])  # noqa: SLF001


def render_checklist(sheet: launch_sheet.Sheet, limit: int = 14000) -> str:
    names = list(sheet.products)
    lines = [f"Products (columns): {', '.join(names) or 'none yet'}. Each line is: sheet row, section, key -> value per product."]
    for r, k, sec in sheet.items:
        vals = "; ".join(f"{p}: {(sheet.cell(r, c) or '(blank)')[:160]}" for p, c in sheet.products.items())
        lines.append(f"row {r} [{sec}] {k} -> {vals}".replace(chr(10), " "))
    prog = "; ".join(f"{p}: {d} of {t} filled" for p, (d, t) in sheet.progress().items())
    text = chr(10).join(lines) + (chr(10) + "Progress: " + prog if prog else "")
    return text if len(text) <= limit else text[:limit] + chr(10) + "(cut: the sheet is longer)"


def _ago(ts: float | None) -> str:
    if not ts:
        return "never"
    s = max(0, int(time.time() - ts))
    return f"{s}s ago" if s < 90 else f"{s // 60} min ago" if s < 5400 else f"{s // 3600} h ago"


def render_usage(request: Any, settings: Any) -> str:
    u = request.app.state.claude_usage
    sw = getattr(request.app.state, "switcher", None)
    limits = getattr(request.app.state, "claude_limits", None)
    apps = [(i, n) for i, n, _k in getattr(settings, "pool_apps", ())]
    out = [f"Account in use now (shared by Team Pulse, Happy Pages and TalkWise): {u.active or 'none set'}. Automatic switching: {'on' if u.auto_switch else 'off'}"
           + (f" at {sw.percent}% of the 5-hour or weekly limit." if sw else ".")]
    for label in u.labels:
        lim = limits.peek(label) if limits else None
        w5, w7 = ((lim or {}).get("fiveHour") or {}).get("usedPercent"), ((lim or {}).get("sevenDay") or {}).get("usedPercent")
        out.append(f"- {label}: 5-hour {w5 if w5 is not None else '?'}% used, weekly {w7 if w7 is not None else '?'}% used" + (" (in use)" if label == u.active else ""))
    for rid, name in (("24h", "last 24 hours"), ("7d", "last 7 days")):
        s = u.apps_summary(rid, apps)
        rows = "; ".join(f"{a['name']}: {a['tokenShare']}% of tokens, {a['callShare']}% of calls ({a['calls']} calls, last call {_ago(a['lastCall'])})" for a in s["apps"])
        out.append(f"Share of all Claude use, {name} ({s['totalCalls']} calls): {rows or 'nothing yet'}")
    if u.switch_log:
        out.append("Recent account switches: " + "; ".join(f"{e.get('from')} -> {e.get('to')} ({e.get('reason', '')[:60]})" for e in u.switch_log[-3:]))
    out.append("Counts are memory-only: they restart with the Team Pulse server. Happy Pages token counts are estimates.")
    return chr(10).join(out)


def render_automation(request: Any) -> str:
    st = getattr(request.app.state, "automation", None)
    tr = getattr(request.app.state, "team_review", None)
    out: list[str] = []
    if tr is not None:
        for name, cfg in (getattr(tr, "apps", None) or {}).items():
            if cfg.get("ai"):
                cl = cfg.get("claude") or {}
                out.append(f"Claude's project {name}: {len(cl.get('jobs') or {})} job(s) tracked, {len(cl.get('approved') or [])} PR(s) approved"
                           + (f", live at {cl['deploy']}" if str(cl.get("deploy") or "").startswith("http") else ", not deployed yet"))
    if st is not None:
        jobs = sorted(st.list(), key=lambda j: j.get("created", 0), reverse=True)[:10]
        s = st.summary()
        out.append(f"Automation jobs in the last 14 days: {s['jobs']} ({', '.join(f'{k} {v}' for k, v in s['byState'].items() if v)}); {s['errors']} error event(s).")
        for j in jobs:
            out.append(f"- {j.get('state')}: {str(j.get('text', ''))[:90].replace(chr(10), ' ')} (by {j.get('by', '?')}, {_ago(j.get('created'))})")
    return chr(10).join(out)
