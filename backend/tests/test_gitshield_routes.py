"""GIT SHIELD over HTTP: the access gate (nobody gets in until the owner allows), and the data routes."""
import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.config import get_settings
from app.gitshield.audit import verify_chain
from app.gitshield.models import AccessRequest, AuditLog
from app.gitshield.service import GitShieldService
from app.services.rate_limit import RateLimiter
from app.services.session_store import UserProfile, sign_value
from tests.gitshield_fakes import TOKEN, default_state, factory_for

OWNER, STRANGER, OTHER = "owner@example.com", "stranger@example.com", "other@example.com"


async def _no_loop(self):  # the periodic loop must not run (or reach GitHub) during tests
    return None


@pytest.fixture
def world(monkeypatch, tmp_path):
    """A running app with GIT SHIELD on, a fake GitHub, and a way to be signed in as different people."""
    monkeypatch.setattr(GitShieldService, "run_forever", _no_loop)
    from app.routes import gitshield_routes as gr           # the rate limiters are module state: fresh ones per test

    for name, (n, window) in {"_sync_limiter": (6, 60), "_ask_limiter": (5, 300), "_decide_limiter": (60, 60)}.items():
        monkeypatch.setattr(gr, name, RateLimiter(max_requests=n, window_seconds=window))
    monkeypatch.setattr(gr, "_seen", {})
    monkeypatch.setenv("GIT_TOKEN", TOKEN)
    monkeypatch.setenv("ADMIN_EMAILS", OWNER)
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("RADAR_DIR", str(tmp_path / "data" / "radar"))
    for off in ("RADAR_ENABLED", "TRENDS_ENABLED", "MEETING_AGENT_ENABLED"):   # unrelated features: keep the test app fast
        monkeypatch.setenv(off, "false")
    get_settings.cache_clear()
    from app.main import create_app

    app = create_app()
    with TestClient(app) as lifespan_client:
        app.state.gitshield.factory = factory_for(default_state())

        class World:
            pass

        w = World()
        w.app, w.svc = app, app.state.gitshield

        def who(email):
            c = TestClient(app)                                   # no lifespan of its own; shares app.state
            s = app.state.sessions.create(None, {}, UserProfile(email.split("@")[0], email, "tid", None))
            c.cookies.set("pra_session", sign_value(s.id, get_settings().session_secret))
            return c

        w.who = who
        yield w
    get_settings.cache_clear()


def _sync_as_owner(w):
    r = w.who(OWNER).post("/api/gitshield/sync")
    assert r.status_code == 200 and r.json()["status"] == "ok", r.text


def test_signed_out_gets_nothing(world):
    anon = TestClient(world.app)
    for path in ("/api/gitshield/status", "/api/gitshield/repositories", "/api/gitshield/accounts", "/api/gitshield/access/me"):
        assert anon.get(path).status_code == 401


def test_a_stranger_is_locked_out_of_everything_by_default(world):
    _sync_as_owner(world)                                          # there IS data - the stranger must still see none of it
    c = world.who(STRANGER)
    st = c.get("/api/gitshield/status").json()
    assert st == {"available": True, "access": "none", "ownerConfigured": True}      # not even a repository count
    assert c.get("/api/gitshield/access/me").json()["status"] == "none"
    for path in ("/api/gitshield/repositories", "/api/gitshield/accounts"):
        r = c.get(path)
        assert r.status_code == 403 and r.headers["x-access"] == "none"
        assert "private-app" not in r.text
    assert c.post("/api/gitshield/sync").status_code == 403
    assert c.get("/api/gitshield/access/requests").status_code == 403


def test_owner_is_always_in_and_sees_the_data(world):
    _sync_as_owner(world)
    o = world.who(OWNER)
    st = o.get("/api/gitshield/status").json()
    assert st["access"] == "owner" and st["isOwner"] and st["totals"]["repositories"] == 4 and st["pendingRequests"] == 0
    assert o.get("/api/gitshield/access/me").json()["status"] == "owner"
    assert len(o.get("/api/gitshield/repositories").json()["items"]) == 4
    assert len(o.get("/api/gitshield/accounts").json()["items"]) == 3


def test_request_then_owner_allows_then_revokes(world):
    _sync_as_owner(world)
    c, o = world.who(STRANGER), world.who(OWNER)
    assert c.post("/api/gitshield/access/request", json={"message": "need to check api repo"}).json() == {"status": "pending"}
    assert c.post("/api/gitshield/access/request", json={}).json() == {"status": "pending"}          # no duplicate request
    assert c.get("/api/gitshield/repositories").status_code == 403                                    # waiting is not access

    st = o.get("/api/gitshield/status").json()
    assert st["pendingRequests"] == 1
    items = o.get("/api/gitshield/access/requests").json()["items"]
    assert len(items) == 1 and items[0]["person"] == STRANGER and items[0]["status"] == "pending"
    assert items[0]["message"] == "need to check api repo"

    assert o.post(f"/api/gitshield/access/requests/{items[0]['id']}", json={"decision": "approve", "hours": 24}).json() == {"status": "approved"}
    r = c.get("/api/gitshield/repositories")
    assert r.status_code == 200 and r.json()["total"] == 4
    assert TOKEN not in r.text and TOKEN not in c.get("/api/gitshield/status").text
    assert c.get("/api/gitshield/access/me").json()["status"] == "approved"
    assert c.post("/api/gitshield/sync").status_code == 403                                           # approved people only LOOK
    assert c.get("/api/gitshield/access/requests").status_code == 403                                 # and cannot approve anyone

    assert o.post(f"/api/gitshield/access/requests/{items[0]['id']}", json={"decision": "revoke"}).json() == {"status": "revoked"}
    assert c.get("/api/gitshield/repositories").status_code == 403                                    # revoked: locked out again
    assert c.get("/api/gitshield/access/me").json()["status"] == "none"


def test_denied_stays_locked_out_and_cannot_be_decided_twice(world):
    c, o = world.who(STRANGER), world.who(OWNER)
    c.post("/api/gitshield/access/request", json={})
    rid = o.get("/api/gitshield/access/requests").json()["items"][0]["id"]
    assert o.post(f"/api/gitshield/access/requests/{rid}", json={"decision": "deny"}).json() == {"status": "denied"}
    assert c.get("/api/gitshield/accounts").status_code == 403
    assert c.get("/api/gitshield/access/me").json()["status"] == "denied"
    assert o.post(f"/api/gitshield/access/requests/{rid}", json={"decision": "approve"}).status_code == 409
    assert o.post("/api/gitshield/access/requests/00000000-0000-0000-0000-000000000000", json={"decision": "deny"}).status_code == 404


def test_nobody_can_approve_themselves_or_anyone_else_unless_owner(world):
    c = world.who(STRANGER)
    c.post("/api/gitshield/access/request", json={})
    rid = world.who(OWNER).get("/api/gitshield/access/requests").json()["items"][0]["id"]
    assert c.post(f"/api/gitshield/access/requests/{rid}", json={"decision": "approve"}).status_code == 403
    assert world.who(OTHER).post(f"/api/gitshield/access/requests/{rid}", json={"decision": "approve"}).status_code == 403
    assert c.get("/api/gitshield/repositories").status_code == 403


def test_a_time_limited_approval_expires_by_itself(world):
    c, o = world.who(STRANGER), world.who(OWNER)
    c.post("/api/gitshield/access/request", json={})
    rid = o.get("/api/gitshield/access/requests").json()["items"][0]["id"]
    o.post(f"/api/gitshield/access/requests/{rid}", json={"decision": "approve", "hours": 1})
    assert c.get("/api/gitshield/accounts").status_code == 200
    with world.svc.db.session() as s:                                     # one hour passes
        s.execute(update(AccessRequest).values(expires_at=datetime.now(UTC) - timedelta(minutes=1)))
    assert c.get("/api/gitshield/accounts").status_code == 403
    assert o.get("/api/gitshield/access/requests").json()["items"][0]["status"] == "expired"
    assert c.post("/api/gitshield/access/request", json={}).json() == {"status": "pending"}   # can ask again


def test_invalid_decisions_are_rejected(world):
    c, o = world.who(STRANGER), world.who(OWNER)
    c.post("/api/gitshield/access/request", json={})
    rid = o.get("/api/gitshield/access/requests").json()["items"][0]["id"]
    assert o.post(f"/api/gitshield/access/requests/{rid}", json={"decision": "approve", "hours": 999}).status_code == 422
    assert o.post(f"/api/gitshield/access/requests/{rid}", json={"decision": "delete-everything"}).status_code == 422
    assert o.post(f"/api/gitshield/access/requests/{rid}", json={"decision": "revoke"}).status_code == 409   # nothing approved yet
    assert c.post("/api/gitshield/access/request", json={"message": "x" * 301}).status_code == 422


def test_state_changing_calls_reject_a_foreign_origin(world):
    evil = {"Origin": "https://evil.example"}
    o = world.who(OWNER)
    assert o.post("/api/gitshield/sync", headers=evil).status_code == 403
    world.who(STRANGER).post("/api/gitshield/access/request", json={})
    rid = o.get("/api/gitshield/access/requests").json()["items"][0]["id"]
    assert o.post(f"/api/gitshield/access/requests/{rid}", json={"decision": "approve"}, headers=evil).status_code == 403
    assert world.who(STRANGER).post("/api/gitshield/access/request", json={}, headers=evil).status_code == 403


def test_without_a_configured_owner_nobody_gets_in(world, monkeypatch):
    monkeypatch.setenv("ADMIN_EMAILS", "")
    get_settings.cache_clear()
    c = world.who(OWNER)                                                  # even the former owner: no owner is configured now
    st = c.get("/api/gitshield/status").json()
    assert st["access"] == "none" and st["ownerConfigured"] is False
    assert c.get("/api/gitshield/repositories").status_code == 403


def test_every_access_decision_is_in_the_tamper_evident_audit_log(world):
    c, o = world.who(STRANGER), world.who(OWNER)
    c.post("/api/gitshield/access/request", json={"message": "hi"})
    rid = o.get("/api/gitshield/access/requests").json()["items"][0]["id"]
    o.post(f"/api/gitshield/access/requests/{rid}", json={"decision": "approve", "hours": 1})
    o.post(f"/api/gitshield/access/requests/{rid}", json={"decision": "revoke"})
    with world.svc.db.session() as s:
        actions = [a.action for a in s.scalars(select(AuditLog).where(AuditLog.action.like("access.%")).order_by(AuditLog.id))]
        assert actions == ["access.requested", "access.approved", "access.revoked"]
        assert verify_chain(s) == (True, None)


def test_data_routes_validate_input_and_never_leak_the_token(world):
    _sync_as_owner(world)
    o = world.who(OWNER)
    assert o.get("/api/gitshield/repositories?visibility=secret").status_code == 422
    assert o.get("/api/gitshield/repositories?limit=100000").status_code == 422
    assert o.get("/api/gitshield/repositories?q=" + "a" * 101).status_code == 422
    assert [r["fullName"] for r in o.get("/api/gitshield/repositories?visibility=public").json()["items"]] == ["me/public-site"]
    everything = json.dumps([o.get(p).json() for p in ("/api/gitshield/status", "/api/gitshield/accounts", "/api/gitshield/repositories",
                                                       "/api/gitshield/access/requests")])
    assert TOKEN not in everything and "github_pat_" not in everything


def test_gitshield_is_off_without_a_token(monkeypatch, tmp_path):
    monkeypatch.delenv("GIT_TOKEN", raising=False)
    monkeypatch.delenv("GITTOKEN", raising=False)
    monkeypatch.setenv("ADMIN_EMAILS", OWNER)
    monkeypatch.setenv("RADAR_DIR", str(tmp_path / "data" / "radar"))
    for off in ("RADAR_ENABLED", "TRENDS_ENABLED", "MEETING_AGENT_ENABLED"):
        monkeypatch.setenv(off, "false")
    monkeypatch.setattr("app.config.load_dotenv", lambda *a, **k: None, raising=False)
    get_settings.cache_clear()
    from app.main import create_app

    app = create_app()
    with TestClient(app):
        s = app.state.sessions.create(None, {}, UserProfile("o", OWNER, "t", None))
        c = TestClient(app)
        c.cookies.set("pra_session", sign_value(s.id, get_settings().session_secret))
        if get_settings().git_token:
            pytest.skip("a real GIT_TOKEN is loaded from the developer's .env")
        assert app.state.gitshield is None
        assert c.get("/api/gitshield/access/me").json()["available"] is False
        assert c.get("/api/gitshield/repositories").status_code == 404
    get_settings.cache_clear()


def test_alerts_are_gated_and_only_the_owner_can_change_them(world):
    from sqlalchemy import select as _sel
    from app.gitshield.models import GithubAccount, SecurityAlert
    _sync_as_owner(world)
    with world.svc.db.session() as s:
        acct = s.scalar(_sel(GithubAccount))
        a = SecurityAlert(event_uid="GSA-T-1", account_id=acct.id, rule_id="x", event_type="x", severity="high",
                          provenance="confirmed_event", title="t", status="open", occurred_at=datetime.now(UTC))
        s.add(a); s.flush(); aid = str(a.id)
    assert world.who(STRANGER).get("/api/gitshield/alerts").status_code == 403
    owner = world.who(OWNER)
    assert owner.get("/api/gitshield/alerts").json()["total"] == 1
    assert world.who(STRANGER).post(f"/api/gitshield/alerts/{aid}", json={"status": "resolved"}).status_code == 403
    assert owner.post(f"/api/gitshield/alerts/{aid}", json={"status": "resolved"}).json()["status"] == "resolved"
    assert owner.post("/api/gitshield/alerts/nope", json={"status": "resolved"}).status_code == 404
    assert owner.get("/api/gitshield/alerts").json()["total"] == 0


def test_owner_sees_who_opened_and_what_they_tried(world):
    _sync_as_owner(world)
    stranger = world.who(STRANGER)
    stranger.get("/api/gitshield/status")                       # opens the locked page
    assert stranger.get("/api/gitshield/repositories").status_code == 403
    assert stranger.get("/api/gitshield/alerts").status_code == 403
    assert stranger.get("/api/gitshield/activity").status_code == 403      # and cannot read the log itself
    owner = world.who(OWNER)
    items = owner.get("/api/gitshield/activity").json()["items"]
    mine = [(i["action"], i["what"], i["access"]) for i in items if i["person"] == STRANGER]
    assert ("gate.opened", "opened the GIT SHIELD page (locked)", "none") in mine
    assert ("gate.denied", "GET /api/gitshield/repositories", "none") in mine
    assert ("gate.denied", "GET /api/gitshield/alerts", "none") in mine
    stranger.get("/api/gitshield/repositories")                 # repeat within a minute is merged, not spammed
    assert len([i for i in owner.get("/api/gitshield/activity").json()["items"] if i["what"] == "GET /api/gitshield/repositories"]) == 1
    rid = stranger.post("/api/gitshield/access/request", json={"message": "hi"}) and owner.get("/api/gitshield/access/requests").json()["items"][0]["id"]
    owner.post(f"/api/gitshield/access/requests/{rid}", json={"decision": "approve", "hours": 1})
    stranger.get("/api/gitshield/repositories")
    acts = [i["action"] for i in owner.get("/api/gitshield/activity").json()["items"]]
    assert "gate.viewed" in acts and "access.requested" in acts
