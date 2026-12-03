"""Daily Claude account usage -> the team's Google Sheet (first tab).

For every shared Claude account in SHARED_CLAUDE_TOKENS (the same accounts the Claude Monitor shows) it asks Claude how full the
5-hour and the weekly limit are and when the weekly limit resets, exactly like Team Pulse's own Claude Monitor does (a 1-token request
per account; the answer's headers carry the numbers). The sheet then gets, in each account holder's row for the day:
  Claude usage = weekly % used, Daily limit = 5-hour % used, Weekly limit = weekly % used, Reset On = weekly reset.
Nothing else in the sheet is changed and a cell that already has something typed by hand is left alone.

Settings (never printed, never committed): SHARED_CLAUDE_TOKENS, USAGE_SHEET_URL, USAGE_SHEET_SECRET, read from the environment,
worker/.env or the Team-Pulse .env next to it. Runs once a day at 17:00 through a Windows scheduled task (install_limits_report.ps1).

  python limits_report.py --local    only read the accounts and show the numbers (the sheet is not contacted)
  python limits_report.py            show what each account would write (nothing is changed)
  python limits_report.py --now      write it into the sheet
  python limits_report.py --inspect  show the heading and the last rows of the sheet
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

HERE = Path(__file__).resolve().parent
ENV_FILES = [HERE / ".env", HERE.parent / ".env"]
API = "https://api.anthropic.com/v1/messages"


def load_settings(environ: Mapping[str, str] | None = None, files: list[Path] | None = None) -> dict[str, str]:
    """Environment first, then the .env files."""
    found: dict[str, str] = {}
    for f in (files if files is not None else ENV_FILES):
        try:
            for line in f.read_text(encoding="utf-8").splitlines():
                if "=" in line and not line.lstrip().startswith("#"):
                    k, v = line.split("=", 1)
                    found.setdefault(k.strip(), v.strip().strip('"'))
        except OSError:
            continue
    env = os.environ if environ is None else environ
    for k in ("SHARED_CLAUDE_TOKENS", "USAGE_SHEET_URL", "USAGE_SHEET_SECRET"):
        if env.get(k):
            found[k] = env[k]
    return found


def parse_accounts(raw: str) -> list[tuple[str, str]]:
    """'Abinaya=tok;Monika=tok' -> [('Abinaya','tok'), ('Monika','tok')]. Bad entries are skipped."""
    out = []
    for part in (raw or "").replace("\n", ";").split(";"):
        if "=" in part:
            name, token = part.split("=", 1)
            if name.strip() and token.strip():
                out.append((name.strip(), token.strip()))
    return out


def read_limits(headers: Mapping[str, str]) -> dict[str, Any] | None:
    """From Claude's answer headers: {'daily': 5-hour % used, 'weekly': weekly % used, 'reset': weekly reset (epoch seconds)}."""
    low = {k.lower(): v for k, v in headers.items()}

    def window(prefix: str) -> tuple[float | None, int | None]:
        util, reset = low.get(f"anthropic-ratelimit-unified-{prefix}-utilization"), low.get(f"anthropic-ratelimit-unified-{prefix}-reset")
        try:
            return (round(float(util) * 100, 1) if util is not None else None), (int(float(reset)) if reset else None)
        except ValueError:
            return None, None

    daily, _ = window("5h")
    weekly, reset = window("7d")
    if daily is None and weekly is None:
        return None
    return {"daily": daily, "weekly": weekly, "reset": reset}


def probe(token: str) -> dict[str, Any] | None:
    body = json.dumps({"model": "claude-haiku-4-5", "max_tokens": 1, "system": "You are Claude Code, Anthropic's official CLI for Claude.",
                       "messages": [{"role": "user", "content": "hi"}]}).encode()
    req = urllib.request.Request(API, data=body, method="POST", headers={
        "Authorization": f"Bearer {token}", "anthropic-beta": "oauth-2025-04-20", "anthropic-version": "2023-06-01", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            return read_limits(dict(res.headers))
    except urllib.error.HTTPError as exc:        # a full limit answers 429 and still carries the numbers
        return read_limits(dict(exc.headers))
    except (urllib.error.URLError, OSError):
        return None


def build_items(accounts: list[tuple[str, str]], day: str, prober=probe) -> tuple[list[dict[str, Any]], list[str]]:
    items, failed = [], []
    for name, token in accounts:
        got = prober(token)
        if got is None:
            failed.append(name)
            continue
        items.append({"date": day, "account": name, **got})
    return items, failed


def post(sink: dict[str, str], items: list[dict[str, Any]] | None, action: str = "limits", dry_run: bool = False) -> dict[str, Any]:
    body = {"secret": sink["secret"], "action": action, "dryRun": dry_run, "items": items or []}
    req = urllib.request.Request(sink["url"], data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=90) as res:      # Apps Script answers through a redirect; urllib follows it
        out = json.loads(res.read().decode() or "{}")
    if not out.get("ok"):
        raise RuntimeError(f"the sheet refused the report: {out.get('error', out)}")
    return out


def main(argv: list[str]) -> int:
    cfg = load_settings()
    sink = {"url": cfg.get("USAGE_SHEET_URL", ""), "secret": cfg.get("USAGE_SHEET_SECRET", "")}
    if "--local" in argv:
        items, failed = build_items(parse_accounts(cfg.get("SHARED_CLAUDE_TOKENS", "")), datetime.now().date().isoformat())
        for it in items:
            when = datetime.fromtimestamp(it["reset"]).strftime("%d/%m/%Y %I:%M %p") if it["reset"] else "?"
            print(f"  {it['account']}: 5-hour {it['daily']}% used, weekly {it['weekly']}% used, weekly reset {when}")
        if failed:
            print("  could not read:", ", ".join(failed), file=sys.stderr)
        return 0 if items else 1
    if not (sink["url"] and sink["secret"]):
        print("USAGE_SHEET_URL / USAGE_SHEET_SECRET are not set.", file=sys.stderr)
        return 2
    if "--inspect" in argv:
        out = post(sink, None, action="inspect")
        print("first tab:", out["firstTab"], "| tabs:", out["tabs"], "| header:", out["header"], "| last row:", out["lastRow"])
        for row in out["tail"]:
            print("  ", row)
        return 0
    accounts = parse_accounts(cfg.get("SHARED_CLAUDE_TOKENS", ""))
    if not accounts:
        print("SHARED_CLAUDE_TOKENS is empty: there are no Claude accounts to read.", file=sys.stderr)
        return 2
    day = datetime.now().date().isoformat()
    items, failed = build_items(accounts, day)
    dry = "--now" not in argv
    answer = post(sink, items, dry_run=dry) if items else {"results": []}
    print(("DRY RUN - nothing written. " if dry else "Written. ") + f"{day}")
    for it, res in zip(items, answer.get("results", [])):
        print(f"  {it['account']}: 5-hour {it['daily']}%, weekly {it['weekly']}%, reset {it['reset']} -> row {res.get('row', '-')}: {res.get('plan') or res.get('reason') or 'ok'}")
    if failed:
        print("  could not read:", ", ".join(failed), file=sys.stderr)
    return 1 if failed and not items else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
