"""Once a day (after USAGE_REPORT_HOUR, India time by default) Team Pulse writes how full each shared Claude account's limits are into
the team's "Claude Usage" Google Sheet (first tab, in the account holder's row for the day):

    Claude usage = weekly % used     Daily limit = 5-hour % used     Weekly limit = weekly % used     Reset On = weekly reset

It uses the same numbers as the Claude Monitor (read with the account's own token, one 1-token request per account). The sheet side is a
Google Apps Script web app (worker/usage_sheet.gs): it matches the account to the Name column, adds a new date block when the day is not in the
sheet yet, and never overwrites a cell somebody typed by hand. Sending a day twice is harmless, so a restart after the hour simply sends again.

Memory only: nothing is stored here. No token ever leaves the server; only account names and percentages are sent.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any

log = logging.getLogger("pr_assistant.usage_sheet")

RETRY_AFTER = 600.0  # seconds to wait after a failed send before trying again


def build_items(day: str, limits: dict[str, dict | None]) -> list[dict[str, Any]]:
    """One item per account whose limits could be read: {date, account, daily (5-hour %), weekly (%), reset (epoch seconds of the weekly reset)}."""
    items = []
    for label, lim in limits.items():
        if not lim:
            continue
        five, seven = lim.get("fiveHour") or {}, lim.get("sevenDay") or {}
        if five.get("usedPercent") is None and seven.get("usedPercent") is None:
            continue
        items.append({"date": day, "account": label, "daily": five.get("usedPercent"), "weekly": seven.get("usedPercent"), "reset": seven.get("resetsAt")})
    return items


class UsageSheet:
    def __init__(self, http: Any, limits: Any, tokens: dict[str, str], url: str, secret: str, hour: int = 17, tz_name: str = "Asia/Kolkata") -> None:
        self.http, self.limits, self.tokens = http, limits, dict(tokens)
        self.url, self.secret, self.hour = (url or "").strip(), (secret or "").strip(), int(hour)
        try:
            from zoneinfo import ZoneInfo

            self.tz: Any = ZoneInfo(tz_name)
        except Exception:  # noqa: BLE001 - tzdata missing: India has no daylight saving, so a fixed offset is right for the default
            self.tz = timezone(timedelta(hours=5, minutes=30)) if tz_name == "Asia/Kolkata" else timezone.utc
        self.last_sent = ""  # the day (YYYY-MM-DD) that was written last
        self.last_result: dict[str, Any] = {}
        self._failed_at = 0.0

    def enabled(self) -> bool:
        return bool(self.url and self.secret and self.tokens)

    def now(self) -> datetime:
        return datetime.now(self.tz)

    def due(self, now: datetime | None = None) -> bool:
        now = now or self.now()
        if not self.enabled() or now.hour < self.hour or self.last_sent == now.date().isoformat():
            return False
        return time.time() - self._failed_at >= RETRY_AFTER

    async def send(self, now: datetime | None = None, dry_run: bool = False) -> dict[str, Any]:
        """Reads every account's limits and writes them into the sheet. Raises when the sheet refuses, so the caller can retry later."""
        now = now or self.now()
        day = now.date().isoformat()
        got = await asyncio.gather(*(self.limits.get(self.http, label, token, force=True) for label, token in self.tokens.items()))
        items = build_items(day, dict(zip(self.tokens, got)))
        if not items:
            raise RuntimeError("no Claude account could be read")
        res = await self.http.post(self.url, json={"secret": self.secret, "action": "limits", "dryRun": dry_run, "items": items}, follow_redirects=True, timeout=90)
        try:
            out = res.json()
        except ValueError:
            out = {}
        if res.status_code >= 400 or not out.get("ok"):
            raise RuntimeError(f"the sheet refused the report: {out.get('error') or res.status_code}")
        if not dry_run:
            self.last_sent = day
        self.last_result = {"day": day, "accounts": [i["account"] for i in items], "results": out.get("results", []), "at": now.isoformat(timespec="seconds")}
        return self.last_result

    async def _keep_awake(self) -> None:
        """A free Render instance sleeps after 15 idle minutes; around the report hour the server calls its own address so the report cannot be missed."""
        url = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
        if url.startswith("https://"):
            try:
                await self.http.get(f"{url}/api/health", timeout=20)
            except Exception:  # noqa: BLE001 - best effort
                pass

    async def run_forever(self) -> None:
        await asyncio.sleep(90)
        ticks = 0
        while True:
            ticks += 1
            try:
                now = self.now()
                if ticks % 8 == 1 and abs(now.hour * 60 + now.minute - self.hour * 60) <= 90:
                    await self._keep_awake()
                if self.due(now):
                    out = await self.send(now)
                    skipped = [f"{r.get('account')}: {r.get('reason')}" for r in out["results"] if r.get("reason")]
                    log.info("Claude usage written to the sheet for %s: %s%s", out["day"], ", ".join(out["accounts"]), f" (not written: {'; '.join(skipped)})" if skipped else "")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - never stop the server over a report; try again in a few minutes
                self._failed_at = time.time()
                log.warning("Could not write the Claude usage to the sheet: %s", str(exc)[:200])
            await asyncio.sleep(60)
