"""Download files that Claude made for the signed-in person (only their own)."""
from __future__ import annotations

import mimetypes
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from fastapi.responses import FileResponse

from ..auth.dependencies import get_current_session, require_same_origin
from ..services.rate_limit import RateLimiter
from ..services.uploads import MAX_BYTES, UploadError, save_upload
from ..services.file_maker import find_file
from ..services.session_store import Session

router = APIRouter(prefix="/api/files", tags=["files"])


_upload_limiter = RateLimiter(max_requests=20, window_seconds=300)


@router.post("/upload-one", dependencies=[Depends(require_same_origin)])
async def upload(file: UploadFile, session: Annotated[Session, Depends(get_current_session)]) -> dict:
    """Attach a file to the chat (a report to copy, a spreadsheet to read ...). Kept 24 hours, visible only to you."""
    who = session.user.email or session.user.name
    if not _upload_limiter.check(who):
        raise HTTPException(status_code=429, detail="Too many uploads. Wait a few minutes.")
    data = await file.read(MAX_BYTES + 1)
    try:
        return save_upload(who, file.filename or "file", data)
    except UploadError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/{file_id:path}")
async def download(file_id: str, session: Annotated[Session, Depends(get_current_session)]) -> FileResponse:
    path = find_file(session.user.email or session.user.name, file_id)
    if path is None:
        raise HTTPException(status_code=404, detail="That file is not available (it may have expired after 24 hours).")
    return FileResponse(path, filename=path.name, media_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                        headers={"X-Content-Type-Options": "nosniff"})
