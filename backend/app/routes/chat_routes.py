from __future__ import annotations

import asyncio
import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from ..auth.dependencies import get_ado_client, get_current_session, require_same_origin
from ..services.session_store import Session
from .claude_routes import account_label, effective_claude_token
from ..services.az_policy import AzContext
from ..azure_devops import models as m
from ..azure_devops.client import AzureDevOpsClient
from ..claude.azure_tools import build_azure_server
from ..claude.progress import ProgressStore
from ..services.uploads import describe as describe_uploads, resolve as resolve_uploads
from ..claude.claude_code_service import ClaudeCodeError, ClaudeCodeService
from ..config import Settings, get_settings
from ..schemas.ask import AskRequest, AskResponse
from ..services.pr_context import build_pr_context
from ..services.pull_requests import get_pr_changes, latest_iteration
from ..services.rate_limit import RateLimiter, rate_limit_dependency

router = APIRouter(prefix="/api", tags=["chat"])

_ask_limiter = RateLimiter(max_requests=10, window_seconds=60)


def scope_description(body: AskRequest) -> str:
    lines = [
        "<azure_devops_scope>",
        f"Organization: {body.organization}",
        f"Project: {body.project or '(none selected - use list_projects, or ask the user)'}",
        f"Repository: {body.repository or '(none selected - use list_repositories)'}",
        "Your mcp__azure__* tools default to this project/repository. 'Latest code' means the head of a branch.",
        "</azure_devops_scope>",
    ]
    return "\n".join(lines)


def _progress_store(request: Request) -> ProgressStore:
    store = getattr(request.app.state, "ask_progress", None)
    if store is None:
        store = request.app.state.ask_progress = ProgressStore()
    return store


@router.get("/ask/progress/{progress_id}", dependencies=[Depends(get_current_session)])
async def ask_progress(progress_id: str, request: Request, session: Annotated[Session, Depends(get_current_session)]) -> dict:
    """What Claude is really doing for the question that is running now (only for the person who asked)."""
    if not re.fullmatch(r"[A-Za-z0-9-]{8,64}", progress_id):
        raise HTTPException(status_code=404, detail="No such question.")
    data = _progress_store(request).get(session.user.email or session.user.name, progress_id)
    if data is None:
        raise HTTPException(status_code=404, detail="No such question.")
    return data


@router.post(
    "/ask",
    response_model=AskResponse,
    response_model_by_alias=True,
    dependencies=[
        Depends(get_current_session),
        Depends(require_same_origin),
        Depends(rate_limit_dependency(_ask_limiter, "ask")),
    ],
)
async def ask(
    body: AskRequest,
    request: Request,
    client: Annotated[AzureDevOpsClient, Depends(get_ado_client)],
    settings: Annotated[Settings, Depends(get_settings)],
    session: Annotated[Session, Depends(get_current_session)],
) -> AskResponse:
    allowed_models = {i for i, _, _ in settings.claude_models}
    if body.model is not None and body.model not in allowed_models:
        raise HTTPException(status_code=422, detail="That Claude model is not available.")
    active = request.app.state.claude_usage.active
    claude_token = effective_claude_token(session, settings, active)
    if settings.require_user_claude_token and not claude_token:
        raise HTTPException(status_code=400, detail="Connect your own Claude account first (paste your Claude token above the chat).")
    org, project, repo, pr_id = body.organization, body.project or "", body.repository, body.pull_request_id
    context_text = scope_description(body)
    files_analyzed = files_total = 0
    truncated = False

    if pr_id is not None and repo and project:
        raw_pr, iterations, commits_raw, threads_raw = await asyncio.gather(
            client.get_pull_request(org, project, repo, pr_id),
            client.list_iterations(org, project, repo, pr_id),
            client.list_commits(org, project, repo, pr_id),
            client.list_threads(org, project, repo, pr_id),
        )
        latest = latest_iteration(iterations)
        pr = m.parse_pr_detail(raw_pr, latest["id"] if latest else None)
        changes = await get_pr_changes(client, org, project, repo, pr_id, max_files=settings.max_changed_files)
        ctx = build_pr_context(
            pr,
            [m.parse_commit(c) for c in commits_raw],
            changes,
            m.parse_threads(threads_raw),
            max_files=settings.max_changed_files,
            max_chars_per_file=settings.max_diff_chars_per_file,
            max_chars_total=settings.max_diff_chars_total,
            max_comments=settings.max_comments,
        )
        context_text = f"{context_text}\n\n{ctx.to_prompt()}"
        files_analyzed, files_total, truncated = ctx.files_included, changes.total_files, ctx.truncated

    az = None
    if settings.az_enabled and session.az_dir and session.az_user:  # az_user is set once az sign-in is verified
        az = AzContext(config_dir=session.az_dir, org=org, policy=settings.az_policy)
    who_id = session.user.email or session.user.name
    attached = resolve_uploads(who_id, body.uploads)
    if attached:
        context_text = f"{context_text}\n\n{describe_uploads(attached)}"
    server, tool_names = build_azure_server(client, org, project, repo, owner=who_id, uploads=dict(attached))
    service: ClaudeCodeService = request.app.state.claude
    label = account_label(session, settings, active)
    sink: dict = {}
    who = session.user.email or session.user.name
    store = _progress_store(request)
    cb = store.begin(who, body.progress_id) if body.progress_id else None
    async def _go(token: str | None) -> str:
        return await service.ask(
            body.question, context_text, mcp_server=server, azure_tools=tool_names, review_mode=pr_id is not None,
            oauth_token=token,
            az=az,
            model=body.model or settings.claude_models[0][0],
            usage_sink=sink,
            progress=cb,
            history=[(t.role, t.text) for t in body.history[-10:]],
        )

    try:
        try:
            answer = await _go(claude_token)
        except ClaudeCodeError as exc:
            text = str(exc).lower()
            usage = request.app.state.claude_usage
            # The shared account is full: move the whole app to the next account and answer again, so nobody waits or pastes a token.
            if usage.active and ("limit" in text or "429" in text) and await request.app.state.switcher.check(force=True):
                answer = await _go(effective_claude_token(session, settings, usage.active))
            else:
                raise
    except ClaudeCodeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return AskResponse(
        answer=answer,
        pull_request_id=pr_id,
        files_analyzed=files_analyzed,
        files_total=files_total,
        context_truncated=truncated,
    )
