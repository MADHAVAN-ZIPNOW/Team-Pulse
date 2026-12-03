"""Who may open GIT SHIELD. Default: NOBODY except the owner (ADMIN_EMAILS).

Anyone else asks for access; the owner sees the request and allows (for 1 hour, 1 day, 7 days or
until revoked) or denies it. Until it is allowed they see no repository, account or alert data.
Every request and decision is written to the tamper-evident audit log.

Scope note: this protects the GIT SHIELD *dashboard and its data*. It cannot stop anybody opening a
public repository on GitHub itself; for GitHub-side access (collaborators, invitations, apps) GIT SHIELD
detects and alerts - see ARCHITECTURE.md.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .audit import append_audit
from .models import AccessRequest
from .models.enums import AccessStatus

ALLOWED_HOURS = (1, 24, 24 * 7, None)        # None = until the owner revokes
MAX_PENDING = 50                              # a flood of requests cannot fill the table


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(dt: datetime | None) -> datetime | None:
    return None if dt is None else (dt if dt.tzinfo else dt.replace(tzinfo=UTC))


def identity_of(email: str | None, name: str | None) -> str:
    return (email or name or "").strip().lower()


def _latest(s: Session, identity: str) -> AccessRequest | None:
    return s.scalar(select(AccessRequest).where(AccessRequest.identity == identity)
                    .order_by(AccessRequest.requested_at.desc()).limit(1))


def _active(r: AccessRequest, now: datetime) -> bool:
    return r.status == AccessStatus.APPROVED and (r.expires_at is None or _aware(r.expires_at) > now)


def status_for(s: Session, identity: str, *, owner: bool, now: datetime | None = None) -> str:
    """owner | approved | pending | denied | none  (an expired/revoked approval is `none`: ask again)."""
    if owner:
        return "owner"
    if not identity:
        return "none"
    r = _latest(s, identity)
    now = now or _now()
    if r is None:
        return "none"
    if _active(r, now):
        return "approved"
    return {AccessStatus.PENDING: "pending", AccessStatus.DENIED: "denied"}.get(r.status, "none")


def request_access(s: Session, identity: str, display_name: str | None, message: str | None) -> str:
    if not identity:
        raise ValueError("Your sign-in has no email or name, so the owner could not tell who is asking.")
    current = status_for(s, identity, owner=False)
    if current in ("approved", "pending"):
        return current                                       # nothing new to ask
    pending = len(s.scalars(select(AccessRequest.id).where(AccessRequest.status == AccessStatus.PENDING)).all())
    if pending >= MAX_PENDING:
        raise ValueError("Too many requests are waiting for the owner. Try again later.")
    req = AccessRequest(identity=identity, display_name=(display_name or "")[:200] or None,
                        message=(message or "").strip()[:300] or None, status=AccessStatus.PENDING, requested_at=_now())
    s.add(req)
    s.flush()
    append_audit(s, action="access.requested", actor_type="user", actor_id=identity, entity_type="access_request",
                 entity_id=str(req.id), details={"message": req.message})
    return "pending"


def decide(s: Session, request_id: str, decision: str, by: str, hours: int | None = None) -> AccessRequest:
    if decision not in ("approve", "deny", "revoke"):
        raise ValueError("decision must be approve, deny or revoke")
    if decision == "approve" and hours not in ALLOWED_HOURS:
        raise ValueError("hours must be 1, 24, 168 or empty (until revoked)")
    try:
        req = s.get(AccessRequest, uuid.UUID(str(request_id)))
    except ValueError:                                       # not even a UUID: same answer as "no such request"
        req = None
    if req is None:
        raise LookupError("No such request.")
    if decision == "revoke":
        if req.status != AccessStatus.APPROVED:
            raise ValueError("Only an approved request can be revoked.")
    elif req.status != AccessStatus.PENDING:
        raise ValueError("This request was already decided.")
    now = _now()
    req.status = {"approve": AccessStatus.APPROVED, "deny": AccessStatus.DENIED, "revoke": AccessStatus.REVOKED}[decision]
    req.decided_by, req.decided_at = by, now
    req.expires_at = now + timedelta(hours=hours) if decision == "approve" and hours else None
    s.flush()
    past = {"approve": "approved", "deny": "denied", "revoke": "revoked"}[decision]
    append_audit(s, action="access." + past,
                 actor_type="user", actor_id=by, entity_type="access_request", entity_id=str(req.id),
                 details={"person": req.identity, "hours": hours if decision == "approve" else None})
    return req


def list_requests(s: Session, now: datetime | None = None) -> list[dict[str, Any]]:
    now = now or _now()
    rows = s.scalars(select(AccessRequest).order_by(AccessRequest.requested_at.desc()).limit(100)).all()
    out = []
    for r in rows:
        state = "expired" if r.status == AccessStatus.APPROVED and not _active(r, now) else r.status.value
        out.append({"id": str(r.id), "person": r.identity, "name": r.display_name, "message": r.message, "status": state,
                    "requestedAt": _aware(r.requested_at).isoformat(), "decidedBy": r.decided_by,
                    "decidedAt": _aware(r.decided_at).isoformat() if r.decided_at else None,
                    "expiresAt": _aware(r.expires_at).isoformat() if r.expires_at else None})
    return out
