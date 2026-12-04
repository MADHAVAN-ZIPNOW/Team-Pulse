"""Files a person attaches in the chat ("create one like this"): stored privately for 24 hours, read as text for Claude, and
copied into the working folder of the file maker so Claude can reuse their real layout and styling."""
from __future__ import annotations

import io
import re
import secrets
import zipfile
from pathlib import Path

from .attachments import extract_document_text
from .file_maker import _owner_dir

MAX_BYTES = 15_000_000
MAX_UNZIPPED = 150_000_000
MAX_PER_ASK = 3
MAX_TEXT_PER_FILE = 25_000
ALLOWED = {".pptx", ".docx", ".xlsx", ".pdf", ".csv", ".txt", ".md", ".json", ".png", ".jpg", ".jpeg"}
ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,40}$")


class UploadError(Exception):
    pass


def _uploads_dir(owner: str) -> Path:
    d = _owner_dir(owner) / "_uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def safe_name(raw: str) -> str:
    base = re.split(r"[\\/]", raw or "")[-1].strip().lstrip(".")
    base = re.sub(r"[^A-Za-z0-9 ._()-]", "_", base)[:100]
    return base or "file"


def save_upload(owner: str, filename: str, data: bytes) -> dict:
    name = safe_name(filename)
    ext = Path(name).suffix.lower()
    if ext not in ALLOWED:
        raise UploadError(f"{ext or 'That'} files are not supported. Use: " + ", ".join(sorted(ALLOWED)))
    if not data or len(data) > MAX_BYTES:
        raise UploadError(f"The file must be between 1 byte and {MAX_BYTES // 1_000_000} MB.")
    if ext in (".pptx", ".docx", ".xlsx"):          # Office files are zips: refuse zip bombs and things that are not Office files
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
            if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED or "[Content_Types].xml" not in z.namelist():
                raise UploadError("That does not look like a normal Office file.")
        except zipfile.BadZipFile:
            raise UploadError("That file is damaged or not a real Office file.") from None
    if ext == ".pdf" and not data.startswith(b"%PDF"):
        raise UploadError("That is not a real PDF.")
    if ext in (".png", ".jpg", ".jpeg") and not (data.startswith(b"\x89PNG") or data.startswith(b"\xff\xd8")):
        raise UploadError("That is not a real image.")
    uid = secrets.token_urlsafe(16)
    folder = _uploads_dir(owner) / uid
    folder.mkdir()
    (folder / name).write_bytes(data)
    return {"id": uid, "name": name, "size": len(data)}


def resolve(owner: str, ids: list[str]) -> list[tuple[str, Path]]:
    """(name, path) for each id the person really uploaded; anything else is ignored."""
    out: list[tuple[str, Path]] = []
    base = _uploads_dir(owner).resolve()
    for uid in ids[:MAX_PER_ASK]:
        if not ID_RE.match(uid):
            continue
        folder = (base / uid).resolve()
        if base in folder.parents and folder.is_dir():
            for f in folder.iterdir():
                if f.is_file():
                    out.append((f.name, f))
    return out


def describe(files: list[tuple[str, Path]]) -> str:
    """What to tell Claude about the attachments: their text, and that the originals are available to make_file."""
    if not files:
        return ""
    parts = ["<attached_files>", "The person attached these files. Their extracted text is below. The ORIGINAL files are also in the working "
             "folder of the make_file tool under the same names: open them there (e.g. python-pptx Presentation('name.pptx')) to copy their "
             "layout, colours, fonts and structure, and save your result under a NEW name."]
    for name, path in files:
        try:
            got = extract_document_text(path.read_bytes()) if path.suffix.lower() not in (".png", ".jpg", ".jpeg") else None
        except Exception:  # noqa: BLE001 - an unreadable file must not break the question
            got = None
        if got:
            kind, text = got
            cut = " [text cut]" if len(text) > MAX_TEXT_PER_FILE else ""
            parts.append(f"\n=== {name} ({kind}){cut} ===\n{text[:MAX_TEXT_PER_FILE]}")
        else:
            parts.append(f"\n=== {name} === (not readable as text here; it is available to make_file)")
    parts.append("</attached_files>")
    return "\n".join(parts)
