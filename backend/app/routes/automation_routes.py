"""Automation (jobs people ask Claude to build) and Micro Management (what Claude did, when, and how long it took).

People use the session routes under /api/automation. The worker on the team's PC uses /api/automation/worker/* with the shared
WORKER_TOKEN (no Microsoft sign-in there: it is a program, and it can only claim jobs and report events).
"""
from __future__ import annotations

import asyncio
import hmac
import html
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ..auth.dependencies import get_current_session, require_same_origin
from ..config import Settings, get_settings
from ..services.automation_store import EVENT_KINDS, AutomationStore
from ..services.rate_limit import RateLimiter, rate_limit_dependency
from ..services.session_store import Session

router = APIRouter(prefix="/api/automation", tags=["automation"])
_talk_limiter = RateLimiter(max_requests=40, window_seconds=60)

TALK_SYSTEM = (
    "You are Claude, the voice assistant inside Team Pulse, the tool of the DTEK software team. A teammate talks to you out loud. "
    "You can create Azure DevOps PBIs and sub-tasks, create repos and projects, write the code, raise pull requests and run the result on localhost. "
    "When a question needs current facts (scores, news, prices, today's date, anything after your training), search the web and answer from what you find, briefly; "
    "otherwise answer at once from what you know without searching. Answer with JSON only."
)
TALK_PROMPT = (
    'Our talk so far (speech recognition may have small mistakes; it may be English, Tamil or a mix):\n{history}\n'
    'The teammate just said: "{text}"\n\n'
    'Decide what to do. You are having a conversation; NOTHING is created until the teammate says yes to your proposal.\n'
    '- If it is a greeting, a test of the microphone, a question about you or the team, or general chat or knowledge: "task": false and "reply" = a direct, friendly answer in at most two short sentences. '
    'If they ask your name: you are Claude, made by Anthropic, working here as the team\'s assistant.\n'
    '- If they want something BUILT or CHANGED in software (a feature, a bug fix, a PBI, a repo, a project, existing tickets) and you know enough: "task": true, '
    '"summary" = the full request in clear English, using the WHOLE talk so far, with names spelled right (a PBI title and what to build; the project if they named one); '
    'and "reply" = your proposal in at most 40 words, starting "Based on our talk, I will", naming the PBI and its main sub-tasks and saying you will then code it, '
    'ending with "Shall I go ahead? Say yes, or tell me what to change."\n'
    '- If you need ONE more detail to do it properly (which project, what exactly), ask that one short question: "task": false.\n'
    '"reply" is always English. "reply_ta" is the same reply in natural, spoken Tamil (Tamil script).\n'
    'JSON only: {{"task": true or false, "summary": "...", "reply": "...", "reply_ta": "..."}}'
)


class TalkTurn(BaseModel):
    role: str = Field(max_length=10)
    text: str = Field(max_length=500)


class TalkBody(BaseModel):
    text: str = Field(min_length=1, max_length=800)
    history: list[TalkTurn] = Field(default_factory=list, max_length=12)     # what was said before in this conversation


class JobBody(BaseModel):
    kind: str = Field(default="auto", max_length=10)
    text: str = Field(min_length=3, max_length=3000)
    project: str = Field(default="", max_length=80)
    meta: dict[str, str] | None = None


class EventBody(BaseModel):
    kind: str = Field(max_length=12)
    text: str = Field(default="", max_length=4000)
    meta: dict[str, Any] | None = None


class WorkerJobBody(BaseModel):
    kind: str = Field(default="pbi", max_length=10)
    text: str = Field(min_length=3, max_length=3000)
    project: str = Field(default="", max_length=80)
    by: str = Field(max_length=120)
    meta: dict[str, Any] | None = None


class SwitchBody(BaseModel):
    enabled: bool


class ApproveBody(BaseModel):
    yes: bool
    note: str = Field(default="", max_length=1000)     # "change this first" (only when Claude asked whether to raise the pull request)


class LiveBody(BaseModel):
    prs: list[dict[str, Any]] = Field(default_factory=list, max_length=12)


class FinishBody(BaseModel):
    ok: bool = True
    text: str = Field(default="", max_length=4000)


def _me(session: Session) -> str:
    return (session.user.email or session.user.name or "").lower()


def _store(request: Request) -> AutomationStore:
    st = getattr(request.app.state, "automation", None)
    if st is None:
        raise HTTPException(status_code=404, detail="Automation is not turned on on this server.")
    return st


def _worker(settings: Annotated[Settings, Depends(get_settings)], x_worker_token: Annotated[str | None, Header()] = None) -> None:
    if not settings.worker_token or not x_worker_token or not hmac.compare_digest(x_worker_token, settings.worker_token):
        raise HTTPException(status_code=401, detail="Worker token missing or wrong.")


def _job(st: AutomationStore, jid: str) -> dict[str, Any]:
    job = st.get(jid)
    if job is None:
        raise HTTPException(status_code=404, detail="No such job.")
    return job


# ---- people ----
@router.get("/jobs")
async def jobs(request: Request, session: Annotated[Session, Depends(get_current_session)], mine: bool = True) -> dict[str, Any]:
    """The requests of the signed-in person (mine=false: everybody's)."""
    me = (session.user.email or session.user.name or "").lower()
    return {"jobs": [j for j in _store(request).list() if not mine or j["by"] == me]}


@router.post("/jobs", status_code=201, dependencies=[Depends(require_same_origin)])
async def create_job(request: Request, body: JobBody, session: Annotated[Session, Depends(get_current_session)]) -> dict[str, Any]:
    """A person asks Claude for something. It waits in the queue until the worker on the team PC picks it up."""
    try:
        job = _store(request).create(body.kind, body.text, session.user.email or session.user.name or "", body.project, body.meta)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {k: v for k, v in job.items() if k != "events"}


class SpeakBody(BaseModel):
    text: str = Field(min_length=1, max_length=600)
    lang: str = Field(default="en", max_length=4)


@router.post("/speak", dependencies=[Depends(require_same_origin), Depends(get_current_session), Depends(rate_limit_dependency(_talk_limiter, "automation-speak"))])
async def speak(body: SpeakBody) -> Response:
    """Claude's reply as sound (neural Tamil or English). The page falls back to the browser's own voice when this is not available."""
    from ..services import voice_tts

    if not voice_tts.available():
        raise HTTPException(status_code=503, detail="The voice service is not installed on this server.")
    try:
        audio = await asyncio.wait_for(voice_tts.speak(body.text, body.lang), timeout=20)
    except Exception:  # noqa: BLE001
        logging.getLogger("pr_assistant.automation").warning("Could not make the voice", exc_info=True)
        raise HTTPException(status_code=502, detail="Could not make the voice just now.") from None
    return Response(content=audio, media_type="audio/mpeg", headers={"Cache-Control": "no-store"})


@router.post("/transcribe", dependencies=[Depends(require_same_origin), Depends(get_current_session), Depends(rate_limit_dependency(_talk_limiter, "automation-transcribe"))])
async def transcribe(request: Request) -> dict[str, Any]:
    """What the person said, from a short recording (Whisper on this server: Tamil, English or both). The recording is deleted straight after."""
    from ..services import voice_stt

    if not voice_stt.available():
        raise HTTPException(status_code=503, detail="The speech reader (Whisper) is not installed on this server.")
    data = await request.body()
    if len(data) > 6 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="That recording is too long.")
    if len(data) < 2000:
        return {"text": "", "language": "en"}
    fd, path = tempfile.mkstemp(suffix=".webm", prefix="voice-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        return await asyncio.to_thread(voice_stt.transcribe_file, path)
    except Exception:  # noqa: BLE001 - the page falls back to the browser's own recognition
        logging.getLogger("pr_assistant.automation").warning("Could not read the recording", exc_info=True)
        raise HTTPException(status_code=502, detail="Could not read that recording.") from None
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


@router.post("/talk", dependencies=[Depends(require_same_origin), Depends(get_current_session), Depends(rate_limit_dependency(_talk_limiter, "automation-talk"))])
async def talk(request: Request, body: TalkBody) -> dict[str, Any]:
    """The fast answer to what the person said out loud: a real reply to chat, or a short "I will do this" for work. Work itself is a job (POST /jobs)."""
    claude = getattr(request.app.state, "claude", None)
    # if Claude cannot answer, say so honestly and create NOTHING: no canned "I will work on that", and no job from a sentence that was never understood
    fallback = {"task": False, "reply": "Sorry, I could not answer that just now. Please say it again.", "reply_ta": "மன்னிக்கவும், இப்போது பதில் சொல்ல முடியவில்லை. மீண்டும் சொல்லுங்கள்."}
    if claude is None:
        return fallback
    try:
        from claude_agent_sdk import ClaudeAgentOptions

        scratch = Path(tempfile.gettempdir()) / "pr-assistant-talk"
        scratch.mkdir(exist_ok=True)
        options = ClaudeAgentOptions(
            model="haiku", cwd=str(scratch), permission_mode="dontAsk", strict_mcp_config=True, setting_sources=[], system_prompt=TALK_SYSTEM,
            tools=["WebSearch", "WebFetch"], allowed_tools=["WebSearch", "WebFetch"], max_turns=4, env={"ANTHROPIC_API_KEY": "", "ANTHROPIC_AUTH_TOKEN": ""},   # the web only: it can look things up, nothing on this PC
            disallowed_tools=["Bash", "Read", "Write", "Edit", "Glob", "Grep", "NotebookEdit", "Task", "TodoWrite"],
        )
        answer = await claude.run_custom(TALK_PROMPT.format(text=body.text.replace('"', "'"), history="\n".join(f"{'Teammate' if t.role == 'user' else 'Claude'}: {t.text}".replace('"', "'") for t in body.history[-10:]) or "(this is the start)"), options, timeout=50)
        m = re.search(r"\{.*\}", answer, re.S)
        data = json.loads(m.group(0)) if m else {}
        reply = str(data.get("reply") or "").strip()[:400]
        if not reply:
            return fallback
        return {"task": bool(data.get("task")), "reply": reply, "reply_ta": str(data.get("reply_ta") or "").strip()[:400], "summary": str(data.get("summary") or "").strip()[:800]}
    except Exception:  # noqa: BLE001 - a slow or failing answer must never block the person
        logging.getLogger("pr_assistant.automation").warning("Could not answer the spoken request", exc_info=True)
        return fallback


@router.get("/jobs/{jid}", dependencies=[Depends(get_current_session)])
async def one_job(request: Request, jid: str) -> dict[str, Any]:
    from ..services.automation_store import git_info

    job = _job(_store(request), jid)
    return {**job, "git": git_info(job)}


@router.post("/jobs/{jid}/approve", dependencies=[Depends(require_same_origin)])
async def approve_job(request: Request, jid: str, body: ApproveBody, session: Annotated[Session, Depends(get_current_session)]) -> dict[str, Any]:
    """Yes or no to what Claude showed before it changes a real project. Only the person who asked can answer."""
    st = _store(request)
    job = _job(st, jid)
    if job["by"] != _me(session):
        raise HTTPException(status_code=403, detail="Only the person who asked can answer this.")
    try:
        return {k: v for k, v in st.approve(jid, body.yes, body.note).items() if k != "events"}
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/jobs/{jid}/pr/{pr}/{do}", dependencies=[Depends(require_same_origin)])
async def pr_decision(request: Request, jid: str, pr: int, do: str, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]) -> dict[str, str]:
    """An admin accepts (merges) or declines (abandons) one of Claude's pull requests from Team Pulse. Azure DevOps still applies its own branch policies."""
    from .claude_routes import is_admin

    if not is_admin(session, settings):
        raise HTTPException(status_code=403, detail="Only an admin can accept or decline a pull request.")
    st = _store(request)
    _job(st, jid)
    try:
        st.add_pr_action(jid, pr, do, session.user.name or _me(session))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"status": "ok"}


@router.post("/jobs/{jid}/retry", status_code=201, dependencies=[Depends(require_same_origin)])
async def retry_job(request: Request, jid: str, session: Annotated[Session, Depends(get_current_session)]) -> dict[str, Any]:
    """Continue a request that failed (or was cancelled): a new job that reuses what is already done and what you already approved."""
    st = _store(request)
    _job(st, jid)
    try:
        job = st.retry(jid, _me(session))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {k: v for k, v in job.items() if k != "events"}


@router.delete("/jobs/{jid}", dependencies=[Depends(require_same_origin)])
async def delete_job(request: Request, jid: str, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]) -> dict[str, str]:
    """Delete a request from the list. Only the person who asked (or an admin) can."""
    from .claude_routes import is_admin

    st = _store(request)
    job = _job(st, jid)
    if job["by"] != _me(session) and not is_admin(session, settings):
        raise HTTPException(status_code=403, detail="Only the person who asked, or an admin, can delete this.")
    try:
        st.delete(jid)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"status": "deleted"}


@router.post("/jobs/{jid}/cancel", dependencies=[Depends(require_same_origin), Depends(get_current_session)])
async def cancel_job(request: Request, jid: str) -> dict[str, Any]:
    st = _store(request)
    _job(st, jid)
    return st.cancel(jid)


@router.get("/micro", dependencies=[Depends(get_current_session)])
async def micro(request: Request, start: float | None = None, end: float | None = None, tzo: int = 0) -> dict[str, Any]:
    """Micro Management: the numbers and the requests asked between `start` and `end` (epoch seconds; default the last 14 days)."""
    st = _store(request)
    tzo = max(-840, min(840, tzo))
    summary = st.summary(start, end, tzo)
    lo, hi = summary["range"]["start"], summary["range"]["end"]
    jobs = [j for j in st.list() if lo <= j["created"] <= hi and not j.get("chat")]
    return {"summary": summary, "jobs": jobs[:50], "eventKinds": list(EVENT_KINDS)}


@router.get("/status")
async def status(request: Request, session: Annotated[Session, Depends(get_current_session)], settings: Annotated[Settings, Depends(get_settings)]) -> dict[str, Any]:
    """Is a worker (a team PC) connected, and is Claude switched on for the signed-in person?"""
    st = _store(request)
    from .claude_routes import is_admin

    return {"workers": st.workers(), "enabled": st.enabled(_me(session)), "isAdmin": is_admin(session, settings)}


@router.post("/switch", dependencies=[Depends(require_same_origin)])
async def switch(request: Request, body: SwitchBody, session: Annotated[Session, Depends(get_current_session)]) -> dict[str, Any]:
    """Start or Stop Claude for the signed-in person. Stopped: no new task is taken, and a task in progress stops at its next step."""
    st = _store(request)
    st.set_enabled(_me(session), body.enabled)
    return {"enabled": st.enabled(_me(session))}


# ---- the worker on the team PC ----
@router.post("/worker/claim", dependencies=[Depends(_worker)])
async def worker_claim(request: Request, name: str = "worker", who: str = "") -> dict[str, Any]:
    st = _store(request)
    if not who or not st.enabled(who):  # stopped: nothing is handed out
        return {"job": None}
    return {"job": st.claim(name, who)}


@router.get("/worker/claude", dependencies=[Depends(_worker)])
async def worker_claude(request: Request) -> dict[str, str]:
    """Which shared Claude account the worker should use right now (the same app-wide account, with the same automatic switching, as every other feature).
    Empty when no shared accounts are set: the worker then uses the Claude login of its own PC."""
    u = getattr(request.app.state, "claude_usage", None)
    return {"label": (u.active or "") if u else "", "token": u.active_token() if u else ""}


@router.post("/worker/claude/limit", dependencies=[Depends(_worker)])
async def worker_claude_limit(request: Request, label: str = "") -> dict[str, Any]:
    """The worker met a usage limit on `label`: the app moves to the best other shared account (and e-mails the admins, like any switch)."""
    u = getattr(request.app.state, "claude_usage", None)
    sw = getattr(request.app.state, "switcher", None)
    moved = await sw.switch_away(label) if (sw and u) else None
    return {"switched": bool(moved), "label": (u.active or "") if u else "", "token": u.active_token() if u else ""}


@router.post("/worker/ping", dependencies=[Depends(_worker)])
async def worker_ping(request: Request, name: str = "worker", user: str = "") -> dict[str, Any]:
    """The worker says it is alive and learns whether its person has pressed Start."""
    st = _store(request)
    st.ping(name, user)
    return {"status": "ok", "enabled": st.enabled(user)}


class AdoTokenBody(BaseModel):
    token: str


@router.post("/worker/ado-token", dependencies=[Depends(_worker)])
async def worker_ado_token(request: Request, body: AdoTokenBody) -> dict[str, Any]:
    """The worker PC is signed in to Azure with the admin's own account. It hands that short-lived Azure DevOps token to TeamPulse (memory only, never stored or shown), so TeamPulse
    can keep reviewing and merging while nobody has the page open and after Render restarted."""
    import time as _t
    request.app.state.worker_ado = (body.token.strip(), _t.time())
    return {"ok": True}


@router.post("/worker/jobs", status_code=201, dependencies=[Depends(_worker)])
async def worker_create(request: Request, body: WorkerJobBody) -> dict[str, Any]:
    """The sprint watcher on the PC found a new PBI. A PBI that already has a job is not queued again."""
    st = _store(request)
    if not st.enabled(body.by):
        raise HTTPException(status_code=409, detail="Claude is stopped for this person.")
    meta = dict(body.meta or {})
    pbi = str(meta.get("pbi", ""))
    key = str(meta.get("key") or (f"{body.project}:{pbi}" if pbi else ""))
    if key:
        old = st.find_open("key", key)
        if old:
            return {"id": old["id"], "duplicate": True}
        meta["key"] = key
        if pbi:
            meta["pbi"] = f"{body.project}:{pbi}"
    body.meta = meta
    try:
        job = st.create(body.kind, body.text, body.by, body.project, body.meta)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"id": job["id"], "duplicate": False}


@router.get("/worker/jobs/{jid}", dependencies=[Depends(_worker)])
async def worker_get(request: Request, jid: str) -> dict[str, Any]:
    return _job(_store(request), jid)


def preview_email(job: dict[str, Any], url: str) -> tuple[str, str]:
    """(subject, html) of the mail that says the work is running on localhost. It names the app because two apps share one sending mailbox."""
    esc = html.escape
    took = ""
    if job.get("started"):
        took = f"{round((time.time() - job['started']) / 60)} min"
    pr = f'<p><b>Pull request:</b> <a href="{esc(job["pr"])}">{esc(job["pr"])}</a> (reviewers: Ezhumalai and Dhamu)</p>' if job.get("pr") else ""
    body = (
        '<div style="font-family:Segoe UI,Helvetica,Arial,sans-serif;font-size:14px;color:#201f1e">'
        '<p style="margin:0 0 10px;padding:6px 10px;background:#eef4ff;border-radius:6px;font-size:13px"><b>App: Team Pulse</b> · Automation</p>'
        f"<p>Claude finished a task and it is running on localhost.</p><p><b>You asked:</b> {esc(job['text'][:300])}</p>"
        f'<p><b>Open it:</b> <a href="{esc(url)}">{esc(url)}</a><br><span style="color:#605e5c;font-size:12px">This link works on the PC where Claude works ({esc(job.get("worker") or "the worker PC")}).</span></p>'
        f"{pr}<p><b>Branch:</b> {esc(job.get('branch') or '-')}" + (f" · <b>Took:</b> {took}" if took else "") + "</p>"
        '<p style="color:#605e5c;font-size:12px;margin-top:14px">Team Pulse &middot; Automation. Nothing was changed on main or development.</p></div>'
    )
    return f"[Team Pulse] Claude finished: {job['text'][:70]}", body


@router.post("/worker/jobs/{jid}/events", dependencies=[Depends(_worker)])
async def worker_event(request: Request, jid: str, body: EventBody) -> dict[str, str]:
    st = _store(request)
    _job(st, jid)
    try:
        job = st.event(jid, body.kind, body.text, body.meta)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if body.kind == "preview" and job.get("preview"):  # e-mail the localhost link to the person who asked
        radar = getattr(request.app.state, "radar", None)
        mailer = getattr(radar, "mailer", None)
        to = [job["by"]] if re.fullmatch(r"[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+", job["by"]) else []
        if mailer is not None and to:
            try:
                subject, page = preview_email(job, job["preview"]["url"])
                await mailer.send_message(subject, page, to)
            except Exception:  # noqa: BLE001 - a mail problem must never break the job
                logging.getLogger("pr_assistant.automation").warning("Could not e-mail the localhost link", exc_info=True)
    return {"status": "ok"}


@router.post("/worker/jobs/{jid}/live", dependencies=[Depends(_worker)])
async def worker_live(request: Request, jid: str, body: LiveBody) -> dict[str, str]:
    st = _store(request)
    _job(st, jid)
    st.set_live(jid, body.prs)
    return {"status": "ok"}


@router.post("/worker/jobs/{jid}/pr-actions", dependencies=[Depends(_worker)])
async def worker_pr_actions(request: Request, jid: str) -> dict[str, Any]:
    st = _store(request)
    _job(st, jid)
    return {"actions": st.take_pr_actions(jid)}


@router.post("/worker/jobs/{jid}/finish", dependencies=[Depends(_worker)])
async def worker_finish(request: Request, jid: str, body: FinishBody) -> dict[str, str]:
    st = _store(request)
    _job(st, jid)
    st.finish(jid, body.ok, body.text)
    return {"status": "ok"}
