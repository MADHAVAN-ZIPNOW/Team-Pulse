"""Sales: products, leads found in public posts, their stage and next step, and the e-mail to the team."""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from ..auth.dependencies import get_current_session, require_same_origin
from ..config import Settings, get_settings
from ..services.rate_limit import RateLimiter, rate_limit_dependency
from ..services.sales_service import COUNTRIES, STAGES, SalesService
from ..services.session_store import Session
from .claude_routes import is_admin

router = APIRouter(prefix="/api/sales", tags=["sales"], dependencies=[Depends(get_current_session)])

_search_limiter = RateLimiter(max_requests=6, window_seconds=60)


class SearchBody(BaseModel):
    product_id: str = Field(default="", max_length=40)  # "" = all products and new demand
    countries: list[str] = Field(default_factory=list, max_length=10)
    note: str = Field(default="", max_length=500)
    email: bool = False


class ProductBody(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=1500)
    audience: str = Field(default="", max_length=400)


class LeadBody(BaseModel):
    stage: str | None = Field(default=None, max_length=20)
    owner: str | None = Field(default=None, max_length=80)
    next_step: str | None = Field(default=None, max_length=300)
    due: str | None = Field(default=None, max_length=10)
    notes: str | None = Field(default=None, max_length=1500)


class EmailBody(BaseModel):
    lead_ids: list[str] = Field(min_length=1, max_length=50)


class AutoBody(BaseModel):
    on: bool
    minutes: int
    email: bool


def _svc(request: Request) -> SalesService:
    svc = getattr(request.app.state, "sales", None)
    if svc is None:
        raise HTTPException(status_code=404, detail="Sales is not available on this server.")
    return svc


def _admin_only(session: Session, settings: Settings) -> None:
    if not is_admin(session, settings):
        raise HTTPException(status_code=403, detail="Only an admin can send e-mail to the team.")


# Plain "def": FastAPI runs these in a thread, so a slow database never blocks the server.
@router.get("")
def overview(request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]) -> dict[str, Any]:
    svc = _svc(request)
    return {
        "products": svc.products(), "leads": svc.leads(), "wishes": svc.wishes(), "wishMailState": svc.wish_mail_state(), "jobs": svc.job_list(), "stages": list(STAGES), "countries": list(COUNTRIES),
        "auto": svc.auto(), "myEmail": session.user.email or "", "mailTo": svc.recipients(), "mailReady": svc.mail_ready(), "isAdmin": is_admin(session, settings),
    }


@router.post("/search", status_code=202, dependencies=[Depends(require_same_origin), Depends(rate_limit_dependency(_search_limiter, "sales-search"))])
async def search(
    request: Request, body: SearchBody, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]
) -> dict[str, str]:
    """Claude searches public posts now (several minutes); the result shows up in GET /api/sales."""
    if body.email:
        _admin_only(session, settings)
    try:
        return {"id": _svc(request).start_search(body.product_id, body.countries, body.note, body.email)}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/replies/check", status_code=202, dependencies=[Depends(require_same_origin), Depends(rate_limit_dependency(_search_limiter, "sales-replies"))])
async def check_replies(request: Request) -> dict[str, str]:
    """Claude opens the posts again: who answered, and what we could say back. Nothing is posted anywhere."""
    try:
        return {"id": _svc(request).start_reply_check()}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/test-mail", dependencies=[Depends(require_same_origin), Depends(rate_limit_dependency(_search_limiter, "sales-test-mail"))])
async def test_mail(
    request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]
) -> dict[str, str]:
    """Admin only: a test Sales e-mail to your own sign-in address, nobody else."""
    _admin_only(session, settings)
    try:
        return {"sentTo": await _svc(request).send_test(session.user.email or "")}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - Microsoft's reason (for example Mail.Send not approved) is shown
        raise HTTPException(status_code=502, detail=str(exc)[:300] or "The test e-mail could not be sent.") from exc


@router.post("/wishes/search", status_code=202, dependencies=[Depends(require_same_origin), Depends(rate_limit_dependency(_search_limiter, "sales-wishes"))])
async def search_wishes(request: Request) -> dict[str, str]:
    """Looks for people who would pay for a product. The e-mail leaves on its own hourly timer."""
    try:
        return {"id": _svc(request).start_wish_search()}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/wishes/email", dependencies=[Depends(require_same_origin)])
async def email_wishes(
    request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]
) -> dict[str, int]:
    _admin_only(session, settings)
    try:
        count, people = await _svc(request).email_wishes()
        return {"entries": count, "sentTo": people}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - Microsoft's reason (for example Mail.Send not approved) is shown
        raise HTTPException(status_code=502, detail=str(exc)[:300] or "The e-mail could not be sent.") from exc


@router.post("/wishes/{wish_id}/reply", dependencies=[Depends(require_same_origin), Depends(rate_limit_dependency(_search_limiter, "sales-reply"))])
async def write_wish_reply(request: Request, wish_id: str) -> dict[str, str]:
    try:
        return {"reply": await _svc(request).write_reply(wish_id)}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="That entry is not in the list.") from exc
    except Exception as exc:  # noqa: BLE001 - Claude's own reason (for example the usage limit) is shown
        raise HTTPException(status_code=502, detail=str(exc)[:300] or "The reply could not be written.") from exc


@router.post("/wishes/{wish_id}/contact", dependencies=[Depends(require_same_origin)])
def contact_wish(request: Request, wish_id: str, session: Annotated[Session, Depends(get_current_session)]) -> dict[str, Any]:
    try:
        return _svc(request).contact_wish(wish_id, (session.user.email or "").split("@")[0])
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="That entry is not in the list.") from exc


@router.delete("/wishes/{wish_id}", status_code=204, dependencies=[Depends(require_same_origin)])
def delete_wish(request: Request, wish_id: str) -> None:
    if not _svc(request).delete_wish(wish_id):
        raise HTTPException(status_code=404, detail="That entry is not in the list.")


@router.put("/auto", dependencies=[Depends(require_same_origin)])
def set_auto(
    request: Request, body: AutoBody, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]
) -> dict[str, Any]:
    """Admin only: the automatic search on or off, how often, and whether it e-mails the team."""
    if not is_admin(session, settings):
        raise HTTPException(status_code=403, detail="Only an admin can change the automatic search.")
    try:
        return _svc(request).set_auto(body.on, body.minutes, body.email)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _save_product(svc: SalesService, pid: str, body: ProductBody) -> dict[str, Any]:
    try:
        return svc.save_product(pid, body.name, body.description, body.audience)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="That product is not in the list.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/products", status_code=201, dependencies=[Depends(require_same_origin)])
def add_product(request: Request, body: ProductBody) -> dict[str, Any]:
    return _save_product(_svc(request), "", body)


@router.put("/products/{pid}", dependencies=[Depends(require_same_origin)])
def edit_product(request: Request, pid: str, body: ProductBody) -> dict[str, Any]:
    return _save_product(_svc(request), pid, body)


@router.delete("/products/{pid}", status_code=204, dependencies=[Depends(require_same_origin)])
def delete_product(request: Request, pid: str) -> None:
    if not _svc(request).delete_product(pid):
        raise HTTPException(status_code=404, detail="That product is not in the list.")


@router.put("/leads/{lead_id}", dependencies=[Depends(require_same_origin)])
def edit_lead(request: Request, lead_id: str, body: LeadBody) -> dict[str, Any]:
    try:
        return _svc(request).update_lead(lead_id, body.model_dump(exclude_none=True))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="That lead is not in the list.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/leads/{lead_id}", status_code=204, dependencies=[Depends(require_same_origin)])
def delete_lead(request: Request, lead_id: str) -> None:
    if not _svc(request).delete_lead(lead_id):
        raise HTTPException(status_code=404, detail="That lead is not in the list.")


@router.post("/email", dependencies=[Depends(require_same_origin)])
async def email(
    request: Request, body: EmailBody, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]
) -> dict[str, int]:
    _admin_only(session, settings)
    try:
        return {"sentTo": await _svc(request).email(body.lead_ids)}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - Microsoft's reason (for example Mail.Send not approved) is shown
        raise HTTPException(status_code=502, detail=str(exc)[:300] or "The e-mail could not be sent.") from exc
