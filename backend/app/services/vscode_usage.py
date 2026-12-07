"""Which Claude account is signed in to Claude Code / VS Code on THIS PC, and how much of its limit is used here, day by day.

Source: Claude Code's own local file (~/.claude.json, or $CLAUDE_CONFIG_DIR/.claude.json). It holds the signed-in e-mail and the
plan's usage percentages that Claude Code last fetched. No token is read, nothing is sent anywhere.

A sample is appended to a small JSON-lines file whenever the account or a number changes, so the history survives restarts.
Reading it back gives, per account and per day:
  * before  - the weekly % already used when this PC first saw the account (what the token's owner had used before handing it over)
  * here    - the weekly % added while that account was signed in on this PC (what the PC's user used from that token)
What was used HERE is read from Claude Code's own conversation logs on this PC (messages, tokens, times), so it never includes the
owner's use on other machines. The % is an estimate: the weekly % rises by some amount per token, learned from the intervals above.
"""
from __future__ import annotations

import asyncio
import bisect
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("pr_assistant.claude.vscode_usage")


def claude_json_path() -> Path:
    base = os.getenv("CLAUDE_CONFIG_DIR", "").strip()
    return (Path(base) if base else Path.home()) / ".claude.json"


# Full names for the shared accounts (the sign-in profile only keeps a short first name). Override: VSCODE_FULL_NAMES="Dhamu=Dhamu Thangadurai;..."
FULL_NAMES = {"monika": "Monikasri Balamani", "dhamu": "Dhamu Thangadurai", "abinaya": "Abinaya Sekar"}
for _pair in os.getenv("VSCODE_FULL_NAMES", "").split(";"):
    if "=" in _pair:
        FULL_NAMES[_pair.split("=", 1)[0].strip().lower()] = _pair.split("=", 1)[1].strip()


def full_name(label: str, email: str = "") -> str:
    """Monika + monikasri.balamani@x -> Monikasri Balamani. From the e-mail (first.last@), else the table above, else as given."""
    local = email.split("@")[0]
    if "." in local:
        return " ".join(w.capitalize() for w in local.replace("_", ".").split(".") if w)
    return FULL_NAMES.get(label.strip().lower(), label)


def projects_dir() -> Path:
    base = os.getenv("CLAUDE_CONFIG_DIR", "").strip()
    return (Path(base) if base else Path.home() / ".claude") / "projects"


def _iso(ts: str) -> float | None:
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return None


def weight(u: dict) -> float:
    """Relative cost of one reply (new input, cache write, cache read, output), so big and small replies count fairly."""
    g = lambda k: float(u.get(k) or 0)  # noqa: E731
    return g("input_tokens") + 1.25 * g("cache_creation_input_tokens") + 0.1 * g("cache_read_input_tokens") + 5 * g("output_tokens")


def read_signed_in(path: Path | None = None) -> dict | None:
    """The account Claude Code is signed in as right now + its last-known limits, or None when it cannot be read."""
    try:
        with open(path or claude_json_path(), encoding="utf8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return None
    acc = d.get("oauthAccount") if isinstance(d, dict) else None
    if not isinstance(acc, dict) or not acc.get("emailAddress"):
        return None
    out = {"email": str(acc["emailAddress"]).lower(), "name": acc.get("displayName") or "", "five": None, "seven": None,
           "fiveReset": None, "sevenReset": None, "fetchedAt": None}
    cu = d.get("cachedUsageUtilization")
    # the cached numbers belong to one account: ignore them if they were fetched for a different one
    if isinstance(cu, dict) and cu.get("accountUuid") == acc.get("accountUuid") and isinstance(cu.get("utilization"), dict):
        u = cu["utilization"]
        for key, win in (("five", "five_hour"), ("seven", "seven_day")):
            w = u.get(win)
            if isinstance(w, dict):
                v = w.get("utilization_precise", w.get("utilization"))
                out[key] = float(v) if isinstance(v, (int, float)) else None
                out[key + "Reset"] = w.get("resets_at")
        out["fetchedAt"] = cu.get("fetchedAtMs")
    return out


class VscodeUsage:
    def __init__(self, file: str, pc_user: str = "Madhavan", tz_offset_min: int = 330, claude_json: Path | None = None, projects: Path | None = None) -> None:
        self.file = Path(file)
        self.pc_user = pc_user
        self.tz = timezone(timedelta(minutes=tz_offset_min))
        self.claude_json = claude_json
        self.projects = projects or projects_dir()
        self._files: dict[str, tuple[tuple[int, int], list]] = {}
        self._scan_lock = threading.Lock()
        self.first_token_ts: float | None = self._first_token()
        self.snap_file = self.file.with_name("account_limits.jsonl")
        self._snaps: list[dict] = self._load_snaps()
        self.periods_file = self.file.with_name("token_periods.json")
        self.periods: list[dict] = self._load_periods()
        self.current: dict | None = None
        self._last: dict | None = None
        self._last_written: dict | None = None
        self._samples: list[dict] = self._load()

    def _first_token(self) -> float | None:
        try:
            with open(self.claude_json or claude_json_path(), encoding="utf8") as fh:
                return _iso(str(json.load(fh).get("claudeCodeFirstTokenDate") or ""))
        except (OSError, ValueError, AttributeError):
            return None

    # -- every shared account's live weekly %, one line per change: this is how we know whose token you were using ------------
    def _load_snaps(self) -> list[dict]:
        out: list[dict] = []
        try:
            with open(self.snap_file, encoding="utf8") as fh:
                for line in fh:
                    try:
                        d = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(d, dict) and isinstance(d.get("seven"), dict) and isinstance(d.get("ts"), (int, float)):
                        out.append(d)
        except OSError:
            pass
        return sorted(out, key=lambda d: d["ts"])

    def record_limits(self, live: dict[str, dict], now: float | None = None) -> bool:
        now = now or time.time()
        seven = {k: float((v.get("sevenDay") or {}).get("usedPercent")) for k, v in live.items() if v and (v.get("sevenDay") or {}).get("usedPercent") is not None}
        if not seven:
            return False
        five = {k: float((v.get("fiveHour") or {}).get("usedPercent")) for k, v in live.items() if v and (v.get("fiveHour") or {}).get("usedPercent") is not None}
        five_reset = {k: int((v.get("fiveHour") or {}).get("resetsAt")) for k, v in live.items() if v and (v.get("fiveHour") or {}).get("resetsAt")}
        prev = self._snaps[-1] if self._snaps else None
        if prev and prev["seven"] == seven and prev.get("five") == five and now - prev["ts"] < 900:
            return False
        snap = {"ts": round(now, 1), "seven": seven, "five": five, "fiveReset": five_reset}
        try:
            self.snap_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.snap_file, "a", encoding="utf8") as fh:
                fh.write(json.dumps(snap) + "\n")
        except OSError:
            return False
        self._snaps.append(snap)
        return True

    def _auto_owner(self, msgs: list[tuple[float, float, int]]) -> dict[int, str]:
        """message index -> the shared account whose weekly % rose while it was sent. Quiet stretches wait for the next rise."""
        owner: dict[int, str] = {}
        times = [m[0] for m in msgs]
        pending: list[int] = []
        for a, b in zip(self._snaps, self._snaps[1:]):
            lo, hi = bisect.bisect_right(times, a["ts"]), bisect.bisect_right(times, b["ts"])
            pending.extend(range(lo, hi))
            rise = {k: b["seven"][k] - a["seven"][k] for k in b["seven"] if k in a["seven"] and b["seven"][k] > a["seven"][k]}
            if rise and pending:
                best = max(rise, key=rise.get)
                for i in pending:
                    owner[i] = best
                pending = []
        return owner

    def _load_periods(self) -> list[dict]:
        try:
            with open(self.periods_file, encoding="utf8") as fh:
                return self._clean_periods(json.load(fh))
        except (OSError, ValueError):
            return []

    @staticmethod
    def _clean_periods(raw) -> list[dict]:
        """Which account's token was used on which days: [{from, to, account}], dates as YYYY-MM-DD."""
        out = []
        for p in raw if isinstance(raw, list) else []:
            try:
                a, f, t = str(p["account"]).strip()[:40], str(p["from"])[:10], str(p["to"])[:10]
                datetime.strptime(f, "%Y-%m-%d"), datetime.strptime(t, "%Y-%m-%d")
            except (KeyError, ValueError, TypeError):
                continue
            if a and f <= t:
                out.append({"account": a, "from": f, "to": t})
        return out[:200]

    def set_periods(self, raw) -> list[dict]:
        self.periods = self._clean_periods(raw)
        tmp = str(self.periods_file) + ".tmp"
        with open(tmp, "w", encoding="utf8") as fh:
            json.dump(self.periods, fh)
        os.replace(tmp, self.periods_file)
        return self.periods

    def _load(self) -> list[dict]:
        out: list[dict] = []
        try:
            with open(self.file, encoding="utf8") as fh:
                for line in fh:
                    try:
                        s = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(s, dict) and s.get("email") and isinstance(s.get("ts"), (int, float)):
                        out.append(s)
        except OSError:
            pass
        out.sort(key=lambda s: s["ts"])
        if out:
            self._last_written = out[-1]
        return out

    def sample(self, now: float | None = None) -> bool:
        """Take one reading. Returns True when a new line was recorded."""
        now = now or time.time()
        cur = read_signed_in(self.claude_json)
        self.current = cur
        if cur is None:
            return False
        key = (cur["email"], cur["five"], cur["seven"])
        prev = self._last_written
        if prev and (prev["email"], prev.get("five"), prev.get("seven")) == key and now - prev["ts"] < 1800:
            return False  # nothing changed: only a heartbeat every 30 min so the timeline shows the PC was on
        s = {"ts": round(now, 1), **{k: cur[k] for k in ("email", "name", "five", "seven", "fiveReset", "sevenReset")}}
        try:
            self.file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.file, "a", encoding="utf8") as fh:
                fh.write(json.dumps(s) + "\n")
        except OSError as exc:
            log.warning("could not save the usage sample (%s)", type(exc).__name__)
            return False
        self._samples.append(s)
        self._last_written = s
        return True

    async def run_forever(self, every: float = 60.0) -> None:
        await asyncio.to_thread(self._scan)  # read the logs once now, so the first page load is quick
        while True:
            try:
                self.sample()
            except Exception as exc:  # noqa: BLE001 - a bad read must never stop the sampler
                log.warning("usage sample failed (%s)", type(exc).__name__)
            await asyncio.sleep(every)

    def _day(self, ts: float) -> str:
        return datetime.fromtimestamp(ts, self.tz).strftime("%Y-%m-%d")

    # -- what this PC sent (Claude Code's own logs) ---------------------------------------------------------------------
    def _scan(self) -> list[tuple[float, float, int]]:
        with self._scan_lock:
            return self._scan_unlocked()

    def _scan_unlocked(self) -> list[tuple[float, float, int]]:
        """Every reply Claude gave on this PC: (time, weight, tokens), de-duplicated, oldest first. Files are re-read only when they change."""
        found = 0
        for f in self.projects.rglob("*.jsonl") if self.projects.is_dir() else []:
            try:
                st = f.stat()
            except OSError:
                continue
            sig = (st.st_mtime_ns, st.st_size)
            hit = self._files.get(str(f))
            if hit and hit[0] == sig:
                continue
            msgs: dict[str, tuple[float, float, int]] = {}
            try:
                with open(f, encoding="utf8", errors="ignore") as fh:
                    for line in fh:
                        if '"usage"' not in line:
                            continue
                        try:
                            d = json.loads(line)
                        except ValueError:
                            continue
                        m = d.get("message") if d.get("type") == "assistant" else None
                        u = m.get("usage") if isinstance(m, dict) else None
                        t = _iso(d.get("timestamp"))
                        if not isinstance(u, dict) or t is None:
                            continue
                        key = str(m.get("id") or d.get("requestId") or d.get("uuid"))
                        tok = int(sum(float(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "output_tokens")))
                        w = weight(u)
                        if key not in msgs or w > msgs[key][1]:  # a reply is logged several times while it streams: keep the final one
                            msgs[key] = (t, w, tok)
            except OSError:
                continue
            self._files[str(f)] = (sig, list(msgs.values()))
            found += 1
        seen: dict[tuple[float, float], tuple[float, float, int]] = {}
        for _, rows in self._files.values():
            for r in rows:
                seen[(r[0], r[1])] = r  # the same reply can sit in a resumed session's file too
        return sorted(seen.values())

    def _timeline(self) -> list[tuple[float, str]]:
        """(from when, which account) - each change of the signed-in account. Before the first reading, the first account since its first token."""
        out: list[tuple[float, str]] = []
        for s in self._samples:
            if not out or out[-1][1] != s["email"]:
                out.append((s["ts"], s["email"]))
        if out and self.first_token_ts and self.first_token_ts < out[0][0]:
            out[0] = (self.first_token_ts, out[0][1])
        return out

    def report(self, days: int = 14, now: float | None = None, live: dict[str, dict] | None = None, labels: list[str] | None = None) -> dict:
        """Only things that were really measured:
        - pcDays: what this PC sent each day (Claude Code's logs), all accounts together;
        - per shared account: its live weekly %, and day by day how far that % really rose (recorded every minute since recording began)."""
        now = now or time.time()
        cutoff = self._day(now - days * 86400)
        if self._snaps:  # fresh start: nothing before the day recording began is shown
            cutoff = max(cutoff, self._day(self._snaps[0]["ts"]))

        # 1) this PC's activity per day
        by_day: dict[str, list[tuple[float, float, int]]] = {}
        allmsgs = self._scan()
        mtimes = [m[0] for m in allmsgs]
        for m in allmsgs:
            by_day.setdefault(self._day(m[0]), []).append(m)
        pc_days = []
        for day, rs in by_day.items():
            if day < cutoff:
                continue
            spans: list[list[float]] = []  # a new stretch of work starts after 30 quiet minutes
            active = 0.0
            hours = [0] * 24
            for r in rs:
                hours[datetime.fromtimestamp(r[0], self.tz).hour] += 1
                if spans and r[0] - spans[-1][1] <= 1800:
                    if r[0] - spans[-1][1] <= 600:
                        active += r[0] - spans[-1][1]
                    spans[-1][1] = r[0]
                else:
                    spans.append([r[0], r[0]])
            pc_days.append({"day": day, "messages": len(rs), "tokens": sum(r[2] for r in rs), "activeMin": round(active / 60), "spans": spans, "hours": hours})
        pc_days.sort(key=lambda d: d["day"], reverse=True)

        # 2) each shared account's weekly % as recorded
        series: dict[str, list[tuple[float, float]]] = {}
        for sn in self._snaps:
            for label, pct in sn["seven"].items():
                series.setdefault(label, []).append((sn["ts"], pct))
        names = list(dict.fromkeys([*(labels or []), *(live or {}), *series]))
        cur = self.current
        out = []
        events: list[dict] = []  # every time an account's weekly % really rose: when, which account, by how much
        for label in names:
            pts = series.get(label, [])
            lim = (live or {}).get(label) or {}
            w7, w5 = lim.get("sevenDay") or {}, lim.get("fiveHour") or {}
            mine = bool(cur and (label.lower() in cur["email"].lower() or label.lower() in (cur.get("name") or "").lower()))
            email = cur["email"] if mine and cur else ""
            drows: dict[str, dict] = {}
            prev = None
            for ts, pct in pts:
                day = self._day(ts)
                d = drows.setdefault(day, {"day": day, "start": prev if prev is not None else pct, "end": pct, "rise": 0.0, "since": ts if prev is None else None})
                if prev is not None:
                    d["rise"] += pct - prev if pct >= prev else pct  # a fall is the weekly reset: count from zero
                d["end"] = pct
                prev = pct
            for (t0, p0), (t1, p1) in zip(pts, pts[1:]):
                if p1 > p0 and self._day(t1) >= cutoff:
                    events.append({"ts": t1, "since": t0, "account": full_name(label, email), "from": p0, "to": p1, "rise": round(p1 - p0, 1),
                                   "pcMessages": bisect.bisect_right(mtimes, t1) - bisect.bisect_right(mtimes, t0)})
            dl = sorted((d for d in drows.values() if d["day"] >= cutoff), key=lambda d: d["day"], reverse=True)
            for d in dl:
                d["rise"] = round(d["rise"], 1)
            reset = w7.get("resetsAt")
            # the CURRENT 5-hour window: what was measured inside it, and how much of that rise came while this PC was working
            f5 = None
            wr = w5.get("resetsAt")
            if wr:
                inwin = [(sn["ts"], sn["five"][label]) for sn in self._snaps if label in (sn.get("five") or {}) and (sn.get("fiveReset") or {}).get(label) == wr]
                if inwin:
                    rise_all = rise_pc = 0.0
                    for (t0, p0), (t1, p1) in zip(inwin, inwin[1:]):
                        if p1 > p0:
                            rise_all += p1 - p0
                            if bisect.bisect_right(mtimes, t1) - bisect.bisect_right(mtimes, t0) > 0:
                                rise_pc += p1 - p0
                    f5 = {"windowStart": wr - 5 * 3600, "firstSeen": inwin[0][0], "atFirstSeen": inwin[0][1], "now": inwin[-1][1],
                          "rise": round(rise_all, 1), "risePc": round(rise_pc, 1)}
            out.append({
                "name": full_name(label, email), "email": email, "signedIn": mine, "live": bool(w7),
                "nowSeven": w7.get("usedPercent", pts[-1][1] if pts else None), "nowFive": w5.get("usedPercent"),
                "fiveReset": datetime.fromtimestamp(w5["resetsAt"], timezone.utc).isoformat() if w5.get("resetsAt") else None,
                "five": f5,
                "sevenReset": datetime.fromtimestamp(reset, timezone.utc).isoformat() if reset else None,
                "recordedSince": pts[0][0] if pts else None, "days": dl,
            })
        out.sort(key=lambda a: (not a["signedIn"], a["name"]))
        return {"pcUser": self.pc_user, "now": now, "current": cur["email"] if cur else None,
                "recordingSince": self._snaps[0]["ts"] if self._snaps else None, "pcDays": pc_days, "events": sorted(events, key=lambda e: -e["ts"])[:500], "accounts": out}
