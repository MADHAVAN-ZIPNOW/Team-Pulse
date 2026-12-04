"""Detection layer: polls GitHub's read APIs per repository and raises alerts when something risky changes.

Honesty rules: an alert is a *rule that fired* (suspicious indicator) or a *state/event GitHub confirmed*;
a capability GitHub will not give this token is recorded as "unavailable" (retried every 6 h), never
guessed. File *contents* and secret values are never read or stored - only names, counts and fingerprints.
Per-repo state lives in `Repository.config_snapshot`; the first observation of each capability only sets a
baseline (no alert storm on first run).
"""
import fnmatch
import hashlib
import logging
import secrets
from itertools import islice
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.gitshield.audit import append_audit
from app.gitshield.client import GitHubClient, GitHubError, GitHubNotFound, GitHubPermissionError, RateLimitExceeded
from app.gitshield.models import (GithubAccount, GithubConnection, Integration, Repository, RepositoryTraffic, ScanFinding,
                                  SecurityAlert, SecurityScan, SynchronizationJob, ThreatAssessment)
from app.gitshield.models.enums import (AlertStatus, AssessmentMethod, FindingStatus, JobStatus, Provenance,
                                        ScanStatus, ScanTrigger, Scanner, Severity, TrafficMetric)

log = logging.getLogger(__name__)

SCORE = {Severity.CRITICAL: 90, Severity.HIGH: 75, Severity.MEDIUM: 50, Severity.LOW: 25, Severity.INFO: 10}
RETRY_UNAVAILABLE = timedelta(hours=6)
MIN_RATE_LEFT = 150
SENSITIVE = ("*.env", ".env*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*", "*.keystore",
             "*.jks", "*credentials*", "*secrets*.json", "*secret*.yml", "*.tfstate", "*.kdbx", ".npmrc", ".pypirc",
             ".git-credentials", "*.ppk")
SAFE_SUFFIX = (".example", ".sample", ".template", ".md", ".pub")
CAPS = ("events", "head", "protection", "collaborators", "invitations", "webhooks", "secret_scanning",
        "dependabot", "traffic", "deploy_keys", "workflows", "stargazers", "watchers", "referrers", "apps")
TOUCH_RULES = ("deploy_key.added", "workflow.unknown_actor", "repository.starred", "repository.watched", "app.installed",
               "collaborator.new", "collaborator.added", "collaborator.invited", "webhook.added", "repository.forked")
MAX_PEOPLE = 300


def sensitive_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1].lower()
    if name.endswith(SAFE_SUFFIX):
        return False
    return any(fnmatch.fnmatch(name, p) for p in SENSITIVE)


def _now_iso(now: datetime) -> str:
    return now.isoformat()


class RepoCheck:
    def __init__(self, db: Session, client: GitHubClient, acct: GithubAccount, repo: Repository, now: datetime):
        self.db, self.c, self.acct, self.repo, self.now = db, client, acct, repo, now
        snap = dict(repo.config_snapshot or {})
        snap.setdefault("state", {})
        snap.setdefault("unavail", {})
        self.snap = snap
        self.raised = 0
        self.path = f"/repos/{repo.full_name}"

    # ---- helpers --------------------------------------------------------------------------
    def attempt(self, cap: str, fn) -> Any:
        """Run one capability; permission/404 => unavailable (remembered), never an exception."""
        when = self.snap["unavail"].get(cap)
        if when and datetime.fromisoformat(when) + RETRY_UNAVAILABLE > self.now:
            return None
        try:
            out = fn()
            self.snap["unavail"].pop(cap, None)
            return out
        except (GitHubPermissionError, GitHubNotFound):
            self.snap["unavail"][cap] = _now_iso(self.now)
            return None

    def first(self, cap: str, value: Any) -> bool:
        """True when this is the first observation (baseline); stores `value` either way."""
        had = cap in self.snap["state"]
        self.snap["state"][cap] = value
        return not had

    def alert(self, rule: str, event_type: str, severity: Severity, title: str, *, dedupe: str,
              provenance: Provenance = Provenance.CONFIRMED_EVENT, actor: str | None = None,
              evidence: dict | None = None, action: str | None = None, when: datetime | None = None) -> None:
        key = f"{self.repo.id if self.repo else self.acct.id}:{dedupe}"
        if self.db.scalar(select(SecurityAlert.id).where(SecurityAlert.dedupe_key == key).limit(1)):
            return
        ev = dict(evidence or {})
        ev["repository"] = self.repo.full_name if self.repo else self.acct.login
        a = SecurityAlert(
            event_uid=f"GSA-{self.now:%Y%m%d}-{secrets.token_hex(3).upper()}", account_id=self.acct.id,
            repository_id=self.repo.id if self.repo else None, rule_id=rule, event_type=event_type, severity=severity,
            provenance=provenance, title=title[:300], actor_login=actor, evidence=ev,
            recommended_action=action, status=AlertStatus.OPEN, dedupe_key=key, occurred_at=when or self.now)
        self.db.add(a)
        self.db.flush()
        self.db.add(ThreatAssessment(
            alert_id=a.id, method=AssessmentMethod.RULES, risk_score=SCORE[severity], risk_level=severity,
            summary=title[:300], reasoning={"rule": rule, "provenance": provenance.value,
                                            "note": "rule-based; an indicator, not proof of an attack"},
            created_at=self.now))
        append_audit(self.db, action="alert.created", entity_type="security_alert", entity_id=str(a.id),
                     account_id=self.acct.id, details={"rule": rule, "severity": severity.value,
                                                       "repository": self.repo.full_name if self.repo else self.acct.login})
        self.raised += 1

    # ---- checks ---------------------------------------------------------------------------
    def events(self) -> None:
        data = self.attempt("events", lambda: self.c.get(f"{self.path}/events", per_page=50))
        if data is None:
            return
        last = int(self.snap["state"].get("events", 0) or 0)
        ids = [int(e["id"]) for e in data if str(e.get("id", "")).isdigit()]
        newest = max(ids + [last])
        baseline = self.first("events", newest)
        if baseline:
            return
        for e in sorted(data, key=lambda x: int(x.get("id", 0))):
            if int(e.get("id", 0)) <= last:
                continue
            actor = (e.get("actor") or {}).get("login")
            p = e.get("payload") or {}
            t = e.get("type")
            eid = e["id"]
            if t == "DeleteEvent" and p.get("ref_type") == "branch":
                br = p.get("ref")
                sev = Severity.HIGH if br == self.repo.default_branch else Severity.MEDIUM
                self.alert("branch.deleted", "branch_deleted", sev, f"Branch '{br}' deleted in {self.repo.full_name}",
                           dedupe=f"ev:{eid}", actor=actor, evidence={"branch": br},
                           action="Confirm the deletion was intended; restore the branch from a local clone if not.")
            elif t == "MemberEvent":
                self.alert("collaborator.added", "collaborator_added", Severity.HIGH,
                           f"Collaborator '{(p.get('member') or {}).get('login')}' added to {self.repo.full_name}",
                           dedupe=f"ev:{eid}", actor=actor,
                           evidence={"member": (p.get("member") or {}).get("login"), "action": p.get("action")},
                           action="Verify this person should have access; remove them in repo Settings if not.")
            elif t == "PublicEvent":
                self.alert("repository.made_public", "repository_made_public", Severity.CRITICAL,
                           f"{self.repo.full_name} was made PUBLIC", dedupe=f"ev:{eid}", actor=actor,
                           action="If unintended, make it private now and rotate any secret it ever contained.")
            elif t == "ForkEvent":
                self.alert("repository.forked", "repository_forked", Severity.LOW,
                           f"{self.repo.full_name} was forked", dedupe=f"ev:{eid}", actor=actor,
                           provenance=Provenance.CONFIRMED_EVENT,
                           evidence={"fork": (p.get("forkee") or {}).get("full_name")},
                           action="Informational: confirm the forking account is expected.")

    def head(self) -> None:
        br = self.repo.default_branch
        if not br:
            return
        data = self.attempt("head", lambda: self.c.get(f"{self.path}/branches/{br}"))
        if data is None:
            return
        new = (data.get("commit") or {}).get("sha")
        if not new:
            return
        old = self.snap["state"].get("head")
        if self.first("head", new) or old == new:
            return
        try:
            cmp = self.c.get(f"{self.path}/compare/{old}...{new}", per_page=100)
        except GitHubNotFound:
            self.alert("history.rewritten", "force_push", Severity.HIGH,
                       f"History rewritten on {self.repo.full_name}@{br}: previous commit no longer exists",
                       dedupe=f"head:{old[:12]}>{new[:12]}", provenance=Provenance.SUSPICIOUS_INDICATOR,
                       evidence={"branch": br, "old": old[:12], "new": new[:12]},
                       action="Check who pushed (repo Activity). If unexpected, treat the account as compromised.")
            return
        except GitHubError:
            return
        if cmp.get("status") in ("diverged", "behind"):
            self.alert("history.rewritten", "force_push", Severity.HIGH,
                       f"Force push / history rewrite on {self.repo.full_name}@{br}",
                       dedupe=f"head:{old[:12]}>{new[:12]}", provenance=Provenance.SUSPICIOUS_INDICATOR,
                       evidence={"branch": br, "old": old[:12], "new": new[:12], "status": cmp.get("status")},
                       action="Check who pushed (repo Activity). If unexpected, treat the account as compromised.")
        files = cmp.get("files") or []
        authors = sorted({((c.get("author") or {}).get("login") or "unknown") for c in cmp.get("commits", [])})
        bad = [f["filename"] for f in files if sensitive_file(f.get("filename", ""))]
        if bad:
            self.alert("sensitive.file_committed", "sensitive_file", Severity.HIGH,
                       f"Sensitive-looking file committed to {self.repo.full_name}: {bad[0]}"
                       + (f" (+{len(bad) - 1} more)" if len(bad) > 1 else ""),
                       dedupe=f"sens:{new[:12]}", provenance=Provenance.SUSPICIOUS_INDICATOR, actor=",".join(authors)[:100],
                       evidence={"files": bad[:10], "commit": new[:12], "note": "file names only; contents not read"},
                       action="Remove it from history, rotate anything it held, and add it to .gitignore.")
        wf = [f["filename"] for f in files if f.get("filename", "").startswith(".github/workflows/")]
        if wf:
            self.alert("workflow.changed", "workflow_changed", Severity.MEDIUM,
                       f"CI workflow changed in {self.repo.full_name}: {wf[0]}", dedupe=f"wf:{new[:12]}",
                       provenance=Provenance.SUSPICIOUS_INDICATOR, actor=",".join(authors)[:100],
                       evidence={"files": wf[:10], "commit": new[:12]},
                       action="Review the workflow diff; malicious workflows can exfiltrate repository secrets.")

    def protection(self) -> None:
        br = self.repo.default_branch
        if not br or self.repo.is_archived:
            return

        def fn():
            try:
                self.c.get(f"{self.path}/branches/{br}/protection")
                return True
            except GitHubNotFound as exc:
                if "not protected" in str(exc).lower():
                    return False
                raise
        prot = self.attempt("protection", fn)
        if prot is None:
            return
        old = self.snap["state"].get("protection")
        self.first("protection", prot)
        if old is True and prot is False:
            self.alert("branch.protection_removed", "protection_removed", Severity.HIGH,
                       f"Branch protection removed from {self.repo.full_name}@{br}",
                       dedupe=f"prot-removed:{self.now:%Y%m%d%H}", action="Re-enable branch protection unless this was planned.")
        elif prot is False and old is None and self.repo.visibility.value == "public":
            self.alert("branch.unprotected", "weak_config", Severity.LOW,
                       f"Default branch of public repo {self.repo.full_name} has no protection",
                       dedupe="unprotected", provenance=Provenance.CONFIRMED_EVENT,
                       action="Require pull requests/reviews and block force pushes on the default branch.")

    def collaborators(self) -> None:
        data = self.attempt("collaborators", lambda: list(self.c.paginate(f"{self.path}/collaborators", affiliation="all")))
        if data is not None:
            cur = {u["login"]: ("admin" if (u.get("permissions") or {}).get("admin") else
                                "write" if (u.get("permissions") or {}).get("push") else "read") for u in data}
            old = self.snap["state"].get("collaborators") or {}
            baseline = self.first("collaborators", cur)
            if not baseline:
                for login, perm in cur.items():
                    if login not in old:
                        self.alert("collaborator.new", "collaborator_added", Severity.HIGH if perm == "admin" else Severity.MEDIUM,
                                   f"New collaborator '{login}' ({perm}) on {self.repo.full_name}",
                                   dedupe=f"collab:{login}", evidence={"login": login, "permission": perm},
                                   action="Verify this person should have access; remove them in repo Settings if not.")
                    elif perm == "admin" and old.get(login) != "admin":
                        self.alert("collaborator.escalated", "permission_escalation", Severity.HIGH,
                                   f"'{login}' became admin on {self.repo.full_name}", dedupe=f"admin:{login}",
                                   action="Confirm this privilege change was intended.")
        inv = self.attempt("invitations", lambda: list(self.c.paginate(f"{self.path}/invitations")))
        if inv is not None:
            ids = sorted(i["id"] for i in inv)
            old_ids = self.snap["state"].get("invitations") or []
            if not self.first("invitations", ids):
                for i in inv:
                    if i["id"] not in old_ids:
                        who = (i.get("invitee") or {}).get("login")
                        self.alert("collaborator.invited", "collaborator_invited", Severity.MEDIUM,
                                   f"Invitation sent to '{who}' for {self.repo.full_name}", dedupe=f"inv:{i['id']}",
                                   actor=(i.get("inviter") or {}).get("login"),
                                   evidence={"invitee": who, "permissions": i.get("permissions")},
                                   action="Cancel the invitation if you do not recognise this person.")

    def webhooks(self) -> None:
        data = self.attempt("webhooks", lambda: list(self.c.paginate(f"{self.path}/hooks")))
        if data is None:
            return
        cur: dict[str, dict] = {}
        for h in data:
            host = urlparse((h.get("config") or {}).get("url") or "").hostname or "unknown"
            digest = hashlib.sha256(repr(sorted(((h.get("config") or {}).get("url") or "", ",".join(h.get("events", [])),
                                                  str(h.get("active"))))).encode()).hexdigest()[:16]
            cur[str(h["id"])] = {"host": host, "hash": digest}     # host only: URL paths/secrets are never stored
        old = self.snap["state"].get("webhooks") or {}
        if self.first("webhooks", cur):
            return
        for hid, v in cur.items():
            if hid not in old:
                self.alert("webhook.added", "webhook_added", Severity.HIGH,
                           f"New webhook on {self.repo.full_name} sending to {v['host']}", dedupe=f"hook:{hid}",
                           evidence={"host": v["host"]}, action="Webhooks can leak repository activity; delete it if not yours.")
            elif old[hid]["hash"] != v["hash"]:
                self.alert("webhook.changed", "webhook_changed", Severity.MEDIUM,
                           f"Webhook changed on {self.repo.full_name} (target {v['host']})",
                           dedupe=f"hookchg:{hid}:{v['hash']}", action="Verify the new webhook target/events.")

    def secret_scanning(self) -> None:
        data = self.attempt("secret_scanning", lambda: list(self.c.paginate(f"{self.path}/secret-scanning/alerts", state="open")))
        if data is None:
            return
        scan = None
        for a in data:
            n = a["number"]
            fp = f"gh-secret-{n}"
            if self.db.scalar(select(ScanFinding.id).where(ScanFinding.repository_id == self.repo.id,
                                                          ScanFinding.fingerprint == fp)):
                continue
            if scan is None:
                scan = SecurityScan(repository_id=self.repo.id, scanner=Scanner.GITHUB, trigger=ScanTrigger.SCHEDULED,
                                    status=ScanStatus.SUCCEEDED, started_at=self.now, finished_at=self.now)
                self.db.add(scan)
                self.db.flush()
            kind = a.get("secret_type_display_name") or a.get("secret_type") or "secret"
            self.db.add(ScanFinding(scan_id=scan.id, repository_id=self.repo.id, scanner=Scanner.GITHUB,
                                    rule_id=str(a.get("secret_type", "secret")), category="secret",
                                    severity=Severity.CRITICAL, fingerprint=fp, status=FindingStatus.OPEN,
                                    message=f"GitHub secret scanning: {kind} (value not stored)",
                                    remediation="Revoke/rotate the credential, then remove it from history."))
            scan.findings_count = (scan.findings_count or 0) + 1
            self.alert("secret.exposed", "secret_exposed", Severity.CRITICAL,
                       f"Exposed secret in {self.repo.full_name}: {kind}", dedupe=f"secret:{n}",
                       evidence={"alert_number": n, "type": kind, "note": "value never stored"},
                       action="Revoke and rotate this credential immediately; GitHub already flagged it.")
        if scan is not None:
            self.repo.last_scan_at = self.now
        elif data is not None:
            self.repo.last_scan_at = self.now

    def dependabot(self) -> None:
        data = self.attempt("dependabot", lambda: list(self.c.paginate(f"{self.path}/dependabot/alerts",
                                                                       state="open", severity="critical,high")))
        if data is None:
            return
        nums = sorted(a["number"] for a in data)
        old = self.snap["state"].get("dependabot") or []
        if self.first("dependabot", nums):
            return
        for a in data:
            if a["number"] in old:
                continue
            adv = a.get("security_advisory") or {}
            sev = Severity.CRITICAL if adv.get("severity") == "critical" else Severity.HIGH
            pkg = ((a.get("dependency") or {}).get("package") or {}).get("name", "dependency")
            self.alert("dependency.vulnerable", "vulnerable_dependency", sev,
                       f"{sev.value.title()} vulnerability in {pkg} ({self.repo.full_name})", dedupe=f"dep:{a['number']}",
                       evidence={"package": pkg, "ghsa": adv.get("ghsa_id")}, action="Upgrade to a patched version.")

    def traffic(self) -> None:
        if self.repo.is_archived:
            return
        got = {}
        for metric in ("clones", "views"):
            d = self.attempt(f"traffic_{metric}", lambda m=metric: self.c.get(f"{self.path}/traffic/{m}"))
            if d is None:
                self.repo.traffic_available = False
                return
            got[metric] = d
        self.repo.traffic_available = True
        for metric, d in got.items():
            tm = TrafficMetric(metric)
            series = d.get(metric, [])
            for row in series:
                day = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")).date()
                ex = self.db.scalar(select(RepositoryTraffic).where(RepositoryTraffic.repository_id == self.repo.id,
                                                                    RepositoryTraffic.metric == tm, RepositoryTraffic.day == day))
                if ex is None:
                    self.db.add(RepositoryTraffic(repository_id=self.repo.id, metric=tm, day=day, count=row["count"],
                                                  uniques=row["uniques"], collected_at=self.now))
                else:
                    ex.count, ex.uniques, ex.collected_at = row["count"], row["uniques"], self.now
            if metric == "clones" and len(series) >= 4:
                counts = [r["count"] for r in series]
                *rest, latest = counts
                avg = sum(rest) / len(rest)
                if latest >= 20 and latest > 5 * max(avg, 1):
                    self.alert("traffic.clone_spike", "clone_spike", Severity.MEDIUM,
                               f"Clone spike on {self.repo.full_name}: {latest} clones vs ~{avg:.0f}/day",
                               dedupe=f"spike:{series[-1]['timestamp'][:10]}", provenance=Provenance.SUSPICIOUS_INDICATOR,
                               evidence={"latest": latest, "avg": round(avg, 1),
                                         "note": "aggregate counts only; GitHub does not reveal who cloned"},
                               action="If this repo is private, check the access list and token usage.")

    def deploy_keys(self) -> None:
        data = self.attempt("deploy_keys", lambda: list(self.c.paginate(f"{self.path}/keys")))
        if data is None:
            return
        ids = sorted(k["id"] for k in data)
        old = self.snap["state"].get("deploy_keys") or []
        if self.first("deploy_keys", ids):
            return
        for k in data:
            if k["id"] not in old:
                self.alert("deploy_key.added", "deploy_key_added", Severity.HIGH,
                           f"New deploy key '{k.get('title', '?')}' on {self.repo.full_name}"
                           + (" (read-only)" if k.get("read_only") else " (can WRITE)"), dedupe=f"key:{k['id']}",
                           evidence={"title": k.get("title"), "read_only": k.get("read_only")},
                           action="A deploy key lets a server or script access this repo with no login. Delete it if you did not add it.")

    def workflows(self) -> None:
        data = self.attempt("workflows", lambda: self.c.get(f"{self.path}/actions/runs", per_page=30))
        if data is None:
            return
        runs = (data or {}).get("workflow_runs", [])
        last = int(self.snap["state"].get("workflows", 0) or 0)
        if self.first("workflows", max([r["id"] for r in runs] + [last])):
            return
        known = {self.acct.login.lower()} | {k.lower() for k in (self.snap["state"].get("collaborators") or {})}
        for r in runs:
            if r["id"] <= last:
                continue
            actor = ((r.get("triggering_actor") or r.get("actor") or {}).get("login") or "unknown")
            if actor.lower() in known:
                continue
            self.alert("workflow.unknown_actor", "automation_run", Severity.MEDIUM,
                       f"Automation ran in {self.repo.full_name}: '{r.get('name')}' by '{actor}' ({r.get('event')})",
                       dedupe=f"run:{r['id']}", actor=actor, provenance=Provenance.SUSPICIOUS_INDICATOR,
                       evidence={"workflow": r.get("name"), "event": r.get("event"), "run_id": r["id"]},
                       action="Not you or a known collaborator. Check the workflow and who can trigger it (forks, bots, schedules).")

    def _people(self, cap: str, path: str, rule: str, verb: str) -> None:
        data = self.attempt(cap, lambda: list(islice(self.c.paginate(f"{self.path}/{path}"), MAX_PEOPLE)))
        if data is None:
            return
        cur = sorted(u["login"] for u in data if u.get("login"))
        old = set(self.snap["state"].get(cap) or [])
        if self.first(cap, cur):
            return
        for login in cur:
            if login not in old:
                self.alert(rule, f"repository_{verb}", Severity.INFO, f"'{login}' {verb} {self.repo.full_name}",
                           dedupe=f"{verb}:{login}", actor=login,
                           action="Informational: a person showed interest in this repository.")

    def stargazers(self) -> None:
        self._people("stargazers", "stargazers", "repository.starred", "starred")

    def watchers(self) -> None:
        self._people("watchers", "subscribers", "repository.watched", "watched")

    def referrers(self) -> None:
        if self.repo.is_archived:
            return
        ref = self.attempt("referrers", lambda: self.c.get(f"{self.path}/traffic/popular/referrers"))
        paths = self.attempt("referrers", lambda: self.c.get(f"{self.path}/traffic/popular/paths"))
        if ref is None or paths is None:
            return
        self.snap["referrers"] = [{"referrer": r["referrer"], "count": r["count"], "uniques": r["uniques"]} for r in ref[:10]]
        self.snap["paths"] = [{"path": x["path"], "count": x["count"], "uniques": x["uniques"]} for x in paths[:10]]

    def run(self) -> None:
        for step in (self.events, self.head, self.protection, self.collaborators, self.webhooks,
                     self.secret_scanning, self.dependabot, self.traffic, self.deploy_keys, self.workflows,
                     self.stargazers, self.watchers, self.referrers):
            step()
        self.snap["checked_at"] = _now_iso(self.now)
        self.repo.config_snapshot = self.snap                     # new dict object => change is persisted


class AcctCheck(RepoCheck):
    """Account/organization-level signals (no repository)."""

    def __init__(self, db: Session, client: GitHubClient, acct: GithubAccount, now: datetime):
        self.db, self.c, self.acct, self.repo, self.now = db, client, acct, None, now
        self.snap = {"state": {}, "unavail": {}}
        self.raised = 0
        self.path = ""

    def apps(self, state: dict) -> None:
        self.snap = state
        path = "/user/installations" if self.acct.type.value == "user" else f"/orgs/{self.acct.login}/installations"

        def fn():
            d = self.c.get(path, per_page=100)
            return (d or {}).get("installations", [])
        found = self.attempt("apps", fn)
        if found is None:
            return
        old = {i.external_id: i for i in self.db.scalars(select(Integration).where(
            Integration.account_id == self.acct.id, Integration.kind == "github_app"))}
        baseline = not old and "apps" not in state["state"]
        state["state"]["apps"] = True
        for inst in found:
            xid = str(inst["id"])
            if xid in old:
                old[xid].last_seen_at, old[xid].removed_at = self.now, None
                continue
            name = inst.get("app_slug") or "app"
            self.db.add(Integration(account_id=self.acct.id, kind="github_app", external_id=xid, name=name,
                                    permissions=inst.get("permissions"), repository_selection=inst.get("repository_selection"),
                                    first_seen_at=self.now, last_seen_at=self.now))
            if not baseline:
                self.alert("app.installed", "app_installed", Severity.HIGH,
                           f"GitHub App '{name}' installed on {self.acct.login}", dedupe=f"app:{xid}",
                           evidence={"app": name, "repositories": inst.get("repository_selection")},
                           action="Apps can read or change your code. Uninstall it in Settings → Applications if unexpected.")


def run_monitoring(db: Session, conn: GithubConnection, client: GitHubClient, *, first_sync: bool = False,
                   visibility_changes: list[tuple[Repository, str, str]] = (),
                   new_repositories: list[str] = ()) -> dict:
    now = datetime.now(UTC)
    job = SynchronizationJob(connection_id=conn.id, job_type="monitoring", status=JobStatus.RUNNING, started_at=now)
    db.add(job)
    db.flush()
    raised = checked = 0
    status = JobStatus.SUCCEEDED
    error = None
    try:
        accts = {a.id: a for a in db.scalars(select(GithubAccount).where(GithubAccount.connection_id == conn.id))}
        repos = [r for r in db.scalars(select(Repository).where(Repository.account_id.in_(list(accts))))
                 if r.monitoring_enabled and not r.is_archived]
        repos.sort(key=lambda r: (r.config_snapshot or {}).get("checked_at", ""))      # least recently checked first

        for repo, old, new in visibility_changes:
            rc = RepoCheck(db, client, accts[repo.account_id], repo, now)
            if old == "private" and new == "public":
                rc.alert("repository.made_public", "repository_made_public", Severity.CRITICAL,
                         f"{repo.full_name} changed from private to PUBLIC", dedupe=f"vis:{old}>{new}:{now:%Y%m%d%H%M}",
                         action="If unintended, make it private now and rotate any secret it ever contained.")
            else:
                rc.alert("repository.visibility_changed", "visibility_changed", Severity.MEDIUM,
                         f"{repo.full_name} visibility changed {old} -> {new}", dedupe=f"vis:{old}>{new}:{now:%Y%m%d%H%M}")
            raised += rc.raised
        if not first_sync:
            for name in new_repositories:
                repo = next((r for r in repos if r.full_name == name), None)
                if repo:
                    rc = RepoCheck(db, client, accts[repo.account_id], repo, now)
                    rc.alert("repository.created", "repository_created", Severity.LOW,
                             f"New repository detected: {name}", dedupe="created",
                             action="Confirm this repository is yours; it is now monitored automatically.")
                    raised += rc.raised

        for acct in accts.values():
            ac = AcctCheck(db, client, acct, now)
            pol = dict(acct.default_repo_policy or {})
            state = dict(pol.get("_monitor") or {"state": {}, "unavail": {}})
            try:
                ac.apps(state)
            except RateLimitExceeded:
                break
            except GitHubError:
                pass
            pol["_monitor"] = ac.snap
            acct.default_repo_policy = pol
            raised += ac.raised

        for repo in repos:
            if client.rate.remaining is not None and client.rate.remaining < MIN_RATE_LEFT:
                status, error = JobStatus.PARTIAL, "stopped early to preserve the GitHub rate limit"
                break
            rc = RepoCheck(db, client, accts[repo.account_id], repo, now)
            try:
                rc.run()
            except RateLimitExceeded:
                status, error = JobStatus.PARTIAL, "GitHub rate limit reached"
                break
            except GitHubError as exc:
                log.warning("monitoring %s failed: %s", repo.full_name, exc)
                status, error = JobStatus.PARTIAL, f"{repo.full_name}: {exc}"
                continue
            checked += 1
            raised += rc.raised
            db.flush()
    finally:
        job.status = status
        job.error = error
        job.items_processed = checked
        job.finished_at = datetime.now(UTC)
        job.details = {"repositories_checked": checked, "alerts_raised": raised}
        db.flush()
    return {"checked": checked, "alerts": raised, "partial": status == JobStatus.PARTIAL}
