import asyncio
import json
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


def call(reply, text="whais your ?"):
    claude = FakeClaude(reply)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(claude=claude, claude_usage=SimpleNamespace(active=None), team_review=None)))
    session = SimpleNamespace(user=SimpleNamespace(email="a@b.c", name="A"), claude_source="own", claude_token=None)
    out = asyncio.run(clarify(ClarifyRequest(question=text), request, get_settings(), session))
    return out, claude


def test_three_options_come_back_and_the_prompt_carries_what_was_typed():
    out, claude = call('Sure: {"options":["What is your name?","What is your purpose?","Which model are you?","a fourth"]}')
    assert out["options"] == ["What is your name?", "What is your purpose?", "Which model are you?"]
    assert "whais your ?" in claude.prompts[0]


def test_when_claude_fails_there_are_no_options_and_the_chat_sends_the_text_as_typed():
    assert call(RuntimeError("down"))[0]["options"] == []
    assert call("not json at all")[0]["options"] == []
