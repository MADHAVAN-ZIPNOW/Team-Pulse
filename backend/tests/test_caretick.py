import base64
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.claude.claude_code_service import ClaudeCodeError, ClaudeCodeService
from app.config import get_settings
from app.routes import caretick_routes, pool_routes
from app.services.claude_usage import ClaudeUsage

CARE, KIDS, PHONE = "c" * 32, "k" * 32, "p" * 32
TOKENS = {"Abi": "sk-ant-" + "a" * 30, "Mon": "sk-ant-" + "m" * 30}
PHOTO = base64.b64encode(b"\xff\xd8" + b"x" * 200).decode()
BODY = {"image": PHOTO, "documents": ["Consent form", "Case sheet"]}


class FakeClaude(ClaudeCodeService):
    """The real run_custom and usage reporting, with the model call replaced."""

    def __init__(self, answers):
        super().__init__("")
        self.answers, self.calls = list(answers), []

    async def _run_inner(self, prompt, options, usage_sink, progress=None):
        photo = next((f for f in Path(options.cwd).glob("*") if f.suffix in (".jpg", ".png")), None)
        self.prompt = prompt
        self.calls.append((options, photo, photo.read_bytes() if photo else b""))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def make(*answers):
    app = FastAPI()
    app.include_router(caretick_routes.router)
    app.include_router(pool_routes.router)
    usage = ClaudeUsage(list(TOKENS), "Abi", TOKENS)
    claude = FakeClaude(answers)
    claude.on_event = usage.record_event

    async def switch_away(label):
        usage.set_active("Mon")
        return True

    app.state.claude_usage, app.state.claude, app.state.switcher = usage, claude, SimpleNamespace(switch_away=switch_away)
    app.dependency_overrides[get_settings] = lambda: SimpleNamespace(pool_apps=(("caretick", "CareTick", CARE), ("carechat", "CareTick chat", PHONE), ("kids", "Happy Pages", KIDS)))
    return usage, claude, TestClient(app)


def good(**rows):
    return "```json\n" + json.dumps({"room": "201", "date": "2027-01-02", "rows": [{"name": n, "status": s} for n, s in rows.items()]}) + "\n```"


def test_only_caretick_may_scan():
    _, claude, client = make()
    assert client.post("/api/pool/scan", json=BODY).status_code == 401
    assert client.post("/api/pool/scan", json=BODY, headers={"X-App-Key": KIDS}).status_code == 403
    assert claude.calls == []


def test_scan_returns_marks_without_any_token_and_deletes_the_photo():
    usage, claude, client = make(good(**{"Consent form": "complete", "Invented": "na"}))
    reply = client.post("/api/pool/scan", json=BODY, headers={"X-App-Key": CARE})
    assert reply.json() == {"ok": True, "room": "201", "date": "2027-01-02",
                            "rows": [{"name": "Consent form", "status": "complete"}, {"name": "Case sheet", "status": "unclear"}]}
    assert "sk-ant" not in reply.text
    options, photo, content = claude.calls[0]
    assert content.startswith(b"\xff\xd8") and not photo.exists()
    assert options.tools == ["Read"] and options.env["CLAUDE_CODE_OAUTH_TOKEN"] == TOKENS["Abi"]
    event = usage.events[-1]
    assert event["app"] == "caretick" and event["feature"] == "CareTick" and event["label"] == "Abi"


def test_full_account_moves_to_the_next_one():
    _, claude, client = make(ClaudeCodeError("usage limit reached"), good(**{"Case sheet": "na"}))
    assert client.post("/api/pool/scan", json=BODY, headers={"X-App-Key": CARE}).status_code == 200
    assert claude.calls[1][0].env["CLAUDE_CODE_OAUTH_TOKEN"] == TOKENS["Mon"]


def test_bad_photo_or_bad_answer_is_refused():
    _, _, client = make("I cannot tell.")
    headers = {"X-App-Key": CARE}
    assert client.post("/api/pool/scan", json={**BODY, "image": "!" * 200}, headers=headers).status_code == 422
    assert client.post("/api/pool/scan", json=BODY, headers=headers).status_code == 502


def test_contradicting_rows_are_unclear():
    answer = json.dumps({"rows": [{"name": "Case sheet", "status": "na"}, {"name": "Case sheet", "status": "complete"}], "date": "soon"})
    result = caretick_routes.parse_answer(answer, ["Case sheet"])
    assert result["rows"][0]["status"] == "unclear" and result["date"] == ""


def test_caretick_is_never_given_a_token():
    _, _, client = make()
    headers = {"X-App-Key": CARE}
    assert client.get("/api/pool/token", headers=headers).status_code == 403
    assert client.post("/api/pool/limit", headers=headers).status_code == 403
    assert client.post("/api/pool/scan", json={}, headers=headers).status_code == 422  # what testSetup relies on
    assert client.post("/api/pool/scan", json={}, headers={"X-App-Key": "x" * 32}).status_code == 401


def test_chat_searches_the_web_and_sees_the_saved_entries_only_for_caretick():
    usage, claude, client = make("You saved 2 sheets.")
    body = {"question": "How many sheets today?", "activity": "Room 208 on 2027-01-02: 3 incomplete",
            "history": [{"question": "hi", "answer": "Hello"}], "name": "Priya"}
    assert client.post("/api/pool/chat", json=body, headers={"X-App-Key": KIDS}).status_code == 403
    reply = client.post("/api/pool/chat", json=body, headers={"X-App-Key": CARE})
    assert reply.json() == {"ok": True, "answer": "You saved 2 sheets."}
    options = claude.calls[0][0]
    assert options.tools == ["WebSearch"] and "WebSearch" not in options.disallowed_tools and "WebFetch" in options.disallowed_tools
    assert "Room 208" in claude.prompt and "How many sheets today?" in claude.prompt and "You: Hello" in claude.prompt
    assert usage.events[-1]["app"] == "caretick"
    assert "name is Priya" in claude.prompt and "Tamil" in claude.prompt and options.model == caretick_routes.CHAT_MODEL


def test_the_phone_key_can_only_chat_and_has_a_daily_limit(monkeypatch):
    usage, claude, client = make("Hello.", "Hello again.")
    monkeypatch.setattr(caretick_routes, "CHATS_A_DAY", 1)
    caretick_routes._chats.clear()
    headers = {"X-App-Key": PHONE}
    assert client.get("/api/pool/token", headers=headers).status_code == 403
    assert client.post("/api/pool/scan", json=BODY, headers=headers).status_code == 403
    assert client.post("/api/pool/chat", json={"question": "hi"}, headers=headers).status_code == 200
    assert client.post("/api/pool/chat", json={"question": "hi"}, headers=headers).status_code == 429
    assert usage.events[-1]["app"] == "caretick" and claude.calls[0][0].thinking == {"type": "disabled"}


PAGE = {"image": PHOTO, "forms": ["Operation Notes", "Pain score"]}


def page_answer(**changes):
    return json.dumps({"form": "operation  notes", "empty_fields": [], "nurse_sign": "not_asked", "doctor_sign": "signed",
                       "room": "208", "date": "2026-12-30", "patient": "A", "summary": "s", "readable": True, **changes})


def test_a_page_is_named_after_the_sheet_and_judged():
    usage, claude, client = make(page_answer(), page_answer(form="New Consent", nurse_sign="maybe"))
    assert client.post("/api/pool/page", json=PAGE, headers={"X-App-Key": KIDS}).status_code == 403
    first = client.post("/api/pool/page", json=PAGE, headers={"X-App-Key": CARE}).json()
    assert first["form"] == "Operation Notes" and first["readable"] and first["doctorSign"] == "signed"
    assert not claude.calls[0][1].exists() and usage.events[-1]["app"] == "caretick"
    second = client.post("/api/pool/page", json=PAGE, headers={"X-App-Key": CARE}).json()
    assert second["form"] == "New Consent" and second["readable"] is False
