"""Talking to the Team Pulse server (only the shared WORKER_TOKEN is used; it is read from the environment and never printed)."""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from engine import Reporter

URL = os.getenv("TEAMPULSE_URL", "http://localhost:8001").rstrip("/")
TOKEN = os.getenv("WORKER_TOKEN", "")


def call(path: str, body: dict | None = None, method: str = "POST") -> dict[str, Any]:
    req = urllib.request.Request(
        f"{URL}/api/automation/worker/{path}", method=method, data=None if method == "GET" else json.dumps(body or {}).encode(),
        headers={"X-Worker-Token": TOKEN, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=60) as res:
        raw = res.read() or b"{}"
    try:
        return json.loads(raw)
    except ValueError:   # the server (or a proxy in front of it) answered with something that is not JSON: say which call and what, never the token
        raise RuntimeError(f"not JSON from {path.split('?')[0]}: {raw[:60]!r}") from None


def reporter(job_id: str) -> Reporter:
    def event(kind: str, text: str, **meta: str) -> None:
        try:
            call(f"jobs/{job_id}/events", {"kind": kind, "text": text[:4000], "meta": meta or None})
        except (urllib.error.URLError, OSError) as exc:
            print("could not report:", exc, file=sys.stderr)

    def finish(ok: bool, text: str = "") -> None:
        try:
            call(f"jobs/{job_id}/finish", {"ok": ok, "text": text})
        except (urllib.error.URLError, OSError) as exc:
            print("could not finish:", exc, file=sys.stderr)

    def live(prs: list[dict[str, Any]]) -> None:
        try:
            call(f"jobs/{job_id}/live", {"prs": prs})
        except (urllib.error.URLError, OSError) as exc:
            print("could not report the live state:", exc, file=sys.stderr)

    def actions() -> list[dict[str, Any]]:
        try:
            return list(call(f"jobs/{job_id}/pr-actions").get("actions", []))
        except (urllib.error.URLError, OSError):
            return []

    return Reporter(event, finish, live, actions)


def ping(name: str, user: str) -> bool:
    """Tells the server this worker is alive; returns True when the person has pressed Start."""
    return bool(call(f"ping?name={urllib.parse.quote(name)}&user={urllib.parse.quote(user)}").get("enabled"))


def claim(name: str, user: str) -> dict[str, Any] | None:
    return call(f"claim?name={urllib.parse.quote(name)}&who={urllib.parse.quote(user)}").get("job")


def queue(kind: str, text: str, project: str, by: str, meta: dict[str, str]) -> dict[str, Any]:
    return call("jobs", {"kind": kind, "text": text, "project": project, "by": by, "meta": meta})


def job_state(job_id: str) -> str:
    """"working", "cancelled", ...: lets the worker notice that a person cancelled the job on the page."""
    try:
        return str(call(f"jobs/{job_id}", method="GET").get("state", ""))
    except (urllib.error.URLError, OSError):
        return ""


def job_approval(job_id: str) -> str:
    """"yes", "no" or "" (not answered yet) for the question Claude asked before changing a real project. A cancelled job counts as no."""
    try:
        j = call(f"jobs/{job_id}", method="GET")
    except (urllib.error.URLError, OSError):
        return ""
    if j.get("state") == "cancelled":
        return "no"
    return str(j.get("approval", ""))


def job_answer(job_id: str) -> tuple[str, str]:
    """(answer, note): "yes", "no", "changes" (with what to change) or "" while the person has not answered. A cancelled job counts as no."""
    try:
        j = call(f"jobs/{job_id}", method="GET")
    except (urllib.error.URLError, OSError):
        return "", ""
    if j.get("state") == "cancelled":
        return "no", ""
    return str(j.get("approval", "")), str(j.get("approval_note", ""))


def claude_account() -> tuple[str, str]:
    """(name, token) of the shared Claude account the whole app is using. ("", "") when the server has none: the PC's own Claude login is used then."""
    try:
        r = call("claude", method="GET")
        return str(r.get("label", "")), str(r.get("token", ""))
    except (urllib.error.URLError, OSError):
        return "", ""


def claude_limit(label: str) -> tuple[str, str]:
    """Tell the server this account hit its usage limit; it moves the app to a roomier one and returns that one."""
    try:
        r = call(f"claude/limit?label={urllib.parse.quote(label)}")
        return str(r.get("label", "")), str(r.get("token", ""))
    except (urllib.error.URLError, OSError):
        return "", ""
