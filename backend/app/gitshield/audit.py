"""Tamper-evident audit trail.

Each row stores `prev_hash` (the previous row's `entry_hash`) and `entry_hash` =
SHA-256(prev_hash + canonical JSON of the row). On PostgreSQL, triggers (see the initial
migration) additionally reject UPDATE / DELETE / TRUNCATE, so history is append-only; the chain
makes tampering by a privileged DB user detectable via `verify_chain`.
"""
import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.gitshield.redact import redact
from app.gitshield.models.security import AuditLog

GENESIS_HASH = "0" * 64
_ADVISORY_LOCK_KEY = 0x6173_6869_656C_64  # arbitrary constant: serializes chain appends


def _sanitize(value: Any) -> Any:
    """Strip anything token-like from details before it becomes permanent history."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {str(k): _sanitize(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize(v) for v in value]
    return value


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def compute_hash(prev_hash: str, *, occurred_at: datetime, actor_type: str, actor_id: str | None,
                 action: str, entity_type: str | None, entity_id: str | None,
                 account_id: uuid.UUID | None, ip_address: str | None, details: dict | None) -> str:
    body = json.dumps(
        {
            "occurred_at": _utc(occurred_at).isoformat(timespec="microseconds"),
            "actor_type": actor_type, "actor_id": actor_id, "action": action,
            "entity_type": entity_type, "entity_id": entity_id,
            "account_id": str(account_id) if account_id else None,
            "ip_address": ip_address, "details": details,
        },
        sort_keys=True, separators=(",", ":"), default=str,
    )
    return hashlib.sha256((prev_hash + body).encode()).hexdigest()


def append_audit(db: Session, *, action: str, actor_type: str = "system", actor_id: str | None = None,
                 entity_type: str | None = None, entity_id: str | None = None,
                 account_id: uuid.UUID | None = None, ip_address: str | None = None,
                 details: dict | None = None) -> AuditLog:
    """Append one entry. Runs inside the caller's transaction (caller commits)."""
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _ADVISORY_LOCK_KEY})
    last = db.scalar(select(AuditLog.entry_hash).order_by(AuditLog.id.desc()).limit(1))
    prev = last or GENESIS_HASH
    now = datetime.now(UTC)
    clean = _sanitize(details) if details else None
    entry = AuditLog(
        occurred_at=now, actor_type=actor_type, actor_id=actor_id, action=action,
        entity_type=entity_type, entity_id=entity_id, account_id=account_id,
        ip_address=ip_address, details=clean, prev_hash=prev,
        entry_hash=compute_hash(prev, occurred_at=now, actor_type=actor_type, actor_id=actor_id,
                                action=action, entity_type=entity_type, entity_id=entity_id,
                                account_id=account_id, ip_address=ip_address, details=clean),
    )
    db.add(entry)
    db.flush()
    return entry


def verify_chain(db: Session) -> tuple[bool, int | None]:
    """Return (ok, first_bad_id). Walks the whole chain in id order."""
    prev = GENESIS_HASH
    for row in db.scalars(select(AuditLog).order_by(AuditLog.id)):
        expected = compute_hash(
            prev, occurred_at=row.occurred_at, actor_type=row.actor_type, actor_id=row.actor_id,
            action=row.action, entity_type=row.entity_type, entity_id=row.entity_id,
            account_id=row.account_id, ip_address=row.ip_address, details=row.details)
        if row.prev_hash != prev or row.entry_hash != expected:
            return False, row.id
        prev = row.entry_hash
    return True, None
