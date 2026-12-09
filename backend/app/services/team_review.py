"""TeamPulse tech lead: watches the two developers' repos, scores each push against the written spec and e-mails feedback.

It only READS the repos (commits, files, pull requests). It never writes code, merges, approves or deletes anything. The only things it
creates are Azure Boards work items (once per app) and e-mails, and ONLY when "live" is switched on. Until then everything it would
create or send is kept in a preview outbox ("test mode"), so nothing reaches the developers by accident.

Spec text lives in teampulse_spec/*.md (copied from the manager's master instruction); nothing is invented here.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import re
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger("pr_assistant.team_review")

ORG = "dteksoftware"
PROJECT = "Lawyer AI"
from ..config import PROJECT_ROOT as _ROOT  # noqa: E402,F401 - importing config loads the .env, so the addresses below are available

# No personal e-mail address lives in the code: they come from the environment (.env locally, Render settings when deployed).
MANAGER = (os.getenv("TEAMPULSE_MANAGER_EMAIL") or (os.getenv("ADMIN_EMAILS") or "").split(",")[0]).strip().lower()
SPEC_DIR = Path(__file__).with_name("teampulse_spec")
APPS: dict[str, dict[str, str]] = {
    "DoseCircle": {"owner": "Monika Balamani", "email": (os.getenv("TEAMPULSE_DOSECIRCLE_EMAIL") or "").strip().lower(), "repo": "DoseCircle", "spec": "dosecircle.md"},
    "UseItUp": {"owner": "Abinaya Sekar", "email": (os.getenv("TEAMPULSE_USEITUP_EMAIL") or "").strip().lower(), "repo": "UseItUp", "spec": "useitup.md"},
}
AREAS = {"specMatch": 25, "dbApi": 20, "ui": 15, "quality": 15, "tests": 10, "security": 10, "git": 5}
AREA_LABEL = {"specMatch": "Spec match", "dbApi": "Database and API", "ui": "UI, colors, texts, translations", "quality": "Code quality", "tests": "Tests", "security": "Security", "git": "Git discipline"}

# (number, title, week, what "done" means). App-specific lines are filled in by _criteria().
DEV_SPRINT = (os.getenv("TEAMPULSE_DEV_SPRINT") or "Lawyer AI" + chr(92) + "Sprint5").strip()   # the sprint TeamPulse puts a developer's PBIs and sub-tasks in
ITEMS = [
    (1, "Project setup, CI pipeline, lint rules", 1, "Repo has main (protected), development and feature/<item-id>-<name> branches; CI pipeline runs lint and tests on every PR; lint rules for Flutter (null safety, no print) and Node.js 20/Express; environment variables for all config."),
    (2, "Database schema and migrations", 1, "PostgreSQL schema and migrations match the spec tables, columns, check constraints and indexes exactly."),
    (3, "Authentication API", 2, "{auth} JWT access token 15 minutes plus refresh token 7 days; /api/v1 JSON camelCase; error shape {\"error\":{\"code\",\"message\"}}; one success and one failure test per endpoint."),
    (4, "Core feature API", 2, "All endpoints listed in the spec exist under /api/v1 with Joi or Zod validation, parameterized SQL only, the spec's business rules enforced, one success and one failure test per endpoint."),
    (5, "Mobile UI screens", 3, "All screens in the spec exist (Flutter, one state solution: Provider or Riverpod), exact colors, fonts and English texts from the spec, tap targets 48x48 dp, contrast 4.5:1, every text in the localization files."),
    (6, "Notifications", 3, "{notif}"),
    (7, "Tests and documentation", 4, "At least 60% coverage on business rules; every endpoint has a success and a failure test; README explains setup, run and API."),
    (8, "Demo build", 4, "A demo build of the app runs end to end on a phone or emulator against the API, covering every MVP feature in the spec, with a short demo script."),
]
APP_AUTH = {"DoseCircle": "Phone number + OTP sign-up/login (POST /auth/otp/request, /auth/otp/verify, /auth/refresh).", "UseItUp": "Email + password sign-up/login with bcrypt hashing (POST /auth/register, /auth/login, /auth/refresh)."}
APP_NOTIF = {
    "DoseCircle": "Dose alarms repeat every 10 minutes up to 3 times; missed-dose alert to caregivers 30 minutes after the scheduled time, once per dose; refill reminder once when quantity is 5 or fewer.",
    "UseItUp": "Expiry alerts at 8:00 AM two days before and on the expiry day (user's local time), at most one alert per item per trigger.",
}

SECRET_RE = re.compile(
    r"(AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----|sk-ant-[A-Za-z0-9_\-]{20,}|ghp_[A-Za-z0-9]{30,}|xox[bp]-[A-Za-z0-9\-]{20,}"
    r"|(?i:password|passwd|secret|api[_-]?key|token)\s*[:=]\s*['\"][^'\"\s]{8,}['\"])")
DOC_ONLY = re.compile(r"(^|/)(readme[^/]*|[^/]+\.md)$", re.I)
CODE_EXT = (".dart", ".js", ".ts", ".json", ".yaml", ".yml", ".sql", ".py", ".md", ".arb", ".gradle", ".kt", ".swift", ".html", ".css", ".env", ".sh", ".txt", ".xml")
MAX_FILE_CHARS, MAX_TOTAL_CHARS, MAX_COMMITS = 6000, 70000, 15
DEADLINE = "2026-12-15"  # every project ends on this day unless it is added with its own end date
DAILY_MAIL_HOUR = 18  # every day at 6 PM IST the manager gets the short status mail


def _spec(name: str) -> str:
    return (SPEC_DIR / name).read_text(encoding="utf8")


from .claude_dev import ClaudeDevMixin, branch_name  # noqa: E402


class TeamReview(ClaudeDevMixin):
    def __init__(self, client: Any, claude: Any, mailer: Any, state_file: str, model: str | None = None, tz_offset_min: int = 330, store: Any = None) -> None:
        self.client, self.claude, self.mailer, self.model = client, claude, mailer, model
        self.store = store   # a database store (free Postgres): the server has no disk, so without it everything is lost at every restart
        self.state_file = Path(state_file)
        self.tz = timezone(timedelta(minutes=tz_offset_min))
        self.state: dict[str, Any] = self._load()
        self.apps: dict[str, dict[str, Any]] = self._projects()
        self._lock = asyncio.Lock()
        self.busy: set[str] = set()

    # -- state ------------------------------------------------------------------------------------------------------
    def _load(self) -> dict[str, Any]:
        try:
            d = self.store.get("team_review") if self.store is not None else None
            if d is None:
                d = json.loads(self.state_file.read_text(encoding="utf8"))
            if isinstance(d, dict):
                d.setdefault("live", False)
                d.setdefault("apps", {})
                d.setdefault("outbox", [])
                d.setdefault("daily", {})
                d.setdefault("projects", {})
                return d
        except (OSError, ValueError):
            pass
        return {"live": False, "apps": {}, "outbox": [], "daily": {}, "projects": {}}

    def _projects(self) -> dict[str, dict[str, Any]]:
        """Every person + project being watched. DoseCircle and UseItUp are built in; more are added from the Team Reviews page."""
        out: dict[str, dict[str, Any]] = {}
        for name, c in APPS.items():
            out[name] = {**c, "specText": _spec(c["spec"]), "weeks": 4, "endDate": DEADLINE, "tasks": [], "builtIn": True, "ai": False}
        for name, c in (self.state.get("projects") or {}).items():
            if isinstance(c, dict) and c.get("email") and c.get("repo"):
                out[name] = {"owner": c.get("owner", ""), "email": c["email"], "repo": c["repo"], "specText": c.get("specText", ""),
                             "weeks": int(c.get("weeks") or 4), "endDate": c.get("endDate") or DEADLINE, "tasks": c.get("tasks") or [], "builtIn": False,
                             "hours": c.get("hours", 0), "changes": c.get("changes") or [],
                             "ai": bool(c.get("ai"))}
        return out

    def add_project(self, name: str, owner: str, email: str, repo: str, spec_text: str, weeks: int = 4, tasks: list[dict[str, Any]] | None = None, end_date: str = "", hours: float = 0) -> dict[str, Any]:
        name = re.sub(r"\s+", " ", name).strip()[:60]
        ai = owner.strip().lower() == "claude"  # "Claude" is the default person: the Automation worker builds it, TeamPulse reviews it
        if ai and "@" not in email:
            email = MANAGER
        if not name or not owner.strip() or "@" not in email or not repo.strip():
            raise ValueError("Give the project name, the person's name and e-mail, and the repository.")
        clean = [{"title": str(t.get("title", ""))[:200], "week": max(1, min(int(t.get("week") or 1), 26)), "criteria": str(t.get("criteria", ""))[:2000]}
                 for t in (tasks or []) if isinstance(t, dict) and str(t.get("title", "")).strip()][:40]
        self.state["projects"][name] = {"owner": owner.strip()[:80], "email": email.strip().lower()[:120], "repo": repo.strip()[:100], "specText": spec_text[:60000],
                                        "weeks": max(1, min(int(weeks or 4), 26)), "endDate": self._valid_date(end_date) or (self._now().date() + timedelta(days=7 * max(1, min(int(weeks or 4), 26)))).strftime("%Y-%m-%d"), "tasks": clean}
        self.state["projects"][name]["ai"] = ai
        if ai and float(hours or 0) > 0:  # Claude works by hours: it must be finished before they run out
            h = max(1.0, min(float(hours), 2000.0))
            end = time.time() + h * 3600   # the end date is only a guide: the hours count while the worker is on
            self.state["projects"][name].update({"hours": h, "used": 0.0, "clockTs": time.time(), "endDate": datetime.fromtimestamp(end, self.tz).strftime("%Y-%m-%d")})
        self.apps = self._projects()
        self.save()
        return self.apps[name]

    @staticmethod
    def _valid_date(v: str) -> str:
        try:
            return datetime.strptime(str(v)[:10], "%Y-%m-%d").strftime("%Y-%m-%d")
        except ValueError:
            return ""

    def _end_date(self, app: str):
        return datetime.strptime(self._valid_date(self.apps[app].get("endDate", "")) or DEADLINE, "%Y-%m-%d").date()

    def _due(self, app: str, week: int):
        """Spreads the task weeks over the time left until the project's end date (week = share of the plan)."""
        start = datetime.strptime(self._app(app)["started"], "%Y-%m-%d").date()
        weeks = max(int(self.apps[app].get("weeks", 4)), week, 1)
        span = max(1, (self._end_date(app) - start).days)
        return start + timedelta(days=round(span * week / weeks))

    def remove_project(self, name: str) -> bool:
        """Stops watching a project you added. The repo, its code and its work items are left alone."""
        if name not in self.state["projects"]:
            return False
        self.state["projects"].pop(name)
        self.apps = self._projects()
        self.save()
        return True

    def save(self) -> None:
        if self.store is not None:
            try:
                self.store.put("team_review", self.state)
                return
            except Exception as exc:  # noqa: BLE001 - fall back to the file
                log.warning("could not save team review state to the database (%s)", type(exc).__name__)
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = str(self.state_file) + ".tmp"
            Path(tmp).write_text(json.dumps(self.state), encoding="utf8")
            os.replace(tmp, self.state_file)
        except OSError as exc:
            log.warning("could not save team review state (%s)", type(exc).__name__)

    @property
    def live(self) -> bool:
        return bool(self.state.get("live"))

    def set_live(self, on: bool) -> None:
        self.state["live"] = bool(on)
        self.save()

    def _app(self, app: str) -> dict[str, Any]:
        a = self.state["apps"].setdefault(app, {})
        a.setdefault("started", datetime.now(self.tz).strftime("%Y-%m-%d"))
        a.setdefault("heads", {})
        a.setdefault("prs", [])
        a.setdefault("watch", {})
        a.setdefault("scores", [])
        a.setdefault("last", None)
        a.setdefault("items", {})
        a.setdefault("violations", [])
        if self.is_ai(app) and not a.get("vfix2"):   # one-time: the worker's first setup commit was wrongly noted as a direct push before it was exempted
            a["violations"] = [v for v in a["violations"] if "went straight to" not in v and "before TeamPulse confirmed" not in v]
            a["vfix2"] = True
        return a

    def _now(self) -> datetime:
        return datetime.now(self.tz)

    # -- work items (Azure Boards) ------------------------------------------------------------------------------------
    def plan_items(self, app: str) -> list[dict[str, Any]]:
        cfg, start = self.apps[app], datetime.strptime(self._app(app)["started"], "%Y-%m-%d")
        out = []
        items = [(i + 1, t["title"], t["week"], t["criteria"] or "As described in the project spec.") for i, t in enumerate(cfg.get("tasks") or [])] or ITEMS
        last = items[-1][2] if items else 1
        items = [*items, *[(len(items) + i + 1, c["title"], last, c["criteria"]) for i, c in enumerate(cfg.get("changes") or [])]]  # change requests are more work items after the standard ones
        total = len(items)
        for n, title, week, crit in items:
            crit = crit.replace("{auth}", APP_AUTH.get(app, "Authentication as described in the project spec.")).replace("{notif}", APP_NOTIF.get(app, "Notifications as described in the project spec."))
            out.append({"n": n, "title": f"[{app}] {n}. {title}", "week": week, "due": self._due(app, week).strftime("%Y-%m-%d"),
                        "assignee": "Claude" if cfg.get("ai") else cfg["email"], "acceptance": f"{crit}\nSpec: see the {app} section of the TeamPulse specification.",
                        "description": f"{app} item {n} of {total}, owner {cfg['owner']}. Due {self._due(app, week).strftime('%Y-%m-%d')}. Final end date for the whole project: {self._end_date(app).strftime('%Y-%m-%d')}."})
        return out

    async def create_items(self, app: str, force: bool = False) -> dict[str, Any]:
        """Creates the work items once per project. In test mode it only returns the plan (unless the manager asked for it: force)."""
        if self.is_ai(app) and (self.live or force):
            try:
                await self.create_repo(app)   # the worker needs the repo to exist before it can branch in it
            except Exception as exc:  # noqa: BLE001
                log.warning("repo for %s could not be created (%s)", app, type(exc).__name__)
                raise
            await self.tasks_from_spec(app)
        plan = self.plan_items(app)
        if not (self.live or force):
            return {"app": app, "created": False, "reason": "test mode: nothing was created", "plan": plan}
        st = self._app(app)
        types = await self.client.list_work_item_types(ORG, PROJECT)
        wtype = next((t for t in ("Product Backlog Item", "User Story", "Task") if t in types), types[0] if types else "Task")
        made = []
        for it in plan:
            if str(it["n"]) in st["items"]:
                continue
            kw = dict(description=it["description"], acceptance_criteria=it["acceptance"], tags=f"TeamPulse;{app}" + (";Claude" if self.is_ai(app) else ""))
            try:
                res = await self.client.create_work_item(ORG, PROJECT, wtype, it["title"], assigned_to=it["assignee"], **kw)
            except Exception:  # noqa: BLE001 - "Claude" is not an Azure DevOps user in every organization: then it is left unassigned and tagged Claude
                if not self.is_ai(app):
                    raise
                res = await self.client.create_work_item(ORG, PROJECT, wtype, it["title"], **kw)
            st["items"][str(it["n"])] = {"id": res.get("id"), "title": it["title"], "due": it["due"], "type": wtype}
            made.append(res.get("id"))
            if self.is_ai(app):  # the worker builds from sub-tasks: TeamPulse makes them under the PBI (the worker adds more if it needs)
                st["items"][str(it["n"])]["subs"] = await self._claude_subtasks(app, res.get("id"), it)
        self.save()
        if self.is_ai(app) and made:
            await self._claude_items_mail(app)
        return {"app": app, "created": True, "workItemType": wtype, "ids": made}

    async def tasks_from_spec(self, app: str) -> int:
        """A Claude project with a spec but no task list: the standard 8 PBIs stay (setup, database, auth, core API, UI, notifications, tests, demo), and TeamPulse
        decides from the spec what "done" means inside each one: those lines become the sub-tasks. The person gives only the spec."""
        cfg, st = self.apps[app], self._app(app)
        if cfg.get("tasks") or st["items"] or len(str(cfg.get("specText") or "").strip()) < 40:
            return 0
        std = "\n".join(f"{n}. {t} - standard rule: {c.replace('{auth}', '').replace('{notif}', 'notifications as the spec says')[:300]}" for n, t, _w, c in ITEMS)
        try:
            res = await self._ask("These are the 8 standard work items of every project:\n" + std + "\n\nRead the project spec below. For EACH of the 8 items decide what has to be built for THIS spec "
                                  "(its features, rules, database tables, API endpoints, screens and texts) and write it as 3 to 7 short, testable lines (one thing per line). If an item does not apply to this spec "
                                  "(for example no notifications), say so in one line. Keep items 1-4 and 6-8 as named. Item 5 is the UI: decide from the spec whether it is a web app, a mobile app or both (do not assume Flutter), "
                                  "list ONE line per screen the features need (for example the farmer entry form, the knowledge library, the weather plan) with the main fields and texts, and give it a fitting title that still contains 'UI'. "
                                  'Answer JSON only: {"tasks": [{"n": 1, "title": "only for item 5", "criteria": "line 1\nline 2"}]}\n\nSPEC:\n' + str(cfg["specText"])[:12000])
        except Exception as exc:  # noqa: BLE001 - the standard wording is used instead
            log.warning("tasks from the spec for %s failed (%s)", app, type(exc).__name__)
            return 0
        got = {int(t["n"]): str(t.get("criteria", "")).strip() for t in (res.get("tasks") or []) if isinstance(t, dict) and str(t.get("n", "")).isdigit()}
        names = {int(t["n"]): str(t.get("title", "")).strip() for t in (res.get("tasks") or []) if isinstance(t, dict) and str(t.get("n", "")).isdigit()}
        tasks = [{"title": (names.get(n) or t)[:120] if n == 5 and "ui" in names.get(n, "").lower() else t, "week": w, "criteria": (got.get(n) or "")[:2000] or c} for n, t, w, c in ITEMS]
        if not any(got.values()):
            return 0
        self.state["projects"][app]["tasks"] = tasks
        self.apps = self._projects()
        self.save()
        return len(tasks)

    @staticmethod
    def _sub_titles(it: dict[str, Any]) -> list[str]:
        """The acceptance text, one sub-task per line or sentence (at most 6), plus tests and README."""
        crit = str(it["acceptance"]).split("\nSpec:")[0]
        parts = [re.sub(r"^[\-\*\d.)\s]+", "", x).strip() for x in re.split(r"\n|;|(?<=[.!?])\s+", crit)]
        parts = [x for x in parts if len(x) > 3][:8]
        return [*parts, "Tests and README for this item"]

    async def change_request(self, app: str, text: str, hours: float = 0) -> dict[str, Any]:
        """The admin wants something different (for example a new main UI): it is added to the spec, TeamPulse decides the PBI and its sub-tasks, the worker builds it
        and the review judges the new code against the changed spec. Extra hours are added to Claude's time."""
        text = re.sub(r"[ 	]+", " ", text).strip()[:4000]
        if not (self.is_ai(app) and len(text) >= 5):
            raise ValueError("Give the change, for example: make the main screen a dashboard with the weather first. (Only for Claude's projects.)")
        title, crit, kind = text.splitlines()[0][:100], text, ""
        try:
            res = await self._ask("A project is already being built. The admin asks for this change:" + chr(10) + text + chr(10) + chr(10) + "Decide what has to be built or changed. Answer JSON only: "
                                  '{"title": "short work item title", "kind": "UI or Backend or Other", "criteria": "3 to 7 short testable lines, one per sub-task"}' + chr(10) + chr(10) + "CURRENT SPEC:" + chr(10) + str(self.apps[app].get("specText", ""))[:8000])
            title, crit, kind = str(res.get("title") or title)[:100], str(res.get("criteria") or crit)[:2000], str(res.get("kind") or "")
        except Exception as exc:  # noqa: BLE001 - the admin's own words are used
            log.warning("change request for %s: Claude could not plan it (%s)", app, type(exc).__name__)
        pr = self.state["projects"][app]
        pr["specText"] = (str(pr.get("specText", "")) + chr(10) + chr(10) + f"CHANGE REQUEST {self._now().strftime('%Y-%m-%d')}: " + text)[:60000]
        kind = kind if kind in ("UI", "Backend", "Other") else ("UI" if re.search(r"ui|screen|page|design|layout|color|colour|image|button|theme", text, re.I) else "Backend" if re.search(r"api|database|db|endpoint|server|auth|backend", text, re.I) else "Other")
        pr["changes"] = [*(pr.get("changes") or []), {"title": f"Change: {title}", "criteria": crit, "kind": kind, "text": text[:600], "ts": time.time(), "hours": float(hours or 0)}]
        if float(hours or 0) > 0:
            pr["hours"] = float(pr.get("hours") or 0) + float(hours)
        cl = self._cl(app)
        cl["deploy"], cl["deploy_mailed"] = "", False  # the changed app is copied and deployed again when it is done
        self.apps = self._projects()
        self.save()
        return await self.create_items(app, force=True)

    def _sub_hours(self, app: str, subs: int) -> float | None:
        """The hours the admin gave Claude, shared over the tasks and their sub-tasks (so the work items show an estimate)."""
        total, n = float(self.apps[app].get("hours") or 0), max(1, len(self.apps[app].get("tasks") or []) or len(ITEMS))
        return round(total / n / max(1, subs), 2) if total > 0 else None

    worker_online: Any = None   # set by main.py: () -> True while a worker PC is on and its owner has pressed Start

    def hours_left(self, app: str) -> float | None:
        """Claude's hours count only while the worker is on (not wall-clock): hours given minus hours the worker was online."""
        pr = self.state["projects"].get(app) or {}
        return round(float(pr["hours"]) - float(pr.get("used") or 0), 2) if float(pr.get("hours") or 0) > 0 else None

    def tick_clock(self, app: str) -> None:
        pr = self.state["projects"].get(app)
        if not pr or float(pr.get("hours") or 0) <= 0:
            return
        now = time.time()
        last = float(pr.get("clockTs") or now)
        pr["clockTs"] = now
        if self.worker_online and self.worker_online():
            pr["used"] = float(pr.get("used") or 0) + min(max(now - last, 0), 600) / 3600   # at most 10 minutes per check (a restart must not count as work)
        self.save()

    async def _claude_subtasks(self, app: str, pbi: int | None, it: dict[str, Any]) -> list[dict[str, Any]]:
        if not pbi:
            return []
        out = []
        for t in self._sub_titles(it):
            try:
                r = await self.client.create_work_item(ORG, PROJECT, "Task", t[:200], description=f"Part of {it['title']}. Built by Claude (the Automation worker); reviewed by TeamPulse.",
                                                       parent_id=pbi, tags=f"TeamPulse;{app};Claude", hours=self._sub_hours(app, len(self._sub_titles(it))))
            except Exception as exc:  # noqa: BLE001
                log.warning("sub-task for %s could not be created (%s)", app, type(exc).__name__)
                break
            out.append({"id": r.get("id"), "title": t[:200]})
        return out

    async def dev_subtasks(self, app: str) -> int:
        """A developer's PBIs get their sub-tasks from TeamPulse too: one per acceptance line plus tests/README, assigned to the developer, 1 hour remaining each. Once per PBI."""
        cfg, st = self.apps[app], self._app(app)
        if self.is_ai(app) or not st["items"]:
            return 0
        made = 0
        for it in self.plan_items(app):
            rec = st["items"].get(str(it["n"]))
            who = cfg.get("email") or ""
            if not rec or not rec.get("id") or (rec.get("subsDone") and rec.get("sprint") == DEV_SPRINT and (not who or rec.get("who") == who)):
                continue
            if not who:   # no e-mail configured here: the PBI's own assignee is the developer
                try:
                    f = (await self.client.get_work_items(ORG, [rec["id"]], ["System.AssignedTo"]))[0]["fields"].get("System.AssignedTo")
                    who = (f.get("uniqueName") if isinstance(f, dict) else str(f or "")) or ""
                except Exception:  # noqa: BLE001
                    who = ""
            have = {x.get("title") for x in rec.get("subs", [])}
            ok = True
            for t in self._sub_titles(it):
                if t[:200] in have:
                    continue
                try:
                    r = await self.client.create_work_item(ORG, PROJECT, "Task", t[:200], description=f"Part of {it['title']}. Created by TeamPulse from the PBI description for {cfg['owner']}.",
                                                           parent_id=rec["id"], tags=f"TeamPulse;{app}", hours=1, assigned_to=who)
                except Exception as exc:  # noqa: BLE001
                    log.warning("sub-task for %s could not be created (%s)", app, type(exc).__name__)
                    ok = False
                    break
                rec.setdefault("subs", []).append({"id": r.get("id"), "title": t[:200]})
                made += 1
            rec["subsDone"] = ok
            if ok:   # the PBI and its sub-tasks move to the current sprint
                moved = set(rec.get("moved") or [])
                for wid in [rec["id"], *[x.get("id") for x in rec.get("subs", [])]]:
                    if not wid or wid in moved:
                        continue
                    try:
                        await self.client.set_work_item_iteration(ORG, wid, DEV_SPRINT)
                        moved.add(wid)
                    except Exception as exc:  # noqa: BLE001 - tried again on the next check
                        log.warning("work item %s could not be moved to %s (%s)", wid, DEV_SPRINT, type(exc).__name__)
                        ok = False
                        break
                rec["moved"] = sorted(moved)
                rec["sprint"] = DEV_SPRINT if ok else rec.get("sprint")
                if ok and who and rec.get("who") != who:   # everything under this PBI is assigned to the developer (items made before the e-mail was known were left unassigned)
                    for wid in [rec["id"], *[x.get("id") for x in rec.get("subs", [])]]:
                        try:
                            await self.client.set_work_item_assignee(ORG, wid, who)
                        except Exception as exc:  # noqa: BLE001 - tried again on the next check
                            log.warning("work item %s could not be assigned (%s)", wid, type(exc).__name__)
                            ok = False
                            break
                    if ok:
                        rec["who"] = who
            self.save()
            if not ok:
                break
        return made

    async def _claude_items_mail(self, app: str) -> None:
        e, st = html.escape, self._app(app)
        rows = "".join(f"<tr><td>#{v.get('id')}</td><td><b>{e(v['title'])}</b></td><td>" + "<br>".join(f"#{x['id']} {e(x['title'])}" for x in v.get("subs", [])) + "</td></tr>"
                       for v in st["items"].values())
        body = (f"<p>For <b>{e(app)}</b> TeamPulse created these work items for <b>Claude</b> (the Automation worker). They are unassigned and tagged Claude; "
                f"TeamPulse made the sub-tasks too, and the worker builds from them on feature branches in <b>{e(self.apps[app]['repo'])}</b>.</p>"
                f"<table border='1' cellpadding='6' style='border-collapse:collapse'><tr><th>PBI</th><th>Title</th><th>Sub-tasks</th></tr>{rows}</table>")
        await self._deliver("tasks", app, f"[TeamPulse] {app}: work items and sub-tasks created for Claude", body, [MANAGER], force=True)

    async def late_items(self, app: str) -> list[dict[str, Any]]:
        """Items more than 2 working days past their due date that are not Done."""
        st, out = self._app(app), []
        ids = [v["id"] for v in st["items"].values() if v.get("id")]
        if not ids:
            return out
        try:
            rows = await self.client.get_work_items(ORG, ids, ["System.Title", "System.State"])
        except Exception:  # noqa: BLE001
            return out
        state_of = {r.get("id"): (r.get("fields") or {}).get("System.State", "") for r in rows}
        today = self._now().date()
        for v in st["items"].values():
            due = datetime.strptime(v["due"], "%Y-%m-%d").date()
            late_days, d = 0, due
            while d < today:
                d += timedelta(days=1)
                late_days += 1 if d.weekday() < 5 else 0
            if late_days > 2 and state_of.get(v["id"], "") not in ("Done", "Closed", "Removed", "Resolved"):
                out.append({"title": v["title"], "due": v["due"], "lateDays": late_days})
        return out

    async def create_repo(self, app: str) -> dict[str, Any]:
        """Creates the project's empty repo in Azure DevOps if it does not exist yet. Never touches an existing one."""
        repo = self.apps[app]["repo"]
        try:
            r = await self.client.get_repository(ORG, PROJECT, repo)
            return {"repo": repo, "created": False, "url": r.get("webUrl", "")}
        except Exception:  # noqa: BLE001 - not found: create it
            r = await self.client.create_repository(ORG, PROJECT, repo)
            return {"repo": repo, "created": True, "url": r.get("webUrl", "")}

    def repo_url(self, app: str) -> str:
        from urllib.parse import quote
        return f"https://dev.azure.com/{ORG}/{quote(PROJECT)}/_git/{quote(self.apps[app]['repo'])}"

    async def task_mail(self, app: str) -> dict[str, Any]:
        """Tells the person which tasks they have (To: the person, Cc: the manager). Sent because the manager asked for it."""
        e, cfg, st = html.escape, self.apps[app], self._app(app)
        plan = self.plan_items(app)
        rows = "".join(
            f"<tr><td>{p['n']}</td><td><b>{e(p['title'].split('. ', 1)[-1])}</b>{(' (work item #' + str(st['items'][str(p['n'])]['id']) + ')') if st['items'].get(str(p['n'])) else ''}</td>"
            f"<td>Week {p['week']}<br>due {p['due']}</td><td>{e(p['acceptance'].splitlines()[0])}</td></tr>" for p in plan)
        total = len(plan)
        body = (f"<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px'><p>Hi {e(cfg['owner'].split()[0])},</p>"
                f"<p>You own <b>{e(app)}</b>. These are your {total} tasks. Everything must be finished by <b>{self._end_date(app).strftime('%d %b %Y')}</b>. "
                f"They are also in Azure Boards (project {e(PROJECT)}), assigned to you.</p>"
                "<table border='1' cellpadding='6' style='border-collapse:collapse'><tr><th>#</th><th>Task</th><th>Target</th><th>Done when</th></tr>" + rows + "</table>"
                f"<p>Your repo: <a href='{self.repo_url(app)}'>{self.repo_url(app)}</a></p>"
                "<p><b>How we work:</b> branches main (protected), development and feature/&lt;item-id&gt;-&lt;short-name&gt;; no direct push to main; commit messages like "
                "<code>feat(auth): add otp verify</code>; every Pull Request has the work item id in its title, what/why/how tested, and a screenshot for UI changes (max 400 changed lines); "
                "no secrets or hardcoded URLs in code.</p>"
                "<p>TeamPulse reads every push to your repo, compares it with the project spec and e-mails you a score and exactly what to change. "
                "Madhavan is copied on every e-mail. Please ask Madhavan if anything in the spec is unclear; do not guess.</p></div>")
        subject = f"[TeamPulse] {app} - your {total} tasks, final end date {self._end_date(app).strftime('%d %b %Y')}"
        sent = await self._deliver("tasks", app, subject, body, [cfg["email"]], [MANAGER], force=True)
        return {"app": app, "sent": sent, "subject": subject, "to": cfg["email"]}

    async def _facts(self, app: str) -> dict[str, Any]:
        """Real numbers about the repo and the plan, read now. Nothing here is guessed."""
        repo, f = self.apps[app]["repo"], {"app": app, "owner": self.apps[app]["owner"], "started": self._app(app)["started"]}
        branches = await self.client.list_branches(ORG, PROJECT, repo)
        f["branches"] = [b["name"].removeprefix("refs/heads/") for b in branches]
        commits: list[dict[str, Any]] = []
        for b in f["branches"][:6]:
            commits += await self.client.list_branch_commits(ORG, PROJECT, repo, b, top=50)
        uniq = {c["commitId"]: c for c in commits}
        f["commitCount"] = len(uniq)
        f["lastCommit"] = max(((c.get("author") or {}).get("date", "") for c in uniq.values()), default="") or None
        f["messages"] = [c.get("comment", "") for c in list(uniq.values())[:25]]
        f["authors"] = sorted({((c.get("author") or {}).get("email") or "") for c in uniq.values()})
        st = self._app(app)
        f["scores"] = [s["score"] for s in st["scores"]]
        f["violations"] = st["violations"][-10:]
        f["lateItems"] = await self.late_items(app)
        f["workItemsCreated"] = len(st["items"])
        f["dayOfPlan"] = (self._now().date() - datetime.strptime(st["started"], "%Y-%m-%d").date()).days + 1
        f["planDays"] = max(1, (self._end_date(app) - datetime.strptime(st["started"], "%Y-%m-%d").date()).days + 1)
        f["endDate"] = self._end_date(app).strftime("%Y-%m-%d")
        try:
            f["workStyle"] = await self.work_style(app)
        except Exception:  # noqa: BLE001
            f["workStyle"] = None
        f["openFindings"] = [x for x in ((st.get("last") or {}).get("findings") or []) if x.get("status") in ("MISMATCH", "MISSING", "EXTRA") and x.get("since") != "fixed"][:25]
        return f

    async def progress_report(self, apps: list[str] | None = None) -> dict[str, Any]:
        """A frank progress report to the manager ONLY: how each person is doing, problems, what to improve, worst case."""
        e, blocks = html.escape, []
        for app in apps or list(self.apps):
            try:
                facts = await self._facts(app)
                prompt = (f"You are TeamPulse, writing to the manager only. Project {app}, owner {facts['owner']}. Below are FACTS read from Azure DevOps and the plan. "
                          f"Write an honest progress report based ONLY on these facts and the spec; where there is no data say so, do not invent anything.\n\n=== PLAN ===\n{_spec('rules.md')}\n\n"
                          f"=== SPEC ===\n{self.apps[app].get('specText', '')[:12000]}\n\n=== FACTS ===\n{json.dumps(facts)[:12000]}\n\n"
                          'Answer with ONE JSON object: {"status":"on track|at risk|behind","howTheyAreDoing":"2-4 sentences","problems":[""],"improve":[""],'
                          '"howTheyWork":"2-3 sentences on pace, size of pushes, commit/PR habits and any sign of pasted AI code, using facts.workStyle only; say plainly that prompts are not visible","worstCase":["what happens if nothing changes, with dates from the plan; this is a projection, label it as such"],"nextSteps":["what the manager or the person should do this week"]}')
                r = await self._ask(prompt)
            except Exception as exc:  # noqa: BLE001
                blocks.append(f"<h3>{e(app)}</h3><p>Could not build this report ({e(type(exc).__name__)}).</p>")
                continue
            ul = lambda xs: "<ul>" + "".join(f"<li>{e(str(x))}</li>" for x in xs) + "</ul>" if xs else "<p>None.</p>"  # noqa: E731
            blocks.append(f"<h3>{e(app)} - {e(facts['owner'])} - <u>{e(str(r.get('status', '?')).upper())}</u></h3>"
                          f"<p>Day {facts['dayOfPlan']} of {facts['planDays']}. Commits: {facts['commitCount']}, branches: {len(facts['branches'])}, work items created: {facts['workItemsCreated']}, "
                          f"scores so far: {e(', '.join(map(str, facts['scores'])) or 'none')}.</p><p><b>How they are doing</b><br>{e(str(r.get('howTheyAreDoing', '')))}</p>"
                          f"<p><b>How they work</b><br>{e(str(r.get('howTheyWork', '')))}</p><ul>{''.join('<li>%s</li>' % e(x) for x in ((facts.get('workStyle') or {}).get('signals') or []))}</ul><p><b>Problems</b></p>{ul(r.get('problems') or [])}<p><b>What they need to improve</b></p>{ul(r.get('improve') or [])}"
                          f"<p><b>Worst case (projection)</b></p>{ul(r.get('worstCase') or [])}<p><b>Next steps</b></p>{ul(r.get('nextSteps') or [])}")
        body = "<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px'><h2>TeamPulse progress report</h2>" + "".join(blocks) + "</div>"
        subject = f"[TeamPulse] Progress report - {self._now().strftime('%Y-%m-%d')}"
        sent = await self._deliver("report", ", ".join(apps or self.apps), subject, body, [MANAGER], force=True)
        return {"sent": sent, "subject": subject}

    @staticmethod
    def _slug(title: str) -> str:
        words = re.sub(r"[^a-z0-9 ]", " ", title.split(". ", 1)[-1].lower()).split()
        return "-".join(words[:4]) or "task"

    def _features(self, app: str) -> list[str]:
        """The MVP feature list copied from the saved spec (no rewording)."""
        text = self.apps[app].get("specText", "")
        m = re.search(r"###\s*Features[^\n]*\n(.*?)(?=\n###|\Z)", text, re.S)
        return [re.sub(r"^\s*\d+[.)]\s*", "", ln).strip() for ln in (m.group(1) if m else "").splitlines() if ln.strip()]

    async def guide_mail(self, app: str) -> dict[str, Any]:
        """What the repo must contain (names and standards only). No commands, no how-to: TeamPulse collects and reviews the work, it does not help build it."""
        e, cfg, st = html.escape, self.apps[app], self._app(app)
        plan, repo_url, first = self.plan_items(app), self.repo_url(app), cfg["owner"].split()[0]
        rows = ""
        for p in plan:
            wid = (st["items"].get(str(p["n"])) or {}).get("id")
            rows += (f"<tr><td>{p['n']}</td><td>{e(p['title'].split('. ', 1)[-1])}</td><td><code>feature/{wid or '&lt;id&gt;'}-{self._slug(p['title'])}</code></td><td>{p['due']}</td></tr>")
        body = (f"<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px'><p>Hi {e(first)},</p>"
                f"<p>What TeamPulse expects to find in <b>{e(cfg['repo'])}</b> ({repo_url}). Final end date: <b>{self._end_date(app).strftime('%d %b %Y')}</b>.</p>"
                "<ul><li>Branches: <b>main</b> (protected, no direct push), <b>development</b>, and one branch per task named as below.</li>"
                "<li>Commit messages: type(scope): summary, with type feat, fix, test, docs or refactor.</li>"
                "<li>Every Pull Request: work item id in the title, what / why / how tested, a screenshot for UI changes, at most 400 changed lines.</li>"
                "<li>No secrets, keys or hardcoded URLs in code.</li></ul>"
                "<table border='1' cellpadding='6' style='border-collapse:collapse'><tr><th>#</th><th>Task</th><th>Branch</th><th>Due</th></tr>" + rows + "</table>"
                "<p>TeamPulse reads what you push and scores it against the spec. If something in the spec is unclear, ask Madhavan.</p></div>")
        subject = f"[TeamPulse] {app} - what is expected in your repo"
        sent = await self._deliver("guide", app, subject, body, [cfg["email"]], [MANAGER], force=True)
        return {"app": app, "sent": sent, "subject": subject, "to": cfg["email"]}

    async def deadline_mail(self, app: str) -> dict[str, Any]:
        """Short: the final end date and each task's due date. Nothing else."""
        e, cfg, st = html.escape, self.apps[app], self._app(app)
        rows = "".join(f"<tr><td>{p['n']}</td><td>{e(p['title'].split('. ', 1)[-1])}</td><td>{p['due']}</td></tr>" for p in self.plan_items(app))
        end = self._end_date(app).strftime("%d %b %Y")
        body = (f"<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px'><p>Hi {e(cfg['owner'].split()[0])},</p>"
                f"<p>The final end date for <b>{e(app)}</b> is <b>{end}</b>. This replaces the dates in my earlier mails.</p>"
                "<table border='1' cellpadding='6' style='border-collapse:collapse'><tr><th>#</th><th>Task</th><th>Due</th></tr>" + rows + "</table></div>")
        sent = await self._deliver("deadline", app, f"[TeamPulse] {app} - final end date {end}", body, [cfg["email"]], [MANAGER], force=True)
        return {"app": app, "sent": sent, "to": cfg["email"]}

    async def refresh_items(self, app: str) -> int:
        """Rewrites the due dates in the description of the work items already created (after the end date changed)."""
        st, n = self._app(app), 0
        for it in self.plan_items(app):
            have = st["items"].get(str(it["n"]))
            if have and have.get("id"):
                await self.client.update_work_item_description(ORG, have["id"], it["description"] + "\n\n" + it["acceptance"])
                have["due"] = it["due"]
                n += 1
        self.save()
        return n

    async def work_style(self, app: str) -> dict[str, Any]:
        """HOW the person works, from signals that can be measured: pace, size and shape of pushes, messages, PRs, Boards activity.
        Their prompts are not visible to TeamPulse, so 'AI-assisted' is only ever a sign, never a proof."""
        repo, st = self.apps[app]["repo"], self._app(app)
        now, w = self._now(), {"app": app, "signals": [], "verdict": "no-data"}
        started = datetime.strptime(st["started"], "%Y-%m-%d").date()
        w["daysSinceAssigned"] = (now.date() - started).days
        branches = [b["name"].removeprefix("refs/heads/") for b in await self.client.list_branches(ORG, PROJECT, repo)]
        commits: dict[str, dict[str, Any]] = {}
        for b in branches[:8]:
            for c in await self.client.list_branch_commits(ORG, PROJECT, repo, b, top=40):
                commits[c["commitId"]] = c
        rows = sorted(commits.values(), key=lambda c: (c.get("author") or {}).get("date", ""))
        stamps = [datetime.fromisoformat(((c.get("author") or {}).get("date") or "").replace("Z", "+00:00")) for c in rows if (c.get("author") or {}).get("date")]
        w["commits"] = len(rows)
        w["activeDays"] = len({t.date() for t in stamps})
        w["lastPushDaysAgo"] = (now.date() - max(stamps).date()).days if stamps else None
        # work items on Boards
        ids = [v["id"] for v in st["items"].values() if v.get("id")]
        states: dict[str, int] = {}
        changed: list[str] = []
        try:
            for r in await self.client.get_work_items(ORG, ids, ["System.State", "System.ChangedDate", "System.ChangedBy"]):
                f = r.get("fields") or {}
                states[f.get("System.State", "?")] = states.get(f.get("System.State", "?"), 0) + 1
                by = f.get("System.ChangedBy")
                by = (by.get("uniqueName") if isinstance(by, dict) else str(by or "")).lower()
                if by and by != MANAGER and "madhavan" not in by:
                    changed.append(f.get("System.ChangedDate", ""))
        except Exception:  # noqa: BLE001
            pass
        w["boardStates"], w["boardTouchedByDeveloper"] = states, len(changed)
        try:
            prs = await self.client.list_pull_requests(ORG, PROJECT, repo, "all")
        except Exception:  # noqa: BLE001
            prs = []
        w["pullRequests"] = len(prs)
        w["prWithoutDescription"] = sum(1 for p in prs if len((p.get("description") or "").strip()) < 40)
        sig: list[str] = w["signals"]
        if not rows:
            sig.append(f"Nothing pushed in {w['daysSinceAssigned']} day(s) since the tasks were given; no branch other than the default exists." if len(branches) <= 1 else
                       f"{len(branches)} branches exist but no commit is visible.")
            sig.append(f"Boards: {', '.join(f'{n} {k}' for k, n in states.items()) or 'no work items'}; touched by the developer: {len(changed)} time(s)."
                       + (" Nobody has moved a task, so there is no sign of work started." if states and len(changed) == 0 else ""))
            w["verdict"] = "not started" if w["daysSinceAssigned"] >= 1 else "just assigned"
            return w
        gaps = [(b - a).total_seconds() / 3600 for a, b in zip(stamps, stamps[1:])]
        sizes: list[int] = []
        for c in rows[-15:]:
            try:
                sizes.append(len(await self.client.get_commit_changes(ORG, PROJECT, repo, c["commitId"])))
            except Exception:  # noqa: BLE001
                pass
        msgs = [(c.get("comment") or "").strip().splitlines()[0] if (c.get("comment") or "").strip() else "" for c in rows]
        conv = re.compile(r"^(feat|fix|test|docs|refactor)(\([^)]+\))?: .{6,}")
        generic = sum(1 for m in msgs if not conv.match(m))
        big = sum(1 for n in sizes if n >= 25)
        burst = sum(1 for g in gaps if g < 0.05)
        long_gap = max(gaps) / 24 if gaps else 0
        sig.append(f"{len(rows)} commit(s) over {w['activeDays']} active day(s); last push {w['lastPushDaysAgo']} day(s) ago"
                   + (f"; longest silence {long_gap:.1f} days." if gaps else "."))
        if sizes:
            sig.append(f"Commit size: median {sorted(sizes)[len(sizes) // 2]} files; {big} of the last {len(sizes)} touched 25+ files"
                       + (" (large generated-looking drops, one commit carrying a whole feature)." if big else "."))
        if burst:
            sig.append(f"{burst} commit(s) pushed within 3 minutes of the previous one (a batch pushed at once, not work built up over the day).")
        sig.append(f"{generic} of {len(msgs)} commit messages are not in type(scope): summary form.")
        if w["pullRequests"]:
            sig.append(f"{w['pullRequests']} pull request(s); {w['prWithoutDescription']} have no real description.")
        else:
            sig.append("No pull request has been opened.")
        sign = []
        if big and burst:
            sign.append("whole features arrive in single large commits pushed in bursts")
        if generic >= max(2, len(msgs) // 2):
            sign.append("messages are generic")
        if sign:
            sig.append("Possible sign of heavy AI-generated code pasted in with little review: " + "; ".join(sign) + ". This is a sign from the repo shape, not proof; their prompts are not visible.")
        w["verdict"] = "slow" if w["lastPushDaysAgo"] is not None and w["lastPushDaysAgo"] >= 3 else "active"
        return w

    async def final_mail(self, app: str) -> dict[str, Any]:
        """ONE correct final mail: replaces the earlier setup mail (it had git commands). Expectations, tasks, dates. No commands, no how-to."""
        e, cfg, st = html.escape, self.apps[app], self._app(app)
        end = self._end_date(app).strftime("%d %b %Y")
        rows = ""
        for p in self.plan_items(app):
            wid = (st["items"].get(str(p["n"])) or {}).get("id")
            rows += f"<tr><td>{p['n']}</td><td>{e(p['title'].split('. ', 1)[-1])}</td><td>#{wid or '-'}</td><td>feature/{wid or '&lt;id&gt;'}-{self._slug(p['title'])}</td><td>{p['due']}</td></tr>"
        body = (f"<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px'><p>Hi {e(cfg['owner'].split()[0])},</p>"
                "<p><b>This is the correct and final mail for your project. Please ignore the commands that were in my first setup mail; I should not have sent them.</b> "
                "Everything you need is in this one mail: what the app is and its features first, then the rules, your tasks and the dates. Your 8 tasks are also in Azure Boards.</p>"
                f"<h2>1. What {e(app)} is and what it must do</h2><p>Build only what is written here (MVP only). If something is unclear or missing, ask Madhavan; do not guess.</p>"
                + self._md_html(cfg.get("specText", "")) + "<h2>2. Rules for how the code is written</h2>" + self._md_html(_spec("rules.md").split("## Timeline")[0]) +
                f"<h2>3. Project, repository and end date</h2><p><b>Project:</b> {e(app)} &nbsp; <b>Repository:</b> {e(cfg['repo'])} ({self.repo_url(app)}) &nbsp; <b>Final end date:</b> {end}</p>"
                "<h2>4. What will be checked in your repo</h2><ul>"
                "<li>Branches: main (protected), development, and one branch per task named as in the table.</li>"
                "<li>Commit messages in the form type(scope): summary, type is feat, fix, test, docs or refactor.</li>"
                "<li>Every Pull Request: work item id in the title, what / why / how tested, a screenshot for UI changes, at most 400 changed lines.</li>"
                "<li>No secrets, keys or hardcoded URLs in code. Build only what the spec lists (MVP). Ask Madhavan if anything is unclear.</li></ul>"
                "<h2>5. Your tasks</h2><table border='1' cellpadding='6' style='border-collapse:collapse'><tr><th>#</th><th>Task</th><th>Work item</th><th>Branch</th><th>Due</th></tr>" + rows + "</table>"
                "<h2>6. How your work is reviewed</h2><p>TeamPulse reads everything you push, compares it with the spec and the rules, and e-mails you the score and what does not match. "
                "It also looks at how the work progresses: how often you push, how big each push is, the commit messages, the pull request descriptions and whether you move your tasks on Boards. "
                "Push small and often, and keep your tasks on Boards up to date. Madhavan is copied on every mail.</p></div>")
        subject = f"[TeamPulse] {app} - FINAL: what the app is, features, tasks and end date {end} (replaces all earlier mails)"
        sent = await self._deliver("final", app, subject, body, [cfg["email"]], [MANAGER], force=True)
        return {"app": app, "sent": sent, "subject": subject, "to": cfg["email"]}

    async def short_status(self, apps: list[str] | None = None) -> dict[str, Any]:
        """A SHORT mail to the manager only: what each person has done (real numbers) and TeamPulse's own review in a line or two."""
        e, rows = html.escape, []
        for app in apps or list(self.apps):
            f = await self._facts(app)
            last = (self._app(app).get("last") or {})
            if f["commitCount"] == 0:
                review = (f"Nothing is pushed, so there is nothing to score. Day {f['dayOfPlan']} of {f['planDays']}; final end date {f['endDate']}.")
            else:
                top = [x for x in (last.get("findings") or []) if x.get("severity") == "High" and x.get("status") != "MATCH"][:2]
                review = (f"Last score {f['scores'][-1] if f['scores'] else 'not scored yet'}/100. " + ("Main issues: " + "; ".join(str(x.get('fix') or x.get('code', '')) for x in top) if top else "No high-severity issues open."))
            ws = f.get("workStyle") or {}
            how = "<br>".join(e(x) for x in (ws.get("signals") or ["No data."])[:5])
            rows.append(f"<tr><td><b>{e(app)}</b><br>{e(f['owner'])}<br><u>{e(str(ws.get('verdict', '?')))}</u></td><td>{f['commitCount']} commits<br>{len(f['branches'])} branches<br>"
                        f"last: {e((f['lastCommit'] or 'none')[:10])}</td><td>{how}</td><td>{e(review)}</td></tr>")
        body = ("<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px'><h3>TeamPulse - short status</h3>"
                "<p style='color:#555'>How they work is read from the repo and Boards only; their prompts are not visible, so AI use is shown only as a sign.</p>"
                "<table border='1' cellpadding='6' style='border-collapse:collapse'><tr><th>Person</th><th>What they have done</th><th>How they work</th><th>My review</th></tr>"
                + "".join(rows) + "</table></div>")
        subject = f"[TeamPulse] Short status - {self._now().strftime('%Y-%m-%d')}"
        sent = await self._deliver("status", ", ".join(apps or self.apps), subject, body, [MANAGER], force=True)
        return {"sent": sent, "subject": subject}

    @staticmethod
    def _md_html(md: str) -> str:
        """The saved spec (simple markdown: ##/### headings, - and 1. lists, paragraphs) as safe HTML. Everything is escaped."""
        e, out, lst = html.escape, [], None

        def close() -> None:
            nonlocal lst
            if lst:
                out.append(f"</{lst}>")
                lst = None

        for raw in md.splitlines():
            ln = raw.rstrip()
            if not ln.strip():
                close()
                continue
            if ln.startswith("#"):
                close()
                lvl = min(len(ln) - len(ln.lstrip("#")), 4)
                out.append(f"<h{lvl + 1}>{e(ln.lstrip('# ').strip())}</h{lvl + 1}>")
                continue
            m = re.match(r"^\s*(\d+)[.)]\s+(.*)", ln)
            kind, text = ("ol", m.group(2)) if m else (("ul", ln.lstrip()[2:]) if ln.lstrip().startswith("- ") else (None, ln.strip()))
            if kind:
                if lst != kind:
                    close()
                    out.append(f"<{kind}>")
                    lst = kind
                out.append(f"<li>{e(text)}</li>")
            else:
                close()
                out.append(f"<p>{e(text)}</p>")
        close()
        return "".join(out)

    async def brief_mail(self, app: str) -> dict[str, Any]:
        """The WHOLE app description: purpose, features, business rules, database, API, UI (colors, fonts, exact texts) and the engineering rules."""
        e, cfg = html.escape, self.apps[app]
        body = (f"<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px'><p>Hi {e(cfg['owner'].split()[0])},</p>"
                f"<p>This is the full description of <b>{e(app)}</b>, what you are building. Build only what is written here (MVP only). "
                "If something is unclear or missing, ask Madhavan before you decide; please do not guess. Your tasks and the branch setup came in separate mails.</p><hr>"
                + self._md_html(cfg.get("specText", "")) + "<hr><h2>Rules for how the code is written</h2>" + self._md_html(_spec("rules.md").split("## Timeline")[0]) + "</div>")
        subject = f"[TeamPulse] {app} - what the app is and everything it needs (full spec)"
        sent = await self._deliver("brief", app, subject, body, [cfg["email"]], [MANAGER], force=True)
        return {"app": app, "sent": sent, "subject": subject, "to": cfg["email"]}

    # -- reading the repo --------------------------------------------------------------------------------------------
    async def _new_commits(self, app: str, branch: str, old: str | None, force: bool) -> list[dict[str, Any]]:
        name = branch.removeprefix("refs/heads/")
        commits = await self.client.list_branch_commits(ORG, PROJECT, self.apps[app]["repo"], name, top=MAX_COMMITS * 2)
        out = []
        for c in commits:
            if c.get("commitId") == old:
                break
            out.append(c)
        return out[:MAX_COMMITS] if (old or not force) else commits[:10]

    async def _collect(self, app: str, commits: list[dict[str, Any]]) -> tuple[list[tuple[str, str]], list[str], list[str]]:
        """-> (files [(path, text)], all changed paths, secret hits). Newest version of each changed file."""
        repo, paths, seen, files, secrets, total = self.apps[app]["repo"], [], set(), [], [], 0
        for c in commits:
            try:
                changes = await self.client.get_commit_changes(ORG, PROJECT, repo, c["commitId"])
            except Exception:  # noqa: BLE001
                continue
            for ch in changes:
                item = ch.get("item") or {}
                path, kind = item.get("path", ""), str(ch.get("changeType", "")).lower()
                if not path or item.get("isFolder") or path in seen:
                    continue
                seen.add(path)
                paths.append(path)
                if "delete" in kind or not path.lower().endswith(CODE_EXT) or total >= MAX_TOTAL_CHARS:
                    continue
                try:
                    fc = await self.client.get_file_text(ORG, PROJECT, repo, path, c["commitId"])
                except Exception:  # noqa: BLE001
                    continue
                if fc.text is None:
                    continue
                if SECRET_RE.search(fc.text) and not re.search(r"(?i)(^|/)(tests?|__tests__|spec|fixtures?|mocks?)/|\.(test|spec)\.[a-z]+$|\.example$|\.sample$", path):   # a test that checks the secret scanner holds fake secrets on purpose
                    secrets.append(path)
                text = SECRET_RE.sub("[REDACTED]", fc.text)[:MAX_FILE_CHARS]  # the secret itself is never sent on to Claude or an e-mail
                files.append((path, text))
                total += len(text)
        return files, paths, secrets

    def _violations(self, app: str, branch: str, commits: list[dict[str, Any]]) -> list[str]:
        owner = self.apps[app]["email"].lower()
        allowed = {owner, MANAGER, *(["noreply@anthropic.com"] if self.is_ai(app) else [])}  # Claude's worker commits as noreply@anthropic.com
        out = []
        for c in commits:
            who = ((c.get("author") or {}).get("email") or "").lower()
            sha = c.get("commitId", "")[:8]
            if who and who not in allowed:
                out.append(f"Commit {sha} in {app} was made by {who}, not by its owner {self.apps[app]['owner']}.")
            br = branch_name(branch)
            setup = self.is_ai(app) and who == "noreply@anthropic.com" and not c.get("parents")   # the worker creating main and development (the first README commit) is not a direct push
            if br in ("main", "development") and len(c.get("parents") or []) <= 1 and who != MANAGER and not setup and c.get("commitId") not in self._app(app).get("merged", []):
                out.append(f"Commit {sha} went straight to {br} (a direct push, not through a Pull Request). Nothing may go to development or main without TeamPulse's confirmation.")
        return out

    # -- scoring with Claude ---------------------------------------------------------------------------------------
    def _prompt(self, app: str, branch: str, commits: list[dict[str, Any]], files: list[tuple[str, str]], paths: list[str], extra: list[str], week: int, task: dict[str, Any] | None = None) -> str:
        st = self._app(app)
        prev = (st.get("last") or {}).get("findings") or []
        msgs = "\n".join(f"- {c.get('commitId', '')[:8]} {((c.get('author') or {}).get('name') or '')}: {c.get('comment', '')}" for c in commits)
        body = "\n\n".join(f"### FILE {p}\n{t}" for p, t in files) or "(no readable code files in this change)"
        lead = ""
        if task and self.is_ai(app):   # Claude delivers one task in several small branches: each branch is judged on its own sub-tasks, never on the whole task
            lead = (f"THIS BRANCH IS PART OF TASK #{task['id']} \"{task['title']}\", which Claude delivers in several small branches and pull requests, one per group of sub-tasks. The full target of the task is: {task['done']}" + chr(92) + "n"
                    "Judge ONLY what THIS branch is meant to deliver: the sub-tasks named in its commit messages (each commit starts with #<sub-task id> and the sub-task title). The other points of the task belong to other sub-tasks and branches: "
                    "never list them as MISSING or in taskRemaining, and never call them a mismatch. Set taskStatus to DONE when everything this branch delivers for its own sub-tasks is correct, complete and production level, otherwise NOT DONE. "
                    "Only a REAL problem is High: broken or missing required behaviour, a failing build or test, a security hole, secrets, or installed packages committed. Style, naming, extra polish and nice-to-have items are Low and are only notes: they never make a branch NOT DONE. Medium is only for a real gap in what this branch delivers. Judge by what the code does now, with the same standard on every review. "
                    "Do not report commit-message format or pull request size: Claude splits its pull requests by design. Never write prompts, commands or step-by-step help; state requirements only." + chr(92) + "n" + chr(92) + "n")
        return (
            (lead or f"THIS BRANCH IS FOR TASK #{task['id']} \"{task['title']}\". The task is DONE only when: {task['done']}\nJudge ONLY this task on this branch. Set taskStatus to DONE only if every point above is met by the code on this branch, otherwise NOT DONE. "
             "Never mention, name, hint at or recommend any other task or any next step; do not tell the developer to move on. Never write prompts, commands, code or step-by-step help; state requirements only.\n\n" if task else
             "Never recommend any next task or next step. Never write prompts, commands, code or step-by-step help; state requirements only.\n\n") +
            f"You are TeamPulse, the automated tech lead. You only READ and REPORT. App: {app}, owner {self.apps[app]['owner']}. Branch: {branch}. "
            f"Today is {self._now().strftime('%Y-%m-%d')}; the project's final end date is {self._end_date(app).strftime('%Y-%m-%d')} (week {week} of {self.apps[app].get('weeks', 4)} of the plan).\n\n=== ENGINEERING RULES, TIMELINE, SCORING ===\n{_spec('rules.md')}\n\n=== APP SPEC ===\n{(self.apps[app].get('specText') or '')}\n\n"
            f"=== COMMITS ===\n{msgs}\n\n=== ALL CHANGED PATHS ===\n" + "\n".join(paths[:200]) + f"\n\n=== FACTS FOUND BY THE SYSTEM ===\n" + ("\n".join(extra) or "none") +
            f"\n\n=== CHANGED FILES (secrets already removed) ===\n{body}\n\n=== YOUR PREVIOUS FINDINGS (do not repeat feedback already sent; report only what is new, fixed or still open) ===\n{json.dumps(prev)[:6000]}\n\n"
            "Answer with ONE JSON object and nothing else, in exactly this shape:\n"
            '{"areas":{"specMatch":0,"dbApi":0,"ui":0,"quality":0,"tests":0,"security":0,"git":0},'
            '"findings":[{"id":"stable-short-slug","area":"","file":"","line":"","spec":"what the spec says","code":"what the code does","status":"MATCH|MISMATCH|MISSING|EXTRA|NOT DUE","severity":"High|Medium|Low","since":"new|open|fixed","fix":"what the spec requires here (state the requirement only; never write code, commands or step-by-step help)"}],'
            '"right":["what was done right"],"missing":["missing against this week\'s target"],"quality":{"strengths":[""],"weaknesses":[""],"habit":"one improvement habit for next week"},'
            '"taskStatus":"DONE|NOT DONE","taskDone":["what the developer has actually built for this task, concrete"],"taskRemaining":["what this task still needs, as requirements"],"followUp":[{"instruction":"from the previous email","state":"DONE|PARTLY DONE|NOT DONE","verdict":"RIGHT|WRONG","reason":""}],"questions":["anything unclear for the manager"]}\n'
            "Each area score is 0 up to its maximum (specMatch 25, dbApi 20, ui 15, quality 15, tests 10, security 10, git 5). "
            "Only judge what is in the files and commits above. Anything not yet due by the timeline is NOT DUE, never MISSING. Do not invent requirements."
            + (" PRODUCTION STANDARD (this project is built by Claude): a stub, placeholder or lorem ipsum text, fake or mock data, a TODO, a half-built or missing screen, a feature simplified or cut compared "
               "with the spec, a missing loading/empty/error state, or a platform the spec names (web, Android APK, mobile) that does not build is a MISSING finding with severity High." if self.is_ai(app) else ""))

    async def _ask(self, prompt: str) -> dict[str, Any]:
        from claude_agent_sdk import ClaudeAgentOptions
        scratch = Path(tempfile.gettempdir()) / "pr-assistant-team-review"
        scratch.mkdir(exist_ok=True)
        opts = ClaudeAgentOptions(
            cwd=str(scratch), permission_mode="dontAsk", strict_mcp_config=True, setting_sources=[], env={"ANTHROPIC_API_KEY": "", "ANTHROPIC_AUTH_TOKEN": ""},
            model=self.model or None, system_prompt="You are a precise code reviewer. Answer with JSON only.", tools=[], allowed_tools=[], max_turns=3,
            disallowed_tools=["Bash", "Read", "Write", "Edit", "Glob", "Grep", "WebFetch", "WebSearch", "NotebookEdit", "Task", "TodoWrite"])
        raw = await self.claude.run_custom(prompt, opts, timeout=600)
        a, b = raw.find("{"), raw.rfind("}")
        if a < 0 or b <= a:
            raise ValueError("Claude did not return JSON")
        return json.loads(raw[a:b + 1])

    # -- e-mail ------------------------------------------------------------------------------------------------------
    @staticmethod
    def _score(res: dict[str, Any]) -> tuple[int, dict[str, int]]:
        areas = {}
        for k, mx in AREAS.items():
            try:
                areas[k] = max(0, min(mx, int(round(float((res.get("areas") or {}).get(k, 0))))))
            except (TypeError, ValueError):
                areas[k] = 0
        return sum(areas.values()), areas

    def _email(self, app: str, branch: str, commits: list[dict[str, Any]], res: dict[str, Any], score: int, areas: dict[str, int], prev_score: int | None, extra: list[str], task: dict[str, Any] | None = None, subs: list[dict[str, Any]] | None = None) -> tuple[str, str]:
        e = html.escape
        findings = [f for f in (res.get("findings") or []) if isinstance(f, dict)]
        todo = [f for f in findings if f.get("status") in ("MISMATCH", "MISSING", "EXTRA") and f.get("since") != "fixed"]
        todo.sort(key=lambda f: {"High": 0, "Medium": 1, "Low": 2}.get(f.get("severity"), 3))
        now = self._now().strftime("%Y-%m-%d %H:%M IST")
        subject = f"[TeamPulse] {app} - {self._now().strftime('%Y-%m-%d')} - Score {score}/100 - {len(todo)} items to fix"
        change = "first review" if prev_score is None else f"{score - prev_score:+d} since the last review ({prev_score})"
        ul = lambda xs: "<ul>" + "".join(f"<li>{e(str(x))}</li>" for x in xs) + "</ul>" if xs else "<p>None.</p>"  # noqa: E731
        parts = [
            f"<h2>{e(app)} review</h2>",
            f"<h3>a) Summary</h3><p>Branch <b>{e(branch.removeprefix('refs/heads/'))}</b>; commits {e(', '.join(c.get('commitId', '')[:8] for c in commits))}; {e(now)}.<br>"
            f"Score <b>{score}/100</b> ({e(change)}).</p><p>" + " &middot; ".join(f"{e(AREA_LABEL[k])}: {v}/{AREAS[k]}" for k, v in areas.items()) + "</p>",
            f"<h3>b) What you did right</h3>{ul(res.get('right') or [])}",
            "<h3>c) What is wrong and what we need</h3>" + ("<ol>" + "".join(
                f"<li><b>[{e(str(f.get('severity', '')))}] {e(str(f.get('status', '')))}</b> - {e(str(f.get('area', '')))} - <code>{e(str(f.get('file', '')))}"
                f"{(':' + e(str(f.get('line')))) if f.get('line') else ''}</code><br>Spec: {e(str(f.get('spec', '')))}<br>Code: {e(str(f.get('code', '')))}<br><b>Fix:</b> {e(str(f.get('fix', '')))}</li>"
                for f in todo) + "</ol>" if todo else "<p>Nothing to change.</p>"),
            (f"<h3>d) Task #{task['id']} - {e(task['title'])}: <u>{e(str(res.get('taskStatus', 'NOT DONE')).upper())}</u></h3><p><b>What you have built for this task</b></p>{ul(res.get('taskDone') or [])}"
             f"<p><b>What this task still needs</b></p>{ul(res.get('taskRemaining') or [])}"
             + ("<p>This task is not complete yet. TeamPulse reviews it again on your next push to this branch.</p>" if str(res.get('taskStatus', '')).upper() != 'DONE' else "<p>This task is complete.</p>")) if task else
            f"<h3>d) What the app still needs</h3>{ul(res.get('taskRemaining') or res.get('missing') or [])}",
        ]
        q = res.get("quality") or {}
        parts.append(f"<h3>e) Quality review</h3><p><b>Strengths</b></p>{ul(q.get('strengths') or [])}<p><b>Weaknesses</b></p>{ul(q.get('weaknesses') or [])}<p><b>One habit to improve:</b> {e(str(q.get('habit', '')))}</p>")
        fu = res.get("followUp") or []
        parts.append("<h3>f) Follow-up on your previous email</h3>" + ("<ul>" + "".join(
            f"<li>{e(str(x.get('instruction', '')))} - <b>{e(str(x.get('state', '')))}</b>, <b>{e(str(x.get('verdict', '')))}</b>: {e(str(x.get('reason', '')))}</li>" for x in fu if isinstance(x, dict)) + "</ul>" if fu else "<p>No earlier instructions yet.</p>"))
        if subs:
            parts.append("<h3>Sub-tasks created for you in Azure Boards</h3><p>Each problem above is now a sub-task under task #" + str(task["id"]) + ", assigned to you:</p>"
                         + ul([f"#{x['id']} {x['title']}" + ("" if x.get("new") else " (already open)") for x in subs]))
        if extra:
            parts.append("<h3>Process notes</h3>" + ul(extra))
        parts.append("<p style='color:#a00'><b>Rule:</b> do not push or raise a Pull Request to development or main until TeamPulse confirms the task is DONE in a separate mail. "
                     "Only that mail allows a Pull Request to development; after it is merged and TeamPulse has reviewed development, a second mail allows the Pull Request to main.</p>")
        return subject, "<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px'>" + "".join(parts) + "</div>"

    async def _deliver(self, kind: str, app: str, subject: str, body: str, to: list[str], cc: list[str] | None = None, force: bool = False) -> bool:
        """Sends the mail when live (or when the manager asked for exactly this mail), otherwise keeps it in the preview outbox. Never raises."""
        rec = {"ts": time.time(), "kind": kind, "app": app, "subject": subject, "to": to, "cc": cc or [], "html": body, "sent": False, "error": ""}
        go = self.live or force
        if go and not all((a or "").strip() for a in [*to, *(cc or [])]):
            rec["error"] = "A recipient address is not set. Set TEAMPULSE_MANAGER_EMAIL / TEAMPULSE_DOSECIRCLE_EMAIL / TEAMPULSE_USEITUP_EMAIL."
            go = False
        if go and self.mailer is not None:
            try:
                await self.mailer.send_message(subject, body, to, cc or None)
                rec["sent"] = True
            except Exception as exc:  # noqa: BLE001
                rec["error"] = str(exc)[:200]
        elif go:
            rec["error"] = "No mailbox is configured for Team Pulse."
        self.state["outbox"] = [rec, *self.state["outbox"]][:40]
        self.save()
        return rec["sent"]

    # -- the review itself --------------------------------------------------------------------------------------------
    async def review(self, app: str, force: bool = False, reason: str = "push") -> dict[str, Any]:
        if app in self.busy:
            return {"app": app, "status": "busy"}
        self.busy.add(app)
        try:
            return await self._review(app, force, reason)
        finally:
            self.busy.discard(app)

    def _pr_stage(self, app: str, pr: dict[str, Any], prev: dict[str, Any] | None, src: str, tgt: str, title: str) -> list[str]:
        """Moves a task through: building -> may-pr-development -> in-development -> may-pr-main -> complete, and flags anything done out of order."""
        st, out = self._app(app), []
        src, tgt = branch_name(src), branch_name(tgt)
        tasks = st.setdefault("tasks", {})
        m = re.match(r"feature/(\d+)-", src)
        status = pr.get("status")
        if m and tgt in ("development", "main"):
            rec = tasks.setdefault(m.group(1), {"stage": "building"})
            if prev is None and status == "active" and rec.get("stage", "building") == "building" and not self.is_ai(app):   # Claude raises its pull requests in parts by design; TeamPulse reviews them and the admin approves
                note = f"{title}: a Pull Request to {tgt} was raised for task #{m.group(1)} before TeamPulse confirmed the task is DONE."
                out.append(note)
                st["violations"] = [*st["violations"], note][-50:]
            if status == "completed" and (prev is None or prev.get("status") != "completed") and tgt == "development":
                if rec.get("stage", "building") == "building" and not self.is_ai(app):
                    note = f"{title}: task #{m.group(1)} was merged into development before TeamPulse confirmed it is DONE."
                    out.append(note)
                    st["violations"] = [*st["violations"], note][-50:]
                rec["stage"] = "in-develop"
                out.append(f"Task #{m.group(1)} is in development now; TeamPulse will review development before a Pull Request to main is allowed.")
        if src == "development" and tgt == "main" and status == "completed" and (prev is None or prev.get("status") != "completed"):
            for tid, rec in tasks.items():
                from .claude_dev import FREE_MERGE
                if rec.get("stage") == "may-pr-main" or (self.is_ai(app) and FREE_MERGE and rec.get("stage") != "complete"):
                    rec["stage"] = "complete"
                    out.append(f"Task #{tid} is complete: merged to main.")
                elif rec.get("stage") in ("building", "may-pr-develop", "in-develop"):
                    note = f"development was merged into main while task #{tid} was not yet verified by TeamPulse (stage {rec.get('stage')})."
                    out.append(note)
                    st["violations"] = [*st["violations"], note][-50:]
        return out

    async def approval_mail(self, app: str, kind: str, task_ids: list[str]) -> None:
        """TeamPulse's explicit yes. Only this mail lets a developer raise a Pull Request (first to development, later development to main)."""
        e, cfg = html.escape, self.apps[app]
        titles = {str((self._app(app)["items"].get(str(p["n"])) or {}).get("id")): p["title"].split(". ", 1)[-1] for p in self.plan_items(app)}
        lst = "<ul>" + "".join(f"<li>#{e(t)} {e(titles.get(t, ''))}</li>" for t in task_ids) + "</ul>"
        if kind == "develop":
            msg = f"<p>TeamPulse has reviewed this work and confirms it is <b>DONE</b>. You may now raise a Pull Request from the task branch to <b>development</b>:</p>{lst}"
            subject = f"[TeamPulse] {app} - APPROVED: Pull Request to development allowed for task(s) {', '.join('#' + t for t in task_ids)}"
        else:
            msg = f"<p>TeamPulse has reviewed <b>development</b> with this work in it and confirms it is correct. You may now raise a Pull Request from <b>development</b> to <b>main</b> for:</p>{lst}"
            subject = f"[TeamPulse] {app} - APPROVED: Pull Request development to main allowed for task(s) {', '.join('#' + t for t in task_ids)}"
        body = (f"<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px'><p>Hi {e(cfg['owner'].split()[0])},</p>{msg}"
                "<p>This confirmation applies only to what is listed here. Nothing else may go to development or main without TeamPulse's confirmation.</p></div>")
        await self._deliver("approval", app, subject, body, [cfg["email"]], [MANAGER])
        await self._deliver("approval-note", app, f"[TeamPulse] I approved {app}: {kind} ({', '.join('#' + t for t in task_ids)})",
                            f"<p>I confirmed {e(app)} task(s) {e(', '.join('#' + t for t in task_ids))} for a Pull Request to {e(kind)}. "
                            f"{'The mail to the developer is held until you press Go live.' if not self.live else 'The developer has been told.'}</p>", [MANAGER], force=True)

    async def make_subtasks(self, app: str, branch: str, task: dict[str, Any], res: dict[str, Any]) -> list[dict[str, Any]]:
        """One sub-task (child of the task's work item, assigned to the developer) for every open problem found on this branch. Never deletes or closes anything."""
        st, out = self._app(app), []
        done = st.setdefault("subtasks", {})
        todo = [f for f in (res.get("findings") or []) if isinstance(f, dict) and f.get("status") in ("MISMATCH", "MISSING", "EXTRA") and f.get("since") != "fixed"]
        if self.is_ai(app):   # Claude's own projects: only real (High) problems become fix sub-tasks; the rest are notes
            todo = [f for f in todo if f.get("severity") == "High"]
        todo.sort(key=lambda f: {"High": 0, "Medium": 1, "Low": 2}.get(f.get("severity"), 3))
        try:
            it = (await self.client.get_work_items(ORG, [task["id"]], ["System.IterationPath"]))[0]["fields"].get("System.IterationPath", "")
        except Exception:  # noqa: BLE001
            it = ""
        for f in todo[:8]:
            key = f"{task['id']}:{re.sub(r'[^a-z0-9-]', '', str(f.get('id') or f.get('area') or 'x').lower())[:40]}"
            if key in done:
                out.append({**done[key], "new": False})
                continue
            title = f"Fix [{f.get('severity', '?')}]: {f.get('area', 'issue')} - {str(f.get('fix') or f.get('spec') or '')[:110]}"
            desc = (f"Found by TeamPulse on branch {branch.removeprefix('refs/heads/')}." + "\n" + f"Status: {f.get('status')}  Severity: {f.get('severity')}" + "\n"
                    + f"File: {f.get('file', '')} {f.get('line', '')}" + "\n" + f"Spec says: {f.get('spec', '')}" + "\n" + f"Code does: {f.get('code', '')}" + "\n" + f"Required: {f.get('fix', '')}")
            try:
                r = await self.client.create_work_item(ORG, PROJECT, "Task", title, description=desc, parent_id=task["id"], tags="TeamPulse" + (";Claude" if self.is_ai(app) else ""), assigned_to="" if self.is_ai(app) else self.apps[app]["email"])
                if it:
                    await self.client.set_work_item_iteration(ORG, r["id"], it)
            except Exception as exc:  # noqa: BLE001
                log.warning("sub-task for %s could not be created (%s)", app, type(exc).__name__)
                break
            done[key] = {"id": r["id"], "title": title, "severity": f.get("severity")}
            out.append({**done[key], "new": True})
        self.save()
        return out

    def _task_of(self, app: str, branch: str) -> dict[str, Any] | None:
        """The task a branch belongs to, from its name feature/<work item id>-<name>."""
        m = re.match(r"(?:refs/heads/)?feature/(\d+)-", branch)
        if not m:
            return None
        wid = int(m.group(1))
        for p in self.plan_items(app):
            if (self._app(app)["items"].get(str(p["n"])) or {}).get("id") == wid:
                return {"id": wid, "n": p["n"], "title": p["title"].split(". ", 1)[-1], "done": p["acceptance"]}
        return None

    async def _review(self, app: str, force: bool, reason: str) -> dict[str, Any]:
        """Every changed branch is reviewed on its own (one review per branch per push)."""
        st, repo = self._app(app), self.apps[app]["repo"]
        branches = await self.client.list_branches(ORG, PROJECT, repo)
        heads = {b["name"].removeprefix("refs/heads/"): b.get("objectId") for b in branches if b.get("name")}
        if not heads:
            return {"app": app, "status": "empty", "message": "The repo has no branches yet."}
        changed = [b for b, sha in heads.items() if st["heads"].get(b) != sha]
        if not changed and not force:
            return {"app": app, "status": "no-change"}
        if not changed and force:  # 6 PM summary check: look at the most recently active branch again
            changed = [next(iter(heads))]
        results, seen = [], set()
        for br in changed[:6]:
            if heads[br] in seen:  # two branches on the same commit: one review is enough
                st["heads"][br] = heads[br]
                continue
            seen.add(heads[br])
            cs = await self._new_commits(app, br, st["heads"].get(br), force)
            if not cs:
                st["heads"][br] = heads[br]
                continue
            r = await self._review_one(app, br, cs, reason)
            if r.get("status") != "error":  # an error keeps the old head, so the next pass tries this branch again
                st["heads"][br] = heads[br]
            results.append(r)
            self.save()
        for br in [x for x in st["heads"] if x not in heads]:
            st["heads"].pop(br, None)
        self.save()
        if not results:
            return {"app": app, "status": "no-change"}
        last = dict(results[-1])
        last["branches"] = [{"branch": x.get("branch"), "status": x.get("status"), "score": x.get("score")} for x in results]
        return last

    async def _review_one(self, app: str, branch: str, commits: list[dict[str, Any]], reason: str) -> dict[str, Any]:
        st = self._app(app)
        files, paths, secrets = await self._collect(app, commits)
        extra = self._violations(app, branch, commits)
        new_violations = [v for v in extra if v not in st["violations"]]
        st["violations"] = [*st["violations"], *new_violations][-50:]
        if secrets:  # immediate, High severity, never waits for the normal review
            note = f"A secret, key or password was found in: {', '.join(secrets)} (branch {branch}). Severity High. Rotate it now and remove it from the code and from git history."
            extra.append(note.replace(" and from git history", "; it must be read from an environment variable instead") if self.is_ai(app) else note)   # Claude cannot rewrite the history of a protected branch
            if not self.is_ai(app):   # Claude's own projects: no mail to the admin; the finding goes to the review and becomes a fix sub-task for the worker
                await self._deliver("alert", app, f"[TeamPulse] HIGH: secret found in {app}", f"<p>{html.escape(note)}</p>", [self.apps[app]["email"]], [MANAGER])
        if paths and all(DOC_ONLY.search(p) for p in paths) and not secrets and not new_violations:
            return {"app": app, "status": "skipped-docs", "branch": branch, "paths": paths[:10]}
        _start = datetime.strptime(st["started"], "%Y-%m-%d").date()
        _span = max(1, (self._end_date(app) - _start).days)
        week = min(int(self.apps[app].get('weeks', 4)), max(1, -(-int(self.apps[app].get('weeks', 4)) * (self._now().date() - _start).days // _span)))
        task = self._task_of(app, branch)
        if branch_name(branch) not in ("main", "development") and task is None:
            extra.append(f"Branch {branch} is not named feature/<work item id>-<name>, so it cannot be tied to one of the 8 tasks.")
        try:
            res = await self._ask(self._prompt(app, branch, commits, files, paths, extra, week, task))
        except Exception as exc:  # noqa: BLE001 - heads are not advanced, so the next run tries again
            log.warning("team review of %s failed (%s)", app, type(exc).__name__)
            await self.push_alert(app, branch, commits, None, None, extra)
            return {"app": app, "status": "error", "branch": branch, "message": f"Claude could not score this push ({type(exc).__name__}). It will be retried."}
        score, areas = self._score(res)
        prev = st["scores"][-1]["score"] if st["scores"] else None
        subs = await self.make_subtasks(app, branch, task, res) if task else []
        subject, body = self._email(app, branch, commits, res, score, areas, prev, extra, task, subs)
        if self.is_ai(app):  # nobody to mail: what is missing goes to Claude as a comment on its pull request, which the worker answers
            sent = False
            await self.claude_feedback(app, branch, res)
            await self.claude_fix(app, branch, task, subs)  # the new bug-fix sub-tasks go to the worker like a developer's
        else:
            sent = await self._deliver("developer", app, subject, body, [self.apps[app]["email"]], [MANAGER])
        st["scores"] = [*st["scores"], {"ts": time.time(), "score": score, "areas": areas, "branch": branch}][-60:]
        if task:
            rec = st.setdefault("tasks", {}).setdefault(str(task["id"]), {"stage": "building"})
            rec.update({"status": str(res.get("taskStatus", "NOT DONE")).upper(), "done": (res.get("taskDone") or [])[:10], "remaining": (res.get("taskRemaining") or [])[:10], "ts": time.time()})
            if rec["status"] == "DONE" and rec.get("stage", "building") == "building":
                rec["stage"] = "may-pr-develop"
                self.save()
                if not self.is_ai(app):
                    await self.approval_mail(app, "develop", [str(task["id"])])
            elif rec["status"] != "DONE" and rec.get("stage") == "may-pr-develop":
                rec["stage"] = "building"  # new pushes broke the approval: it must be reviewed again
            if self.is_ai(app) and rec["status"] == "DONE" and rec.get("stage") == "may-pr-develop" and not self.must_fix(res):
                rec["branch"] = branch_name(branch)   # TeamPulse asks again at every check until a pull request for it exists
                self._cl(app).setdefault("clean", {})[branch_name(branch)] = time.time()   # remembered: a later review of another branch must not undo this one
                await self.claude_ask(app, branch, "development")  # clean review: the admin is asked to approve the feature pull request
            elif self.is_ai(app) and rec["status"] == "DONE":
                log.warning("%s: %s reviewed DONE but is not clean: %s", app, branch_name(branch), " | ".join(self.must_fix(res))[:400])
        if branch_name(branch) == "development":
            high = [f for f in (res.get("findings") or []) if isinstance(f, dict) and f.get("severity") == "High" and f.get("status") in ("MISMATCH", "MISSING", "EXTRA") and f.get("since") != "fixed"]
            ready = [tid for tid, r in st.get("tasks", {}).items() if r.get("stage") == "in-develop"]
            if ready and not high:
                for tid in ready:
                    st["tasks"][tid]["stage"] = "may-pr-main"
                self.save()
                if not self.is_ai(app):
                    await self.approval_mail(app, "main", ready)
            if self.is_ai(app) and not high and any(r.get("stage") == "may-pr-main" for r in st.get("tasks", {}).values()):
                await self.claude_ask(app, "development", "main")  # development reviewed clean: the admin is asked to approve the release pull request
        st["last"] = {"ts": time.time(), "score": score, "findings": [f for f in (res.get("findings") or []) if isinstance(f, dict)][:60],
                      "questions": [q for q in (res.get("questions") or []) if isinstance(q, str)][:10], "missing": (res.get("missing") or [])[:20]}
        if reason != "6 PM summary check":
            await self.push_alert(app, branch, commits, res, score, extra, files)
        self.save()
        return {"app": app, "status": "reviewed", "branch": branch, "score": score, "subject": subject, "sent": sent, "live": self.live, "reason": reason}

    async def push_alert(self, app: str, branch: str, commits: list[dict[str, Any]], res: dict[str, Any] | None, score: int | None, extra: list[str], files: list[tuple[str, str]] | None = None) -> None:
        """Sudden mail to the manager ONLY for every new push: who pushed what, the problems, and what the app still needs. Sent even in test mode."""
        e = html.escape
        ul = lambda xs: "<ul>" + "".join(f"<li>{e(str(x))}</li>" for x in xs) + "</ul>" if xs else "<p>None found.</p>"  # noqa: E731
        who = sorted({((c.get("author") or {}).get("name") or "?") for c in commits})
        msgs = [f"{(c.get('comment') or '').strip().splitlines()[0][:100] if (c.get('comment') or '').strip() else '(no message)'}" for c in commits[:10]]
        res = res or {}
        probs = [f"[{x.get('severity', '?')}] {x.get('area', '')}: {x.get('fix') or x.get('code') or x.get('spec') or ''} ({x.get('file', '')})".strip()
                 for x in (res.get("findings") or []) if isinstance(x, dict) and x.get("status") in ("MISMATCH", "EXTRA") ][:10]
        missing = [str(m) if not isinstance(m, dict) else (m.get("feature") or m.get("title") or json.dumps(m)) for m in (res.get("missing") or [])][:12]
        ws = ""
        try:
            w = await self.work_style(app)
            ws = f"<h3>How they work</h3>{ul(w.get('signals') or [])}"
        except Exception:  # noqa: BLE001
            pass
        tk = self._app(app).get("tasks", {}).get(str((self._task_of(app, branch) or {}).get("id")))
        task_html = (f"<h3>Task #{e(str((self._task_of(app, branch) or {}).get('id')))}: {e(tk['status'])}</h3><p><b>What the developer has done</b></p>{ul(tk['done'])}<p><b>What it still needs</b></p>{ul(tk['remaining'])}" if tk else "")
        opinion = ""
        if files:
            try:
                code = "\n\n".join(f"--- {pth}\n{txt[:3500]}" for pth, txt in files[:12])[:30000]
                o = await self._ask(f"You are TeamPulse writing a PRIVATE opinion for the manager only; the developer never sees this. App {app}, developer {self.apps[app]['owner']}. "
                                    f"Read the pushed code below and give your honest professional opinion based only on this code and these facts: commit messages {msgs}, review problems {probs}.\n"
                                    f"=== SPEC ===\n{self.apps[app].get('specText', '')[:8000]}\n=== CODE ===\n{code}\n"
                                    'Answer ONE JSON object: {"opinion":"3-5 plain sentences: is the code good, does it follow the spec, is it hand-written or looks AI-generated and unreviewed, can the end date be met",'
                                    '"concerns":["specific concerns with file names"],"goodPoints":[""],"shouldWorry":"yes|no|watch"}. Do not invent; if the sample is too small say so.')
                opinion = (f"<h3>My opinion (private, not sent to the developer) - worry: {e(str(o.get('shouldWorry', '?')))}</h3><p>{e(str(o.get('opinion', '')))}</p>"
                           f"<p><b>Concerns</b></p>{ul(o.get('concerns') or [])}<p><b>Good points</b></p>{ul(o.get('goodPoints') or [])}")
            except Exception:  # noqa: BLE001
                opinion = "<p>My code opinion could not be produced this time.</p>"
        body = (f"<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px'><h2>New push in {e(app)} ({e(self.apps[app]['owner'])})</h2>"
                f"<p>Branch <b>{e(branch)}</b>, {len(commits)} new commit(s) by {e(', '.join(who))}. Score: <b>{score if score is not None else 'not scored (Claude could not run, will retry)'}</b>/100.</p>"
                f"{opinion}{task_html}<h3>Commits</h3>{ul(msgs)}<h3>Problems in this push</h3>{ul(probs + list(extra)[:5])}"
                f"<h3>What the app still needs (not in the code yet, from the spec)</h3>{ul(missing)}{ws}</div>")
        await self._deliver("push-alert", app, f"[TeamPulse] New push in {app}: {len(commits)} commit(s), score {score if score is not None else '-'}", body, [MANAGER], force=True)

    async def watch_events(self, app: str) -> list[str]:
        """Everything that CHANGED in Azure since the last pass: work items, pull requests, branches, pipelines. First pass only records the baseline."""
        st, repo, e = self._app(app), self.apps[app]["repo"], []
        w, first = st["watch"], not st["watch"]
        # work items: state, comments, who changed it
        ids = [v["id"] for v in st["items"].values() if v.get("id")]
        try:
            rows = await self.client.get_work_items(ORG, ids, ["System.Title", "System.State", "System.CommentCount", "System.ChangedBy"])
        except Exception:  # noqa: BLE001
            rows = []
        old = w.setdefault("wi", {})
        for r in rows:
            f, key = r.get("fields") or {}, str(r.get("id"))
            cur = {"state": f.get("System.State", ""), "comments": int(f.get("System.CommentCount") or 0)}
            prev = old.get(key)
            if prev and prev != cur:
                by = f.get("System.ChangedBy")
                by = by.get("displayName") if isinstance(by, dict) else str(by or "")
                if prev["state"] != cur["state"]:
                    e.append(f"Task #{key} \"{f.get('System.Title', '')}\" moved {prev['state']} -> {cur['state']} (by {by}).")
                if prev["comments"] != cur["comments"]:
                    e.append(f"Task #{key} \"{f.get('System.Title', '')}\" has {cur['comments']} comment(s) now (was {prev['comments']}).")
            old[key] = cur
        # pull requests: new, status, reviewer votes, comment threads
        try:
            prs = await self.client.list_pull_requests(ORG, PROJECT, repo, "all")
        except Exception:  # noqa: BLE001
            prs = []
        oldp = w.setdefault("pr", {})
        for p in prs:
            pid = str(p.get("pullRequestId"))
            votes = {((r.get("displayName") or "?")): r.get("vote", 0) for r in (p.get("reviewers") or [])}
            threads = 0
            if p.get("status") == "active":
                try:
                    threads = len([t for t in await self.client.list_threads(ORG, PROJECT, repo, int(pid)) if not t.get("isDeleted") and any(not c.get("isDeleted") and c.get("commentType") != "system" for c in (t.get("comments") or []))])
                except Exception:  # noqa: BLE001
                    threads = (oldp.get(pid) or {}).get("threads", 0)
            cur = {"status": p.get("status"), "votes": votes, "threads": threads}
            src, tgt = str(p.get("sourceRefName", "")).removeprefix("refs/heads/"), str(p.get("targetRefName", "")).removeprefix("refs/heads/")
            mc = (p.get("lastMergeCommit") or {}).get("commitId")
            if p.get("status") == "completed" and mc and mc not in st.setdefault("merged", []):
                st["merged"] = [*st["merged"], mc][-200:]
            prev, title = oldp.get(pid), f"PR #{pid} \"{p.get('title', '')}\" ({(p.get('createdBy') or {}).get('displayName', '?')})"
            if prev is None:
                e.append(f"New {title}: {p.get('sourceRefName', '').removeprefix('refs/heads/')} -> {p.get('targetRefName', '').removeprefix('refs/heads/')}.") if not first else None
            else:
                if prev["status"] != cur["status"]:
                    e.append(f"{title} is now {cur['status']}" + (" (merged)." if cur["status"] == "completed" else " (closed without merging)." if cur["status"] == "abandoned" else "."))
                if prev["votes"] != votes:
                    e.append(f"{title}: reviewer votes now {votes or 'none'} (10 approved, 5 approved with suggestions, -5 waiting, -10 rejected).")
                if prev["threads"] != threads:
                    e.append(f"{title}: {threads} comment thread(s) now (was {prev['threads']}).")
            e += self._pr_stage(app, p, prev, src, tgt, title)
            oldp[pid] = cur
        # branches: deleted, rewritten (force-push), created
        try:
            branches = await self.client.list_branches(ORG, PROJECT, repo)
        except Exception:  # noqa: BLE001
            branches = []
        heads = {b["name"].removeprefix("refs/heads/"): b.get("objectId") for b in branches if b.get("name")}
        oldh = w.setdefault("heads", {})
        if branches:
            for b, sha in oldh.items():
                if b not in heads:
                    e.append(f"Branch {b} was DELETED.")
            for b, sha in heads.items():
                prev = oldh.get(b)
                if prev is None and not first and oldh:
                    e.append(f"New branch {b}.")
                elif prev and prev != sha:
                    try:
                        ids_ = {c["commitId"] for c in await self.client.list_branch_commits(ORG, PROJECT, repo, b, top=100)}
                        if prev not in ids_ and len(ids_) < 100:
                            e.append(f"Branch {b} was REWRITTEN (force-push): the previous head {prev[:8]} is no longer in its history.")
                    except Exception:  # noqa: BLE001
                        pass
            w["heads"] = heads
        # pipelines
        oldb = w.setdefault("builds", {})
        try:
            rid = (await self.client.get_repository(ORG, PROJECT, repo)).get("id")
            for b in await self.client.list_builds(ORG, PROJECT, rid):
                bid, cur = str(b.get("id")), f"{b.get('status')}/{b.get('result') or '-'}"
                if oldb.get(bid) != cur and (not first) and b.get("status") == "completed":
                    e.append(f"Pipeline run #{b.get('buildNumber')} finished: {b.get('result')}" + (" (FAILED)." if b.get("result") in ("failed", "canceled") else "."))
                oldb[bid] = cur
        except Exception:  # noqa: BLE001
            pass
        w["builds"] = dict(list(oldb.items())[-50:])
        self.save()
        if e and not first:
            body = ("<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px'>"
                    f"<h2>Activity in {html.escape(app)} ({html.escape(self.apps[app]['owner'])})</h2>" + "<ul>" + "".join(f"<li>{html.escape(x)}</li>" for x in e) + "</ul></div>")
            await self._deliver("activity", app, f"[TeamPulse] Activity in {app}: {len(e)} change(s)", body, [MANAGER], force=True)
        return [] if first else e

    async def check_pull_requests(self, app: str) -> list[int]:
        """A new Pull Request also starts a review (of the repo's current state)."""
        st = self._app(app)
        try:
            prs = await self.client.list_pull_requests(ORG, PROJECT, self.apps[app]["repo"], "active")
        except Exception:  # noqa: BLE001
            return []
        ids = [p.get("pullRequestId") for p in prs if p.get("pullRequestId")]
        new = [i for i in ids if i not in st["prs"]]
        st["prs"] = list(dict.fromkeys([*st["prs"], *ids]))[-200:]
        if new:
            self.save()
        return new

    # -- manager e-mail ----------------------------------------------------------------------------------------------
    async def manager_summary(self) -> dict[str, Any]:
        e, rows, flags, worst = html.escape, [], [], "on track"
        rank = {"on track": 0, "at risk": 1, "behind": 2}
        for app in self.apps:
            st = self._app(app)
            sc = [s["score"] for s in st["scores"]][-5:]
            late = await self.late_items(app)
            score = sc[-1] if sc else None
            verdict = "behind" if (score is not None and score < 50) or len(late) >= 2 else "at risk" if (score is not None and score < 70) or late or score is None else "on track"
            worst = verdict if rank[verdict] > rank[worst] else worst
            rows.append(f"<tr><td>{e(app)} ({e(self.apps[app]['owner'])})</td><td>{score if score is not None else 'no review yet'}</td><td>{e(' → '.join(map(str, sc)) or '-')}</td>"
                        f"<td>{len(late)}</td><td><b>{verdict}</b></td></tr>")
            for l in late:
                flags.append(f"{app}: '{l['title']}' is {l['lateDays']} working days late (due {l['due']}).")
            flags += [f"{app}: {v}" for v in st["violations"][-5:]]
            for q in ((st.get("last") or {}).get("questions") or [])[:5]:
                flags.append(f"NEEDS DECISION ({app}): {q}")
        body = ("<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px'><h2>TeamPulse daily manager summary</h2>"
                "<table border='1' cellpadding='6' style='border-collapse:collapse'><tr><th>App</th><th>Score</th><th>Trend (last 5)</th><th>Late items</th><th>Status</th></tr>"
                + "".join(rows) + "</table><h3>Late items, violations and decisions needed</h3>"
                + ("<ul>" + "".join(f"<li>{e(f)}</li>" for f in flags) + "</ul>" if flags else "<p>None.</p>")
                + f"<h3>Recommendation</h3><p><b>{worst.upper()}</b></p></div>")
        subject = f"[TeamPulse] Manager summary - {self._now().strftime('%Y-%m-%d')} - {worst}"
        sent = await self._deliver("manager", "both", subject, body, [MANAGER])
        return {"status": worst, "sent": sent, "subject": subject}

    # -- the loop ----------------------------------------------------------------------------------------------------
    async def run_once(self, apps: list[str] | None = None, force: bool = False, reason: str = "push") -> list[dict[str, Any]]:
        out = []
        for app in apps or list(self.apps):
            try:
                if self.live and not self._app(app)["items"]:
                    await self.create_items(app)
                if self.live and not self.is_ai(app):
                    await self.dev_subtasks(app)   # the developer's PBIs get their sub-tasks (1 hour each, assigned)
                await self.watch_events(app)
                new_prs = await self.check_pull_requests(app)
                from .claude_dev import FREE_MERGE
                if self.is_ai(app) and FREE_MERGE:
                    out.append({"app": app, "status": "free-merge", "message": "no review gate: Claude's pull requests are merged as they come"})
                else:
                    out.append(await self.review(app, force=force or bool(new_prs), reason="pull request" if new_prs else reason))
                if self.is_ai(app):  # Claude's project: hand the worker the next work item, and deploy when everything is on main
                    await self.claude_drive(app)
                    await self.claude_deploy(app)
                    self.tick_clock(app)
                    await self.claude_clock(app)  # warns the admin when Claude's hours run low or out
                    await self.claude_deploy_mail(app)  # mail the GitHub and live links once the worker has finished
            except Exception as exc:  # noqa: BLE001 - one app failing must not stop the other
                log.warning("team review of %s failed (%s)", app, type(exc).__name__)
                out.append({"app": app, "status": "error", "message": f"{type(exc).__name__}"})
        return out

    async def tick(self) -> None:
        """One pass of the schedule: the 6 PM mail once a day (every day), otherwise a normal check of both repos."""
        now = self._now()
        done = self.state["daily"].setdefault(now.strftime("%Y-%m-%d"), {})
        if now.hour >= DAILY_MAIL_HOUR and not done.get("daily"):
            done["daily"] = True  # saved before sending, so a restart never mails twice
            self.save()
            if now.weekday() < 5:
                await self.run_once(force=True, reason="6 PM summary check")  # weekdays: check the repos first
            await self.short_status()  # EVERY day at 6 PM: a short mail to the manager only (sent even in test mode: he asked for it)
        else:
            await self.run_once()
        for k in sorted(self.state["daily"])[:-10]:
            self.state["daily"].pop(k, None)
        self.save()

    async def run_forever(self, every: float = 300.0) -> None:
        await asyncio.sleep(30)
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("team review loop failed (%s)", type(exc).__name__)
            await asyncio.sleep(every)

    # -- for the page and the chat ------------------------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        apps = {}
        for app, cfg in self.apps.items():
            st = self._app(app)
            apps[app] = {"owner": cfg["owner"], "email": cfg["email"], "repo": cfg["repo"], "repoUrl": self.repo_url(app), "builtIn": bool(cfg.get("builtIn")),
                         "weeks": cfg.get("weeks", 4), "endDate": self._end_date(app).strftime("%Y-%m-%d"), "started": st["started"], "scores": st["scores"][-10:], "branches": len(st["heads"]),
                         "items": st["items"], "violations": st["violations"][-5:], "busy": app in self.busy, "plan": self.plan_items(app),
                         "ai": bool(cfg.get("ai")), "changes": [{"kind": c.get("kind", "Other"), "title": c.get("title", ""), "text": c.get("text", ""), "ts": c.get("ts", 0), "hours": c.get("hours", 0)} for c in (cfg.get("changes") or [])], "hours": cfg.get("hours", 0), "hoursLeft": self.hours_left(app), "approvals": [{"pr": int(k), **v} for k, v in ((st.get("claude") or {}).get("pending") or {}).items()], "deploy": (st.get("claude") or {}).get("deploy", ""), "deployLinks": (st.get("claude") or {}).get("links")}
        return {"live": self.live, "manager": MANAGER, "apps": apps,
                "outbox": [{k: v for k, v in o.items() if k != "html"} | {"preview": o["html"][:30000]} for o in self.state["outbox"][:15]]}

    async def azure_chat(self, text: str) -> str:
        """The admin's full Azure DevOps access from the chat: Claude plans the calls, TeamPulse runs them with the admin's Azure sign-in."""
        from .azure_ops import AzureOps
        people = {c["owner"]: c["email"] for c in self.apps.values() if c.get("email") and c.get("owner")}
        if MANAGER:
            people["Madhavan (the admin)"] = MANAGER
        ops = AzureOps(self.client._http, self.client._token_provider, self._ask, people, self.store)
        try:
            return await ops.run(text)
        except Exception as exc:  # noqa: BLE001
            log.warning("azure chat failed (%s)", type(exc).__name__)
            return f"I could not finish that in Azure DevOps ({type(exc).__name__}). Check the worker PC's Azure sign-in, then say it again."

    async def chat(self, text: str) -> str | None:
        """Chat commands (admins). None = not a TeamPulse command, so the normal chat answers."""
        t = text.strip().lower()
        from .azure_ops import wants_azure
        if wants_azure(text) and not re.search(r"\b(go live|test mode|manager summary|progress report|short status|setup guide)\b", t) and not re.match(r"^\s*(create|make) (the )?work ?items?\s*\W*$", t):
            return await self.azure_chat(text)   # create / read / update / delete anything in Azure DevOps, in plain words
        if not (re.search(r"\b(team ?pulse|team review)\b", t) or any(a.lower() in t or a.lower().replace(" ", "") in t.replace(" ", "") for a in self.apps)):
            return None
        if re.search(r"\b(ideas?|innovative|sheet|spreadsheet|similar|simillar|who (wrote|write|suggested)|people (wrote|write))\b", t):
            return None  # a question about the ideas sheet that only mentions a project name: the normal chat answers it
        which = [a for a, c in self.apps.items() if a.lower() in t or a.lower().replace(" ", "") in t.replace(" ", "") or c["owner"].split()[0].lower() in t] or list(self.apps)
        mode = "LIVE: e-mails are really sent" if self.live else "TEST MODE: nothing is sent to the developers"
        if re.search(r"\bgo live\b", t):
            self.set_live(True)
            return "TeamPulse is now **LIVE**. Work items will be created and e-mails sent to Monika, Abinaya and you."
        if re.search(r"\b(test mode|stop sending|go offline)\b", t):
            self.set_live(False)
            return "TeamPulse is back in **test mode**. Nothing is sent to the developers."
        if re.search(r"\b(work ?items?|tasks?|boards?)\b", t):
            lines = []
            for app in which:
                r = await self.create_items(app, force=True)
                lines.append(f"**{app}**: " + (f"created {len(r.get('ids') or [])} new work items." if r["created"] else r["reason"] + " (" + ", ".join(i["title"].split('. ', 1)[1] for i in r["plan"][:8]) + ")"))
            return f"({mode})\n" + "\n".join(lines)
        if re.search(r"\b(guide|guidance|set ?up|branches)\b", t):
            rs = [await self.guide_mail(a) for a in which]
            return "\n".join(f"Setup guide to {r['to']}: " + ("sent." if r["sent"] else "could not be sent (preview outbox).") for r in rs)
        if re.search(r"\b(short|brief|quick)\b.*\b(status|report|update)\b", t):
            r = await self.short_status(which)
            return f"Short status {'sent to ' + MANAGER if r['sent'] else 'could not be sent; it is in the preview outbox'}."
        if re.search(r"\b(progress|how (are|is) .* doing|report)\b", t):
            r = await self.progress_report(which)
            return f"Progress report {'sent to ' + MANAGER if r['sent'] else 'could not be sent; it is in the preview outbox'}."
        if re.search(r"\b(mail|e-?mail|tell|notify)\b.*\b(task|tasks)\b", t):
            rs = [await self.task_mail(a) for a in which]
            return "\n".join(f"Task mail to {r['to']}: " + ("sent." if r["sent"] else "could not be sent (preview outbox).") for r in rs)
        if re.search(r"\b(summary|manager)\b", t):
            r = await self.manager_summary()
            return f"({mode})\nManager summary: **{r['status']}**. " + ("Sent." if r["sent"] else "Kept in the preview outbox.")
        if re.search(r"\b(review|check|score|run)\b", t):
            res = await self.run_once(which, force=True, reason="asked in chat")
            lines = [f"**{r['app']}**: " + (f"score {r['score']}/100, mail {'sent' if r['sent'] else 'in the preview outbox'}" if r["status"] == "reviewed" else r.get("message") or r["status"]) for r in res]
            return f"({mode})\n" + "\n".join(lines)
        if not re.search(r"\b(status|overview|team ?pulse|team review|where are we|how far)\b", t):
            return None  # only a status request gets the status; any other mention of a project goes to the normal chat
        s = self.status()
        lines = [f"**{a}** ({v['owner']}): " + (f"last score {v['scores'][-1]['score']}/100" if v["scores"] else "no review yet") + f", {len(v['items'])} work items created" for a, v in s["apps"].items()]
        return f"({mode})\n" + "\n".join(lines) + "\nYou can say: review DoseCircle, review both, create the work items, manager summary, go live, test mode."
