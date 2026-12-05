"""The portal's door: shut without a long secret, shut to a wrong secret, and Claude gets no tools."""
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.claude.claude_code_service import ClaudeCodeError
from app.routes import portal_routes
from app.services import portal_gateway

KEY = "k" * 40


class FakeClaude:
    def __init__(self, answer='{"a": 1}', fail=False):
        self.answer, self.fail, self.calls = answer, fail, []

    async def run_custom(self, prompt, options, timeout=0, sem=None):
        self.calls.append((prompt, options))
        if self.fail:
            raise ClaudeCodeError("Claude Code took too long to answer.")
        return self.answer


def client(claude):
    app = FastAPI()
    app.include_router(portal_routes.router)
    app.state.claude = claude
    app.state.claude_usage = type("U", (), {"active": "Dhamu"})()
    return TestClient(app)


BODY = {"system": "s", "prompt": "p", "schema": {"type": "object"}}


def test_door_is_shut_without_a_secret_in_the_server(monkeypatch):
    monkeypatch.delenv("PORTAL_SERVICE_KEY", raising=False)
    assert client(FakeClaude()).post("/api/service/claude", json=BODY, headers={"X-Service-Key": KEY}).status_code == 404
    monkeypatch.setenv("PORTAL_SERVICE_KEY", "short")
    assert client(FakeClaude()).post("/api/service/claude", json=BODY, headers={"X-Service-Key": "short"}).status_code == 404


def test_wrong_or_missing_secret_is_refused_and_claude_not_called(monkeypatch):
    monkeypatch.setenv("PORTAL_SERVICE_KEY", KEY)
    fake = FakeClaude()
    c = client(fake)
    assert c.post("/api/service/claude", json=BODY).status_code == 401
    assert c.post("/api/service/claude", json=BODY, headers={"X-Service-Key": "x" * 40}).status_code == 401
    assert fake.calls == []


def test_good_call_returns_text_json_and_the_account(monkeypatch):
    monkeypatch.setenv("PORTAL_SERVICE_KEY", KEY)
    fake = FakeClaude('```json\n{"a": 1}\n```')
    r = client(fake).post("/api/service/claude", json=BODY, headers={"X-Service-Key": KEY})
    assert r.status_code == 200 and r.json()["data"] == {"a": 1} and r.json()["account"] == "Dhamu"
    opts = fake.calls[0][1]
    assert opts.tools == [] and opts.allowed_tools == [] and opts.env["ANTHROPIC_API_KEY"] == ""  # no tools, no API-key billing
    assert "JSON schema" in opts.system_prompt


def test_claude_failure_is_a_clean_502(monkeypatch):
    monkeypatch.setenv("PORTAL_SERVICE_KEY", KEY)
    r = client(FakeClaude(fail=True)).post("/api/service/claude", json=BODY, headers={"X-Service-Key": KEY})
    assert r.status_code == 502


def test_json_is_found_inside_chatter():
    assert portal_gateway.parse_json('Sure! {"x": 2} done') == {"x": 2}
    assert portal_gateway.parse_json("no json here") is None
