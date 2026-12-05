"""Server-to-server door for the company portal: POST /api/service/claude. No browser, no Microsoft sign-in: a shared secret instead."""
from __future__ import annotations

import hmac
import logging
import os
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field

from ..claude.claude_code_service import ClaudeCodeError
from ..services import portal_gateway
from ..services.rate_limit import RateLimiter

logger = logging.getLogger("pr_assistant.portal")
router = APIRouter(prefix="/api/service", tags=["service"])
_limiter = RateLimiter(max_requests=40, window_seconds=60)


class ServiceAsk(BaseModel):
    system: str = Field(min_length=1, max_length=portal_gateway.MAX_SYSTEM)
    prompt: str = Field(min_length=1, max_length=portal_gateway.MAX_PROMPT)
    schema_: dict[str, Any] | None = Field(default=None, alias="schema")


def _key_ok(given: str | None) -> bool:
    expected = os.getenv("PORTAL_SERVICE_KEY", "").strip()
    if len(expected) < 32:  # an unset or short secret keeps the door shut
        raise HTTPException(status_code=404, detail="Not found.")
    return bool(given) and hmac.compare_digest(given.encode(), expected.encode())


@router.post("/claude")
async def claude_for_portal(request: Request, body: ServiceAsk, x_service_key: Annotated[str | None, Header()] = None) -> dict[str, Any]:
    if not _key_ok(x_service_key):
        raise HTTPException(status_code=401, detail="Not allowed.")
    if not _limiter.check("portal"):
        raise HTTPException(status_code=429, detail="Too many requests. Please slow down.")
    usage = getattr(request.app.state, "claude_usage", None)
    try:
        out = await portal_gateway.ask(request.app.state.claude, body.system, body.prompt, body.schema_)
    except ClaudeCodeError as exc:
        logger.warning("Portal request failed: %s", exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {**out, "account": usage.active if usage else None}
