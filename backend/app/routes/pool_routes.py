"""Other DTEK apps (Happy Pages, TalkWise, ...) borrow the same shared Claude accounts Team Pulse uses.

An app never asks its users for a code or a token: it asks Team Pulse "which account is in use now?" with its own secret key, uses that
account, and tells Team Pulse how much it used. When an account is full the app tells Team Pulse, which moves everyone (Team Pulse
included) to the account with the most room, exactly as it does for its own features. Usage is memory-only, like the rest of the Monitor.
"""
from __future__ import annotations

import hmac
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field

from ..config import Settings, get_settings
from ..auth.dependencies import get_current_session
from ..services.claude_usage import ClaudeUsage
from ..services.session_store import Session
from .claude_routes import is_admin

router = APIRouter(prefix="/api/pool", tags=["claude-pool"])


def _app(settings: Annotated[Settings, Depends(get_settings)], x_app_key: Annotated[str | None, Header()] = None) -> tuple[str, str]:
    """Which app is calling: matched by its secret key (constant-time). Returns (id, display name)."""
    if x_app_key:
        for app_id, name, key in settings.pool_apps:
            if hmac.compare_digest(x_app_key, key):
                return app_id, name
    raise HTTPException(status_code=401, detail="Unknown app key.")


SERVER_ONLY = {"caretick", "carechat"}  # these send their work to Team Pulse and are never given a token


def _borrower(who: Annotated[tuple[str, str], Depends(_app)]) -> tuple[str, str]:
    """An app that may be handed a shared account's token."""
    if who[0] in SERVER_ONLY:
        raise HTTPException(status_code=403, detail="This app cannot borrow a token.")
    return who


class UsageIn(BaseModel):
    ok: bool = True
    input: int = Field(0, ge=0, le=50_000_000)
    output: int = Field(0, ge=0, le=50_000_000)
    cost: float = Field(0.0, ge=0, le=10_000)
    latency: float = Field(0.0, ge=0, le=3600)
    model: str = Field("", max_length=80)
    error: str = Field("", max_length=300)
    label: str = Field("", max_length=40)  # the account name the app used (as returned by /token); lets the call be counted on it


def _usage(request: Request) -> ClaudeUsage:
    u = getattr(request.app.state, "claude_usage", None)
    if u is None:
        raise HTTPException(status_code=503, detail="Claude usage is not running.")
    return u


@router.get("/token")
async def token(request: Request, who: Annotated[tuple[str, str], Depends(_borrower)]) -> dict[str, str]:
    """The shared account to use right now (it changes as accounts fill up, so ask again for each job or every few minutes).
    Empty token = no shared accounts are set; the app then uses its own server login."""
    u = _usage(request)
    u.seen_app(who[0], who[1])
    return {"label": u.active or "", "token": u.active_token()}


@router.post("/usage", status_code=204)
async def usage(request: Request, body: UsageIn, who: Annotated[tuple[str, str], Depends(_app)]) -> None:
    """One finished Claude call made by an app. Counted under the app's name, on the account it used."""
    u = _usage(request)
    tok = u._tokens.get(body.label) if body.label else None  # noqa: SLF001 - label -> token, so the call lands on that account
    u.record_event({
        "feature": who[1], "app": who[0], "token": tok or u.active_token() or None, "model": body.model, "ok": body.ok,
        "input": body.input, "output": body.output, "cost": body.cost, "latency": body.latency, "error": body.error,
    })


@router.post("/limit")
async def limit(request: Request, who: Annotated[tuple[str, str], Depends(_borrower)], label: str = "") -> dict[str, Any]:
    """The app met "usage limit" on `label`: move everyone to the best other account, and return the one to use now."""
    u = _usage(request)
    sw = getattr(request.app.state, "switcher", None)
    moved = await sw.switch_away(label) if sw else None
    return {"switched": bool(moved), "label": u.active or "", "token": u.active_token()}


@router.get("/apps")
async def apps(
    request: Request,
    session: Annotated[Session, Depends(get_current_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    range: str = "24h",
) -> dict[str, Any]:
    """The Monitor's "Apps" tab (admins only): each app's share of all Claude use through the shared accounts."""
    if not is_admin(session, settings):
        raise HTTPException(status_code=403, detail="Only an admin can see Claude usage.")
    u = _usage(request)
    return u.apps_summary(range, [(i, n) for i, n, _ in settings.pool_apps])
