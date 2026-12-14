from types import SimpleNamespace

import pytest

from app.services import connected_context as cc
from app.services import launch_sheet as ls
from app.services.claude_usage import ClaudeUsage

GRID = [
    ["Checklist", "", ""],
    ["Product name finalized", "Happy Pages", "Dhisai"],
    ["Product tagline", "Every book comes alive", ""],
    ["Logo designed", "", "Compass arrow"],
]
TOKENS = {"Abi": "sk-ant-" + "a" * 30, "Mon": "sk-ant-" + "m" * 30}


@pytest.fixture(autouse=True)
def cache():
    ls._cache.update(t=0.0, keys=[], products=[])
    yield
    ls._cache.update(t=0.0, keys=[], products=[])


def test_each_source_is_recognised_only_when_the_question_is_about_it():
    assert cc.wants_usage("how much is Happy Pages using Claude") and cc.wants_usage("which claude account is active")
    assert not cc.wants_usage("show open pull requests") and not cc.wants_usage("what is the weather")
    assert cc.wants_automation("what is the farmer app status") and cc.wants_automation("is the worker running")
    assert not cc.wants_automation("create a work item for login")
    assert cc.wants_checklist("show the launch checklist")
    assert not cc.wants_checklist("list my pull requests")
    ls._cache.update(products=["Dhisai"], keys=["Brand colors selected"])
    assert cc.wants_checklist("what did we write for Dhisai")


def test_the_checklist_is_shown_cell_by_cell_with_blanks_and_progress():
    text = cc.render_checklist(ls.Sheet(GRID))
    assert "Products (columns): Happy Pages, Dhisai" in text
    assert "row 3 [] Product tagline -> Happy Pages: Every book comes alive; Dhisai: (blank)" in text
    assert "row 4 [] Logo designed -> Happy Pages: (blank); Dhisai: Compass arrow" in text
    assert "Progress: Happy Pages: 1 of 2 filled; Dhisai: 1 of 2 filled" in text


def test_usage_text_has_the_active_account_apps_and_shares():
    usage = ClaudeUsage(list(TOKENS), "Abi", TOKENS)
    usage.record_event({"feature": "Happy Pages", "app": "kids", "token": TOKENS["Abi"], "ok": True, "input": 300, "output": 100})
    usage.record_event({"feature": "PR Assistant", "token": TOKENS["Abi"], "ok": True, "input": 100, "output": 100})
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(claude_usage=usage, switcher=SimpleNamespace(percent=90), claude_limits=None)))
    text = cc.render_usage(req, SimpleNamespace(pool_apps=(("kids", "Happy Pages", "k" * 30),)))
    assert "Account in use now" in text and ": Abi." in text.split("Automatic")[0] and "at 90%" in text
    assert "Happy Pages: 66.7% of tokens" in text and "Team Pulse: 33.3% of tokens" in text and "- Mon:" in text
