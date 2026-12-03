"""GIT SHIELD service: keeps every repository/organization the token can reach in sync, and answers
the dashboard's questions. Same shape as the Radar/Trends services: one object on app.state, a
`run_forever` task started in the app's lifespan.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .client import GitHubError
from .connections import ClientFactory, client_for, default_client_factory, ensure_env_connection, expiry_warning, validate_connection
from .db import GitShieldDB
from .discovery import sync_connection
from .models import GithubAccount, GithubConnection, Repository, SynchronizationJob
from .models.enums import Visibility

logger = logging.getLogger("pr_assistant.gitshield")


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).isoformat()


class GitShieldService:
    def __init__(self, db: GitShieldDB, env_token: str, interval_minutes: int = 15,
                 factory: ClientFactory = default_client_factory) -> None:
        self.db, self.env_token, self.interval = db, env_token, max(1, interval_minutes) * 60
        self.factory = factory
        self._lock = asyncio.Lock()
        self.syncing = False

    # ---- background ------------------------------------------------------------------------
    async def run_forever(self) -> None:
        await asyncio.sleep(3)                      # let the server finish starting first
        while True:
            try:
                await self.sync_now()
            except Exception:  # noqa: BLE001 - never let the loop die
                logger.exception("GIT SHIELD sync crashed")
            await asyncio.sleep(self.interval)

    async def sync_now(self) -> dict[str, Any]:
        if self._lock.locked():
            return {"status": "already_running"}
        async with self._lock:
            self.syncing = True
            try:
                return await asyncio.to_thread(self._sync)
            finally:
                self.syncing = False

    def _sync(self) -> dict[str, Any]:
        with self.db.session() as s:
            conn = ensure_env_connection(s, self.env_token)
            if conn is None:
                return {"status": "not_configured"}
            with client_for(conn, self.env_token, self.factory) as client:
                try:
                    r = sync_connection(s, conn, client)
                except GitHubError as exc:           # the failed job + audit row are kept (we do not re-raise)
                    logger.warning("GIT SHIELD sync failed: %s", exc)
                    return {"status": "failed", "error": str(exc)}
        logger.info("GIT SHIELD sync: %d accounts, %d repositories, %d new", r.accounts, r.repositories, len(r.new_repositories))
        return {"status": "ok", "accounts": r.accounts, "repositories": r.repositories,
                "new": r.new_repositories, "changed": r.changed, "warnings": r.warnings}

    # ---- reads -----------------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        with self.db.session() as s:
            conn = s.scalar(select(GithubConnection).where(GithubConnection.token_source == "env"))
            job = s.scalar(select(SynchronizationJob).where(SynchronizationJob.job_type == "discovery")
                           .order_by(SynchronizationJob.started_at.desc()).limit(1))
            count = lambda *w: s.scalar(select(func.count()).select_from(Repository).where(*w)) or 0  # noqa: E731
            return {
                "configured": bool(self.env_token),
                "syncing": self.syncing,
                "intervalMinutes": self.interval // 60,
                "storage": {"kind": self.db.kind, "persistent": self.db.kind == "postgresql"},
                "connection": None if conn is None else {
                    "label": conn.label, "login": conn.github_login, "status": conn.status.value,
                    "tokenExpiresAt": _iso(conn.token_expires_at), "expiryWarning": expiry_warning(conn),
                    "rateLimitRemaining": conn.rate_limit_remaining, "rateLimitResetAt": _iso(conn.rate_limit_reset_at),
                    "lastValidatedAt": _iso(conn.last_validated_at), "lastError": conn.last_error,
                },
                "lastSync": None if job is None else {
                    "status": job.status.value, "startedAt": _iso(job.started_at), "finishedAt": _iso(job.finished_at),
                    "repositories": job.items_processed, "error": job.error,
                    "warnings": (job.details or {}).get("warnings", []),
                    "newRepositories": (job.details or {}).get("new", []),
                    "changes": (job.details or {}).get("changed", []),
                },
                "totals": {
                    "accounts": s.scalar(select(func.count()).select_from(GithubAccount)) or 0,
                    "repositories": count(),
                    "public": count(Repository.visibility == Visibility.PUBLIC),
                    "private": count(Repository.visibility == Visibility.PRIVATE),
                    "internal": count(Repository.visibility == Visibility.INTERNAL),
                    "archived": count(Repository.is_archived.is_(True)),
                    "forks": count(Repository.is_fork.is_(True)),
                    "flagged": count(Repository.is_flagged.is_(True)),
                    "monitored": count(Repository.monitoring_enabled.is_(True)),
                },
            }

    def accounts(self) -> list[dict[str, Any]]:
        with self.db.session() as s:
            counts = dict(s.execute(select(Repository.account_id, func.count()).group_by(Repository.account_id)).all())
            rows = s.scalars(select(GithubAccount).order_by(GithubAccount.type, GithubAccount.login)).all()
            return [{"login": a.login, "type": a.type.value, "isAdmin": a.is_admin, "monitoringEnabled": a.monitoring_enabled,
                     "autoRegisterNewRepos": a.auto_register_new_repos, "repositories": counts.get(a.id, 0),
                     "auditLog": {None: "unknown", True: "available", False: "unavailable"}[a.audit_log_available],
                     "lastSyncedAt": _iso(a.last_synced_at)} for a in rows]

    def repositories(self, *, visibility: str | None = None, archived: bool | None = None, flagged: bool | None = None,
                     q: str | None = None, account: str | None = None, limit: int = 200, offset: int = 0) -> dict[str, Any]:
        with self.db.session() as s:
            stmt = select(Repository, GithubAccount).join(GithubAccount, Repository.account_id == GithubAccount.id)
            if visibility:
                stmt = stmt.where(Repository.visibility == Visibility(visibility))
            if archived is not None:
                stmt = stmt.where(Repository.is_archived.is_(archived))
            if flagged is not None:
                stmt = stmt.where(Repository.is_flagged.is_(flagged))
            if account:
                stmt = stmt.where(GithubAccount.login == account)
            if q:
                like = f"%{q.lower()}%"
                stmt = stmt.where(or_(func.lower(Repository.full_name).like(like), func.lower(func.coalesce(Repository.description, "")).like(like)))
            total = s.scalar(select(func.count()).select_from(stmt.subquery())) or 0
            rows = s.execute(stmt.order_by(Repository.full_name).limit(limit).offset(offset)).all()
            return {"total": total, "items": [self._repo(r, a) for r, a in rows]}

    @staticmethod
    def _repo(r: Repository, a: GithubAccount) -> dict[str, Any]:
        perms = r.permissions or {}
        return {
            "id": str(r.id), "fullName": r.full_name, "name": r.name, "account": {"login": a.login, "type": a.type.value},
            "visibility": r.visibility.value, "description": r.description, "defaultBranch": r.default_branch,
            "archived": r.is_archived, "fork": r.is_fork, "flagged": r.is_flagged, "stars": r.stars, "forks": r.forks_count,
            "openIssues": r.open_issues, "pushedAt": _iso(r.pushed_at), "updatedAt": _iso(r.github_updated_at),
            "yourAccess": "admin" if perms.get("admin") else "write" if perms.get("push") else "read" if perms else "unknown",
            "monitoring": r.monitoring_enabled, "securityStatus": r.security_status.value, "securityScore": r.security_score,
            "firstSeenAt": _iso(r.first_seen_at), "lastSyncedAt": _iso(r.last_synced_at),
            # Honest placeholders: not collected yet (traffic arrives in Phase 3) is not the same as zero.
            "traffic": None,
        }

    def validate(self) -> dict[str, Any]:
        """Re-check the token right now (no repository sync)."""
        with self.db.session() as s:
            conn = ensure_env_connection(s, self.env_token)
            if conn is None:
                return {"status": "not_configured"}
            with client_for(conn, self.env_token, self.factory) as client:
                validate_connection(s, conn, client)
            return {"status": conn.status.value, "error": conn.last_error}
