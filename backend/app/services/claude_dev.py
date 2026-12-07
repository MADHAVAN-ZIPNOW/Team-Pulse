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
        for it in self.plan_items(app):  # type: ignore[attr-defined]
            n = str(it["n"])
            item = st["items"].get(n) or {}
            if not item.get("id"):
                return {"app": app, "queued": None, "reason": "the work items are not created yet"}
            if (st.get("tasks", {}).get(str(item["id"])) or {}).get("stage") == "complete":
                continue
            if cl["jobs"].get(n):  # this one is already with the worker: nothing else starts until it is merged to main
                return {"app": app, "queued": None, "waiting_for": item["id"]}
            left = self.hours_left(app)  # type: ignore[attr-defined]
            clock = f"\nTime: the admin gave this project {self.apps[app].get('hours')} hours in all and {max(left, 0)} hours are left. Finish this item well inside that time; keep it small and working." if left is not None else ""
            spec = (self.apps[app].get("specText") or "")[:2500]  # type: ignore[attr-defined]
            text = (f"Work on PBI #{item['id']}: {item['title']}. Repository: {self.apps[app]['repo']} (project {PROJECT}). "  # type: ignore[attr-defined]
                    f"Acceptance: {it['acceptance']}\nCreate its sub-tasks, build it on a feature branch named feature/{item['id']}-<short-name>, and open a pull request into development.\n"
                    f"{clock}\nProject spec:\n{spec}")[:3000]
            job = await self.jobs.create("pbi", text, PROJECT, self._by(), {"pbi": str(item["id"]), "own": "yes", "repo": self.apps[app]["repo"], "key": f"{PROJECT}:{item['id']}:teampulse", "approved": "yes"})
            cl["jobs"][n] = job.get("id", "")
            self.save()  # type: ignore[attr-defined]
            return {"app": app, "queued": item["id"], "job": job.get("id")}
        return {"app": app, "queued": None, "reason": "every task is complete"}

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
            if isinstance(f, dict) and f.get("status") in ("MISMATCH", "MISSING", "EXTRA") and f.get("since") != "fixed" and f.get("severity") in ("High", "Medium"):
                out.append(f"[{f.get('severity')}] {f.get('file') or f.get('area') or ''}: the spec says {f.get('spec', '')}; the code {f.get('code', '')}. Required: {f.get('fix', '')}".strip())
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
        job = await self.jobs.create("pbi", f"Fix the TeamPulse sub-tasks {', '.join(new)} of PBI #{task['id']} on the branch {branch_name(branch)} of {self.apps[app]['repo']} (project {PROJECT}), then update its pull request into development.",
                                     PROJECT, self._by(), {"pbi": str(task["id"]), "tasks": ",".join(new), "own": "yes", "repo": self.apps[app]["repo"], "key": f"{PROJECT}:{task['id']}:fix:{new[0]}", "approved": "yes"})
        cl.setdefault("fixes", []).append(job.get("id", ""))
        self.save()  # type: ignore[attr-defined]

    # -- 3. a clean review: the admin is asked, and merges with one click --------------------------------------------------
    async def claude_ask(self, app: str, src: str, tgt: str) -> str:
        pr = await self._active_pr(app, src, tgt)
        if pr is None:
            return "no-pr"
        cl, pid = self._cl(app), int(pr["pullRequestId"])
        pend = cl.setdefault("pending", {})
        if str(pid) in pend or pid in cl["approved"]:
            return "already-asked"
        pend[str(pid)] = {"src": branch_name(src), "tgt": branch_name(tgt), "title": pr.get("title", "")}
        self.save()  # type: ignore[attr-defined]
        from .team_review import MANAGER
        await self._deliver("approval", app, f"[TeamPulse] {app}: approve pull request !{pid}?",  # type: ignore[attr-defined]
                            f"<p>TeamPulse reviewed Claude's pull request <b>!{pid}</b> ({branch_name(src)} to {branch_name(tgt)}) and it is clean.</p>"
                            "<p>Open Team Reviews and press <b>Approve</b>; TeamPulse then approves and merges it.</p>", [MANAGER], force=True)
        return "asked"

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
        if not plan or not done or cl.get("deploy"):
            return {"app": app, "deploy": cl.get("deploy") or None}
        job = await self.jobs.create("auto", f"Deploy {app} to Render", PROJECT, self._by(),
                                     {"ship": "mirror", "repo": self.apps[app]["repo"], "app": re.sub(r"[^A-Za-z0-9-]+", "-", app).strip("-").lower(),  # type: ignore[attr-defined]
                                      "key": f"{PROJECT}:{app}:deploy", "approved": "yes"})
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
