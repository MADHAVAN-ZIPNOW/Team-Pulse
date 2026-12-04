"""Download files that Claude made for the signed-in person (only their own)."""
from __future__ import annotations

import mimetypes
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

from ..auth.dependencies import get_current_session
from ..services.file_maker import find_file
from ..services.session_store import Session

router = APIRouter(prefix="/api/files", tags=["files"])


@router.get("/{file_id:path}")
async def download(file_id: str, session: Annotated[Session, Depends(get_current_session)]) -> FileResponse:
    path = find_file(session.user.email or session.user.name, file_id)
    if path is None:
        raise HTTPException(status_code=404, detail="That file is not available (it may have expired after 24 hours).")
    return FileResponse(path, filename=path.name, media_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                        headers={"X-Content-Type-Options": "nosniff"})
