"""Attach a file in the chat, then 'create one like this': upload checks, privacy, and the file maker reusing the upload."""
import io

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.services import file_maker as fm
from app.services import uploads as up
from app.services.session_store import UserProfile, sign_value


@pytest.fixture(autouse=True)
def _files_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("FILES_DIR", str(tmp_path / "files"))


def _pptx_bytes(title="Sprint 4 Planning") -> bytes:
    from pptx import Presentation
    p = Presentation()
    p.slides.add_slide(p.slide_layouts[0]).shapes.title.text = title
    buf = io.BytesIO()
    p.save(buf)
    return buf.getvalue()


def test_upload_is_checked_stored_privately_and_described_for_claude():
    saved = up.save_upload("a@x.com", "../../Sprint 4 Report.pptx", _pptx_bytes())
    assert saved["name"] == "Sprint 4 Report.pptx"                       # path tricks are stripped
    files = up.resolve("a@x.com", [saved["id"], "../../etc/passwd", "x" * 20])
    assert [n for n, _ in files] == ["Sprint 4 Report.pptx"]
    assert up.resolve("b@x.com", [saved["id"]]) == []                    # nobody else can use it
    text = up.describe(files)
    assert "Sprint 4 Planning" in text and "ORIGINAL files are also in the working folder" in text


@pytest.mark.parametrize("name,data", [("evil.exe", b"MZ"), ("fake.pptx", b"not a zip"), ("fake.pdf", b"hello"), ("fake.png", b"hello"), ("empty.csv", b"")])
def test_bad_uploads_are_refused(name, data):
    with pytest.raises(up.UploadError):
        up.save_upload("a@x.com", name, data)


def test_the_file_maker_can_open_the_upload_as_a_template_and_returns_only_the_new_file():
    saved = up.save_upload("a@x.com", "Template.pptx", _pptx_bytes("Old title"))
    inputs = dict(up.resolve("a@x.com", [saved["id"]]))
    code = ("from pptx import Presentation\n"
            "p = Presentation('Template.pptx')\n"
            "p.slides[0].shapes.title.text = 'Sprint 5 Planning'\n"
            "p.save('Sprint_5.pptx')\n")
    files, _ = fm.make_files("a@x.com", code, inputs=inputs)
    assert [f.name for f in files] == ["Sprint_5.pptx"]                  # the untouched template is not handed back
    from pptx import Presentation
    assert Presentation(str(fm.find_file("a@x.com", files[0].id))).slides[0].shapes.title.text == "Sprint 5 Planning"


def test_upload_route_needs_sign_in_and_limits_types(monkeypatch):
    from app.main import create_app
    for off in ("RADAR_ENABLED", "TRENDS_ENABLED", "MEETING_AGENT_ENABLED", "GITSHIELD_ENABLED"):
        monkeypatch.setenv(off, "false")
    get_settings.cache_clear()
    app = create_app()
    with TestClient(app) as c:
        files = {"file": ("r.pptx", _pptx_bytes(), "application/octet-stream")}
        assert c.post("/api/files/upload-one", files=files).status_code == 401
        s = app.state.sessions.create(None, {}, UserProfile("T", "t@example.com", "tid", None))
        c.cookies.set("pra_session", sign_value(s.id, get_settings().session_secret))
        ok = c.post("/api/files/upload-one", files={"file": ("r.pptx", _pptx_bytes(), "application/octet-stream")})
        assert ok.status_code == 200 and ok.json()["name"] == "r.pptx"
        assert c.post("/api/files/upload-one", files={"file": ("x.exe", b"MZ", "application/octet-stream")}).status_code == 422
    get_settings.cache_clear()
