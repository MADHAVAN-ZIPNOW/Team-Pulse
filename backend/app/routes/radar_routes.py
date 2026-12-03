"""Problem Radar: the saved reports. The radar researches by itself three times a day; nobody has to start it."""
from __future__ import annotations

import asyncio
import base64
import binascii
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from ..auth.dependencies import get_current_session, require_same_origin
from ..claude.claude_code_service import ClaudeCodeError
from ..config import Settings, get_settings
from ..services.radar_service import RadarService
from ..services.rate_limit import RateLimiter, rate_limit_dependency
from ..services.session_store import Session
from .claude_routes import is_admin

router = APIRouter(prefix="/api/radar", tags=["radar"], dependencies=[Depends(get_current_session)])


_search_limiter = RateLimiter(max_requests=8, window_seconds=60)


class SearchBody(BaseModel):
    query: str = Field(min_length=3, max_length=200)
    domain: str = Field(default="", max_length=80)


class ControlBody(BaseModel):
    hours: list[int] | None = Field(default=None, min_length=3, max_length=3)
    mail_to: list[str] | None = Field(default=None, max_length=30)
    mail_on: bool | None = None
    language: str | None = Field(default=None, max_length=30)


class KindBody(BaseModel):
    name: str = Field(default="", max_length=80)
    text: str = Field(default="", max_length=1500)
    image_b64: str = Field(default="", max_length=6_000_000)  # about 4 MB of picture
    mime: str = Field(default="", max_length=30)


MAX_IMAGE = 4 * 1024 * 1024
MAGIC = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF8", "image/gif"))


def _image_type(raw: bytes) -> str | None:
    for head, mime in MAGIC:
        if raw.startswith(head):
            return mime
    return "image/webp" if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP" else None


def _admin(session: Session, settings: Settings) -> None:
    if not is_admin(session, settings):
        raise HTTPException(status_code=403, detail="Only an admin can change the radar settings.")


def _svc(request: Request) -> RadarService:
    svc = getattr(request.app.state, "radar", None)
    if svc is None:
        raise HTTPException(status_code=404, detail="The Problem Radar is turned off on this server (RADAR_ENABLED).")
    return svc


@router.get("")
async def overview(request: Request) -> dict[str, Any]:
    """The newest report and the radar's state (running, next run, which reports exist, email)."""
    svc = _svc(request)
    return {"status": svc.status(), "report": svc.latest()}


@router.post("/search", dependencies=[Depends(require_same_origin), Depends(rate_limit_dependency(_search_limiter, "radar-search"))])
async def start_search(request: Request, body: SearchBody) -> dict[str, str]:
    """Claude researches the typed problem or domain now (a few minutes). Poll GET /search/{id}."""
    svc = _svc(request)
    if body.domain and body.domain not in svc.domains():
        raise HTTPException(status_code=422, detail="Choose a domain from the list.")
    try:
        return {"id": svc.start_search(body.query, body.domain)}
    except ClaudeCodeError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc


@router.get("/search/{sid}")
async def search_state(request: Request, sid: str) -> dict[str, Any]:
    state = _svc(request).search_state(sid)
    if state is None:
        raise HTTPException(status_code=404, detail="That search is no longer available. Search again.")
    return state


def _control_view(svc: RadarService, admin: bool) -> dict[str, Any]:
    c = svc.control
    if c is None:
        raise HTTPException(status_code=404, detail="The radar control panel is not available on this server.")
    d = c.data()
    return {
        "isAdmin": admin, "hours": d["hours"], "mailOn": d["mail_on"], "mailTo": d["mail_to"], "language": d["language"],
        "mailReady": svc.mailer is not None and bool(getattr(svc.mailer, "sender", True)),
        "kinds": d["kinds"], "jobs": svc.kind_state(), "timezone": svc.tz_name, "storage": getattr(svc.store, "kind", "files"),
        "nextRun": svc.next_run(), "missed": svc.missed(), "running": svc.running,
    }


@router.get("/control/settings")
async def get_control(request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]) -> dict[str, Any]:
    """What the radar is set to (times, e-mail, kinds of problem). Everybody can look; only an admin can change it."""
    return _control_view(_svc(request), is_admin(session, settings))


@router.put("/control/settings", dependencies=[Depends(require_same_origin)])
async def set_control(
    request: Request, body: ControlBody, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]
) -> dict[str, Any]:
    _admin(session, settings)
    svc = _svc(request)
    if svc.control is None:
        raise HTTPException(status_code=404, detail="The radar control panel is not available on this server.")
    try:
        await asyncio.to_thread(svc.control.update, body.hours, body.mail_to, body.mail_on, body.language)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _control_view(svc, True)


@router.post("/control/kinds", status_code=202, dependencies=[Depends(require_same_origin)])
async def add_kind(
    request: Request, body: KindBody, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]
) -> dict[str, str]:
    """An example of a kind of problem (words and/or a picture). Claude reads it in the background; the new kind then shows in the list."""
    _admin(session, settings)
    svc = _svc(request)
    image, mime = None, ""
    if body.image_b64:
        try:
            raw = base64.b64decode(body.image_b64.split(",")[-1], validate=True)
        except (binascii.Error, ValueError) as exc:
            raise HTTPException(status_code=422, detail="That picture could not be read. Try another one.") from exc
        if len(raw) > MAX_IMAGE:
            raise HTTPException(status_code=413, detail="That picture is too big. Use one under 4 MB.")
        mime = _image_type(raw) or ""
        if not mime:
            raise HTTPException(status_code=422, detail="Upload a PNG, JPG, WEBP or GIF picture.")
        image = raw
    try:
        return {"id": svc.start_kind(body.name, body.text, image, mime)}
    except ClaudeCodeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/control/kinds/{kind_id}", status_code=204, dependencies=[Depends(require_same_origin)])
async def delete_kind(
    request: Request, kind_id: str, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]
) -> None:
    _admin(session, settings)
    svc = _svc(request)
    if svc.control is None or not await asyncio.to_thread(svc.control.delete_kind, kind_id):
        raise HTTPException(status_code=404, detail="That kind of problem is not in the list.")


@router.post("/control/run", status_code=202, dependencies=[Depends(require_same_origin)])
async def run_now(
    request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]
) -> dict[str, str]:
    """Runs the radar for the current slot now and e-mails it now (takes a few minutes)."""
    _admin(session, settings)
    svc = _svc(request)
    if svc.running:
        raise HTTPException(status_code=409, detail="The radar is already running. It takes a few minutes.")
    task = asyncio.create_task(svc.run(force=True))
    svc.tasks.add(task)
    task.add_done_callback(lambda t: (svc.tasks.discard(t), None if t.cancelled() else t.exception()))
    return {"status": "started"}


@router.post("/control/test-mail", dependencies=[Depends(require_same_origin)])
async def test_mail(
    request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]
) -> dict[str, Any]:
    """Sends a TEST e-mail right now (no research, a few seconds): the latest saved report plus the uploaded watch list."""
    _admin(session, settings)
    try:
        sent = await _svc(request).send_test_mail()
    except ClaudeCodeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - Microsoft's reason (for example Mail.Send not approved) is shown to the admin
        raise HTTPException(status_code=502, detail=str(exc)[:300] or "The test e-mail could not be sent.") from exc
    return {"sentTo": sent}


@router.get("/{key}")
async def one_report(request: Request, key: str) -> dict[str, Any]:
    report = _svc(request).get(key)
    if report is None:
        raise HTTPException(status_code=404, detail="There is no report with that name.")
    return report
