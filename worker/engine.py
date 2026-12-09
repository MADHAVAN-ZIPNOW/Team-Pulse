"""The coding engine: turns a job (PBI, "I need this feature", "create a repo") into pull requests, and follows them until they are merged.

Rules it never breaks:
- main and development are changed only by a pull request that someone else approved. Claude works on feature/ branches only.
- every feature branch goes to development first; only after that is merged does Claude raise development -> main.
- Ezhumalai and Dhamu are the reviewers on every pull request.
- a pull request is kept small (about 400 changed lines at most): a bigger piece of work is split into stacked pull requests, one per sub-task group.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import brain
import gitops
from azdo import Azdo, AzdoError
from preview import PreviewManager
from ship import ShipError, ShipMixin

PR_LIMIT = int(os.getenv("WORKER_PR_LINES", "400"))
ACTIVE = ["Active", "In Progress", "Doing"]
COMMITTED = ["Committed", "Active", "In Progress", "Doing"]
CLOSED = ["Closed", "Done", "Resolved"]


@dataclass
class Config:
    org: str = os.getenv("AZDO_ORG", "dteksoftware")
    project: str = os.getenv("AZDO_PROJECT", "Lawyer AI")
    home: Path = Path(os.getenv("WORKER_HOME") or (Path(__file__).resolve().parents[2] / "Generated"))
    reviewers: list[str] = field(default_factory=lambda: [x.strip() for x in os.getenv("WORKER_REVIEWERS", "eazhumalai,dhamu").split(",") if x.strip()])
    state_file: Path = Path(os.getenv("WORKER_STATE") or (Path(__file__).resolve().parent / "state.json"))


class Reporter:
    """What the engine tells Team Pulse (shown on Micro Management)."""

    def __init__(self, event: Callable[..., None], finish: Callable[[bool, str], None], live: Callable[[list[dict[str, Any]]], None] | None = None, actions: Callable[[], list[dict[str, Any]]] | None = None) -> None:
        self.event, self.finish = event, finish
        self.actions = actions or (lambda: [])      # Accept / Decline pressed by an admin on the Micro Management page
        self.live = live or (lambda prs: None)   # the live review state of the pull requests (who approved, comments, merge state)


RULES = (
    "How to work, like a careful senior engineer in a team:\n"
    "1. First look around. Read the README, any CLAUDE.md or contributing notes, and the files near where you will work. Use the same language, framework, folder structure, naming and style as the code that is already there.\n"
    "2. Build it completely and well: working code with no placeholders or TODOs, sensible error handling and edge cases, clear names, and for a user interface a clean, responsive, accessible layout.\n"
    "3. Test it. Add tests next to the existing ones in the same style, then run the project's own tests, linter and type check or build (for example npm test, npm run lint, tsc, pytest) when they exist. Fix anything you broke.\n"
    "4. Before you finish, read your own `git diff` like a reviewer: remove debug output, unused code and any change that is not needed for this sub-task.\n"
    "5. Keep this sub-task to about 250 changed lines. Do not commit, push or change branches (that is done for you).\n"
)
RULES_EXISTING = (
    "THIS IS A LIVE CODEBASE USED BY A TEAM. DO NOT DISTURB IT.\n"
    "- Put the new work in NEW files or a NEW folder (follow the repo's own layout for features).\n"
    "- Change an existing file only where the feature must plug in, and then with the smallest possible edit (a few lines). If you can avoid touching an existing file, do.\n"
    "- Never rename, move, delete or reformat existing code. No drive-by fixes, no refactors, no style changes to files you did not need.\n"
    "- Never touch dependency files (package.json, lock files, requirements.txt, pyproject.toml and the like), CI or pipeline files, Dockerfiles, environment files or secrets. "
    "Do NOT add any dependency: use only what the project already has installed. If a test would need a library it lacks, test the logic without it, or leave that test out.\n"
)
FREE_ONLY = (
    "FREE ONLY, NO EXCEPTIONS: never use, create, sign up for or recommend anything that costs money (paid plans, paid cloud services on Azure, Render or anywhere else, paid APIs or keys). "
    "Use only free tiers, open-source libraries and what is already installed. If something would need payment, leave it out and say so in your last line.\n"
)
RULES = RULES + FREE_ONLY
RULES_EXISTING = RULES_EXISTING + FREE_ONLY
RULES_PRO = (
    "PRODUCTION LEVEL, NO LESS: this is a real product that people will use, not a demo. Build every feature in the spec completely and to a professional standard: no stubs, no placeholder or lorem ipsum text, "
    "no fake or mock data, no TODOs, no half-built screens, nothing cut or simplified to save time. Handle loading, empty and error states, validate input, keep it secure and accessible, and make it look polished and responsive.\n"
    "You may search the web and fetch pages whenever you need something (design references, library docs, API usage, images, icons, fonts). For pictures use only FREE-licence sources (for example Unsplash, Pexels, "
    "Pixabay, Wikimedia Commons), download them into the project's assets folder with curl, never hotlink, and add the credits to the README. Use only free libraries and services.\n"
    "Build for every platform the project spec names (web app, Android/iOS mobile app, APK). A Flutter project must build (flutter build apk / flutter build web) without errors before you finish.\n"
)
FINISH = "When finished, reply with three short lines: what you added, which existing files you had to touch and why (or 'none'), and how you checked it."
MAX_EXISTING_EDITS = 6                      # more edited existing files than this and Claude is asked to cut them back
MANIFESTS = {"package.json", "requirements.txt", "pyproject.toml", "pipfile", "setup.py", "setup.cfg", "go.mod", "pom.xml", "build.gradle", "composer.json", "gemfile"}
LOCKFILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "pipfile.lock", "composer.lock", "gemfile.lock", "go.sum", "cargo.lock"}


def protected(path: str) -> bool:
    """Files Claude must never change in someone else's repo: dependency files (package.json, requirements, pyproject, lock files), CI and pipeline files,
    Dockerfiles, environment files and keys. A new dependency would change every developer's install, so it is never added by Claude."""
    low = path.lower().replace("\\", "/")
    base = low.rsplit("/", 1)[-1]
    return (base in LOCKFILES or base in MANIFESTS or base.endswith(".csproj") or base.startswith((".env", "dockerfile", "docker-compose", "azure-pipelines", "jenkinsfile", ".gitlab-ci"))
            or low.startswith((".github/", ".azure-pipelines/")) or base.endswith((".pem", ".key", ".pfx")))


class Stopped(Exception):
    """The person pressed Stop."""


class Rejected(Exception):
    """The person said no, or did not answer: nothing was changed."""


class Engine(ShipMixin):
    def __init__(self, az: Azdo, cfg: Config, brain_ask: Callable[..., str] | None = None, brain_json: Callable[[str], dict] | None = None,
                 stop_check: Callable[[], bool] | None = None, previewer: Any = None, queue_job: Callable[..., Any] | None = None,
                 job_cancelled: Callable[[str], bool] | None = None, job_approval: Callable[[str], str] | None = None, job_answer: Callable[[str], tuple[str, str]] | None = None,
                 approval_wait: float = float(os.getenv("WORKER_APPROVAL_WAIT", "1800")), approval_poll: float = 3.0) -> None:
        self.az, self.cfg = az, cfg
        self.stop_check = stop_check or (lambda: False)
        self.queue_job = queue_job
        self.job_cancelled = job_cancelled
        self.job_approval = job_approval
        self.job_answer = job_answer
        self.approval_wait, self.approval_poll = approval_wait, approval_poll
        self._job_id = ""
        self._who = ""
        self._meta: dict[str, Any] = {}
        self.previewer = previewer if previewer is not None else PreviewManager(cfg.home)
        self.ask = brain_ask or (lambda *a, **k: brain.ask(*a, stop=self._stopped, **k))  # Stop cuts a running Claude off at once
        self.ask_json = brain_json or brain.ask_json
        self._reviewers: list[str] | None = None
        cfg.home.mkdir(parents=True, exist_ok=True)

    # ---- state that survives a restart ----
    def state(self) -> dict[str, Any]:
        try:
            return json.loads(self.cfg.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def save(self, st: dict[str, Any]) -> None:
        tmp = self.cfg.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, indent=1), encoding="utf-8")
        tmp.replace(self.cfg.state_file)

    def owned(self) -> list[str]:
        """Projects Claude created itself: the only ones where Claude also picks up items from the board."""
        return list(self.state().get("_owned", []))

    def mark_owned(self, project: str) -> None:
        st = self.state()
        if project not in st.setdefault("_owned", []):
            st["_owned"].append(project)
            self.save(st)

    def reviewer_names(self) -> list[str]:
        """Claude's own projects: the person who owns the project is the reviewer. Other projects keep the configured reviewers."""
        return [self._who] if self._meta.get("own") == "yes" and self._who else list(self.cfg.reviewers)

    def reviewer_ids(self) -> list[str]:
        names = self.reviewer_names()
        if self._reviewers is None or getattr(self, "_reviewers_for", None) != names:
            ids = []
            for name in names:
                p = self.az.find_person(name)
                if p:
                    ids.append(p["id"])
            self._reviewers, self._reviewers_for = ids, names
        return self._reviewers

    # ---- a job from start to its first pull request ----
    def _stopped(self) -> bool:
        """Stop was pressed, or this job was cancelled on the page."""
        if self.stop_check():
            return True
        return bool(self._job_id and self.job_cancelled and self.job_cancelled(self._job_id))

    def handle(self, job: dict[str, Any], rep: Reporter) -> None:
        """Runs a job. Whatever goes wrong, at any step, is reported on the job: a job must never stay "working" for ever."""
        self._job_id = job["id"]
        self._who = str(job.get("by") or "")
        self._meta = job.get("meta") or {}
        brain.PRO = self._meta.get("own") == "yes"      # TeamPulse's own projects: web search, downloads and Flutter builds are allowed for this job only
        try:
            self._run(job, rep)
        except Rejected as exc:
            rep.finish(False, str(exc) or "You did not approve, so nothing was changed.")
        except (Stopped, brain.StoppedByUser):
            self._discard_unfinished()
            rep.finish(False, "Stopped by you. Claude was cut off at once. Sub-tasks already committed stay on the local feature branch; the half-done one was discarded. Nothing was pushed.")
        except (AzdoError, gitops.GitError, brain.BrainError, ShipError) as exc:
            rep.finish(False, str(exc))
        except Exception as exc:  # noqa: BLE001
            rep.finish(False, f"Unexpected problem: {type(exc).__name__}: {str(exc)[:300]}")
        finally:
            brain.PRO = False

    def _run(self, job: dict[str, Any], rep: Reporter) -> None:
        project = (job.get("project") or "").strip() or self.cfg.project
        if self._meta.get("ship") == "mirror":  # TeamPulse: every task of a Claude project is on main in Azure Repos, so copy it to GitHub and deploy it
            try:
                self.ship_mirror(project, str(self._meta.get("repo", "")), str(self._meta.get("app", "")), rep)
            except ShipError as exc:
                rep.finish(False, str(exc))
            return
        if job["kind"] == "auto":  # spoken or free text: Claude decides what was asked, and in which project
            try:
                known = self.az.projects()
            except AzdoError:
                known = []
            try:
                c = self.ask_json("A teammate said this (it may be English, Tamil or a mix):\n---\n" + job["text"][:2000] + "\n---\n"
                                  'Decide what they want: "none" (it is only a greeting, a test of the microphone, a question or chat: NOT a request to build or change anything), "github" (a brand new project, app or repository that does NOT say Azure: it is created on GitHub; put its name in "new_project"), "deploy" (they want a project published or deployed, for example on Render: put the name of the project in "new_project", or null for the latest one), "project" (a brand new AZURE DevOps project, only when they say Azure and name no existing project: put its name in "new_project"; a project cannot be created inside another project, so "create a project or an app in WeCare4U" means a new "repo" in that existing project), "repo" (a new repository in an existing project), '
                                  '"pbi" (work on existing PBIs they name by number: put every number in "pbis"; if they say "all the tickets of this sprint" set "all_sprint" to true), '
                                  'or "feature" (anything else they want built). '
                                  f'If they name one of these existing projects (any spelling), put its exact name in "project", otherwise null: {", ".join(known) or "none"}. '
                                  'JSON: {"kind": "none|github|deploy|project|repo|pbi|feature", "pbis": [], "all_sprint": false, "project": null, "new_project": null}')
            except brain.BrainError:
                c = {}
            kind = c.get("kind") if c.get("kind") in ("none", "github", "deploy", "project", "repo", "pbi", "feature") else "feature"
            if kind == "none":  # a greeting or a question is never turned into work
                rep.finish(True, "That was not a work request, so nothing was created or changed.")
                return
            if kind in ("github", "deploy"):
                label = "A new GitHub project" if kind == "github" else "Deploy to Render"
                rep.event("step", f"Understood as: {label}")
                try:
                    if kind == "github":
                        self.ship_new(str(c.get("new_project") or ""), job, rep)
                    else:
                        self.ship_deploy(str(c.get("new_project") or ""), job, rep)
                except ShipError as exc:
                    rep.finish(False, str(exc))
                return
            named = next((k for k in known if k.lower() == str(c.get("project") or "").lower()), "")
            if named and not (job.get("project") or "").strip():
                project = named
            text = job["text"]
            if kind == "project":
                name = "".join(ch for ch in str(c.get("new_project") or "").strip() if ch.isalnum() or ch in " -_")[:60].strip()
                if len(name) < 2:
                    rep.finish(False, "I did not catch the name of the new project. Say it again, for example: create a new project called Shop App.")
                    return
                if name.lower() in (k.lower() for k in known):
                    rep.finish(False, f"The project {name} already exists. Say 'in {name}' and what you need, so Claude works in it.")
                    return
                self.az.create_project(name)
                self.mark_owned(name)  # from now on Claude also picks up the board items of this project by itself
                project = name
                rep.event("step", f"Created the Azure DevOps project {name}. Claude owns it: board items added there are picked up automatically.")
                kind, text = "repo", f"Create the first repository of the new project {name} ({job['text']})"
            ids = [int(x) for x in (c.get("pbis") or []) if str(x).isdigit()][:15]
            if kind == "pbi" and c.get("all_sprint"):
                ids = [i["id"] for i in self.az.current_sprint_items(project)][:15]
            if kind == "pbi" and ids:
                text = f"{ids[0]} {job['text']}"
                for extra in ids[1:]:  # several tickets in one sentence: each becomes its own job (own branch and pull request), done one after another
                    if self.queue_job:
                        self.queue_job("pbi", f"{extra} {job['text']}", project, job["by"], {"pbi": str(extra), "key": f"{project}:{extra}:voice-{job['id']}"})
                if len(ids) > 1:
                    rep.event("step", f"{len(ids)} tickets named: {', '.join('#' + str(i) for i in ids)}. Each gets its own branch and pull request, one after another.")
            elif kind == "pbi":
                kind = "feature"
            job = {**job, "kind": kind, "text": text}
            rep.event("step", f"Understood as: {kind} in project {project}" + (" (you named it)" if named else "" if project in self.owned() else " (default project)"))
        rep.event("prompt", f"{job['kind']} in {project}: {job['text']}")
        t0 = time.time()
        try:
            repo, pbi, tasks, goal = self.resolve(job, project, rep)
            self.ensure_branches(project, repo, rep)
            self.build(job, project, repo, pbi, tasks, goal, rep)
            rep.event("note", f"First pull request ready in {round(time.time() - t0)}s. Waiting for the reviewers.")
        except Rejected as exc:
            rep.finish(False, str(exc) or "You did not approve, so nothing was changed.")
        except (Stopped, brain.StoppedByUser):
            self._discard_unfinished()
            rep.finish(False, "Stopped by you. Claude was cut off at once. Sub-tasks already committed stay on the local feature branch; the half-done one was discarded. Nothing was pushed.")
        except (AzdoError, gitops.GitError, brain.BrainError) as exc:
            rep.finish(False, str(exc))
        except Exception as exc:  # noqa: BLE001 - a job must never kill the worker
            rep.finish(False, f"Unexpected problem: {type(exc).__name__}: {str(exc)[:300]}")

    # ---- 1. what to build, and where ----
    def resolve(self, job: dict[str, Any], project: str, rep: Reporter) -> tuple[dict[str, Any], int, list[dict[str, Any]], str]:
        repos = self.az.repos(project)
        names = [r["name"] for r in repos]
        meta = job.get("meta") or {}
        pbi_id = None
        if job["kind"] == "pbi":
            digits = (meta.get("pbi", "").split(":")[-1] or "".join(c for c in job["text"].split()[0] if c.isdigit())) if job["text"] else ""
            pbi_id = int(digits) if digits.isdigit() else None
        if pbi_id:
            item = self.az.item(pbi_id)
            title = item["fields"]["System.Title"]
            goal = f"{title}\n{item['fields'].get('System.Description', '')}"
            rep.event("step", f"Found PBI #{pbi_id}: {title}")
            only = {int(x) for x in str(meta.get("tasks", "")).split(",") if x.strip().isdigit()}
            kids = [{"id": k["id"], "title": k["fields"]["System.Title"], "description": k["fields"].get("System.Description", "")} for k in self.az.children(pbi_id)
                    if k["fields"].get("System.State") not in ("Done", "Closed", "Removed") and (not only or k["id"] in only)]
            repo = next((r for r in repos if r["name"].lower() == str(meta.get("repo", "")).lower()), None) or self.pick_repo(goal, repos, rep, project)  # TeamPulse names the repo it created
            if not kids:
                rep.event("step", "The PBI has no sub-tasks, so Claude is planning them.")
                plan = self.plan(goal, names, rep)
                self.confirm(project, self.summary(project, repo, "", pbi_id, title, plan["tasks"]), rep)
                kids = self.make_tasks(project, pbi_id, plan["tasks"], rep)
            else:
                self.confirm(project, self.summary(project, repo, "", pbi_id, title, kids), rep)
            return repo, pbi_id, kids, goal
        # a new feature or a new repo: Claude plans it, then the PBI and sub-tasks are made
        want = job["text"]
        if job["kind"] == "repo":
            want = "Create a new repository and set up its first working version. " + want
        plan = self.plan(want, names, rep, new_repo_allowed=True, force_new=job["kind"] == "repo")
        repo, new_name = self.choose_repo(plan, repos)                  # a choice only: nothing is created yet
        existing = None
        hint = str(self._meta.get("pbi_hint", ""))
        if hint.isdigit():  # a retry: the PBI the first run made is used again, unless it is gone or finished
            try:
                if self.az.item(int(hint))["fields"].get("System.State") not in ("Done", "Closed", "Removed"):
                    existing = int(hint)
            except AzdoError:
                existing = None
        if existing is None and job["kind"] != "repo":
            existing = self.match_pbi(project, f"{plan['pbi']['title']}. {job['text']}")
        found_kids: list[dict[str, Any]] = []
        found_title = plan["pbi"]["title"]
        if existing:
            found_title = self.az.item(existing)["fields"]["System.Title"]
            found_kids = [{"id": k["id"], "title": k["fields"]["System.Title"], "description": k["fields"].get("System.Description", "")} for k in self.az.children(existing)
                          if k["fields"].get("System.State") not in ("Done", "Closed", "Removed")]
        # a real project is never changed on a sentence alone: show what will happen and wait for yes
        self.confirm(project, self.summary(project, repo, new_name, existing, found_title, found_kids or plan["tasks"]), rep)
        if not repo:
            rep.event("step", f"Creating repository {new_name} in {project}")
            repo = {**self.az.create_repo(project, new_name), "_created_by_claude": True}
        if existing:  # the PBI is already on the board: use it and its open sub-tasks, create only what is missing
            item = self.az.item(existing)
            kids = found_kids
            rep.event("step", f"PBI #{existing} already exists: {item['fields']['System.Title']}. " + (f"Using its {len(kids)} open sub-tasks." if kids else "It has no open sub-tasks, so Claude is adding them."))
            if not kids:
                kids = self.make_tasks(project, existing, plan["tasks"], rep)
            return repo, existing, kids, f"{item['fields']['System.Title']}\n{item['fields'].get('System.Description', '')}"
        pbi = self.new_pbi(project, plan["pbi"], rep)
        kids = self.make_tasks(project, pbi, plan["tasks"], rep)
        return repo, pbi, kids, f"{plan['pbi']['title']}\n{plan['pbi'].get('description', '')}"

    def summary(self, project: str, repo: dict[str, Any] | None, new_name: str, pbi_id: int | None, pbi_title: str, tasks: list[dict[str, Any]]) -> str:
        """Exactly what Claude is about to do, in plain words, shown to the person before anything is changed."""
        where = f'in the existing repo "{repo["name"]}"' if repo else f'in a NEW repo "{new_name}"'
        pbi = f'use the existing PBI #{pbi_id} "{pbi_title}"' if pbi_id else f'create a new PBI "{pbi_title}" in the backlog (not in the sprint)'
        subs = "; ".join(t["title"] for t in tasks[:8])
        who = " and ".join(self.reviewer_names()) or "the reviewers"
        return (f"In {project} I will {pbi}, with {len(tasks)} sub-tasks ({subs}). I will work {where} on a new feature branch and open a pull request into development for {who}. "
                f"I will not change main or development. Nothing in {project} changes until you approve.")

    def confirm(self, project: str, text: str, rep: Reporter) -> None:
        """A real project (one Claude did not create) is never changed on a spoken or typed sentence alone: Claude shows what it will do and waits for yes.
        Raises Rejected on no, on no answer in time, or when there is no way to ask (then nothing is changed either)."""
        if project in self.owned():
            return
        if self._meta.get("approved") == "yes":      # a retry of a job the person already approved
            rep.event("note", "You already approved this work, so Claude continues without asking again.")
            return
        rep.event("approval", text)
        waited = 0.0
        while True:
            if self._stopped():
                raise Stopped()
            answer = self.job_approval(self._job_id) if self.job_approval else "no"
            if answer == "yes":
                return
            if answer == "no":
                raise Rejected("You did not approve, so nothing was changed.")
            if waited >= self.approval_wait:
                raise Rejected(f"No answer in {round(self.approval_wait / 60)} minutes, so nothing was changed.")
            time.sleep(self.approval_poll)
            waited += self.approval_poll

    def match_pbi(self, project: str, want: str) -> int | None:
        """Is this request already a PBI on the board? Claude compares it with the open PBIs; only a clear match counts."""
        try:
            items = self.az.open_pbis(project)
        except AzdoError:
            return None
        if not items:
            return None
        listing = "\n".join(f"{i['id']}: {i['title']}" for i in items)
        ans = self.ask_json(f"Request: {want[:600]}\nOpen PBIs:\n{listing[:5000]}\nIs the request clearly the SAME work as one of these PBIs? "
                            'JSON: {"pbi": <id or null>}. Say null unless it is clearly the same work.')
        pid = ans.get("pbi")
        return int(pid) if str(pid).isdigit() and any(i["id"] == int(pid) for i in items) else None

    def plan(self, want: str, repo_names: list[str], rep: Reporter, new_repo_allowed: bool = False, force_new: bool = False) -> dict[str, Any]:
        prompt = (
            "You plan software work for a team using Azure DevOps. The request:\n---\n" + want[:3000] + "\n---\n"
            f"Existing repositories: {', '.join(repo_names) or 'none'}.\n"
            + ("Choose a short good repo name for it: set \"new_repo\" to it and leave \"repo\" empty.\n" if force_new else
               "Follow the person's words about WHERE the code goes. If they name a repo, or say 'in <project>' and one repo has that project's name, use that existing repo (\"repo\"). "
               "Set \"new_repo\" only when they ask for a new repo or a new project, or name no place and no existing repo fits.\n" if new_repo_allowed else
               "Pick the existing repo this work belongs in (\"repo\").\n")
            + 'JSON shape: {"repo": "", "new_repo": "", "pbi": {"title": "", "description": "", "acceptance": ""}, "tasks": [{"title": "", "description": ""}]}\n'
            "Write the PBI and sub-task titles in clear English even if the request is in another language. Give the PBI a short product title (for example 'Calculator web app'), not an instruction. The system itself already creates the repository, the main and development branches, the feature branch, the commits, the pull request and its reviewers, so NEVER make a sub-task for any of those: sub-tasks are only the code to write and the tests to write. Make 2 to 6 sub-tasks. Each sub-task must be small (about 100 to 250 changed lines) and testable, in the order they should be built."
        )
        rep.event("prompt", prompt)
        plan = self.ask_json(prompt)
        if not plan.get("tasks") or not (plan.get("pbi") or {}).get("title"):
            raise brain.BrainError("Claude could not plan this. Say a bit more about what you need.")
        rep.event("step", f"Plan: {plan['pbi']['title']} ({len(plan['tasks'])} sub-tasks)")
        return plan

    def pick_repo(self, goal: str, repos: list[dict[str, Any]], rep: Reporter, project: str) -> dict[str, Any]:
        if len(repos) == 1:
            return repos[0]
        for r in repos:
            if r["name"].lower() == project.lower():
                return r
        names = [r["name"] for r in repos]
        pick = self.ask_json(f"Which repository fits this work? Work:\n{goal[:1500]}\nRepositories: {', '.join(names)}\nJSON: {{\"repo\": \"<one of the names>\"}}").get("repo", "")
        for r in repos:
            if r["name"].lower() == str(pick).lower():
                return r
        raise brain.BrainError("Could not tell which repository this work belongs in. Say the repo name in the request.")

    def choose_repo(self, plan: dict[str, Any], repos: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, str]:
        """Which repo the work goes in: (an existing repo, "") or (None, the name of a new one). Nothing is created here."""
        for r in repos:
            if r["name"].lower() == str(plan.get("repo", "")).lower():
                return r, ""
        name = gitops.slug(plan.get("new_repo") or plan["pbi"]["title"], 50)
        for r in repos:
            if r["name"].lower() == name:
                return r, ""
        return None, name

    def repo_for(self, plan: dict[str, Any], repos: list[dict[str, Any]], project: str, rep: Reporter) -> dict[str, Any]:
        repo, name = self.choose_repo(plan, repos)
        if repo:
            return repo
        rep.event("step", f"Creating repository {name} in {project}")
        return {**self.az.create_repo(project, name), "_created_by_claude": True}

    # ---- work items ----
    def new_pbi(self, project: str, pbi: dict[str, Any], rep: Reporter) -> int:
        types = self.az.work_item_types(project)
        wtype = next((t for t in ("Product Backlog Item", "User Story", "Issue") if t in types), types[0])
        desc = f"<p>{pbi.get('description', '')}</p><p><b>Acceptance:</b> {pbi.get('acceptance', '')}</p><p><i>Created by Claude (DTEK Automation).</i></p>"
        # the active sprint of an old project is the team's board: Claude's items go there only in a project Claude created; elsewhere they stay in the backlog
        sprint = self.az.current_iteration(project) if project in self.owned() else None
        item = self.az.create_item(project, wtype, pbi["title"], desc, iteration=sprint, tags="claude-auto", assigned_to=self._who)
        rep.event("step", f"Created {wtype} #{item['id']}: {pbi['title']}", pbi=str(item["id"]))
        return item["id"]

    def make_tasks(self, project: str, pbi: int, tasks: list[dict[str, Any]], rep: Reporter) -> list[dict[str, Any]]:
        out = []
        it = self.az.current_iteration(project) if project in self.owned() else None
        for t in tasks[:8]:
            w = self.az.create_item(project, "Task", t["title"], f"<p>{t.get('description', '')}</p>", parent=pbi, iteration=it, tags="claude-auto", assigned_to=self._who)
            out.append({"id": w["id"], "title": t["title"], "description": t.get("description", "")})
        rep.event("step", f"Created {len(out)} sub-tasks under PBI #{pbi}")
        return out

    # ---- 2. branches: main + development, and policies so nobody pushes to them directly ----
    def ensure_branches(self, project: str, repo: dict[str, Any], rep: Reporter) -> None:
        rid = repo["id"]
        ours = bool(repo.get("_created_by_claude"))   # branch protections are only ever added to a repo Claude created in this job
        heads = self.az.branches(rid, project)
        if not heads:
            self.first_commit(project, repo, rep)
            heads = self.az.branches(rid, project)
        default = str(repo.get("defaultBranch") or "refs/heads/main").removeprefix("refs/heads/")
        if default not in heads:
            default = "main" if "main" in heads else "master" if "master" in heads else next(iter(heads))
        if "development" not in heads:
            self.az.create_branch(rid, project, "development", heads[default])
            rep.event("step", f"Created branch development from {default}")
            for b in (default, "development") if ours else ():
                ok = self.az.require_review(rid, project, b)
                rep.event("step", f"{'Protected' if ok else 'Could not protect (needs permission)'} branch {b}: changes only by approved pull request")

    def first_commit(self, project: str, repo: dict[str, Any], rep: Reporter) -> None:
        """An empty repository gets a README so that main exists."""
        work = self.cfg.home / gitops.slug(project) / ("_init_" + gitops.slug(repo["name"]))
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True)
        env = self.az.git_env()
        gitops.run(["init", "-q", "-b", "main"], work)
        (work / "README.md").write_text(f"# {repo['name']}\n\nCreated by Claude (DTEK Automation).\n", encoding="utf-8")
        gitops.run(["add", "-A"], work)
        gitops.run(["-c", "user.name=Claude (DTEK Automation)", "-c", "user.email=noreply@anthropic.com", "commit", "-q", "-m", "Initial commit"], work)
        gitops.run(["remote", "add", "origin", repo["remoteUrl"]], work)
        gitops.run(["push", "-u", "origin", "main"], work, env)
        shutil.rmtree(work, ignore_errors=True)
        rep.event("step", "Created branch main with a README")

    # ---- 3. code it ----
    def checkout(self, project: str, repo: dict[str, Any], rep: Reporter) -> Path:
        d = self.cfg.home / gitops.slug(project) / repo["name"]
        env = self.az.git_env()
        if not (d / ".git").is_dir():
            d.parent.mkdir(parents=True, exist_ok=True)
            gitops.run(["clone", "-q", repo["remoteUrl"], str(d)], d.parent, env)
            rep.event("step", f"Project folder: {d}")
        else:
            try:
                dirty = gitops.run(["status", "--porcelain"], d)
            except gitops.GitError as exc:
                if "packed-refs" not in str(exc):
                    raise
                broken = d / ".git" / "packed-refs"   # the PC went off while git wrote its branch list: set it aside and fetch everything again
                broken.replace(broken.with_name("packed-refs.broken"))
                gitops.run(["fetch", "-q", "origin"], d, env)
                gitops.run(["checkout", "-q", "-f", "--detach", "origin/development"], d, check=False)
                rep.event("note", "The local branch list was damaged (the PC was switched off while git wrote it). Repaired it and fetched again.")
                dirty = gitops.run(["status", "--porcelain"], d)
            if dirty:
                if gitops.is_feature(gitops.current(d)) or self._meta.get("own") == "yes":   # Claude's own work and project: whatever an earlier run left is thrown away   # Claude's own unfinished work from a stopped or failed run: start clean
                    gitops.abort_merge(d)
                    gitops.run(["reset", "--hard"], d, check=False)
                    gitops.run(["clean", "-fd"], d, check=False)
                    rep.event("note", "Cleaned up the unfinished work of the earlier run.")
                else:
                    raise gitops.GitError(f"The folder {d} has changes nobody committed. Commit or discard them, then ask again.")
            gitops.run(["fetch", "-q", "origin"], d, env)
        return d

    def build(self, job: dict[str, Any], project: str, repo: dict[str, Any], pbi: int, tasks: list[dict[str, Any]], goal: str, rep: Reporter) -> None:
        d = self.checkout(project, repo, rep)
        self._workdir = d  # remembered so that Stop can clean up a task that was cut off half way
        self.az.set_state(pbi, COMMITTED)  # the PBI is no longer "New" once Claude works on it
        env = self.az.git_env()
        existing_repo = not (repo.get("_created_by_claude") or project in self.owned() or self._meta.get("own") == "yes")   # someone else's code: never disturbed
        only_some = bool((job.get("meta") or {}).get("tasks"))  # the person added just some sub-tasks to an older PBI
        part, branch, parent = 1, "", "development"
        prs: list[dict[str, Any]] = []
        done_tasks: list[dict[str, Any]] = []
        group: list[dict[str, Any]] = []

        fix = str((job.get("meta") or {}).get("fixbranch") or "")   # a TeamPulse bug-fix job: continue the branch of the pull request that was reviewed
        if fix and not gitops.run(["rev-parse", "--verify", "-q", f"origin/{fix}"], d, check=False):
            fix = ""

        def open_branch(stack_on: str) -> str:
            gen = str((job.get("meta") or {}).get("gen") or "")   # a restarted project builds on fresh branches (the old ones are left alone)
            name = fix or (f"feature/{pbi}-" + (f"t{tasks[0]['id']}-" if only_some else "") + gitops.slug(goal.splitlines()[0], 30) + (f"-{gen}" if gen else "") + (f"-part{part}" if part > 1 else ""))
            exists = gitops.run(["rev-parse", "--verify", "-q", f"origin/{name}"], d, check=False)
            local = gitops.run(["rev-parse", "--verify", "-q", name], d, check=False)
            ahead = gitops.run(["log", "--oneline", f"origin/{stack_on}..{name}"], d, check=False) if local else ""
            if not exists and local and ahead:   # an earlier run was cut off: its committed (not yet pushed) sub-tasks stay, and the work continues after them
                gitops.run(["checkout", "-q", name], d)
            else:
                gitops.run(["checkout", "-q", "-B", name, f"origin/{name if exists else stack_on}"], d)  # a branch already on the server is continued, never replaced
            gitops.guard(d)
            rep.event("step", f"Working on branch {name} (from {stack_on})", branch=name)
            return name

        reviewed = [False]

        def raise_pr(final: bool) -> None:
            nonlocal part, parent, branch, group
            if self._meta.get("own") == "yes" and group:   # Claude projects: check the work against the spec first
                self.self_review(d, parent, goal, group, rep)
            if not reviewed[0]:                     # before anything is pushed: run it, show it, and ask
                reviewed[0] = True
                self.local_review(job, project, repo, branch, d, goal, existing_repo, rep)
            gitops.push(d, self.az.git_env())   # a fresh token: the one from the start of a long job may have expired
            lines = gitops.changed_lines(d, parent)
            old = self.az.find_pr(repo["id"], project, branch, parent)  # a pull request that is already open for this branch is reused
            pr = old or self.az.create_pr(repo["id"], project, branch, parent, f"#{pbi} {goal.splitlines()[0][:100]}" + (f" (part {part})" if part > 1 or not final else ""),
                                   self.describe(d, parent, goal, group, lines, pbi, part, prs), self.reviewer_ids(), [pbi])
            url = self.az.pr_url(project, repo["name"], pr["pullRequestId"])
            prs.append({"id": pr["pullRequestId"], "source": branch, "target": parent, "created": time.time(), "stage": "dev", "lines": lines, "url": url, "threads": []})
            rep.event("pr", f"Pull request !{pr['pullRequestId']} into {parent} ({lines} changed lines). Reviewers: {', '.join(self.reviewer_names())}", url=url, branch=branch, lines=str(lines))
            group = []

        if fix:
            cur = self.az.find_pr_from(repo["id"], project, fix)
            if cur:
                parent = str(cur["targetRefName"]).removeprefix("refs/heads/")
        branch = open_branch(parent)
        pushed = gitops.run(["rev-parse", "--verify", "-q", f"origin/{branch}"], d, check=False)
        already = set(re.findall(r"^#(\d+) ", gitops.run(["log", "--format=%s", f"origin/{branch if pushed else parent}..HEAD"], d, check=False), re.M))   # committed, not yet pushed: an earlier run was cut off
        for i, t in enumerate(tasks):
            if self._stopped():
                raise Stopped()
            if str(t["id"]) in already:
                rep.event("step", f"Sub-task #{t['id']} is already committed on this branch: continuing after it ({t['title'][:60]})")
                group.append(t)
                done_tasks.append(t)
                continue
            t0 = time.time()
            self.az.set_state(t["id"], ACTIVE)
            rep.event("step", f"Sub-task #{t['id']} started: {t['title']}")
            prompt = (
                f"You are a senior engineer working in this repository on branch {branch}. Product backlog item: {goal[:1200]}\n"
                f"Do this sub-task now: {t['title']}\n{t.get('description', '')[:1500]}\n\n"
                + (RULES_EXISTING if existing_repo else "") + (RULES_PRO if self._meta.get("own") == "yes" else "") + RULES + FINISH
            )
            rep.event("prompt", prompt)
            self._code_run(prompt, d, rep)
            if existing_repo:
                self.guard_existing(d, rep)
            changed = []
            for ln in gitops.run(["status", "--porcelain"], d).splitlines():          # the first line may have lost its leading space
                m = re.match(r"^\s*[MADRCU?]{1,2}\s+(.+)$", ln)
                if m:
                    changed.append(m.group(1).split(" -> ")[-1].strip().strip('"'))
            ok, out = self.tests(d, changed)
            rep.event("step" if ok else "error", f"Tests: {out}")
            if not ok:
                rep.event("step", "Asking Claude to fix the failing tests once")
                self.ask(f"The tests failed with:\n{out[-1500:]}\nFix the code (or the test if it is wrong). Do not commit.", cwd=str(d), code=True)
                ok, out = self.tests(d, changed)
                rep.event("step" if ok else "error", f"Tests after the fix: {out}")
            sha = gitops.commit_all(d, f"#{t['id']} {t['title']}")
            if sha:
                rep.event("commit", f"{sha} {t['title']} (took {round(time.time() - t0)}s)", sha=sha, task=str(t["id"]))
            else:
                rep.event("note", f"Sub-task #{t['id']} changed nothing.")
            group.append(t)
            done_tasks.append(t)
            last = i == len(tasks) - 1
            size = gitops.changed_lines(d, parent)
            if not last and size >= PR_LIMIT and not fix and self._meta.get("own") != "yes":  # keep each pull request small: raise this one, then stack the next part on it (Claude's own project: one pull request per PBI, nobody reads it)
                raise_pr(False)
                part += 1
                parent = branch
                branch = open_branch(parent)
        if not gitops.run(["log", "--oneline", f"origin/{parent}..HEAD"], d):
            if self._meta.get("own") != "yes":
                raise gitops.GitError("Claude changed nothing, so there is nothing to review.")
            nl = chr(10)   # Claude's own project: the item needs nothing more (already covered, or it does not apply), so a short note is committed and the PBI can complete
            note = Path(d) / "docs" / f"pbi-{pbi}-notes.md"
            note.parent.mkdir(parents=True, exist_ok=True)
            note.write_text(f"# PBI {pbi}{nl}{nl}{goal[:1500]}{nl}{nl}Claude checked the repository against this item and found nothing more to build: it is already covered by the code on development, or it does not apply to this project.{nl}", encoding="utf-8")
            gitops.commit_all(d, f"#{pbi} notes: nothing more to build for this item")
        raise_pr(True)
        if self.job_answer is None:
            self.preview(job, project, repo, branch, d, rep)
        st = self.state()  # re-read: the watcher keeps its memory in the same file
        st[job["id"]] = {"project": project, "repo_id": repo["id"], "repo": repo["name"], "pbi": pbi, "tasks": [t["id"] for t in done_tasks], "prs": prs, "released": False, "goal": goal[:300]}
        self.save(st)

    def self_review(self, d: Path, parent: str, goal: str, group: list[dict[str, Any]], rep: Reporter) -> None:
        """A good developer checks their own work before it goes to review: Claude re-reads the sub-tasks and the diff, fixes every gap (stubs, missing tests, lint, secrets,
        hard-coded text, wrong docs) and commits the fixes. It saves review rounds. Never fatal: if it cannot run, the pull request is raised as it is."""
        nl = chr(10)
        subs = nl.join(f"- #{t['id']} {t['title']}: {str(t.get('description', ''))[:400]}" for t in group) or "- (the fixes asked by the reviewer)"
        rep.event("step", "Checking my own work against the spec before the pull request")
        prompt = (f"You are the senior engineer who wrote this branch. Before it goes to review, check your own work like a strict reviewer. Product backlog item: {goal[:1200]}{nl}"
                  f"The sub-tasks this branch must deliver:{nl}{subs}{nl}"
                  f"Run `git diff origin/{parent}...HEAD --stat` and read the changed files. For every sub-task confirm that its text is met completely in the code, not as a stub or a placeholder. Check: "
                  "tests exist for the new behaviour and pass; lint passes; every setting comes from environment variables with no fallback literal and no secret in the repo; every user-visible text is in the "
                  "localization files; the README and docs match what the code does; no TODO, lorem ipsum or fake data; the rules below are kept. Fix every gap you find in this branch now, with small correct changes. "
                  f"Do not commit. Do not start any other task.{nl}" + RULES_PRO + RULES + FINISH)
        try:
            self._code_run(prompt, d, rep)
            changed = []
            for ln in gitops.run(["status", "--porcelain"], d).splitlines():
                m = re.match(r"^\s*[MADRCU?]{1,2}\s+(.+)$", ln)
                if m:
                    changed.append(m.group(1).split(" -> ")[-1].strip().strip('"'))
            if changed:
                ok, out = self.tests(d, changed)
                rep.event("step" if ok else "error", f"Tests after my own check: {out}")
                sha = gitops.commit_all(d, "Self-review: close the gaps found before review")
                if sha:
                    rep.event("commit", f"{sha} Self-review: close the gaps found before review", sha=sha)
            else:
                rep.event("note", "My own check found nothing to change.")
        except (Stopped, brain.StoppedByUser):
            raise
        except Exception as exc:  # noqa: BLE001 - the pull request goes on without it
            rep.event("note", f"My own check could not run ({type(exc).__name__}); the pull request goes on.")

    def local_review(self, job: dict[str, Any], project: str, repo: dict[str, Any], branch: str, d: Path, goal: str, existing_repo: bool, rep: Reporter) -> None:
        """The work is coded and committed on the local branch, but nothing is pushed yet. Claude runs it on localhost, gives the link, and asks: shall I raise the
        pull request? "Yes" goes on. A change request is done by Claude, shown again, and asked again. "No" leaves the code on the local branch and raises nothing."""
        if self.job_answer is None or self._meta.get("own") == "yes":   # no way to ask, or Claude's own project: TeamPulse reviews the pull request and the admin approves it there
            return
        for round_ in range(6):
            self.previewer.stop(job["id"])
            url = None
            try:
                url = self.previewer.start(job["id"], project, repo["name"], branch, d, lambda m: rep.event("step", m))
            except Exception as exc:  # noqa: BLE001 - no preview must not block the question
                rep.event("note", f"Could not run it on localhost: {str(exc)[:200]}")
            if url:
                rep.event("preview", f"Running on {url} (open it on this PC)", url=url, branch=branch, repo=repo["name"], project=project)
            where = f"It is running on {url}. Look at it." if url else "It has nothing that can run on localhost, so check the code on the branch."
            rep.event("approval", f"I finished the code. {where} Shall I raise the pull request for the reviewers? Say yes, or tell me what to change.", ask="review")
            waited = 0.0
            while True:
                if self._stopped():
                    raise Stopped()
                answer, note = self.job_answer(self._job_id)
                if answer in ("yes", "no", "changes"):
                    break
                if waited >= self.approval_wait:
                    raise Rejected(f"No answer in {round(self.approval_wait / 60)} minutes, so no pull request was raised. The code stays on the local branch {branch}.")
                time.sleep(self.approval_poll)
                waited += self.approval_poll
            if answer == "yes":
                return
            if answer == "no":
                raise Rejected(f"You did not want the pull request, so nothing was pushed. The code stays on the local branch {branch}.")
            rep.event("step", f"Changing it as you asked: {note[:200]}")
            self._code_run(f"You are a senior engineer on branch {branch}. Product backlog item: {goal[:800]}\nThe person looked at the running result and asks for this change: {note}\n"
                           "Make exactly this change, nothing more.\n" + (RULES_EXISTING if existing_repo else "") + (RULES_PRO if self._meta.get("own") == "yes" else "") + RULES + FINISH, d, rep)
            if existing_repo:
                self.guard_existing(d, rep)
            sha = gitops.commit_all(d, f"Change as asked: {note[:80]}")
            rep.event("commit" if sha else "note", f"{sha} Change as asked: {note[:80]}" if sha else "That change did not alter any file.", **({"sha": sha} if sha else {}))
        raise Rejected("Too many change rounds. Nothing was pushed; the code stays on the local branch. Ask again to continue.")

    def _discard_unfinished(self, folder: Path | None = None) -> None:
        """After Stop cut Claude off in the middle of a sub-task: undo a half-done merge and throw away uncommitted edits, so the folder is clean for the next job.
        Only the project folder Claude works in is touched, and committed work is kept."""
        d = folder or getattr(self, "_workdir", None)
        if not d or not (Path(d) / ".git").is_dir():
            return
        gitops.abort_merge(d)
        gitops.run(["reset", "--hard"], d, check=False)
        gitops.run(["clean", "-fd"], d, check=False)

    def guard_existing(self, d: Path, rep: Reporter) -> list[str]:
        """After Claude has coded in someone else's repo: whatever disturbs existing code is undone before it can be committed.
        A deleted or renamed file is brought back, a protected file (lock file, CI, Dockerfile, env) is reverted, and if too many existing files were edited
        Claude is asked to cut them back. Returns the existing files that stay edited."""
        def scan() -> tuple[list[str], list[str], list[str]]:
            restored, reverted, edited = [], [], []
            for line in gitops.run(["status", "--porcelain", "--untracked-files=no"], d).splitlines():
                m = re.match(r"^\s*([MADRCU]{1,2})\s+(.+)$", line)       # the first line may have lost its leading space
                if not m:
                    continue
                code, path = m.group(1), m.group(2).strip().strip('"')
                if " -> " in path:                                  # a rename: the old file comes back, the new name stays as an extra file
                    path = path.split(" -> ")[0]
                    code = " D"
                if "D" in code:
                    gitops.run(["checkout", "HEAD", "--", path], d, check=False)
                    restored.append(path)
                elif protected(path):
                    gitops.run(["checkout", "HEAD", "--", path], d, check=False)
                    reverted.append(path)
                elif "M" in code or "A" in code:
                    edited.append(path)
            return restored, reverted, edited

        restored, reverted, edited = scan()
        if len(edited) > MAX_EXISTING_EDITS:
            rep.event("note", f"Claude edited {len(edited)} existing files; asking it to cut that back to what is strictly needed.")
            self.ask("You changed these EXISTING files: " + ", ".join(edited[:30]) + ". Undo every change to an existing file that the feature does not strictly need in order to plug in "
                     "(put new work in new files instead). Do not commit.", cwd=str(d), code=True)
            more_restored, more_reverted, edited = scan()
            restored, reverted = restored + more_restored, reverted + more_reverted
        if restored or reverted:
            rep.event("note", "Kept the existing code safe: " + (f"brought back {len(restored)} deleted or renamed file(s) ({', '.join(restored[:5])}). " if restored else "")
                      + (f"reverted {len(reverted)} protected file(s) ({', '.join(reverted[:5])})." if reverted else ""))
        if edited:
            rep.event("note", f"Existing files edited to plug the feature in ({len(edited)}): {', '.join(edited[:8])}")
        return edited

    def _code_run(self, prompt: str, d: Path, rep: Reporter) -> str:
        """One coding run. If Claude does not answer, it is tried once more before the job is given up (a single empty answer must not fail the job)."""
        try:
            return self.ask(prompt, cwd=str(d), code=True)
        except brain.StoppedByUser:
            raise
        except brain.BrainError as exc:
            if "usage limit" in str(exc):
                raise
            rep.event("note", f"Claude did not answer ({str(exc)[:90]}). Trying once more.")
            time.sleep(3)
            return self.ask(prompt, cwd=str(d), code=True)

    def preview(self, job: dict[str, Any], project: str, repo: dict[str, Any], branch: str, d: Path, rep: Reporter) -> None:
        """Runs the finished work on this PC and reports its localhost link (the server shows it on Micro Management and e-mails it)."""
        try:
            url = self.previewer.start(job["id"], project, repo["name"], branch, d, lambda m: rep.event("step", m))
        except Exception as exc:  # noqa: BLE001 - a preview problem must never undo finished work
            rep.event("note", f"Could not run it on localhost: {str(exc)[:300]}")
            return
        if url:
            rep.event("preview", f"Running on {url} (open it on this PC)", url=url, branch=branch, repo=repo["name"], project=project)

    def describe(self, d: Path, parent: str, goal: str, tasks: list[dict[str, Any]], lines: int, pbi: int, part: int, prs: list[dict[str, Any]]) -> str:
        stat = gitops.run(["diff", "--stat", f"origin/{parent}...HEAD"], d, check=False)[-1200:]
        what = ""
        try:
            what = self.ask(f"Write 3 short lines for a pull request: what changed and why. Goal: {goal[:600]}\nDiff summary:\n{stat}\nPlain text only.")[:700]
        except brain.BrainError:
            what = goal.splitlines()[0]
        stacked = f"\n\n**Stacked on** !{prs[-1]['id']} (review that one first)." if prs else ""
        changed = [ln.split("\t", 1) for ln in gitops.run(["diff", "--name-status", f"origin/{parent}...HEAD"], d, check=False).splitlines() if "\t" in ln]
        existing_edited = [p[1] for p in changed if p[0] == "M"]
        existing_note = ("None. Only new files were added." if not existing_edited else f"{len(existing_edited)} file(s), each a small edit to plug the feature in: " + ", ".join(existing_edited[:12]))
        return (f"## What and why\n{what}\n\n## Changes\n" + "\n".join(f"- #{t['id']} {t['title']}" for t in tasks) + f"\n\n## Existing code touched\n{existing_note}\n\n## Testing\nTests were run before this pull request was raised.\n\n"
                f"## Ticket\nPBI #{pbi}\n\n## Size\n{lines} changed lines (limit {PR_LIMIT}). Part {part}.{stacked}\n\n*Raised by Claude (DTEK Automation). One logical change per pull request.*")

    def project_roots(self, d: Path, paths: list[str]) -> list[Path]:
        """The projects Claude's changes belong to: for each changed file the nearest folder above it that has a package.json or Python tests. A repo with
        frontend/ and backend/ folders is tested in the one that was changed. The repo root when nothing more specific is found."""
        roots: list[Path] = []
        for p in paths:
            cur = (d / p.strip().strip('"')).parent
            while True:
                if (cur / "package.json").is_file() or (cur / "pytest.ini").is_file() or ((cur / "tests").is_dir() and any((cur / "tests").glob("test_*.py"))):
                    roots.append(cur)
                    break
                if cur == d or d not in cur.parents:
                    break
                cur = cur.parent
        return list(dict.fromkeys(roots)) or [d]

    def tests(self, d: Path, paths: list[str] | None = None) -> tuple[bool, str]:
        """Runs the checks of every project Claude changed (see `project_roots`) and reports all of them."""
        results = []
        for root in self.project_roots(d, paths or []):
            ok, text = self._tests_in(root)
            where = root.relative_to(d).as_posix() if root != d else "."
            results.append((ok, f"{where}: {text}" if len(self.project_roots(d, paths or [])) > 1 else text))
            if not ok:
                break
        return all(ok for ok, _ in results), "; ".join(t for _, t in results)

    def _tests_in(self, d: Path) -> tuple[bool, str]:
        """The project's own checks: its tests and, when it has one, its linter (node projects get their packages installed first)."""
        steps: list[list[str]] = []
        pkg = d / "package.json"
        if pkg.is_file():
            text = pkg.read_text(encoding="utf-8", errors="ignore")
            npm = shutil.which("npm") or "npm"
            if '"test"' in text and "no test specified" not in text:
                steps.append([npm, "test", "--silent"])
            if '"lint"' in text:
                steps.append([npm, "run", "lint", "--silent"])
            if steps and not (d / "node_modules").is_dir():
                try:
                    subprocess.run([npm, "install", "--no-audit", "--no-fund"], cwd=str(d), capture_output=True, text=True, timeout=900)
                except (subprocess.TimeoutExpired, OSError):
                    return False, "could not install the project's packages"
        elif (d / "tests").is_dir() or (d / "pytest.ini").is_file():
            steps.append([sys.executable, "-m", "pytest", "-q", "-x"])
        if not steps:
            return True, "no tests found in this project"
        last = ""
        for cmd in steps:
            try:
                r = subprocess.run(cmd, cwd=str(d), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
            except (subprocess.TimeoutExpired, OSError) as exc:
                return False, f"could not run {' '.join(cmd[-2:])} ({type(exc).__name__})"
            tail = ((r.stdout or "") + (r.stderr or "")).strip()[-600:]
            last = tail.splitlines()[-1] if tail else ""
            if r.returncode != 0:
                return False, f"{' '.join(cmd[1:3])} failed. {last}"
        return True, f"passed ({len(steps)} check{'s' if len(steps) != 1 else ''}). {last}"

    # ---- 4. follow the pull requests until they are merged ----
    def follow(self, report_for: Callable[[str], Reporter]) -> None:
        st = self.state()
        changed = False
        for jid, rec in list(st.items()):
            if jid.startswith("_") or rec.get("finished"):
                continue
            rep = report_for(jid)
            try:
                if self._follow_one(jid, rec, rep):
                    changed = True
            except brain.StoppedByUser:
                self._discard_unfinished(self.cfg.home / gitops.slug(rec["project"]) / rec["repo"])
                rep.event("note", "Stopped by you while answering a pull request. It will continue after Start.")
            except (AzdoError, gitops.GitError, brain.BrainError) as exc:
                rep.event("error", f"While following the pull requests: {exc}")
        if changed:
            self.save(st)

    def _follow_one(self, jid: str, rec: dict[str, Any], rep: Reporter) -> bool:
        project, rid = rec["project"], rec["repo_id"]
        changed = False
        snapshot: list[dict[str, Any]] = []
        for act in rep.actions():                      # an admin pressed Accept or Decline on a pull request
            pr = next((p for p in rec["prs"] if p["id"] == act.get("pr") and not p.get("closed")), None)
            if pr is None:
                continue
            try:
                if act.get("do") == "accept":
                    self.az.accept_pr(rid, project, pr["id"])
                    rep.event("review", f"Pull request !{pr['id']} accepted by {act.get('by', 'an admin')} in Team Pulse", url=pr["url"])
                else:
                    self.az.decline_pr(rid, project, pr["id"])
                    rep.event("review", f"Pull request !{pr['id']} declined by {act.get('by', 'an admin')} in Team Pulse", url=pr["url"])
            except AzdoError as exc:
                rep.event("error", f"Could not {act.get('do')} pull request !{pr['id']} (Azure DevOps said no): {str(exc)[:300]}", url=pr["url"])
        for pr in rec["prs"]:
            if pr.get("closed"):
                continue
            info = self.az.pr(rid, project, pr["id"])
            now_target = str(info.get("targetRefName") or "").removeprefix("refs/heads/")
            if now_target and now_target != pr["target"]:   # TeamPulse moved a stacked part to development after its base was merged
                pr["target"] = now_target
                changed = True
            try:
                open_threads = len(self.az.pr_threads_open(rid, project, pr["id"])) if info["status"] == "active" else 0
            except AzdoError:
                open_threads = 0
            snapshot.append({
                "id": pr["id"], "source": pr["source"], "target": pr["target"], "url": pr["url"], "status": info["status"], "merge": str(info.get("mergeStatus", "")),
                "created": pr["created"], "stage": pr["stage"], "lines": pr.get("lines", 0), "threads": open_threads,
                "reviewers": [{"name": str(r.get("displayName", "")), "vote": int(r.get("vote", 0)), "required": bool(r.get("isRequired", False))} for r in info.get("reviewers", [])],
            })
            if info["status"] in ("completed", "abandoned"):
                pr["result"] = info["status"]
            if info["status"] == "completed":
                pr["closed"] = True
                changed = True
                rep.event("review", f"Pull request !{pr['id']} approved and merged into {pr['target']}", waited=str(round(time.time() - pr["created"])), url=pr["url"])
            elif info["status"] == "abandoned":
                pr["closed"] = True
                changed = True
                rep.event("review", f"Pull request !{pr['id']} was abandoned", url=pr["url"])
            else:
                if info.get("mergeStatus") == "conflicts":
                    changed = self.fix_conflicts(rec, pr, rep) or changed
                else:
                    changed = self.answer_comments(rec, pr, rep) or changed
        key = json.dumps(snapshot, sort_keys=True)
        if snapshot and key != rec.get("live_sent"):
            rep.live(snapshot)
            rec["live_sent"] = key
            changed = True
        # stacked pull requests: when the one underneath is merged, the next one is moved to `development`, so that merging it really brings its part in
        for pr in rec["prs"]:
            if pr.get("closed") or pr["stage"] != "dev" or pr["target"] == "development":
                continue
            base = next((b for b in rec["prs"] if b["source"] == pr["target"] and b.get("result") == "completed"), None)
            if base is not None:
                self.az.retarget_pr(rid, project, pr["id"], "development")
                rep.event("step", f"Pull request !{base['id']} is merged, so !{pr['id']} now targets development.", url=pr["url"])
                pr["target"] = "development"
                changed = True
        if all(p.get("closed") for p in rec["prs"]) and not rec["released"]:
            if all(self.az.pr(rid, project, p["id"])["status"] == "completed" for p in rec["prs"] if p["stage"] == "dev"):
                heads = self.az.branches(rid, project)
                default = "main" if "main" in heads else "master" if "master" in heads else None
                if default and "development" in heads:
                    pr = self.az.create_pr(rid, project, "development", default, f"Release: #{rec['pbi']} {rec['goal'].splitlines()[0][:90]}",
                                           f"## Release\nPromotes development to {default}.\n\nIncludes PBI #{rec['pbi']}. All feature pull requests were approved and merged into development first.\n\n*Raised by Claude (DTEK Automation).*",
                                           self.reviewer_ids(), [rec["pbi"]])
                    url = self.az.pr_url(project, rec["repo"], pr["pullRequestId"])
                    rec["prs"].append({"id": pr["pullRequestId"], "source": "development", "target": default, "created": time.time(), "stage": "release", "lines": 0, "url": url, "threads": []})
                    rep.event("pr", f"Release pull request !{pr['pullRequestId']} development into {default}. Reviewers: {', '.join(self.reviewer_names())}", url=url)
                    rec["released"] = True
                    changed = True
            else:
                rec["finished"] = True
                rep.finish(False, "A pull request was abandoned, so the work was not merged.")
                changed = True
        elif rec["released"] and all(p.get("closed") for p in rec["prs"]):
            rec["finished"] = True
            if any(p["stage"] == "release" and p.get("result") != "completed" for p in rec["prs"]):
                rep.finish(False, "The release pull request was abandoned, so nothing reached main.")
                return True
            for t in rec["tasks"]:
                self.az.set_state(t, CLOSED)
            self.az.set_state(rec["pbi"], CLOSED)
            rep.finish(True, "Merged into main. Sub-tasks and PBI are closed.")
            changed = True
        return changed

    def fix_conflicts(self, rec: dict[str, Any], pr: dict[str, Any], rep: Reporter) -> bool:
        """The target branch moved and this pull request now conflicts. Claude merges the target into the feature branch, resolves every conflict,
        runs the tests and pushes the merge (never a force push), so the pull request is mergeable again without a person."""
        tries = pr.get("conflict_tries", 0)
        if tries >= 3 and time.time() - float(pr.get("conflict_ts", 0)) > 900:   # three tries in a row did not work: after a quarter of an hour (the code or the target changed) it starts again
            tries = 0
        if tries >= 3 or self.stop_check():
            return False
        pr["conflict_tries"], pr["conflict_ts"] = tries + 1, time.time()
        d = self.cfg.home / gitops.slug(rec["project"]) / rec["repo"]
        if gitops.run(["status", "--porcelain"], d):
            return False
        env = self.az.git_env()
        gitops.run(["fetch", "-q", "origin"], d, env)
        gitops.run(["checkout", "-q", pr["source"]], d)
        gitops.guard(d)
        gitops.run(["reset", "-q", "--hard", f"origin/{pr['source']}"], d)
        rep.event("step", f"Pull request !{pr['id']} has merge conflicts with {pr['target']}. Claude is resolving them (try {tries + 1} of 3).", url=pr["url"])
        files = gitops.merge_in(d, pr["target"])
        if files:
            rep.event("step", f"Conflicts in: {', '.join(files[:8])}")
            locks = [f for f in files if Path(f).name in ("package-lock.json", "yarn.lock", "pnpm-lock.yaml", "pubspec.lock")]   # a lock file is rebuilt, never merged by hand
            for f in locks:
                gitops.run(["checkout", "--ours", "--", f], d, check=False)
                gitops.run(["add", "--", f], d, check=False)
            files = [f for f in files if f not in locks]
            if files:
                self.ask("Git stopped a merge of the target branch into this feature branch because of conflicts in these files:" + chr(10) + chr(10).join(files) + chr(10) +
                         "Open each one and resolve every conflict (the parts between <<<<<<<, ======= and >>>>>>>), keeping what BOTH sides intended. Remove all markers. "
                         "Do not commit and do not run git.", cwd=str(d), code=True)
            for f in locks:
                if Path(f).name == "package-lock.json":
                    try:
                        subprocess.run(["npm", "install", "--package-lock-only", "--ignore-scripts", "--no-audit", "--no-fund"], cwd=str(d / Path(f).parent), capture_output=True, text=True, timeout=300, shell=(os.name == "nt"))
                    except (OSError, subprocess.SubprocessError):
                        pass
            left = gitops.markers_left(d, files) if files else []
            if left:
                gitops.abort_merge(d)
                rep.event("error", f"Could not resolve the conflicts in {', '.join(left)}. The merge was undone; Claude will try again.")
                return True
            ok, out = self.tests(d)
            rep.event("step" if ok else "error", f"Tests after resolving the conflicts: {out}")
            if not ok:
                self.ask(f"The tests failed after resolving merge conflicts:\n{out[-1500:]}\nFix the code. Do not commit.", cwd=str(d), code=True)
        sha = gitops.commit_all(d, f"Merge {pr['target']} into {pr['source']} and resolve conflicts") or gitops.run(["rev-parse", "--short", "HEAD"], d)
        gitops.push(d, env)
        rep.event("commit", f"{sha} merged {pr['target']} into the branch; conflicts resolved", sha=sha, url=pr["url"])
        return True

    def answer_comments(self, rec: dict[str, Any], pr: dict[str, Any], rep: Reporter) -> bool:
        """Review comments get an answer the same day: Claude changes the code on the feature branch and replies."""
        if pr["stage"] != "dev":
            return False
        new = [c for c in self.az.pr_threads_open(rec["repo_id"], rec["project"], pr["id"]) if c.split("|")[0] not in pr["threads"]]
        if not new:
            return False
        d = self.cfg.home / gitops.slug(rec["project"]) / rec["repo"]
        if gitops.run(["status", "--porcelain"], d):
            return False
        env = self.az.git_env()
        gitops.run(["fetch", "-q", "origin"], d, env)
        gitops.run(["checkout", "-q", pr["source"]], d)
        gitops.guard(d)
        gitops.run(["reset", "-q", "--hard", f"origin/{pr['source']}"], d)
        notes = "\n".join(c.split("|", 1)[1] for c in new)
        rep.event("review", f"Reviewer comments on !{pr['id']}: {notes[:600]}", url=pr["url"])
        self.ask(f"A reviewer left these comments on this branch:\n{notes}\nChange the code to address them. Do not commit.", cwd=str(d), code=True)
        sha = gitops.commit_all(d, "Address review comments")
        if sha:
            gitops.push(d, env)
            rep.event("commit", f"{sha} Address review comments", sha=sha)
        for c in new:
            tid = c.split("|")[0]
            self.az.reply(rec["repo_id"], rec["project"], pr["id"], int(tid), f"Updated{' in ' + sha if sha else ''}. Please take another look.")
            pr["threads"].append(tid)
        return True
