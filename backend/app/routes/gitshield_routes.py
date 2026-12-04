"""GIT SHIELD: one account-wide view of every GitHub repository the monitoring token can reach.

ACCESS RULE: nobody sees anything until the owner (ADMIN_EMAILS) allows it. The owner is always in;
everyone else must request access and wait for an approval, which can expire or be revoked.
No GitHub credential is ever returned by these routes.
"""
from __future__ import annotations

import asyncio
import time
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..auth.dependencies import get_current_session, require_same_origin
from ..config import Settings, get_settings
from ..gitshield import access
from ..gitshield.audit import append_audit
from ..gitshield.models import AuditLog
from ..gitshield.service import GitShieldService
from ..services.rate_limit import RateLimiter
from ..services.session_store import Session
from .claude_routes import is_admin

router = APIRouter(prefix="/api/gitshield", tags=["gitshield"], dependencies=[Depends(get_current_session)])

_sync_limiter = RateLimiter(max_requests=6, window_seconds=60)
_ask_limiter = RateLimiter(max_requests=5, window_seconds=300)
_decide_limiter = RateLimiter(max_requests=60, window_seconds=60)


_seen: dict[tuple[str, str, str], float] = {}     # (who, action, what) -> last time logged; keeps the log readable
_MAX_SEEN = 5000


def _note(svc: GitShieldService, who: str, action: str, what: str, state: str, every: int = 60) -> None:
    """Write one activity line (who tried what, and whether they were let in). Repeats inside `every` seconds are merged."""
    now = time.monotonic()
    key = (who, action, what)
    if now - _seen.get(key, -1e9) < every:
        return
    if len(_seen) > _MAX_SEEN:
        _seen.clear()
    _seen[key] = now
    try:
        with svc.db.session() as s:
            append_audit(s, action=action, actor_type="user", actor_id=who, entity_type="route", entity_id=what[:64],
                         details={"what": what, "access": state})
    except Exception:                                    # logging must never break the request
        pass


def _svc(request: Request) -> GitShieldService:
    svc = getattr(request.app.state, "gitshield", None)
    if svc is None:
        raise HTTPException(status_code=404, detail="GIT SHIELD is off on this server: set GIT_TOKEN (and leave GITSHIELD_ENABLED on).")
    return svc


def _who(session: Session) -> str:
    return access.identity_of(session.user.email, session.user.name)


def _access_state(svc: GitShieldService, session: Session, settings: Settings) -> str:
    with svc.db.session() as s:
        return access.status_for(s, _who(session), owner=is_admin(session, settings))


async def require_access(request: Request, session: Annotated[Session, Depends(get_current_session)],
                         settings: Annotated[Settings, Depends(get_settings)]) -> str:
    """Default deny: only the owner or a person the owner approved gets through."""
    svc = _svc(request)
    state = await asyncio.to_thread(_access_state, svc, session, settings)
    who = _who(session)
    if state == "approved":
        await asyncio.to_thread(_note, svc, who, "gate.viewed", f"{request.method} {request.url.path}", state)
    if state not in ("owner", "approved"):
        await asyncio.to_thread(_note, svc, who, "gate.denied", f"{request.method} {request.url.path}", state)
        raise HTTPException(status_code=403, detail="The owner has not allowed you to open GIT SHIELD yet.",
                            headers={"X-Access": state})
    return state


def require_owner(session: Annotated[Session, Depends(get_current_session)],
                  settings: Annotated[Settings, Depends(get_settings)]) -> None:
    if not is_admin(session, settings):
        raise HTTPException(status_code=403, detail="Only the owner can do this.")


# ---- access: who is asking, who decides -------------------------------------------------------
@router.get("/access/me")
async def my_access(request: Request, session: Annotated[Session, Depends(get_current_session)],
                    settings: Annotated[Settings, Depends(get_settings)]) -> dict[str, Any]:
    svc = getattr(request.app.state, "gitshield", None)
    if svc is None:
        return {"available": False, "configured": bool(settings.git_token), "enabled": settings.gitshield_enabled,
                "ownerConfigured": bool(settings.admin_users)}
    return {"available": True, "status": await asyncio.to_thread(_access_state, svc, session, settings),
            "ownerConfigured": bool(settings.admin_users)}


class AskBody(BaseModel):
    message: str = Field(default="", max_length=300)


@router.post("/access/request", dependencies=[Depends(require_same_origin)])
async def ask_for_access(body: AskBody, request: Request, session: Annotated[Session, Depends(get_current_session)],
                         settings: Annotated[Settings, Depends(get_settings)]) -> dict[str, Any]:
    if is_admin(session, settings):
        return {"status": "owner"}
    if not _ask_limiter.check(_who(session) or "?"):
        raise HTTPException(status_code=429, detail="You asked too often. Wait a few minutes.")
    svc = _svc(request)

    def _go() -> str:
        with svc.db.session() as s:
            return access.request_access(s, _who(session), session.user.name, body.message)

    try:
        return {"status": await asyncio.to_thread(_go)}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/access/requests", dependencies=[Depends(require_owner)])
async def access_requests(request: Request) -> dict[str, Any]:
    svc = _svc(request)

    def _go() -> list[dict[str, Any]]:
        with svc.db.session() as s:
            return access.list_requests(s)

    return {"items": await asyncio.to_thread(_go)}


class DecideBody(BaseModel):
    decision: Literal["approve", "deny", "revoke"]
    hours: Literal[1, 24, 168] | None = None   # approve only: for how long; empty = until revoked


@router.post("/access/requests/{request_id}", dependencies=[Depends(require_owner), Depends(require_same_origin)])
async def decide_request(request_id: str, body: DecideBody, request: Request,
                         session: Annotated[Session, Depends(get_current_session)]) -> dict[str, Any]:
    if not _decide_limiter.check(_who(session) or "?"):
        raise HTTPException(status_code=429, detail="Too many decisions. Slow down.")
    svc = _svc(request)

    def _go() -> str:
        with svc.db.session() as s:
            return access.decide(s, request_id, body.decision, _who(session), body.hours).status.value

    try:
        return {"status": await asyncio.to_thread(_go)}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


# ---- data (all behind the access gate) --------------------------------------------------------
@router.get("/status")
async def status(request: Request, session: Annotated[Session, Depends(get_current_session)],
                 settings: Annotated[Settings, Depends(get_settings)]) -> dict[str, Any]:
    """Connection health (token status, expiry warning, rate limit), last sync and totals."""
    svc = getattr(request.app.state, "gitshield", None)
    if svc is None:
        return {"configured": bool(settings.git_token), "enabled": settings.gitshield_enabled, "available": False}
    state = await asyncio.to_thread(_access_state, svc, session, settings)
    if state not in ("owner", "approved"):                  # nothing about the repositories is revealed
        await asyncio.to_thread(_note, svc, _who(session), "gate.opened", "opened the GIT SHIELD page (locked)", state, 600)
        return {"available": True, "access": state, "ownerConfigured": bool(settings.admin_users)}
    data = await asyncio.to_thread(svc.status)

    def _pending() -> int:
        with svc.db.session() as s:
            return sum(1 for r in access.list_requests(s) if r["status"] == "pending")

    return {**data, "enabled": True, "available": True, "access": state, "isOwner": state == "owner",
            "pendingRequests": await asyncio.to_thread(_pending) if state == "owner" else 0}


@router.get("/accounts", dependencies=[Depends(require_access)])
async def accounts(request: Request) -> dict[str, Any]:
    return {"items": await asyncio.to_thread(_svc(request).accounts)}


@router.get("/repositories", dependencies=[Depends(require_access)])
async def repositories(
    request: Request,
    visibility: Literal["public", "private", "internal"] | None = None,
    archived: bool | None = None,
    flagged: bool | None = None,
    q: str | None = Query(default=None, max_length=100),
    account: str | None = Query(default=None, max_length=100),
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    return await asyncio.to_thread(
        lambda: _svc(request).repositories(visibility=visibility, archived=archived, flagged=flagged, q=q, account=account,
                                           limit=limit, offset=offset))


@router.get("/alerts", dependencies=[Depends(require_access)])
async def alerts(
    request: Request,
    status: Literal["open", "investigating", "resolved", "false_positive"] | None = "open",
    severity: Literal["info", "low", "medium", "high", "critical"] | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    return await asyncio.to_thread(
        lambda: _svc(request).alerts(status=status, severity=severity, limit=limit, offset=offset))


class AlertBody(BaseModel):
    status: Literal["open", "investigating", "resolved", "false_positive"]


@router.post("/alerts/{alert_id}", dependencies=[Depends(require_owner), Depends(require_same_origin)])
async def update_alert(alert_id: str, body: AlertBody, request: Request,
                       session: Annotated[Session, Depends(get_current_session)]) -> dict[str, Any]:
    if not _decide_limiter.check(_who(session) or "?"):
        raise HTTPException(status_code=429, detail="Too many changes. Slow down.")
    try:
        return await asyncio.to_thread(_svc(request).set_alert_status, alert_id, body.status, _who(session))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/touches", dependencies=[Depends(require_access)])
async def touches(request: Request) -> dict[str, Any]:
    return await asyncio.to_thread(_svc(request).touches)


@router.get("/activity", dependencies=[Depends(require_owner)])
async def activity(request: Request, limit: int = Query(default=60, ge=1, le=200)) -> dict[str, Any]:
    """Owner only: who opened GIT SHIELD, what they tried, and whether the gate let them in."""
    svc = _svc(request)

    def _go() -> list[dict[str, Any]]:
        with svc.db.session() as s:
            rows = s.scalars(select(AuditLog).where(AuditLog.action.like("gate.%") | AuditLog.action.like("access.%"))
                             .order_by(AuditLog.id.desc()).limit(limit)).all()
            return [{"id": r.id, "at": r.occurred_at.isoformat(), "person": r.actor_id, "action": r.action,
                     "what": (r.details or {}).get("what"), "access": (r.details or {}).get("access")} for r in rows]

    return {"items": await asyncio.to_thread(_go)}


@router.post("/sync", dependencies=[Depends(require_owner), Depends(require_same_origin)])
async def sync(request: Request, session: Annotated[Session, Depends(get_current_session)]) -> dict[str, Any]:
    """Re-read every account, organization and repository now (the server also does this by itself)."""
    if not _sync_limiter.check(_who(session) or "?"):
        raise HTTPException(status_code=429, detail="Too many syncs. Wait a minute.")
    return await _svc(request).sync_now()
