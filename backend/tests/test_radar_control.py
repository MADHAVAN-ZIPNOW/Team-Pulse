import asyncio
import json
from datetime import datetime, timezone

import pytest

from app.services import radar_mail
from app.services.radar_control import RadarControl
from app.services.radar_service import RadarService, clean
from app.services.radar_store import FileStore

CTX = {"domains": "Backend services", "watchlist": "FastAPI", "languages": "Python", "platforms": "Azure", "role": "Engineer", "skill": "Mid", "stack": "FastAPI"}


def _p(title):
    return {"title": title, "problem_sources": [{"url": "https://example.com/a", "title": "t"}], "solution_sources": []}


ANSWER = json.dumps({"daily_summary": "s", "problems": [_p("Issue one")]})


class FakeClaude:
    def __init__(self, answer=ANSWER):
        self.answer, self.prompt, self.calls = answer, "", 0

    async def run_custom(self, prompt, options, timeout=0):
        self.prompt, self.calls = prompt, self.calls + 1
        return self.answer


class FakeMail:
    configured = True

    def __init__(self):
        self.recipients, self.sent = [], []

    async def send(self, report):
        self.sent.append((report["key"], list(self.recipients)))


def _svc(tmp_path, claude=None, mail=None, hour=9, minute=0, control=True):
    ctl = RadarControl(FileStore(tmp_path), (8, 14, 20), ["env@x.com"]) if control else None
    svc = RadarService(claude or FakeClaude(), "sonnet", str(tmp_path), (8, 14, 20), "UTC", CTX, mail, control=ctl)  # type: ignore[arg-type]
    svc._now = lambda: datetime(2026, 11, 26, hour, minute, tzinfo=timezone.utc)  # type: ignore[method-assign]
    return svc


def test_settings_are_saved_validated_and_survive_a_restart(tmp_path):
    ctl = RadarControl(FileStore(tmp_path), (8, 14, 20), ["env@x.com"])
    assert ctl.hours() == (8, 14, 20) and ctl.mail_to() == ["env@x.com"] and ctl.mail_on()
    ctl.update(hours=[7, 13, 21], mail_to=["A@x.com", "bad", "a@x.com", "b@y.org"], mail_on=False, language="Tamil and English")
    again = RadarControl(FileStore(tmp_path), (8, 14, 20), ["env@x.com"])  # a new object = a restart
    assert again.hours() == (7, 13, 21) and again.mail_to() == ["a@x.com", "b@y.org"] and not again.mail_on() and again.language() == "Tamil and English"
    for bad in ([9, 9, 20], [20, 14, 8], [8, 14, 25]):
        with pytest.raises(ValueError):
            again.update(hours=bad)
    with pytest.raises(ValueError):
        again.update(language="Klingon")
    again.update(mail_to=[])  # an empty list is a choice too: nobody gets the e-mail
    assert RadarControl(FileStore(tmp_path), (8, 14, 20), ["env@x.com"]).mail_to() == []


def test_the_set_times_drive_the_schedule(tmp_path):
    svc = _svc(tmp_path)
    svc.control.update(hours=[7, 13, 21])
    assert svc.hours == (7, 13, 21) and svc.status()["schedule"][1]["hour"] == 13


def test_research_starts_before_the_set_time_and_the_email_waits_for_it(tmp_path):
    mail = FakeMail()
    svc = _svc(tmp_path, mail=mail, hour=7, minute=45)  # 15 minutes before the 8:00 slot
    assert svc.due_key() == "2026-11-26-morning" and svc._research_due() is True
    asyncio.run(svc.run())
    assert svc.get("2026-11-26-morning") is not None and mail.sent == []  # researched, not e-mailed yet
    assert svc._mail_due() is None
    svc._now = lambda: datetime(2026, 11, 26, 8, 0, tzinfo=timezone.utc)  # type: ignore[method-assign]
    pending = svc._mail_due()
    assert pending is not None
    asyncio.run(svc.send_mail(pending))
    assert mail.sent == [("2026-11-26-morning", [])] or mail.sent[0][0] == "2026-11-26-morning"
    assert svc._mail_due() is None and svc._research_due() is False


def test_a_slot_the_server_slept_through_is_skipped_not_sent_as_stale_news(tmp_path):
    svc = _svc(tmp_path, hour=12, minute=0)  # morning (8:00) is 4 hours old: too late; afternoon (14:00) is not due yet
    assert svc.due_key() is None and svc._research_due() is False
    assert svc.missed()[0] == "2026-11-26-morning"
    svc2 = _svc(tmp_path, hour=10, minute=30)  # 2.5 hours late: still made up
    assert svc2.due_key() == "2026-11-26-morning"


def test_recipients_come_from_the_control_panel_and_email_can_be_switched_off(tmp_path):
    mail = FakeMail()
    svc = _svc(tmp_path, mail=mail, hour=9)
    svc.control.update(mail_to=["boss@x.com", "dev@x.com"])
    asyncio.run(svc.run())
    assert mail.sent == [("2026-11-26-morning", ["boss@x.com", "dev@x.com"])]
    mail2 = FakeMail()
    svc2 = _svc(tmp_path / "two", mail=mail2, hour=9)
    svc2.control.update(mail_on=False)
    asyncio.run(svc2.run())
    assert mail2.sent == [] and svc2.status()["email"]["switchedOff"] is True


def test_reports_are_not_repeated_after_a_restart(tmp_path):
    claude = FakeClaude()
    asyncio.run(_svc(tmp_path, claude, FakeMail()).run())
    after_restart = _svc(tmp_path, claude, FakeMail())
    assert after_restart._research_due() is False and claude.calls == 1


def test_kinds_text_only_become_part_of_the_prompt_with_app_idea_and_language(tmp_path):
    answer = json.dumps({"name": "Farm accidents", "pattern": "Fires and disease that kill farm animals; reported in district news.", "where": "district news in Tamil Nadu", "app": "Alerts and insurance reminders for farmers."})
    claude = FakeClaude(answer)
    svc = _svc(tmp_path, claude)

    async def go():
        jid = svc.start_kind("", "Poultry farm fire, 4,500 chicks died, Tamil Nadu news")
        await asyncio.gather(*list(svc.tasks))
        return jid

    jid = asyncio.run(go())
    assert svc.kind_jobs[jid]["status"] == "done"
    kinds = svc.control.kinds()
    assert kinds[0]["name"] == "Farm accidents" and "Alerts" in kinds[0]["app"]
    svc.control.update(language="Tamil and English")
    claude.answer = ANSWER
    asyncio.run(svc.run(force=True))
    assert "WATCH LIST" in claude.prompt and "Farm accidents" in claude.prompt and "app_idea" in claude.prompt and "Tamil script" in claude.prompt
    assert svc.control.delete_kind(kinds[0]["id"]) is True and svc.control.kinds() == []


def test_kind_needs_words_or_a_picture_and_failures_are_shown(tmp_path):
    svc = _svc(tmp_path, FakeClaude("not json"))
    from app.claude.claude_code_service import ClaudeCodeError

    with pytest.raises(ClaudeCodeError):
        svc.start_kind("x", "")

    async def go():
        jid = svc.start_kind("x", "a problem in words")
        await asyncio.gather(*list(svc.tasks))
        return jid

    jid = asyncio.run(go())
    assert svc.kind_jobs[jid]["status"] == "error" and svc.control.kinds() == []


def test_the_email_shows_the_app_idea_and_where_it_happens():
    rep = clean({"problems": [{**_p("Fire"), "app_idea": "An alert <app> for farmers", "where_it_happens": "Viruthachalam"}]}, "2026-11-26-morning", set())
    html = radar_mail.render(rep)
    assert "App idea" in html and "An alert &lt;app&gt; for farmers" in html and "Where it happens" in html and "Viruthachalam" in html


# ---- the web API: only an admin changes anything; a picture is checked before Claude sees it ----
def _client(tmp_path, admin: bool):
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.auth.dependencies import get_current_session, require_same_origin
    from app.config import get_settings
    from app.routes import radar_routes

    svc = _svc(tmp_path, FakeClaude(json.dumps({"name": "N", "pattern": "A kind of problem in general terms.", "where": "w", "app": "a"})), FakeMail())
    app = FastAPI()
    app.include_router(radar_routes.router)
    app.state.radar = svc
    me = SimpleNamespace(user=SimpleNamespace(email="boss@x.com" if admin else "dev@x.com", name="n"))
    app.dependency_overrides[get_current_session] = lambda: me
    app.dependency_overrides[require_same_origin] = lambda: None
    app.dependency_overrides[get_settings] = lambda: SimpleNamespace(admin_users=("boss@x.com",))
    return TestClient(app), svc


def test_api_only_an_admin_can_change_the_settings(tmp_path):
    c, _ = _client(tmp_path / "a", admin=False)
    assert c.get("/api/radar/control/settings").json()["isAdmin"] is False
    assert c.put("/api/radar/control/settings", json={"mail_on": False}).status_code == 403
    assert c.post("/api/radar/control/kinds", json={"text": "a problem in words"}).status_code == 403
    assert c.delete("/api/radar/control/kinds/x").status_code == 403
    assert c.post("/api/radar/control/run").status_code == 403
    admin, _ = _client(tmp_path / "b", admin=True)
    r = admin.put("/api/radar/control/settings", json={"hours": [7, 13, 21], "mail_to": ["a@x.com"], "mail_on": True, "language": "English"})
    assert r.status_code == 200 and r.json()["hours"] == [7, 13, 21] and r.json()["mailTo"] == ["a@x.com"]
    assert admin.put("/api/radar/control/settings", json={"hours": [21, 13, 7]}).status_code == 422


def test_api_pictures_are_checked_before_they_are_used(tmp_path):
    import base64

    c, _ = _client(tmp_path, admin=True)
    notpic = base64.b64encode(b"just some text, not a picture").decode()
    assert c.post("/api/radar/control/kinds", json={"image_b64": notpic}).status_code == 422
    assert c.post("/api/radar/control/kinds", json={"image_b64": "@@@not base64@@@"}).status_code == 422
    assert c.post("/api/radar/control/kinds", json={"name": "x"}).status_code == 422  # neither words nor a picture
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 40).decode()
    assert c.post("/api/radar/control/kinds", json={"image_b64": png}).status_code == 202
