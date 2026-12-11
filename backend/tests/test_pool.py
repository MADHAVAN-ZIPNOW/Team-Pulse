from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth.dependencies import get_current_session
from app.config import _parse_pool_apps, get_settings
from app.routes import pool_routes
from app.services.claude_usage import ClaudeUsage

KIDS, TALK = "k" * 32, "t" * 32
TOKENS = {"Abi": "sk-ant-" + "a" * 30, "Mon": "sk-ant-" + "m" * 30}


def make(admin=True):
    app = FastAPI()
    app.include_router(pool_routes.router)
    app.state.claude_usage = ClaudeUsage(list(TOKENS), "Abi", TOKENS)
    app.state.switcher = None
    settings = SimpleNamespace(pool_apps=(("kids", "Happy Pages", KIDS), ("talkwise", "TalkWise", TALK)), admin_users=("a@x.com",) if admin else ())
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_current_session] = lambda: SimpleNamespace(user=SimpleNamespace(email="a@x.com", name="A"))
    return app, TestClient(app)


def test_pool_apps_are_parsed_and_bad_entries_skipped():
    got = _parse_pool_apps(f"kids=Happy Pages={KIDS};bad=x;talkwise=TalkWise={TALK};Up=Name=short")
    assert got == (("kids", "Happy Pages", KIDS), ("talkwise", "TalkWise", TALK))
    assert _parse_pool_apps("") == ()


def test_an_app_gets_the_account_in_use_and_nobody_without_a_key_does():
    app, c = make()
    assert c.get("/api/pool/token").status_code == 401
    assert c.get("/api/pool/token", headers={"X-App-Key": "wrong-key-wrong-key-wrong-key!!"}).status_code == 401
    got = c.get("/api/pool/token", headers={"X-App-Key": KIDS}).json()
    assert got == {"label": "Abi", "token": TOKENS["Abi"]}
    app.state.claude_usage.set_active("Mon")  # rotation: the next call sees the new account
    assert c.get("/api/pool/token", headers={"X-App-Key": TALK}).json()["label"] == "Mon"


def test_usage_is_counted_under_the_app_and_split_in_percent():
    app, c = make()
    h = {"X-App-Key": KIDS}
    t = {"X-App-Key": TALK}
    assert c.post("/api/pool/usage", headers=h, json={"input": 600, "output": 200, "label": "Abi"}).status_code == 204
    assert c.post("/api/pool/usage", headers=t, json={"input": 150, "output": 50, "label": "Mon"}).status_code == 204
    assert c.post("/api/pool/usage", headers=t, json={"ok": False, "error": "usage limit reached"}).status_code == 204
    assert c.post("/api/pool/usage", headers=h, json={"input": -5}).status_code == 422
    data = c.get("/api/pool/apps?range=24h").json()
    by = {a["id"]: a for a in data["apps"]}
    assert by["kids"]["tokenShare"] == 80.0 and by["talkwise"]["tokenShare"] == 20.0 and by["teampulse"]["tokenShare"] == 0.0
    assert by["kids"]["accounts"] == [{"name": "Abi", "calls": 1}]
    assert by["talkwise"]["failed"] == 1 and by["talkwise"]["rateLimited"] == 1 and by["talkwise"]["calls"] == 2
    assert data["totalTokens"] == 1000 and data["apps"][0]["id"] == "kids"
    assert "token" not in str(data).lower().replace("tokens", "").replace("tokenshare", "")


def test_team_pulse_own_calls_count_as_team_pulse():
    app, c = make()
    app.state.claude_usage.record_event({"feature": "PR Assistant", "token": TOKENS["Abi"], "ok": True, "input": 100, "output": 100})
    c.post("/api/pool/usage", headers={"X-App-Key": KIDS}, json={"input": 100, "output": 100})
    by = {a["id"]: a for a in c.get("/api/pool/apps").json()["apps"]}
    assert by["teampulse"]["tokenShare"] == 50.0 and by["kids"]["tokenShare"] == 50.0


def test_only_an_admin_sees_the_apps_tab(monkeypatch):
    monkeypatch.setattr(pool_routes, "is_admin", lambda session, settings: False)
    _, c = make()
    assert c.get("/api/pool/apps").status_code == 403
