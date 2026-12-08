"""TeamPulse tech lead: status, run now, work items, and the live switch. Admins only."""
from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..auth.dependencies import get_current_session, require_same_origin
from ..config import Settings, get_settings
from ..services.session_store import Session

router = APIRouter(prefix="/api/team-review", tags=["team-review"])


LAST_ADMIN: Session | None = None   # the admin whose Microsoft sign-in TeamPulse uses for Azure DevOps when the server has no az CLI


def _admin(session: Session, settings: Settings) -> None:
    global LAST_ADMIN
    if (session.user.email or "").lower() not in settings.admin_users:
        raise HTTPException(status_code=403, detail="Only an admin can use TeamPulse.")
    LAST_ADMIN = session


class RunBody(BaseModel):
    app: str | None = None
    force: bool = True


class AppBody(BaseModel):
    app: str | None = None


class LiveBody(BaseModel):
    live: bool


def _apps(request: Request, name: str | None) -> list[str]:
    known = request.app.state.team_review.apps
    if name is None:
        return list(known)
    if name not in known:
        raise HTTPException(status_code=422, detail="Unknown project.")
    return [name]


class TaskIn(BaseModel):
    title: str
    week: int = 1
    criteria: str = ""


class ProjectBody(BaseModel):
    name: str
    owner: str
    email: str
    repo: str
    specText: str = ""
    weeks: int = 4
    endDate: str = ""
    hours: float = 0
    tasks: list[TaskIn] = []
    createRepo: bool = False
    createItems: bool = False
    mailTasks: bool = False


@router.get("/status")
async def status(request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    _admin(session, settings)
    return request.app.state.team_review.status()


@router.post("/run", dependencies=[Depends(require_same_origin)])
async def run(body: RunBody, request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    _admin(session, settings)
    return {"results": await request.app.state.team_review.run_once(_apps(request, body.app), force=body.force, reason="asked by admin")}


@router.post("/work-items", dependencies=[Depends(require_same_origin)])
async def work_items(body: AppBody, request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    _admin(session, settings)
    # creating them from this page is the manager's own request, so it works in test mode too
    return {"results": [await request.app.state.team_review.create_items(a, force=True) for a in _apps(request, body.app)]}


@router.post("/manager-summary", dependencies=[Depends(require_same_origin)])
async def manager_summary(request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    _admin(session, settings)
    return await request.app.state.team_review.manager_summary()


@router.put("/live", dependencies=[Depends(require_same_origin)])
async def live(body: LiveBody, request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    """The switch between test mode (nothing is created or sent) and live (work items are created, e-mails go to the developers)."""
    _admin(session, settings)
    request.app.state.team_review.set_live(body.live)
    return {"live": body.live}


@router.post("/projects", dependencies=[Depends(require_same_origin)])
async def add_project(body: ProjectBody, request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    """Start watching a new person + project (any number). Optionally creates the empty repo in Azure DevOps."""
    _admin(session, settings)
    t = request.app.state.team_review
    try:
        t.add_project(body.name, body.owner, body.email, body.repo, body.specText, body.weeks, [x.model_dump() for x in body.tasks], body.endDate, body.hours)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    name, did = body.name.strip(), []
    name = next((n for n in t.apps if n.lower() == name.lower()), name)
    repo = None
    try:
        if body.createRepo:
            repo = await t.create_repo(name)
            did.append("repo created" if repo["created"] else "repo already existed")
        if body.createItems:
            r = await t.create_items(name, force=True)
            did.append(f"{len(r.get('ids') or [])} work items created")
        if body.mailTasks:
            r = await t.final_mail(name)  # one self-contained mail: what the app is, rules, tasks, branches, end date, how work is reviewed
            did.append("final mail sent" if r["sent"] else "final mail could not be sent")
    except Exception as exc:  # noqa: BLE001 - the project is saved either way; say what did not work
        did.append(f"stopped: {type(exc).__name__}")
    # watching starts now: the first check runs in the background, then the 5-minute loop keeps going
    asyncio.get_running_loop().create_task(t.run_once([name], reason="project added"))
    did.append("watching started")
    return {"ok": True, "repo": repo, "did": did}


@router.post("/projects/{name}/approve/{pr}", dependencies=[Depends(require_same_origin)])
async def approve_pr(name: str, pr: int, request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    """The admin said yes: TeamPulse approves and merges Claude's pull request."""
    _admin(session, settings)
    r = await request.app.state.team_review.claude_approve(name, pr)
    if r == "unknown":
        raise HTTPException(status_code=404, detail="That pull request is not waiting for approval.")
    return {"ok": True, "result": r}


@router.post("/projects/{name}/restart", dependencies=[Depends(require_same_origin)])
async def restart_claude(name: str, request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    """Closes Claude's stuck job for this project and sends the work to the worker again."""
    _admin(session, settings)
    t = request.app.state.team_review
    if name not in t.apps or not t.is_ai(name):
        raise HTTPException(status_code=404, detail="Not a Claude project.")
    r = await t.claude_restart(name)
    return {"ok": True, **{k: v for k, v in r.items() if k in ("closed", "queued", "reason", "waiting_for")}}


class ChangeBody(BaseModel):
    text: str
    hours: float = 0


@router.post("/projects/{name}/change", dependencies=[Depends(require_same_origin)])
async def change_request(name: str, body: ChangeBody, request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    """A different main UI, a new feature: TeamPulse adds it to the spec, makes the PBI and sub-tasks, and the worker builds it."""
    _admin(session, settings)
    t = request.app.state.team_review
    if name not in t.apps:
        raise HTTPException(status_code=404, detail="No such project.")
    try:
        r = await t.change_request(name, body.text, body.hours)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, "created": r.get("ids", [])}


@router.delete("/projects/{name}", dependencies=[Depends(require_same_origin)])
async def remove_project(name: str, request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    _admin(session, settings)
    if not request.app.state.team_review.remove_project(name):
        raise HTTPException(status_code=404, detail="Only projects you added can be removed; its repo and work items are left alone.")
    return {"ok": True}


@router.post("/task-mail", dependencies=[Depends(require_same_origin)])
async def task_mail(body: AppBody, request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    """E-mails the person their task list (Cc: you)."""
    _admin(session, settings)
    return {"results": [await request.app.state.team_review.task_mail(a) for a in _apps(request, body.app)]}


@router.post("/progress-report", dependencies=[Depends(require_same_origin)])
async def progress_report(body: AppBody, request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    """E-mails ONLY the manager a frank report: how they are doing, problems, what to improve, worst case."""
    _admin(session, settings)
    return await request.app.state.team_review.progress_report(_apps(request, body.app))


@router.post("/guide-mail", dependencies=[Depends(require_same_origin)])
async def guide_mail(body: AppBody, request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    """E-mails the person the branch/PR/commit setup guide for their project (Cc: you)."""
    _admin(session, settings)
    return {"results": [await request.app.state.team_review.guide_mail(a) for a in _apps(request, body.app)]}


@router.post("/short-status", dependencies=[Depends(require_same_origin)])
async def short_status(body: AppBody, request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    """A short mail to you only: what each person has done, and TeamPulse's review."""
    _admin(session, settings)
    return await request.app.state.team_review.short_status(_apps(request, body.app))


@router.post("/brief-mail", dependencies=[Depends(require_same_origin)])
async def brief_mail(body: AppBody, request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    """E-mails the person the full description of their app (purpose, features, rules, database, API, UI) and the code rules. Cc: you."""
    _admin(session, settings)
    return {"results": [await request.app.state.team_review.brief_mail(a) for a in _apps(request, body.app)]}


@router.post("/deadline-mail", dependencies=[Depends(require_same_origin)])
async def deadline_mail(body: AppBody, request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    """Short mail with the final end date and each task's due date (and the work items are updated to match)."""
    _admin(session, settings)
    t = request.app.state.team_review
    out = []
    for a in _apps(request, body.app):
        await t.refresh_items(a)
        out.append(await t.deadline_mail(a))
    return {"results": out}


@router.post("/final-mail", dependencies=[Depends(require_same_origin)])
async def final_mail(body: AppBody, request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    """The one correct final mail to the developer (no commands). Cc the manager."""
    _admin(session, settings)
    t = request.app.state.team_review
    return {"results": [await t.final_mail(a) for a in _apps(request, body.app)]}
