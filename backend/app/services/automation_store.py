"""Automation jobs and the Micro Management timeline.

A job is something a person asked Claude to build (a PBI with sub-tasks, "I need this feature", "create a repo"). A worker on the
team's own PC claims it, does the coding with git/VS Code, and reports every step here: the prompt it was given, each step, errors, the
commit, the push, the PR and the end. Micro Management shows those events and how long things took.

Kept in its own table (automation_blobs) of the same free Postgres, or in small JSON files without a database. Nothing secret is stored:
the worker never sends tokens or passwords, and text that looks like one is hidden before it is saved.
"""
from __future__ import annotations

import re
import threading
import time
import uuid
from typing import Any

from .radar_store import FileStore, PgStore

KINDS = ("auto", "pbi", "feature", "repo")                      # what the person asked for
EVENT_KINDS = ("start", "prompt", "step", "error", "commit", "push", "pr", "review", "preview", "approval", "done", "note")
STATES = ("queued", "working", "needs_approval", "waiting_review", "done", "failed", "cancelled")
MAX_EVENTS = 400
MAX_TEXT = 4000
SECRET_RE = re.compile(r"(?i)(?:bearer\s+[a-z0-9._~+/=-]{12,}|(?:password|secret|token|pat|api[_-]?key)\s*[:=]\s*\S+|[a-z0-9]{52}|sk-[a-z0-9_-]{16,})")
INDEX = "index"
STAGES = ("Heard", "Planned", "Coding", "PR raised", "Reviewed", "Release PR", "Merged")


def stage_of(job: dict[str, Any]) -> tuple[int, int]:
    """(stage number 0-6, progress percent) worked out from what the worker reported."""
    ev = job.get("events") or []
    text = lambda e: str(e.get("text", ""))  # noqa: E731
    idx = 0
    if any(e["kind"] == "step" and text(e).startswith(("Plan:", "Found PBI", "Created")) for e in ev):
        idx = 1
    commits = sum(1 for e in ev if e["kind"] == "commit")
    if commits or any(e["kind"] == "step" and text(e).startswith("Sub-task #") for e in ev):
        idx = 2
    if any(e["kind"] == "pr" and not text(e).startswith("Release") for e in ev):
        idx = 3
    if any(e["kind"] == "review" and "merged into" in text(e) for e in ev):
        idx = 4
    if any(e["kind"] == "pr" and text(e).startswith("Release") for e in ev):
        idx = 5
    if job["state"] == "done":
        idx = 6
    pct = round(idx * 100 / 6) if idx != 2 else 33
    if idx == 2:
        import re
        n = next((int(m.group(1)) for e in ev for m in [re.search(r"(\d+) sub-tasks", text(e))] if m), max(commits, 1))
        pct = 33 + round(16 * min(1, commits / max(n, 1)))
    return idx, max(pct, 5) if job["state"] != "done" else 100


def is_chat(job: dict[str, Any]) -> bool:
    """True for a spoken sentence that turned out to be only talking: nothing was created or changed, so it is never counted as work."""
    return any(e["kind"] == "done" and str(e.get("text", "")).startswith("That was not a work request") for e in job.get("events", []))


BRANCH_RE = re.compile(r"^Working on branch (\S+) \(from (\S+)\)$")
PR_RE = re.compile(r"^(?:Release pull request|Pull request) !(\d+) (?:development )?into (\S+) ?(?:\((\d+) changed lines\))?")
REPO_URL_RE = re.compile(r"/([^/]+)/_git/([^/]+)/pullrequest/\d+")


def git_info(job: dict[str, Any]) -> dict[str, Any]:
    """Where a job's work lives: the repo, every branch (and the branch it was cut from), its commits and its pull request.
    Worked out from the steps the worker reported, so it also works for jobs that were reported before this view existed."""
    import urllib.parse

    branches: list[dict[str, Any]] = []
    repo = project = ""
    for e in job.get("events", []):
        text, meta = str(e.get("text", "")), e.get("meta") or {}
        m = BRANCH_RE.match(text)
        if m and e["kind"] == "step":
            branches.append({"name": m.group(1), "from": m.group(2), "commits": [], "pr": None})
        elif e["kind"] == "commit" and branches and meta.get("sha"):
            title = re.sub(r"^[0-9a-f]+ ", "", text)
            title = re.sub(r" \(took \d+s\)$", "", title)
            branches[-1]["commits"].append({"sha": str(meta["sha"])[:10], "title": title[:100]})
        elif e["kind"] == "pr" and meta.get("url"):
            p = PR_RE.match(text)
            target = p.group(2) if p else ""
            rv = re.search(r"Reviewers?: (.+?)\.?$", text)
            entry = {"id": int(p.group(1)) if p else 0, "url": meta["url"], "target": target, "lines": int(p.group(3)) if p and p.group(3) else 0,
                     "reviewers": [x.strip() for x in rv.group(1).split(",")] if rv else []}
            holder = next((b for b in branches if b["name"] == meta.get("branch")), None) or (branches[-1] if branches else None)
            if holder is not None and not text.startswith("Release"):
                holder["pr"] = entry
            elif text.startswith("Release"):
                branches.append({"name": "development", "from": "", "commits": [], "pr": {**entry, "release": True}})
            u = REPO_URL_RE.search(urllib.parse.unquote(str(meta["url"])))
            if u:
                project, repo = u.group(1), u.group(2)
    return {"repo": repo, "project": project or job.get("project", ""), "branches": branches}


def hide_secrets(text: Any) -> str:
    return SECRET_RE.sub("[hidden]", str(text or ""))[:MAX_TEXT]


class AutomationStore:
    def __init__(self, store: FileStore | PgStore) -> None:
        self.store = store
        self._lock = threading.RLock()

    # ---- jobs ----
    def create(self, kind: str, text: str, who: str, project: str = "", meta: dict[str, Any] | None = None) -> dict[str, Any]:
        if kind not in KINDS:
            raise ValueError("kind must be pbi, feature or repo")
        text = hide_secrets(text).strip()
        if len(text) < 3:
            raise ValueError("Say what you need.")
        job = {
            "id": uuid.uuid4().hex[:12], "kind": kind, "text": text, "project": project.strip()[:80], "by": who.lower(), "state": "queued",
            "created": time.time(), "started": None, "ended": None, "worker": "", "branch": "", "pr": "", "events": [],
            "meta": {str(k)[:30]: hide_secrets(v)[:200] for k, v in list((meta or {}).items())[:8]},
        }
        with self._lock:
            self.store.put(f"job_{job['id']}", job)
            idx = self.store.get(INDEX) or {"ids": []}
            idx["ids"] = ([job["id"]] + idx["ids"])[:300]
            self.store.put(INDEX, idx)
        return job

    def find_open(self, meta_key: str, meta_value: str) -> dict[str, Any] | None:
        """A job (any state but cancelled) that already carries this meta value, so the watcher never queues the same PBI twice."""
        for jid in (self.store.get(INDEX) or {}).get("ids", []):
            job = self.get(jid)
            if job and job["state"] != "cancelled" and (job.get("meta") or {}).get(meta_key) == meta_value:
                return job
        return None

    def enabled(self, user: str) -> bool:
        """Is Claude allowed to work for this person? Off until they press Start."""
        return bool((self.store.get("switch") or {}).get(user.lower().strip(), False))

    def set_enabled(self, user: str, on: bool) -> None:
        with self._lock:
            sw = self.store.get("switch") or {}
            sw[user.lower().strip()] = bool(on)
            self.store.put("switch", sw)

    def ping(self, name: str, user: str) -> None:
        w = self.store.get("workers") or {}
        w[name[:60]] = {"user": user.lower()[:120], "seen": time.time()}
        self.store.put("workers", w)

    def workers(self) -> list[dict[str, Any]]:
        now = time.time()
        return [{"name": n, "user": v["user"], "online": now - v["seen"] < 90, "seen": v["seen"], "enabled": self.enabled(v["user"])} for n, v in (self.store.get("workers") or {}).items()]

    def get(self, jid: str) -> dict[str, Any] | None:
        return self.store.get(f"job_{re.sub(r'[^a-z0-9]', '', jid.lower())}") if jid else None

    def list(self) -> list[dict[str, Any]]:
        out = []
        for jid in (self.store.get(INDEX) or {}).get("ids", []):
            job = self.get(jid)
            if job:
                idx, pct = stage_of(job)
                out.append({k: v for k, v in job.items() if k != "events"} | {"eventCount": len(job["events"]), "stage": idx, "progress": pct, "lastEvent": job["events"][-1]["text"][:160] if job["events"] else "", "chat": is_chat(job), "git": git_info(job), "live": job.get("live"), "pendingActions": [{"pr": a["pr"], "do": a["do"]} for a in job.get("pr_actions", [])],
                                                                                          "approvalText": job.get("approval_text", "") if job["state"] == "needs_approval" else "",
                                                                                          "approvalKind": job.get("approval_kind", "go") if job["state"] == "needs_approval" else ""})
        return out

    def claim(self, worker: str, who: str = "") -> dict[str, Any] | None:
        """The oldest queued job (for one person, when `who` is given) goes to the worker."""
        with self._lock:
            for jid in reversed((self.store.get(INDEX) or {}).get("ids", [])):
                job = self.get(jid)
                if job and job["state"] == "queued" and (not who or job["by"] == who.lower()):
                    job.update(state="working", started=time.time(), worker=worker[:60])
                    self._event(job, "start", f"Claude started ({worker[:60]})")
                    self.store.put(f"job_{jid}", job)
                    return job
        return None

    def event(self, jid: str, kind: str, text: str, meta: dict[str, Any] | None = None) -> dict[str, Any]:
        if kind not in EVENT_KINDS:
            raise ValueError("unknown event kind")
        with self._lock:
            job = self.get(jid)
            if job is None:
                raise KeyError(jid)
            if job["state"] in ("done", "failed", "cancelled"):
                raise ValueError("That job already ended.")
            self._event(job, kind, text, meta)
            meta = meta or {}
            if kind == "approval":          # in a real project nothing is changed until the person says yes
                job["state"] = "needs_approval"
                job["approval"] = ""
                job["approval_note"] = ""
                job["approval_kind"] = "review" if meta.get("ask") == "review" else "go"     # "review": the work runs on localhost and the person decides about the pull request
                job["approval_text"] = hide_secrets(text)[:900]
            if kind == "pr" and meta.get("url"):
                job["pr"] = str(meta["url"])[:300]
                job["state"] = "waiting_review"
            if meta.get("branch"):
                job["branch"] = str(meta["branch"])[:120]
            if kind == "preview" and str(meta.get("url", "")).startswith("http://localhost:"):
                job["preview"] = {"url": str(meta["url"])[:60], "repo": str(meta.get("repo", ""))[:80], "project": str(meta.get("project", ""))[:80],
                                  "branch": str(meta.get("branch", ""))[:120], "t": time.time()}
            self.store.put(f"job_{jid}", job)
            return job

    def finish(self, jid: str, ok: bool, text: str = "") -> dict[str, Any]:
        with self._lock:
            job = self.get(jid)
            if job is None:
                raise KeyError(jid)
            if job["state"] == "cancelled":   # a person cancelled it: it stays cancelled
                return job
            job["state"] = "done" if ok else "failed"
            job["ended"] = time.time()
            self._event(job, "done" if ok else "error", text or ("Finished" if ok else "Failed"))
            self.store.put(f"job_{jid}", job)
            return job

    def approve(self, jid: str, yes: bool, note: str = "") -> dict[str, Any]:
        """The person answers the question Claude asked before changing a real project. Yes: it goes on. No: the job is cancelled and nothing was changed."""
        with self._lock:
            job = self.get(jid)
            if job is None:
                raise KeyError(jid)
            if job["state"] != "needs_approval":
                raise ValueError("That job is not waiting for an answer.")
            note = note.strip()[:1000]
            if note and not yes and job.get("approval_kind") == "review":      # "change this first": Claude changes the code and asks again
                job.update(approval="changes", approval_note=note, state="working")
                self._event(job, "note", f"You asked for a change: {hide_secrets(note)}")
                self.store.put(f"job_{jid}", job)
                return job
            job["approval"] = "yes" if yes else "no"
            if yes:
                job["state"] = "working"
                self._event(job, "note", "You approved. Claude raises the pull request." if job.get("approval_kind") == "review" else "You approved. Claude starts.")
            else:
                job.update(state="cancelled", ended=time.time())
                self._event(job, "note", "You said no. No pull request was raised." if job.get("approval_kind") == "review" else "You said no. Nothing was changed.")
            self.store.put(f"job_{jid}", job)
            return job

    def retry(self, jid: str, who: str) -> dict[str, Any]:
        """A new job that continues a failed one: the same request, the answer already given (if the person approved it) and the PBI already made."""
        with self._lock:
            old = self.get(jid)
            if old is None:
                raise KeyError(jid)
            if old["state"] not in ("failed", "cancelled") or old["by"] != who.lower():
                raise ValueError("Only your own failed or cancelled request can be retried.")
            meta = {k: v for k, v in (old.get("meta") or {}).items() if k not in ("key",)}
            meta["retry_of"] = jid
            if old.get("approval") == "yes":
                meta["approved"] = "yes"                      # the person already said yes to this very work: it is not asked again
            pbi = next((str(e["meta"]["pbi"]) for e in reversed(old["events"]) if (e.get("meta") or {}).get("pbi", "").isdigit()), "")
            if pbi:
                meta["pbi_hint"] = pbi                        # the PBI Claude already created: reuse it, never make a second one
            return self.create(old["kind"], old["text"], old["by"], old["project"], meta)

    def add_pr_action(self, jid: str, pr: int, do: str, by: str) -> None:
        """An admin asked to accept or decline a pull request; the worker does it in Azure DevOps at its next look."""
        if do not in ("accept", "decline"):
            raise ValueError("Unknown action.")
        with self._lock:
            job = self.get(jid)
            if job is None:
                raise KeyError(jid)
            if pr not in [p["id"] for p in ((job.get("live") or {}).get("prs") or [])]:
                raise ValueError("That pull request is not open.")
            acts = [a for a in job.get("pr_actions", []) if a["pr"] != pr]
            acts.append({"pr": pr, "do": do, "by": by, "at": time.time()})
            job["pr_actions"] = acts
            self._event(job, "note", f"{by} chose to {do} pull request !{pr}. Claude does it in Azure DevOps now.")
            self.store.put(f"job_{jid}", job)

    def take_pr_actions(self, jid: str) -> list[dict[str, Any]]:
        with self._lock:
            job = self.get(jid)
            if job is None or not job.get("pr_actions"):
                return []
            acts, job["pr_actions"] = job["pr_actions"], []
            self.store.put(f"job_{jid}", job)
            return acts

    def set_live(self, jid: str, prs: list[dict[str, Any]]) -> None:
        """The live review state of the job's pull requests, as the worker sees them in Azure DevOps right now."""
        clean = []
        for p in prs[:12]:
            clean.append({
                "id": int(p.get("id", 0)), "source": str(p.get("source", ""))[:120], "target": str(p.get("target", ""))[:120], "url": str(p.get("url", ""))[:300],
                "status": str(p.get("status", ""))[:20], "merge": str(p.get("merge", ""))[:30], "created": float(p.get("created", 0)), "stage": str(p.get("stage", ""))[:10],
                "lines": int(p.get("lines", 0)), "threads": int(p.get("threads", 0)),
                "reviewers": [{"name": str(r.get("name", ""))[:80], "vote": int(r.get("vote", 0)), "required": bool(r.get("required", False))} for r in (p.get("reviewers") or [])[:10]],
            })
        with self._lock:
            job = self.get(jid)
            if job is None:
                raise KeyError(jid)
            job["live"] = {"prs": clean, "at": time.time()}
            self.store.put(f"job_{jid}", job)

    def delete(self, jid: str) -> None:
        """Remove a request from the list (the history on this page only; nothing already made in Azure DevOps or GitHub is touched).
        A request that is being worked on must be cancelled first."""
        with self._lock:
            job = self.get(jid)
            if job is None:
                raise KeyError(jid)
            if job["state"] == "working":
                raise ValueError("Claude is working on this one. Cancel it first, then delete it.")
            idx = self.store.get(INDEX) or {"ids": []}
            idx["ids"] = [i for i in idx.get("ids", []) if i != jid]
            self.store.put(INDEX, idx)
            self.store.delete(f"job_{jid}")

    def cancel(self, jid: str) -> dict[str, Any]:
        with self._lock:
            job = self.get(jid)
            if job is None:
                raise KeyError(jid)
            if job["state"] in ("queued", "working", "waiting_review"):
                job.update(state="cancelled", ended=time.time())
                self._event(job, "note", "Cancelled by a person")
                self.store.put(f"job_{jid}", job)
            return job

    @staticmethod
    def _event(job: dict[str, Any], kind: str, text: str, meta: dict[str, Any] | None = None) -> None:
        ev = {"t": time.time(), "kind": kind, "text": hide_secrets(text)}
        if meta:
            ev["meta"] = {str(k)[:30]: hide_secrets(v)[:300] for k, v in list(meta.items())[:8]}
        job["events"] = (job["events"] + [ev])[-MAX_EVENTS:]

    # ---- Micro Management numbers ----
    def summary(self, start: float | None = None, end: float | None = None, tzo: int = 0) -> dict[str, Any]:
        """The Micro Management numbers for requests asked between `start` and `end` (epoch seconds; default the last 14 days).
        `tzo` is the browser's time-zone offset in minutes (JavaScript getTimezoneOffset), so that a "day" is the person's own day."""
        everything = [self.get(j) for j in (self.store.get(INDEX) or {}).get("ids", [])]
        everything = [j for j in everything if j]
        end = time.time() if end is None else end
        start = end - 13 * 86400 if start is None else start
        jobs = [j for j in everything if start <= j["created"] <= end and not is_chat(j)]   # chat is not work: it is never counted
        done = [j for j in jobs if j["state"] == "done" and j["started"] and j["ended"]]
        seconds = [j["ended"] - j["started"] for j in done]
        errors = sum(1 for j in jobs for e in j["events"] if e["kind"] == "error")
        by_state = {s: sum(1 for j in jobs if j["state"] == s) for s in STATES}
        return {
            "jobs": len(jobs), "byState": by_state, "errors": errors,
            "avgSeconds": round(sum(seconds) / len(seconds)) if seconds else None,
            "slowest": [{"id": j["id"], "text": j["text"][:80], "seconds": round(j["ended"] - j["started"])} for j in sorted(done, key=lambda x: x["started"] - x["ended"])[:5]],
            "commits": sum(1 for j in jobs for e in j["events"] if e["kind"] == "commit"),
            "pushes": sum(1 for j in jobs for e in j["events"] if e["kind"] == "push"),
            "prs": sum(1 for j in jobs for e in j["events"] if e["kind"] == "pr"),
            "perPerson": self._per_person(jobs),
            "reviewWaitSeconds": self._review_wait(jobs),
            "workers": self.workers(),
            "previews": [{"id": j["id"], "text": j["text"][:120], "by": j["by"], "pr": j["pr"], "state": j["state"], **j["preview"]}
                         for j in sorted((x for x in jobs if x.get("preview")), key=lambda x: -x["preview"]["t"])][:12],
            "stages": self._stage_counts(jobs),
            "daily": self._daily(jobs, start, end, tzo),
            "feed": self._feed(jobs),
            "range": {"start": start, "end": end}, "serverTime": time.time(),
            "openPrs": [{"job": j["id"], "text": j["text"][:100], "by": j["by"], "state": j["state"], "at": j["live"]["at"], "prs": j["live"]["prs"], "pending": [x["pr"] for x in j.get("pr_actions", [])]}
                        for j in everything if j.get("live") and any(p["status"] == "active" for p in j["live"]["prs"]) and j["state"] not in ("cancelled", "failed")][:8],
            "now": [{"id": j["id"], "text": j["text"][:100], "progress": stage_of(j)[1], "stage": stage_of(j)[0], "started": j["started"], "last": j["events"][-1]["text"][:140] if j["events"] else "",
                     "branch": (git_info(j)["branches"] or [{"name": ""}])[-1]["name"]}
                    for j in everything if j["state"] == "working"][:4],
        }

    @staticmethod
    def _stage_counts(jobs: list[dict[str, Any]]) -> list[int]:
        counts = [0] * len(STAGES)
        for j in jobs:
            if j["state"] not in ("cancelled", "failed"):
                counts[stage_of(j)[0]] += 1
        return counts

    @staticmethod
    def _daily(jobs: list[dict[str, Any]], start: float, end: float, tzo: int = 0) -> list[dict[str, Any]]:
        """Requests asked, finished and failed per day from `start` to `end` (at most 92 days, oldest first). `day` is the local midnight, in epoch seconds."""
        day, shift = 86400, tzo * 60
        first = int((start - shift) // day)
        last = int((end - shift) // day)
        first = max(first, last - 91)
        rows = {d: {"day": d * day + shift, "asked": 0, "done": 0, "failed": 0} for d in range(first, last + 1)}
        for j in jobs:
            d = int((j["created"] - shift) // day)
            if d in rows:
                rows[d]["asked"] += 1
            e = int(((j["ended"] or 0) - shift) // day)
            if j["state"] == "done" and e in rows:
                rows[e]["done"] += 1
            if j["state"] == "failed" and e in rows:
                rows[e]["failed"] += 1
        return list(rows.values())

    @staticmethod
    def _feed(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The 14 newest events across all jobs (a live activity stream)."""
        items = [{"job": j["id"], "what": j["text"][:70], "t": e["t"], "kind": e["kind"], "text": e["text"][:160]} for j in jobs for e in j["events"] if e["kind"] != "prompt"]
        return sorted(items, key=lambda x: -x["t"])[:14]

    @staticmethod
    def _per_person(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for j in jobs:
            row = out.setdefault(j["by"], {"who": j["by"], "jobs": 0, "done": 0, "failed": 0})
            row["jobs"] += 1
            row["done"] += j["state"] == "done"
            row["failed"] += j["state"] == "failed"
        return sorted(out.values(), key=lambda r: -r["jobs"])

    @staticmethod
    def _review_wait(jobs: list[dict[str, Any]]) -> int | None:
        """Average seconds a pull request waited for its review (the worker reports it when a PR is approved and merged)."""
        waits = [float(e["meta"]["waited"]) for j in jobs for e in j["events"] if e["kind"] == "review" and (e.get("meta") or {}).get("waited", "").replace(".", "", 1).isdigit()]
        return round(sum(waits) / len(waits)) if waits else None
