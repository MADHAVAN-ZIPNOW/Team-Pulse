"""Azure DevOps through the signed-in `az` account of this PC (each person's own access; no password or token is ever stored or printed)."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

RESOURCE = "499b84ac-1321-427f-aa17-267ca6975798"  # Azure DevOps
API = "7.1"
ZERO = "0000000000000000000000000000000000000000"


class AzdoError(Exception):
    """Message is safe to show: it never contains a token."""


def az() -> str:
    found = shutil.which("az") or (shutil.which("az.cmd") if sys.platform == "win32" else None)
    if not found:
        raise AzdoError("Azure CLI (az) not found on this PC.")
    return found


class Azdo:
    def __init__(self, org: str) -> None:
        self.org = org
        self.base = f"https://dev.azure.com/{org}"
        self._token = ("", 0.0)

    # ---- identity / token ----
    def token(self) -> str:
        if time.time() < self._token[1] - 120:
            return self._token[0]
        for attempt in range(2):   # az hands back its cached token, which can be a few minutes from its end: use its real expiry, and ask again if it is nearly over
            out = subprocess.run([az(), "account", "get-access-token", "--resource", RESOURCE, "--query", "{t:accessToken,e:expires_on}", "-o", "json"], capture_output=True, text=True, timeout=60)
            tok, exp = "", 0.0
            try:
                got = json.loads(out.stdout or "{}")
                tok = str(got.get("t") or "").strip()
                exp = float(got.get("e") or 0)
            except (ValueError, TypeError):
                tok = ""
            if out.returncode or not tok:
                out = subprocess.run([az(), "account", "get-access-token", "--resource", RESOURCE, "--query", "accessToken", "-o", "tsv"], capture_output=True, text=True, timeout=60)
                tok = out.stdout.strip()
                if out.returncode or not tok:
                    raise AzdoError("Not signed in to Azure. Run `az login` on this PC.")
                exp = time.time() + 10 * 60   # expiry unknown: trust it for ten minutes only
            if exp - time.time() > 5 * 60 or attempt == 1:
                break
            time.sleep(20)
        self._token = (tok, min(exp, time.time() + 45 * 60))
        return tok

    def me(self) -> str:
        for _ in range(3):
            try:
                out = subprocess.run([az(), "account", "show", "--query", "user.name", "-o", "tsv"], capture_output=True, text=True, timeout=90)
            except subprocess.TimeoutExpired:
                continue
            if out.stdout.strip():
                return out.stdout.strip().lower()
        return ""

    def git_env(self) -> dict[str, str]:
        """Lets git use the token without it appearing in any command line."""
        return {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.extraheader", "GIT_CONFIG_VALUE_0": f"Authorization: Bearer {self.token()}", "GIT_TERMINAL_PROMPT": "0"}

    # ---- HTTP ----
    def call(self, method: str, url: str, body: Any = None, content_type: str = "application/json", retries: int = 2) -> Any:
        data = None if body is None else json.dumps(body).encode()
        for attempt in range(retries + 1):
            req = urllib.request.Request(url, data=data, method=method, headers={"Authorization": f"Bearer {self.token()}", "Content-Type": content_type})
            try:
                with urllib.request.urlopen(req, timeout=60) as res:
                    raw = res.read()
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as exc:
                if exc.code in (429, 502, 503, 504) and attempt < retries:
                    time.sleep(2 * (attempt + 1))
                    continue
                try:
                    why = json.loads(exc.read()).get("message", "")
                except Exception:  # noqa: BLE001
                    why = ""
                raise AzdoError(f"Azure DevOps said {exc.code} for {method} {urllib.parse.urlparse(url).path[:80]}. {why[:240]}") from None
            except (urllib.error.URLError, OSError) as exc:
                if attempt < retries:
                    time.sleep(2)
                    continue
                raise AzdoError(f"Cannot reach Azure DevOps: {exc}") from None

    def u(self, project: str, path: str, **q: Any) -> str:
        params = {"api-version": API, **{k.replace("_", "."): v for k, v in q.items()}}
        proj = f"/{urllib.parse.quote(project)}" if project else ""
        return f"{self.base}{proj}/_apis/{path}?{urllib.parse.urlencode(params)}"

    # ---- projects, repos, branches ----
    def projects(self) -> list[str]:
        return [p["name"] for p in self.call("GET", self.u("", "projects"))["value"]]

    def create_project(self, name: str) -> None:
        """Creates a new Azure DevOps project (Git, Agile process when the organisation has it) and waits until it is ready."""
        procs = self.call("GET", f"{self.base}/_apis/process/processes?api-version={API}").get("value", [])
        proc = next((p for p in procs if p.get("name") == "Agile"), next((p for p in procs if p.get("isDefault")), procs[0] if procs else None))
        body: dict[str, Any] = {"name": name, "description": "Created by Claude (DTEK Automation)", "visibility": 0,
                                "capabilities": {"versioncontrol": {"sourceControlType": "Git"}}}
        if proc:
            body["capabilities"]["processTemplate"] = {"templateTypeId": proc["id"]}
        try:
            op = self.call("POST", f"{self.base}/_apis/projects?api-version={API}", body)
        except AzdoError as exc:
            if "TF50309" in str(exc) or " 403 " in str(exc):
                raise AzdoError("Azure DevOps does not allow this account to create new projects (it needs the 'Create new projects' permission, which an organisation admin gives). "
                                "Ask for a new repo inside an existing project instead, for example: create a new repo called calculator in WeCare4U.") from None
            raise
        for _ in range(60):
            state = self.call("GET", op["url"]).get("status")
            if state == "succeeded":
                return
            if state in ("failed", "cancelled"):
                raise AzdoError(f"Azure DevOps could not create the project {name}.")
            time.sleep(3)
        raise AzdoError(f"Creating the project {name} took too long. Check Azure DevOps.")

    def repos(self, project: str) -> list[dict[str, Any]]:
        return self.call("GET", self.u(project, "git/repositories"))["value"]

    def create_repo(self, project: str, name: str) -> dict[str, Any]:
        pid = self.call("GET", self.u("", f"projects/{urllib.parse.quote(project)}"))["id"]
        return self.call("POST", self.u(project, "git/repositories"), {"name": name, "project": {"id": pid}})

    def branches(self, repo_id: str, project: str) -> dict[str, str]:
        v = self.call("GET", self.u(project, f"git/repositories/{repo_id}/refs", filter="heads/"))["value"]
        return {r["name"].removeprefix("refs/heads/"): r["objectId"] for r in v}

    def create_branch(self, repo_id: str, project: str, name: str, from_sha: str) -> None:
        self.call("POST", self.u(project, f"git/repositories/{repo_id}/refs"), [{"name": f"refs/heads/{name}", "oldObjectId": ZERO, "newObjectId": from_sha}])

    def set_default_branch(self, repo_id: str, project: str, branch: str) -> None:
        self.call("PATCH", self.u(project, f"git/repositories/{repo_id}"), {"defaultBranch": f"refs/heads/{branch}"})

    def require_review(self, repo_id: str, project: str, branch: str, minimum: int = 1) -> bool:
        """Branch policy: nobody pushes to the branch directly; a pull request with at least `minimum` approval is needed. False if the policy could not be set."""
        try:
            types = self.call("GET", self.u(project, "policy/types"))["value"]
            tid = next(t["id"] for t in types if t["displayName"] == "Minimum number of reviewers")
            self.call("POST", self.u(project, "policy/configurations"), {
                "isEnabled": True, "isBlocking": True, "type": {"id": tid},
                "settings": {"minimumApproverCount": minimum, "creatorVoteCounts": False, "allowDownvotes": False, "resetOnSourcePush": False,
                             "scope": [{"repositoryId": repo_id, "refName": f"refs/heads/{branch}", "matchKind": "Exact"}]},
            })
            return True
        except (AzdoError, StopIteration):
            return False

    # ---- people ----
    def identity(self, email: str) -> dict[str, str] | None:
        url = f"https://vssps.dev.azure.com/{self.org}/_apis/identities?" + urllib.parse.urlencode({"searchFilter": "MailAddress", "filterValue": email, "queryMembership": "None", "api-version": API})
        v = self.call("GET", url).get("value") or []
        return {"id": v[0]["id"], "name": v[0].get("providerDisplayName", email)} if v else None

    def find_person(self, name_part: str) -> dict[str, str] | None:
        """A person of the organisation by (part of) their name, for example "dhamu"."""
        url = f"https://vssps.dev.azure.com/{self.org}/_apis/graph/users?api-version=7.1-preview.1"
        for u in self.call("GET", url).get("value", []):
            if name_part.lower() in (u.get("displayName", "") + " " + u.get("mailAddress", "")).lower() and u.get("mailAddress"):
                return self.identity(u["mailAddress"])
        return None

    # ---- work items ----
    def work_item_types(self, project: str) -> list[str]:
        return [t["name"] for t in self.call("GET", self.u(project, "wit/workitemtypes"))["value"]]

    def current_iteration(self, project: str) -> str | None:
        try:
            team = urllib.parse.quote(f"{project} Team")
            v = self.call("GET", f"{self.base}/{urllib.parse.quote(project)}/{team}/_apis/work/teamsettings/iterations?%24timeframe=current&api-version={API}")["value"]
            return v[0]["path"] if v else None
        except AzdoError:
            return None

    def create_item(self, project: str, wtype: str, title: str, description: str = "", parent: int | None = None, iteration: str | None = None, tags: str = "",
                    assigned_to: str = "") -> dict[str, Any]:
        ops: list[dict[str, Any]] = [{"op": "add", "path": "/fields/System.Title", "value": title[:250]}]
        if description:
            ops.append({"op": "add", "path": "/fields/System.Description", "value": description})
        if iteration:
            ops.append({"op": "add", "path": "/fields/System.IterationPath", "value": iteration})
        if tags:
            ops.append({"op": "add", "path": "/fields/System.Tags", "value": tags})
        if assigned_to:
            ops.append({"op": "add", "path": "/fields/System.AssignedTo", "value": assigned_to})
        if parent:
            ops.append({"op": "add", "path": "/relations/-", "value": {"rel": "System.LinkTypes.Hierarchy-Reverse", "url": f"{self.base}/_apis/wit/workItems/{parent}"}})
        return self.call("POST", self.u(project, f"wit/workitems/${urllib.parse.quote(wtype)}"), ops, "application/json-patch+json")

    def item(self, wid: int, expand: bool = False) -> dict[str, Any]:
        return self.call("GET", self.u("", f"wit/workitems/{wid}", **({"$expand": "relations"} if expand else {})))

    def children(self, wid: int) -> list[dict[str, Any]]:
        rels = [r for r in self.item(wid, True).get("relations", []) if r.get("rel") == "System.LinkTypes.Hierarchy-Forward"]
        ids = [int(r["url"].rsplit("/", 1)[1]) for r in rels]
        return [self.item(i) for i in ids]

    def update_item(self, wid: int, fields: dict[str, Any]) -> None:
        self.call("PATCH", self.u("", f"wit/workitems/{wid}"), [{"op": "add", "path": f"/fields/{k}", "value": v} for k, v in fields.items()], "application/json-patch+json")

    def set_state(self, wid: int, candidates: list[str]) -> str | None:
        """The state names differ by process (Active/Closed, In Progress/Done, Doing/Done); the first one this item accepts is used."""
        for state in candidates:
            try:
                self.update_item(wid, {"System.State": state})
                return state
            except AzdoError:
                continue
        return None

    def add_tag(self, wid: int, tag: str) -> None:
        tags = str(self.item(wid)["fields"].get("System.Tags", ""))
        if tag.lower() not in tags.lower():
            self.update_item(wid, {"System.Tags": (tags + "; " + tag).strip("; ")})

    def current_sprint_items(self, project: str) -> list[dict[str, Any]]:
        """Backlog items (not tasks) in the current sprint that are not finished."""
        it = self.current_iteration(project)
        if not it:
            return []
        wiql = (f"SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = '{project.replace(chr(39), '')}' AND [System.IterationPath] UNDER '{it.replace(chr(39), '')}' "
                "AND [System.WorkItemType] IN ('Product Backlog Item','User Story','Issue','Bug') AND [System.State] NOT IN ('Done','Closed','Removed','Resolved') ORDER BY [System.Id] DESC")
        ids = [w["id"] for w in self.call("POST", self.u(project, "wit/wiql", **{"$top": 50}), {"query": wiql}).get("workItems", [])]
        return [self.item(i) for i in ids]

    def open_pbis(self, project: str, limit: int = 60) -> list[dict[str, Any]]:
        """The newest unfinished backlog items of the project (id and title), used to see whether a request already has a PBI."""
        wiql = (f"SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = '{project.replace(chr(39), '')}' "
                "AND [System.WorkItemType] IN ('Product Backlog Item','User Story','Issue','Bug') AND [System.State] NOT IN ('Done','Closed','Removed','Resolved') ORDER BY [System.ChangedDate] DESC")
        ids = [w["id"] for w in self.call("POST", self.u(project, "wit/wiql", **{"$top": limit}), {"query": wiql}).get("workItems", [])]
        return [{"id": i["id"], "title": i["fields"].get("System.Title", "")} for i in (self.item(x) for x in ids)]

    def new_tasks(self, project: str, me: str) -> list[dict[str, Any]]:
        """Unfinished sub-tasks of the current sprint that the signed-in person created, each with its parent PBI id (None when it has no parent)."""
        it = self.current_iteration(project)
        if not it:
            return []
        wiql = (f"SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = '{project.replace(chr(39), '')}' AND [System.IterationPath] UNDER '{it.replace(chr(39), '')}' "
                "AND [System.WorkItemType] = 'Task' AND [System.State] NOT IN ('Done','Closed','Removed','Resolved') AND [System.CreatedBy] = @Me ORDER BY [System.Id] DESC")
        ids = [w["id"] for w in self.call("POST", self.u(project, "wit/wiql", **{"$top": 100}), {"query": wiql}).get("workItems", [])]
        out = []
        for i in ids:
            w = self.item(i, True)
            parent = next((int(r["url"].rsplit("/", 1)[1]) for r in w.get("relations", []) if r.get("rel") == "System.LinkTypes.Hierarchy-Reverse"), None)
            out.append({"id": i, "title": w["fields"].get("System.Title", ""), "tags": str(w["fields"].get("System.Tags", "")), "parent": parent})
        return out

    def new_pbis(self, project: str, limit: int = 50) -> list[dict[str, Any]]:
        """Unfinished backlog items the signed-in person created (any sprint or none), with how many open sub-tasks each has."""
        wiql = (f"SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = '{project.replace(chr(39), '')}' "
                "AND [System.WorkItemType] IN ('Product Backlog Item','User Story','Issue') AND [System.State] NOT IN ('Done','Closed','Removed','Resolved') "
                "AND [System.CreatedBy] = @Me ORDER BY [System.Id] DESC")
        ids = [w["id"] for w in self.call("POST", self.u(project, "wit/wiql", **{"$top": limit}), {"query": wiql}).get("workItems", [])]
        out = []
        for i in ids:
            w = self.item(i, True)
            kids = [r for r in w.get("relations", []) if r.get("rel") == "System.LinkTypes.Hierarchy-Forward"]
            out.append({"id": i, "title": w["fields"].get("System.Title", ""), "tags": str(w["fields"].get("System.Tags", "")), "children": len(kids)})
        return out

    def find_pr(self, repo_id: str, project: str, source: str, target: str) -> dict[str, Any] | None:
        v = self.call("GET", self.u(project, f"git/repositories/{repo_id}/pullrequests", **{"searchCriteria.status": "active", "searchCriteria.sourceRefName": f"refs/heads/{source}",
                                                                                          "searchCriteria.targetRefName": f"refs/heads/{target}"}))["value"]
        return v[0] if v else None

    def find_pr_from(self, repo_id: str, project: str, source: str) -> dict[str, Any] | None:
        """The open pull request of this branch, whatever it targets."""
        v = self.call("GET", self.u(project, f"git/repositories/{repo_id}/pullrequests", **{"searchCriteria.status": "active", "searchCriteria.sourceRefName": f"refs/heads/{source}"}))["value"]
        return v[0] if v else None

    # ---- pull requests ----
    def create_pr(self, repo_id: str, project: str, source: str, target: str, title: str, description: str, reviewer_ids: list[str], work_item_ids: list[int]) -> dict[str, Any]:
        body = {
            "sourceRefName": f"refs/heads/{source}", "targetRefName": f"refs/heads/{target}", "title": title[:400], "description": description[:3900],
            "reviewers": [{"id": r} for r in reviewer_ids], "workItemRefs": [{"id": str(i)} for i in work_item_ids],
        }
        return self.call("POST", self.u(project, f"git/repositories/{repo_id}/pullrequests"), body)

    def retarget_pr(self, repo_id: str, project: str, pr_id: int, target: str) -> None:
        """Point a pull request at another branch (a stacked pull request moves to `development` once the one under it has been merged)."""
        self.call("PATCH", self.u(project, f"git/repositories/{repo_id}/pullrequests/{pr_id}"), {"targetRefName": f"refs/heads/{target}"})

    def accept_pr(self, repo_id: str, project: str, pr_id: int) -> None:
        """Complete (merge) a pull request. Azure DevOps still enforces its own branch policies and says no if one is not met."""
        info = self.pr(repo_id, project, pr_id)
        self.call("PATCH", self.u(project, f"git/repositories/{repo_id}/pullrequests/{pr_id}"),
                  {"status": "completed", "lastMergeSourceCommit": info["lastMergeSourceCommit"], "completionOptions": {"deleteSourceBranch": False, "mergeStrategy": "noFastForward"}})

    def decline_pr(self, repo_id: str, project: str, pr_id: int) -> None:
        self.call("PATCH", self.u(project, f"git/repositories/{repo_id}/pullrequests/{pr_id}"), {"status": "abandoned"})

    def pr(self, repo_id: str, project: str, pr_id: int) -> dict[str, Any]:
        return self.call("GET", self.u(project, f"git/repositories/{repo_id}/pullrequests/{pr_id}"))

    def pr_url(self, project: str, repo: str, pr_id: int) -> str:
        return f"{self.base}/{urllib.parse.quote(project)}/_git/{urllib.parse.quote(repo)}/pullrequest/{pr_id}"

    def pr_threads_open(self, repo_id: str, project: str, pr_id: int) -> list[str]:
        """Review comments that are still open (active), so Claude can answer them."""
        v = self.call("GET", self.u(project, f"git/repositories/{repo_id}/pullrequests/{pr_id}/threads"))["value"]
        out = []
        for t in v:
            if t.get("status") in ("active", "pending") and not t.get("isDeleted"):
                for c in t.get("comments", [])[:1]:
                    if c.get("commentType") == "text":
                        out.append(f"{t['id']}|{c['content'][:500]}")
        return out

    def reply(self, repo_id: str, project: str, pr_id: int, thread_id: int, text: str) -> None:
        self.call("POST", self.u(project, f"git/repositories/{repo_id}/pullrequests/{pr_id}/threads/{thread_id}/comments"), {"content": text, "parentCommentId": 1, "commentType": 1})
