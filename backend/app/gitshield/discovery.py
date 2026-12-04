"""Account-wide discovery: personal account, organizations and every repository the credential can
reach. Idempotent; the same code path serves periodic sync and (Phase 4) webhook-driven discovery.
"""
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.gitshield.client import GitHubClient, GitHubError, GitHubPermissionError, parse_time
from app.gitshield.models import GithubAccount, GithubConnection, Repository, RepositoryEvent, SynchronizationJob
from app.gitshield.models.enums import (AccountType, ConnectionStatus, EventSource, JobStatus, Provenance,
                              SecurityStatus, Visibility)
from app.gitshield.audit import append_audit
from app.gitshield.connections import _apply_client_state

log = logging.getLogger(__name__)


@dataclass
class SyncResult:
    accounts: int = 0
    repositories: int = 0
    new_repositories: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    first_sync: bool = False
    visibility_changes: list = field(default_factory=list)     # (Repository, old, new)


def _visibility(raw: dict) -> Visibility:
    v = raw.get("visibility") or ("private" if raw.get("private") else "public")
    return Visibility(v) if v in Visibility._value2member_map_ else Visibility.PRIVATE  # fail closed


def _upsert_account(db: Session, conn: GithubConnection, owner: dict, *, is_admin: bool,
                    cache: dict[int, GithubAccount]) -> GithubAccount:
    if owner["id"] in cache:
        return cache[owner["id"]]
    acct = db.scalar(select(GithubAccount).where(GithubAccount.connection_id == conn.id,
                                                 GithubAccount.github_id == owner["id"]))
    typ = AccountType.ORGANIZATION if owner.get("type") == "Organization" else AccountType.USER
    if acct is None:
        acct = GithubAccount(connection_id=conn.id, github_id=owner["id"], login=owner["login"],
                             type=typ, is_admin=is_admin)
        db.add(acct)
        append_audit(db, action="account.discovered", entity_type="github_account",
                     details={"login": owner["login"], "type": typ.value})
    else:
        acct.login, acct.type, acct.is_admin = owner["login"], typ, is_admin
    db.flush()
    cache[owner["id"]] = acct
    return acct


def register_repository(db: Session, acct: GithubAccount, repo: Repository, now: datetime) -> None:
    """New-repository protocol, steps 1-2, 5 and 7's hook. Scans (steps 3-4) arrive in Phase 6;
    until then `security_status` stays UNKNOWN rather than claiming health."""
    repo.first_seen_at = now
    repo.registered_at = now
    repo.monitoring_enabled = bool(acct.monitoring_enabled and acct.auto_register_new_repos)
    repo.security_status = SecurityStatus.UNKNOWN
    append_audit(db, action="repository.registered", entity_type="repository", entity_id=str(repo.id),
                 account_id=acct.id, details={"full_name": repo.full_name,
                                              "visibility": repo.visibility.value,
                                              "monitoring_enabled": repo.monitoring_enabled})


def _record_change(db: Session, acct: GithubAccount, repo: Repository, event_type: str, old, new,
                   now: datetime) -> None:
    db.add(RepositoryEvent(
        account_id=acct.id, repository_id=repo.id, source=EventSource.STATE_DIFF,
        provenance=Provenance.CONFIRMED_EVENT, event_type=event_type, occurred_at=now, received_at=now,
        payload={"old": old, "new": new, "note": "detected by comparing API snapshots; "
                                                 "exact change time/actor not provided"}))


def sync_connection(db: Session, conn: GithubConnection, client: GitHubClient) -> SyncResult:
    now = datetime.now(UTC)
    job = SynchronizationJob(connection_id=conn.id, job_type="discovery", status=JobStatus.RUNNING,
                             started_at=now)
    db.add(job)
    db.flush()
    result = SyncResult()
    result.first_sync = db.scalar(select(Repository.id).limit(1)) is None
    try:
        me = client.get("/user")
        conn.github_login = me["login"]
        cache: dict[int, GithubAccount] = {}
        _upsert_account(db, conn, {"id": me["id"], "login": me["login"], "type": "User"},
                        is_admin=True, cache=cache)

        # Organizations + the caller's role in each (admin => may have audit-log/app visibility).
        org_admin: dict[int, bool] = {}
        try:
            for m in client.paginate("/user/memberships/orgs", state="active"):
                org = m["organization"]
                org_admin[org["id"]] = m.get("role") == "admin"
                _upsert_account(db, conn, {"id": org["id"], "login": org["login"], "type": "Organization"},
                                is_admin=org_admin[org["id"]], cache=cache)
        except GitHubPermissionError:
            result.warnings.append("Organization memberships unavailable with this token; "
                                   "organizations are discovered only via their repositories.")

        seen: set[int] = set()
        for raw in client.paginate("/user/repos", affiliation="owner,collaborator,organization_member",
                                   visibility="all", sort="full_name"):
            owner = raw["owner"]
            acct = _upsert_account(db, conn, owner, is_admin=org_admin.get(owner["id"], owner["id"] == me["id"]),
                                   cache=cache)
            seen.add(raw["id"])
            repo = db.scalar(select(Repository).where(Repository.account_id == acct.id,
                                                      Repository.github_id == raw["id"]))
            new_vis = _visibility(raw)
            is_new = repo is None
            if is_new:
                repo = Repository(account_id=acct.id, github_id=raw["id"], full_name=raw["full_name"],
                                  name=raw["name"], visibility=new_vis)
                db.add(repo)
            else:
                if repo.visibility != new_vis:
                    _record_change(db, acct, repo, "repository.visibility_changed",
                                   repo.visibility.value, new_vis.value, now)
                    result.visibility_changes.append((repo, repo.visibility.value, new_vis.value))
                    result.changed.append(f"{repo.full_name}: visibility {repo.visibility.value} -> {new_vis.value}")
                if repo.full_name != raw["full_name"]:
                    _record_change(db, acct, repo, "repository.renamed_or_transferred",
                                   repo.full_name, raw["full_name"], now)
                    result.changed.append(f"{repo.full_name} -> {raw['full_name']}")
                if repo.default_branch and repo.default_branch != raw.get("default_branch"):
                    _record_change(db, acct, repo, "repository.default_branch_changed",
                                   repo.default_branch, raw.get("default_branch"), now)
            repo.full_name, repo.name, repo.visibility = raw["full_name"], raw["name"], new_vis
            repo.description = raw.get("description")
            repo.default_branch = raw.get("default_branch")
            repo.is_archived, repo.is_fork = bool(raw.get("archived")), bool(raw.get("fork"))
            repo.stars, repo.forks_count = raw.get("stargazers_count", 0), raw.get("forks_count", 0)
            repo.open_issues = raw.get("open_issues_count", 0)
            repo.pushed_at, repo.github_updated_at = parse_time(raw.get("pushed_at")), parse_time(raw.get("updated_at"))
            repo.permissions = raw.get("permissions")
            repo.last_synced_at = now
            db.flush()
            if is_new:
                register_repository(db, acct, repo, now)
                result.new_repositories.append(repo.full_name)
            result.repositories += 1

        for acct in cache.values():
            acct.last_synced_at = now
        result.accounts = len(cache)
        conn.status = ConnectionStatus.ACTIVE
        conn.last_error = None
        job.status = JobStatus.PARTIAL if result.warnings else JobStatus.SUCCEEDED
        job.items_processed = result.repositories
        job.details = {"accounts": result.accounts, "new": result.new_repositories,
                       "changed": result.changed, "warnings": result.warnings}
    except GitHubError as exc:
        job.status, job.error = JobStatus.FAILED, str(exc)
        if exc.status == 401:
            conn.status, conn.last_error = ConnectionStatus.INVALID, str(exc)
        append_audit(db, action="sync.failed", entity_type="github_connection", entity_id=str(conn.id),
                     details={"error": str(exc)})
        raise
    finally:
        job.finished_at = datetime.now(UTC)
        _apply_client_state(conn, client)
        db.flush()
    append_audit(db, action="sync.completed", entity_type="github_connection", entity_id=str(conn.id),
                 details={"accounts": result.accounts, "repositories": result.repositories,
                          "new": len(result.new_repositories), "changed": len(result.changed)})
    return result
