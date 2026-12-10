"""Claude as the developer of a Team Reviews project.

When a project's person is "Claude", TeamPulse does not wait for a human. It hands the work items to the Automation worker on the team PC one at a time
(the worker creates the sub-tasks, a feature branch, the code, and a pull request), TeamPulse reviews that work the way it reviews a person's, writes
what is missing as a comment on Claude's pull request (the worker answers it), and approves and merges when the review is clean. When every task
is merged to main, the worker copies main to GitHub and deploys it to Render (free plan).
"""
from __future__ import annotations

import hashlib
import logging
import re
from typing import Any

import httpx

log = logging.getLogger("pr_assistant.claude_dev")

import os

AGENTS = int(os.getenv("TEAMPULSE_AGENTS", "4"))   # how many PBIs are built at the same time (one per worker agent on the team PC)
FREE_MERGE = os.getenv("TEAMPULSE_FREE_MERGE", "1") != "0"   # the admin's decision for now: Claude's own pull requests are merged by TeamPulse without a review gate, so the worker can finish
ORG = "dteksoftware"
PROJECT = "Lawyer AI"


class JobQueue:
    """The Automation job queue (on the live server; the worker on the team PC picks jobs up from there)."""

    def __init__(self, http: httpx.AsyncClient, base_url: str, token: str) -> None:
        self._http, self._base, self._token = http, base_url.rstrip("/"), token

    async def create(self, kind: str, text: str, project: str, by: str, meta: dict[str, Any]) -> dict[str, Any]:
        res = await self._http.post(f"{self._base}/api/automation/worker/jobs", headers={"X-Worker-Token": self._token},
                                    json={"kind": kind, "text": text, "project": project, "by": by, "meta": meta}, timeout=30)
        res.raise_for_status()
        return res.json()

    async def finish(self, jid: str, text: str) -> None:
        """Marks a job that can never finish (the worker was cut off) as failed, so it is not stuck on 'working' for ever."""
        res = await self._http.post(f"{self._base}/api/automation/worker/jobs/{jid}/finish", headers={"X-Worker-Token": self._token}, json={"ok": False, "text": text}, timeout=30)
        res.raise_for_status()

    async def get(self, jid: str) -> dict[str, Any]:
        res = await self._http.get(f"{self._base}/api/automation/worker/jobs/{jid}", headers={"X-Worker-Token": self._token}, timeout=30)
        res.raise_for_status()
        return res.json()


def branch_name(ref: str) -> str:
    """The integration branch is called development everywhere (the worker and TeamPulse both use it); an old 'develop' ref is read as development."""
    b = (ref or "").removeprefix("refs/heads/")
    return "development" if b == "develop" else b


class ClaudeDevMixin:
    """Mixed into TeamReview: needs self.apps, self._app(), self.client, self.live, self.save(), self.plan_items(), self._deliver(), MANAGER."""

    jobs: JobQueue | None = None
    _my_id: str = ""

    def is_ai(self, app: str) -> bool:
        return bool((self.apps.get(app) or {}).get("ai"))

    def _cl(self, app: str) -> dict[str, Any]:
        return self._app(app).setdefault("claude", {"jobs": {}, "commented": [], "approved": [], "deploy": ""})  # type: ignore[attr-defined]

    # -- 1. hand the next work item to the worker (one at a time, in order) --------------------------------------------
    async def claude_drive(self, app: str) -> dict[str, Any]:
        if not (self.is_ai(app) and self.live and self.jobs):  # type: ignore[attr-defined]
            return {"app": app, "queued": None, "reason": "not live, not a Claude project, or no job queue"}
        st, cl = self._app(app), self._cl(app)  # type: ignore[attr-defined]
        await self.claude_reset(app)
        if FREE_MERGE:
            await self.claude_free_merge(app)   # no review gate: the worker's pull requests are merged as they come
        else:
            await self.claude_refix(app)
        for b in list((cl.get("clean") or {}).keys()):   # a branch that reviewed clean is merged as soon as its pull request exists, whatever a later review of another branch said
            got = await self.claude_ask(app, b, "development")
            if got in ("merged", "already-asked"):
                cl["clean"].pop(b, None)
                self.save()  # type: ignore[attr-defined]
        for tid, rec in list((st.get("tasks") or {}).items()):   # a clean review whose pull request did not exist yet: ask the admin as soon as it does
            if rec.get("stage") == "may-pr-develop" and rec.get("status") == "DONE":
                b = rec.get("branch") or ((st.get("scores") or [{}])[-1].get("branch") or "")   # no branch noted: the latest review is the one that made it DONE
                if b and not self.must_fix(st.get("last") or {}):
                    await self.claude_ask(app, branch_name(b), "development")
        plan = self.plan_items(app)  # type: ignore[attr-defined]

        def is_complete(it2: dict[str, Any]) -> bool:
            it_rec = st["items"].get(str(it2["n"])) or {}
            return (st.get("tasks", {}).get(str(it_rec.get("id"))) or {}).get("stage") == "complete"
        active, started = 0, []
        for it in plan:
            n = str(it["n"])
            item = st["items"].get(n) or {}
            if not item.get("id"):
                return {"app": app, "queued": None, "reason": "the work items are not created yet"}
            if is_complete(it):
                continue
            if cl["jobs"].get(n):  # this one is already with an agent
                if await self._job_dead(app, n):
                    cl["jobs"].pop(n, None)   # the job failed or was cut off: it is sent again below
                else:
                    active += 1
                    continue
            if active >= AGENTS:   # every agent has a PBI
                break
            if it["n"] >= 7 and any(not is_complete(x) for x in plan if x["n"] < it["n"]):   # tests and the demo come last: they need the rest to be on main
                continue
            left = self.hours_left(app)  # type: ignore[attr-defined]
            clock = f"\nTime: the admin gave this project {self.apps[app].get('hours')} hours in all and {max(left, 0)} hours are left. Finish this item well inside that time; keep it small and working." if left is not None else ""
            spec = (self.apps[app].get("specText") or "")[:2500]  # type: ignore[attr-defined]
            text = (f"Work on PBI #{item['id']}: {item['title']}. Repository: {self.apps[app]['repo']} (project {PROJECT}). "  # type: ignore[attr-defined]
                    f"Acceptance: {it['acceptance']}\nCreate its sub-tasks, build it on a feature branch named feature/{item['id']}-<short-name>, and open a pull request into development.\n"
                    f"{clock}\nProject spec:\n{spec}")[:3000]
            job = await self.jobs.create("pbi", text, PROJECT, self._by(), {"pbi": str(item["id"]), "own": "yes", "repo": self.apps[app]["repo"], "key": f"{PROJECT}:{item['id']}:teampulse" + (f":{cl['gen']}" if cl.get("gen") else "") + (f":r{cl.get('attempts', {}).get(n, 0) + cl.get('restarts', {}).get(n, 0)}" if cl.get("attempts", {}).get(n, 0) + cl.get("restarts", {}).get(n, 0) else ""), "approved": "yes", "gen": str(cl.get("gen") or "")})
            cl["jobs"][n] = job.get("id", "")
            self.save()  # type: ignore[attr-defined]
            active += 1
            started.append(item["id"])
        if started:
            return {"app": app, "queued": started[0], "started": started}
        return {"app": app, "queued": None, "reason": "every task is complete" if active == 0 else f"{active} PBIs are with the agents"}

    async def claude_reset(self, app: str) -> bool:
        """One time, for a project that already has a tangle of old branches: forget the old scores, tasks, fix jobs and approvals, close the open jobs, and start the build again on fresh branches (a new generation tag in the branch name). The old pull requests are abandoned by hand beforehand; nothing is deleted in Azure."""
        st, cl = self._app(app), self._cl(app)  # type: ignore[attr-defined]
        if cl.get("reset") or not st.get("scores"):
            return False
        if any(r.get("stage") in ("may-pr-develop", "in-develop", "may-pr-main", "complete") or r.get("status") == "DONE" for r in (st.get("tasks") or {}).values()):
            cl["reset"] = "not-needed"   # a clean review exists: the work is going to merge, so nothing is wiped
            self.save()  # type: ignore[attr-defined]
            return False
        for jid in [*(cl.get("fixmeta") or {}).keys(), *(cl.get("jobs") or {}).values()]:
            if jid and self.jobs:  # type: ignore[attr-defined]
                try:
                    await self.jobs.finish(jid, "Closed: the project was restarted on fresh branches.")  # type: ignore[union-attr]
                except Exception:  # noqa: BLE001 - already finished
                    pass
        st["scores"], st["tasks"] = [], {}   # the sub-tasks already made in Azure stay (nothing is deleted)
        cl["jobs"], cl["fixmeta"], cl["fixes"], cl["fixfilled"] = {}, {}, [], True
        cl["pending"], cl["approved"], cl["attempts"], cl["restarts"] = {}, [], {}, {}
        for k in [k for k in cl if k.startswith("gave_up_")]:
            cl.pop(k, None)
        cl["gen"], cl["reset"] = "v2", "v2"
        self.save()  # type: ignore[attr-defined]
        return True

    async def claude_restart(self, app: str) -> dict[str, Any]:
        """The admin pressed Restart: every job still open for an unfinished item is closed as failed, the retry counters are cleared, and the next work item is sent again now."""
        if not self.is_ai(app):
            return {"app": app, "restarted": False}
        st, cl = self._app(app), self._cl(app)  # type: ignore[attr-defined]
        closed = 0
        for it in self.plan_items(app):  # type: ignore[attr-defined]
            n = str(it["n"])
            item = st["items"].get(n) or {}
            if (st.get("tasks", {}).get(str(item.get("id"))) or {}).get("stage") == "complete":
                continue
            jid = cl["jobs"].pop(n, None)
            if jid:
                cl.setdefault("restarts", {})[n] = int(cl.get("restarts", {}).get(n, 0)) + 1   # a new job key: the server would otherwise answer "duplicate" with the old job
            if jid and self.jobs:
                try:
                    await self.jobs.finish(jid, "Restarted by the admin from TeamPulse.")
                except Exception:  # noqa: BLE001 - already finished or the server is asleep
                    pass
                closed += 1
        cl["attempts"] = {}
        for k in [k for k in cl if k.startswith("gave_up_")]:
            cl.pop(k, None)
        self.save()  # type: ignore[attr-defined]
        out = await self.claude_drive(app)
        return {"app": app, "restarted": True, "closed": closed, **out}

    STALE_SECONDS = 2400    # a working job with no step for 40 minutes was cut off (a coding step is at most 25 minutes)

    async def _job_dead(self, app: str, n: str) -> bool:
        """True when the job TeamPulse gave the worker for item n has failed, was cancelled, or is stuck (the PC was turned off). It is then sent again, up to 3 times."""
        import time
        cl = self._cl(app)
        try:
            job = await self.jobs.get(cl["jobs"][n])  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001 - server asleep or busy: try again at the next check
            return False
        events = job.get("events") or []
        last = max([float(e.get("t") or 0) for e in events] + [float(job.get("created") or 0)])
        state = job.get("state")
        stale = state in ("working", "queued") and last and time.time() - last > self.STALE_SECONDS
        if not (state in ("failed", "cancelled") or stale):
            return False
        tries = cl.setdefault("attempts", {})
        if int(tries.get(n, 0)) >= 6:
            if not cl.get("gave_up_" + n):
                from .team_review import MANAGER
                why = next((str(e.get("text", "")) for e in reversed(events) if e.get("kind") in ("error", "done")), state)
                await self._deliver("approval", app, f"[TeamPulse] {app}: Claude's worker could not finish item {n}",  # type: ignore[attr-defined]
                                    f"<p>The worker tried 3 times and did not finish item {n} of <b>{app}</b>.</p><p>Last message: {why[:300]}</p><p>Please look at the Automation tab.</p>", [MANAGER], force=True)
                cl["gave_up_" + n] = True
                self.save()  # type: ignore[attr-defined]
            return False   # stays with the failed job: nothing new starts
        tries[n] = int(tries.get(n, 0)) + 1
        if stale:
            try:
                await self.jobs.finish(cl["jobs"][n], "TeamPulse: this job was cut off (the PC was off), so it is sent again.")  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                pass
        self.save()  # type: ignore[attr-defined]
        return True

    def _by(self) -> str:
        from .team_review import MANAGER
        return MANAGER

    # -- 2. what is missing goes to Claude as a comment on its own pull request ------------------------------------------
    async def _active_pr(self, app: str, src: str, tgt: str) -> dict[str, Any] | None:
        try:
            prs = await self.client.list_pull_requests(ORG, PROJECT, self.apps[app]["repo"], "active")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            return None
        for p in prs:
            if branch_name(p.get("sourceRefName", "")) == branch_name(src) and branch_name(p.get("targetRefName", "")) == branch_name(tgt):
                return p
        return None

    @staticmethod
    def must_fix(res: dict[str, Any]) -> list[str]:
        out = []
        for f in res.get("findings") or []:
            if isinstance(f, dict) and f.get("status") in ("MISMATCH", "MISSING", "EXTRA") and f.get("since") != "fixed" and f.get("severity") == "High":   # only a real (High) problem blocks the merge: Medium and Low are notes
                out.append(f"[{f.get('severity')}] {f.get('file') or f.get('area') or ''}: the spec says {f.get('spec', '')}; the code {f.get('code', '')}. Required: {f.get('fix', '')}".strip())
        if str(res.get("taskStatus", "")).upper() != "DONE":   # a review that says DONE is not held back by a leftover note
            out += [f"Still needed: {x}" for x in (res.get("taskRemaining") or []) if isinstance(x, str)]
        return out[:12]

    async def claude_feedback(self, app: str, branch: str, res: dict[str, Any]) -> str:
        """Posts the requirements that are not met as a comment on Claude's pull request. Returns what happened."""
        todo = self.must_fix(res)
        if not todo:
            return "clean"
        pr = await self._active_pr(app, branch, "development")
        if pr is None:
            return "no-pr"
        text = "TeamPulse review: these requirements are not met yet.\n" + "\n".join(f"- {t}" for t in todo)
        digest = hashlib.sha1(text.encode()).hexdigest()[:12]
        cl = self._cl(app)
        if digest in cl["commented"]:
            return "already-sent"
        await self.client.comment_pull_request(ORG, PROJECT, self.apps[app]["repo"], int(pr["pullRequestId"]), text)  # type: ignore[attr-defined]
        cl["commented"] = [*cl["commented"], digest][-100:]
        self.save()  # type: ignore[attr-defined]
        return "commented"

    # -- 2b. TeamPulse's own bug-fix sub-tasks go to the worker, like a developer's ----------------------------------------
    async def claude_fix(self, app: str, branch: str, task: dict[str, Any] | None, subs: list[dict[str, Any]]) -> None:
        new = [str(s["id"]) for s in subs if s.get("new")]
        if not (new and task and self.jobs and self.live):
            return
        cl = self._cl(app)
        text = f"Fix the TeamPulse sub-tasks {', '.join(new)} of PBI #{task['id']} on the branch {branch_name(branch)} of {self.apps[app]['repo']} (project {PROJECT}), then update its pull request into development."
        meta = {"pbi": str(task["id"]), "tasks": ",".join(new), "own": "yes", "repo": self.apps[app]["repo"], "key": f"{PROJECT}:{task['id']}:fix:{new[0]}", "approved": "yes", "fixbranch": branch_name(branch)}   # the worker continues THIS branch and its pull request
        job = await self.jobs.create("pbi", text, PROJECT, self._by(), meta)
        cl.setdefault("fixes", []).append(job.get("id", ""))
        cl.setdefault("fixmeta", {})[job.get("id", "")] = {"text": text, "meta": meta, "tries": 0}   # kept so that a fix job that failed or was cut off is sent again
        self.save()  # type: ignore[attr-defined]

    async def claude_refix(self, app: str) -> int:
        """A bug-fix job that failed, was cancelled or was cut off is sent again (up to 3 times), so Claude's fixes are never silently dropped. Returns how many were re-sent."""
        import time
        cl = self._cl(app)  # type: ignore[attr-defined]
        meta_all, sent = cl.get("fixmeta") or {}, 0
        if not cl.get("fixfilled"):   # one time: the bug-fix jobs sent before this existed are taken over too
            for jid in (cl.get("fixes") or [])[-12:]:
                if not jid or jid in meta_all:
                    continue
                try:
                    old = await self.jobs.get(jid)  # type: ignore[union-attr]
                except Exception:  # noqa: BLE001
                    continue
                if old.get("text") and (old.get("meta") or {}).get("key"):
                    meta_all[jid] = {"text": old["text"], "meta": dict(old["meta"]), "tries": 0}
            cl["fixfilled"] = True
        for jid, rec in list(meta_all.items()):
            if not jid:
                meta_all.pop(jid, None)
                continue
            try:
                job = await self.jobs.get(jid)  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001 - server asleep: next check
                continue
            state = job.get("state")
            events = job.get("events") or []
            last = max([float(e.get("t") or 0) for e in events] + [float(job.get("created") or 0)])
            stale = state in ("working", "queued") and last and time.time() - last > self.STALE_SECONDS
            if state not in ("failed", "cancelled") and not stale:
                if state not in ("working", "queued"):
                    meta_all.pop(jid, None)   # finished: nothing more to do
                continue
            meta_all.pop(jid, None)
            if int(rec.get("tries", 0)) >= 6:
                continue
            if stale:
                try:
                    await self.jobs.finish(jid, "TeamPulse: this job was cut off, so it is sent again.")  # type: ignore[union-attr]
                except Exception:  # noqa: BLE001
                    pass
            n = int(rec.get("tries", 0)) + 1
            import re as _re
            found = _re.search(r"on the branch (\S+) of ", rec["text"])
            base = {**rec["meta"], **({"fixbranch": found.group(1)} if found and not rec["meta"].get("fixbranch") else {})}
            meta = {**base, "key": f"{rec['meta']['key']}:r{n}"}
            new = await self.jobs.create("pbi", rec["text"], PROJECT, self._by(), meta)  # type: ignore[union-attr]
            meta_all[new.get("id", "")] = {"text": rec["text"], "meta": {k: v for k, v in base.items()}, "tries": n}
            sent += 1
        cl["fixmeta"] = meta_all
        if sent:
            self.save()  # type: ignore[attr-defined]
        return sent

    # -- 3. a clean review: the admin is asked, and merges with one click --------------------------------------------------
    async def claude_ask(self, app: str, src: str, tgt: str, quiet: bool = False) -> str:
        """The admin gave TeamPulse full control over Claude's pull requests: a clean pull request is approved and merged here, and the admin gets a note."""
        pr = await self._active_pr(app, src, tgt)
        if pr is None:
            return "no-pr"
        cl, pid = self._cl(app), int(pr["pullRequestId"])
        if pid in cl["approved"]:
            return "already-asked"
        r = await self.claude_merge(app, src, tgt)
        if r == "merged" and not quiet:
            from .team_review import MANAGER
            await self._deliver("approval", app, f"[TeamPulse] {app}: pull request !{pid} approved and merged",  # type: ignore[attr-defined]
                                f"<p>TeamPulse reviewed Claude's pull request <b>!{pid}</b> ({branch_name(src)} to {branch_name(tgt)}), found it clean, approved it and merged it. Nothing is needed from you.</p>", [MANAGER], force=True)
        return "merged" if r == "merged" else r

    async def claude_free_merge(self, app: str) -> int:
        """Merges Claude's active pull requests in order: feature branches into development first, then development into main. A part that sits on top of another part
        is moved to development as soon as its base is merged (no waiting for the worker), and merged in the same pass. Returns how many were merged."""
        repo, merged = self.apps[app]["repo"], 0  # type: ignore[attr-defined]
        for _round in range(14):   # one round per level of the stack
            try:
                prs = await self.client.list_pull_requests(ORG, PROJECT, repo, "active")  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001 - Azure is not reachable right now: the next check
                return merged
            rows = [(branch_name(p.get("sourceRefName", "")), branch_name(p.get("targetRefName", "")), p) for p in prs]
            sources = {s for s, _t, _p in rows}
            for src, tgt, p in rows:   # the base is gone (merged): this part now targets development
                if src.startswith("feature/") and tgt.startswith("feature/") and tgt not in sources:
                    try:
                        await self.client.set_pull_request_target(ORG, PROJECT, repo, int(p["pullRequestId"]), "development")  # type: ignore[attr-defined]
                    except Exception:  # noqa: BLE001
                        pass
            features_left = any(src.startswith("feature/") for src, _t, _p in rows)   # the release to main waits until every feature part is in development
            ready = sorted((0 if tgt == "development" else 1, int(p["pullRequestId"]), src, tgt) for src, tgt, p in rows
                           if (src.startswith("feature/") and tgt == "development") or (src == "development" and tgt == "main" and not features_left))
            progressed = False
            cl = self._cl(app)  # type: ignore[attr-defined]
            clean = {int(p["pullRequestId"]) for _s, _t, p in rows if str(p.get("mergeStatus", "")) == "succeeded"}
            for _k, pid, src, tgt in ready:
                if pid in clean and pid in cl["approved"]:   # it was approved while it still had conflicts and did not complete: complete it again now that it can
                    cl["approved"] = [x for x in cl["approved"] if x != pid]
                if await self.claude_ask(app, src, tgt, quiet=True) == "merged":
                    merged += 1
                    progressed = True
            if not progressed and not any(src.startswith("feature/") and tgt.startswith("feature/") and tgt not in sources for src, tgt, _p in rows):
                break
        return merged

    async def claude_approve(self, app: str, pid: int) -> str:
        """The admin said yes: approve and merge that pull request."""
        p = (self._cl(app).get("pending") or {}).get(str(pid))
        if not p:
            return "unknown"
        r = await self.claude_merge(app, p["src"], p["tgt"])
        if r in ("merged", "needs-manager"):
            self._cl(app)["pending"].pop(str(pid), None)
            self.save()  # type: ignore[attr-defined]
        return r

    # -- 3b. approve and merge when the review is clean ---------------------------------------------------------------------
    async def claude_merge(self, app: str, src: str, tgt: str) -> str:
        """Approves and merges the active pull request src -> tgt. Returns merged | no-pr | needs-manager (and the manager is mailed)."""
        pr = await self._active_pr(app, src, tgt)
        if pr is None:
            return "no-pr"
        cl = self._cl(app)
        pid = int(pr["pullRequestId"])
        if pid in cl["approved"]:
            return "already"
        repo = self.apps[app]["repo"]  # type: ignore[attr-defined]
        try:
            if not self._my_id:
                self._my_id = await self.client.my_identity_id(ORG)  # type: ignore[attr-defined]
            await self.client.vote_pull_request(ORG, PROJECT, repo, pid, self._my_id, 10)  # type: ignore[attr-defined]
            await self.client.complete_pull_request(ORG, PROJECT, repo, pid, (pr.get("lastMergeSourceCommit") or {}).get("commitId", ""))  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001 - e.g. the repo policy does not let the author approve, or a conflict
            from .team_review import MANAGER
            msg = getattr(exc, "message", None) or str(exc)
            await self._deliver("approval", app, f"[TeamPulse] {app}: pull request !{pid} needs you",  # type: ignore[attr-defined]
                                f"<p>TeamPulse reviewed Claude's pull request <b>!{pid}</b> ({src} to {tgt}) and found it clean, but could not merge it: {msg}</p>"
                                "<p>Please approve and complete it in Azure DevOps.</p>", [MANAGER], force=True)
            cl["approved"] = [*cl["approved"], pid][-100:]
            self.save()  # type: ignore[attr-defined]
            return "needs-manager"
        cl["approved"] = [*cl["approved"], pid][-100:]
        self.save()  # type: ignore[attr-defined]
        return "merged"

    # -- 4. when everything is on main: copy to GitHub and deploy to Render ------------------------------------------------
    async def claude_deploy(self, app: str) -> dict[str, Any]:
        if not (self.is_ai(app) and self.live and self.jobs):  # type: ignore[attr-defined]
            return {"app": app, "deploy": None}
        st, cl = self._app(app), self._cl(app)  # type: ignore[attr-defined]
        plan = self.plan_items(app)  # type: ignore[attr-defined]
        done = all((st.get("tasks", {}).get(str((st["items"].get(str(p["n"])) or {}).get("id"))) or {}).get("stage") == "complete" for p in plan)
        if cl.get("deploy") and cl["deploy"] != "queued" and plan and done and int(cl.get("deploy_tries", 0)) < 20:   # a deploy that failed is tried again (up to twenty times): a timeout or a blip must not end the project
            try:
                last = await self.jobs.get(cl["deploy"])  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                last = {}
            if last.get("state") == "failed":
                cl["deploy_tries"] = int(cl.get("deploy_tries", 0)) + 1
                cl["deploy"], cl["deploy_mailed"] = "", False
                self.save()  # type: ignore[attr-defined]
        if not plan or not done or cl.get("deploy"):
            return {"app": app, "deploy": cl.get("deploy") or None}
        job = await self.jobs.create("auto", f"Deploy {app} to Render", PROJECT, self._by(),
                                     {"ship": "mirror", "repo": self.apps[app]["repo"], "app": re.sub(r"[^A-Za-z0-9-]+", "-", app).strip("-").lower(),  # type: ignore[attr-defined]
                                      "key": f"{PROJECT}:{app}:deploy" + (f":r{cl['deploy_tries']}" if cl.get("deploy_tries") else ""), "approved": "yes"})
        cl["deploy"] = job.get("id", "queued")
        self.save()  # type: ignore[attr-defined]
        return {"app": app, "deploy": cl["deploy"]}

    async def claude_deploy_mail(self, app: str) -> str:
        """When the worker has copied main to GitHub and deployed it (or failed), the admin gets one mail with the links."""
        cl = self._cl(app)
        jid = cl.get("deploy")
        if not (jid and self.jobs and not cl.get("deploy_mailed")):  # type: ignore[attr-defined]
            return "nothing"
        try:
            job = await self.jobs.get(jid)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            return "unreachable"
        if job.get("state") not in ("done", "failed"):
            return "running"
        urls = [str((e.get("meta") or {}).get("url", "")) for e in job.get("events", []) if (e.get("meta") or {}).get("url")]
        apk = next((u for u in urls if "/releases" in u), "")
        git = next((u for u in urls if "github.com" in u and "/releases" not in u), "")
        live = next((u for u in reversed(urls) if "github.com" not in u), "")
        last = next((e.get("text", "") for e in reversed(job.get("events", [])) if e.get("kind") in ("done", "error")), "")
        import html as _h
        from .team_review import MANAGER
        link = lambda u: f'<a href="{_h.escape(u)}">{_h.escape(u)}</a>'  # noqa: E731
        if job["state"] == "done":
            body = (f"<p>Claude's work on <b>{_h.escape(app)}</b> is merged, copied to GitHub and deployed on Render (free plan).</p>"
                    + (f"<p>GitHub: {link(git)}</p>" if git else "") + (f"<p>Live app: {link(live)}</p>" if live else "") + (f"<p>Android APK (download on the phone): {link(apk)}</p>" if apk else "") + f"<p>{_h.escape(last)}</p>")
            subject = f"[TeamPulse] {app}: deployed"
        else:
            body = f"<p>Copying <b>{_h.escape(app)}</b> to GitHub and deploying it did not work.</p><p>{_h.escape(last)}</p>" + (f"<p>GitHub: {link(git)}</p>" if git else "")
            subject = f"[TeamPulse] {app}: deploy failed"
        await self._deliver("approval", app, subject, body, [MANAGER], force=True)  # type: ignore[attr-defined]
        cl["deploy_mailed"] = True
        cl["links"] = {"state": job["state"], "github": git, "live": live, "apk": apk, "note": last[:300], "id": str(jid)}   # the Team Reviews page shows them in a pop-up
        self.save()  # type: ignore[attr-defined]
        return job["state"]

    async def claude_clock(self, app: str) -> str:
        """Hours the admin gave Claude: one mail when 75% is used and work remains, one when the hours are over."""
        left, total = self.hours_left(app), float(self.apps[app].get("hours") or 0)  # type: ignore[attr-defined]
        if left is None or total <= 0 or not self.live:  # type: ignore[attr-defined]
            return "no-clock"
        st, cl = self._app(app), self._cl(app)  # type: ignore[attr-defined]
        plan = self.plan_items(app)  # type: ignore[attr-defined]
        done = bool(plan) and all((st.get("tasks", {}).get(str((st["items"].get(str(p["n"])) or {}).get("id"))) or {}).get("stage") == "complete" for p in plan)
        if done:
            return "finished"
        flag = "over" if left <= 0 else "low" if left <= total * 0.25 else ""
        if not flag or cl.get("clock_" + flag):
            return flag or "ok"
        from .team_review import MANAGER
        todo = [str(st["items"][str(p["n"])].get("title")) for p in plan if str(p["n"]) in st["items"] and (st.get("tasks", {}).get(str(st["items"][str(p["n"])].get("id"))) or {}).get("stage") != "complete"]
        msg = (f"<p>Claude has used all {total:g} hours given for <b>{app}</b> and is not finished.</p>" if flag == "over"
               else f"<p>Claude has about <b>{left:g} of {total:g} hours</b> left on <b>{app}</b> and is not finished.</p>")
        await self._deliver("approval", app, f"[TeamPulse] {app}: Claude's hours are {'over' if flag == 'over' else 'running low'}",  # type: ignore[attr-defined]
                            msg + "<p>Not complete yet:</p><ul>" + "".join(f"<li>{t}</li>" for t in todo[:15]) + "</ul>", [MANAGER], force=True)
        cl["clock_" + flag] = True
        self.save()  # type: ignore[attr-defined]
        return flag
