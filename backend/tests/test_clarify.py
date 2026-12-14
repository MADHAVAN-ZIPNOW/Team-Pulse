import asyncio
from types import SimpleNamespace

from app.config import get_settings
from app.routes.chat_routes import ClarifyRequest, clarify


class FakeClaude:
    def __init__(self, reply):
        self.reply, self.prompts = reply, []

    async def run_custom(self, prompt, options, timeout=0):
        self.prompts.append(prompt)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


class FakeSheets:
    async def digest(self):
        return "Sheet 'Innovative ideas', tab 'Sheet1': 179 rows; columns: Name, Topic, Explainations; people: Dhamu T, Monika Sri B"


def call(reply, text="ideas simmilar to monica projct"):
    claude = FakeClaude(reply)
    state = SimpleNamespace(claude=claude, claude_usage=SimpleNamespace(active=None), team_review=None, sheets=FakeSheets())
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    session = SimpleNamespace(user=SimpleNamespace(email="a@b.c", name="A"), claude_source="own", claude_token=None)
    return asyncio.run(clarify(ClarifyRequest(question=text), request, get_settings(), session)), claude


def test_a_clear_question_comes_back_rewritten_with_the_place_to_look():
    out, claude = call('{"status":"clear","question":"Which ideas in the Innovative ideas sheet are similar to Monika\'s project?","source":"sheet","options":[]}')
    assert out["status"] == "clear" and out["source"] == "sheet" and "Monika" in out["question"] and out["options"] == []
    assert "Dhamu T" in claude.prompts[0] and "ideas simmilar to monica projct" in claude.prompts[0]   # the sheet's people and the typed text are what Claude sees


def test_in_doubt_three_options_come_back():
    out, _ = call('{"status":"doubt","question":"q","source":"sheet","options":["one?","two?","three?","four?"]}')
    assert out["status"] == "doubt" and out["options"] == ["one?", "two?", "three?"] and out["source"] == "sheet"


def test_doubt_without_usable_options_is_treated_as_clear():
    out, _ = call('{"status":"doubt","question":"q","source":"azure","options":["only one"]}')
    assert out["status"] == "clear" and out["options"] == []


def test_when_claude_fails_the_text_is_sent_as_typed_and_nothing_is_searched():
    for bad in (RuntimeError("down"), "not json"):
        out, _ = call(bad)
        assert out == {"status": "clear", "question": "ideas simmilar to monica projct", "source": None, "options": []}


def test_the_conversation_so_far_reaches_claude_so_a_follow_up_is_understood():
    claude = FakeClaude('{"status":"clear","question":"Show only the ideas that match DoseCircle","source":"sheet","options":[]}')
    state = SimpleNamespace(claude=claude, claude_usage=SimpleNamespace(active=None), team_review=None, sheets=FakeSheets())
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    session = SimpleNamespace(user=SimpleNamespace(email="a@b.c", name="A"), claude_source="own", claude_token=None)
    body = ClarifyRequest(question="say only that match", history=[{"role": "user", "text": "ideas similar to monica project"}, {"role": "assistant", "text": "VisitCircle and RehabReminder are similar to DoseCircle"}])
    out = asyncio.run(clarify(body, request, get_settings(), session))
    assert out["source"] == "sheet" and "VisitCircle" in claude.prompts[0] and "follow-up" in claude.prompts[0]


def test_a_greeting_is_answered_instantly_without_claude():
    from app.routes.chat_routes import ask
    claude = FakeClaude("{}")
    state = SimpleNamespace(claude=claude, claude_usage=SimpleNamespace(active=None), team_review=None, sheets=None)
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    from app.schemas.ask import AskRequest
    out = asyncio.run(ask(AskRequest(organization="dteksoftware", question="hii"), request, None, get_settings(), None))
    assert "Hi!" in out.answer and claude.prompts == []


def test_connect_tracker_saves_the_link_and_a_question_reads_it():
    from app.routes import chat_routes
    from app.routes.chat_routes import ask
    from app.schemas.ask import AskRequest
    saved = {}
    auto = SimpleNamespace(set_excel=lambda owner, url: saved.update(o=owner, u=url), excel=lambda owner: saved.get("u", ""))
    state = SimpleNamespace(claude=FakeClaude("{}"), claude_usage=SimpleNamespace(active=None), team_review=None, sheets=None, auto=auto)
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    session = SimpleNamespace(user=SimpleNamespace(email="a@b.c", name="A", object_id="oid"), claude_source="own", claude_token=None)
    url = "https://x.sharepoint.com/:x:/r/personal/a/_layouts/15/Doc.aspx?file=Discussion_Tracker.xlsx"
    out = asyncio.run(ask(AskRequest(organization="o", question="connect tracker " + url), request, None, get_settings(), session))
    assert "Connected" in out.answer and saved["u"] == url and saved["o"] == "oid"
    assert chat_routes.TRACKER_WORDS.search("what decisions came from the discussion tracker")


def test_add_to_tracker_without_a_saved_link_says_how_to_connect(monkeypatch):
    monkeypatch.delenv("DISCUSSION_TRACKER_URL", raising=False)
    from app.routes.chat_routes import ask
    from app.schemas.ask import AskRequest
    auto = SimpleNamespace(excel=lambda owner: "")
    state = SimpleNamespace(claude=FakeClaude("{}"), claude_usage=SimpleNamespace(active=None), team_review=None, sheets=None, auto=auto, meetings=SimpleNamespace())
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    session = SimpleNamespace(user=SimpleNamespace(email="a@b.c", name="A", object_id="oid"), claude_source="own", claude_token=None)
    out = asyncio.run(ask(AskRequest(organization="o", question="add to tracker: Monika sends the spec by Friday"), request, None, get_settings(), session))
    assert "connect tracker" in out.answer


def test_a_statement_understood_as_a_checklist_update_goes_to_the_checklist(monkeypatch):
    from app.routes import chat_routes
    from app.schemas.ask import AskRequest
    seen = {}
    async def fake(request, session, note, history=None):
        seen["note"] = note
        return "ok"
    monkeypatch.setattr(chat_routes, "checklist_chat", fake)
    state = SimpleNamespace(claude=FakeClaude("{}"), claude_usage=SimpleNamespace(active=None), team_review=None, sheets=None, auto=SimpleNamespace())
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    session = SimpleNamespace(user=SimpleNamespace(email="a@b.c", name="A", object_id="o"), claude_source="own", claude_token=None)
    out = asyncio.run(chat_routes.ask(AskRequest(organization="o", question="dosecircle logo is ready now", source="checklist"), request, None, get_settings(), session))
    assert out.answer == "ok" and seen["note"] == "dosecircle logo is ready now"


def test_a_sheet_question_is_answered_without_starting_the_azure_assistant(monkeypatch):
    from app.routes import chat_routes
    from app.schemas.ask import AskRequest
    got = {}
    async def quick(service, settings, body, context_text, token):
        got["ctx"] = context_text
        return "VisitCircle is similar."
    monkeypatch.setattr(chat_routes, "_quick_answer", quick)
    monkeypatch.setattr(chat_routes, "build_azure_server", lambda *a, **k: (_ for _ in ()).throw(AssertionError("Azure assistant must not start")))
    class Sheets(FakeSheets):
        async def context(self, q):
            return "Idea | Owner"
    state = SimpleNamespace(claude=FakeClaude("{}"), claude_usage=SimpleNamespace(active=None), team_review=None, sheets=Sheets(), auto=None)
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    session = SimpleNamespace(user=SimpleNamespace(email="a@b.c", name="A", object_id="o"), claude_source="own", claude_token="t")
    out = asyncio.run(chat_routes.ask(AskRequest(organization="o", question="ideas similar to DoseCircle", source="sheet"), request, None, get_settings(), session))
    assert out.answer == "VisitCircle is similar."


def test_a_claude_usage_question_is_answered_from_live_usage_not_from_azure(monkeypatch):
    from app.config import get_settings as gs
    from app.routes import chat_routes
    from app.schemas.ask import AskRequest
    from app.services.claude_usage import ClaudeUsage
    monkeypatch.setenv("ADMIN_EMAILS", "a@b.c")
    gs.cache_clear()
    got = {}
    async def quick(service, settings, body, context_text, token):
        got["ctx"] = context_text
        return "Happy Pages is 100%."
    monkeypatch.setattr(chat_routes, "_quick_answer", quick)
    monkeypatch.setattr(chat_routes, "build_azure_server", lambda *a, **k: (_ for _ in ()).throw(AssertionError("Azure assistant must not start")))
    tokens = {"Abi": "sk-ant-" + "a" * 30}
    usage = ClaudeUsage(["Abi"], "Abi", tokens)
    usage.record_event({"feature": "Happy Pages", "app": "kids", "token": tokens["Abi"], "ok": True, "input": 10, "output": 10})
    state = SimpleNamespace(claude=FakeClaude("{}"), claude_usage=usage, switcher=SimpleNamespace(percent=90), claude_limits=None, team_review=None, sheets=None, auto=None)
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    session = SimpleNamespace(user=SimpleNamespace(email="a@b.c", name="A", object_id="o"), claude_source="own", claude_token="t")
    out = asyncio.run(chat_routes.ask(AskRequest(organization="o", question="how much is each app using Claude"), request, None, gs(), session))
    assert out.answer == "Happy Pages is 100%." and "<claude_usage>" in got["ctx"] and "Happy Pages: 100.0% of tokens" in got["ctx"]
    gs.cache_clear()
