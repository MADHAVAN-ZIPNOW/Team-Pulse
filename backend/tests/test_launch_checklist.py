import asyncio
from types import SimpleNamespace

from app.services import launch_checklist as lc


class FakeBook(lc.Checklist):
    """An in-memory workbook instead of Microsoft Graph."""

    def __init__(self):
        super().__init__(None, None, "https://x.sharepoint.com/f")  # type: ignore[arg-type]
        self.tabs: dict[str, list[list]] = {}
        self._book = "/b"

    async def _call(self, method, path, what, body=None):
        if path.endswith("/worksheets?$select=name"):
            return {"value": [{"name": n} for n in self.tabs]}
        if path.endswith("/worksheets/add"):
            self.tabs[body["name"]] = []
            return {}
        if method == "PATCH" and "/range(address='A1:" in path and "format" not in path:
            name = path.split("worksheets('")[1].split("')")[0].replace("%20", " ")
            self.tabs[name] = body["values"]
            return {}
        if path.endswith("/clear"):
            return {}
        if "usedRange" in path:
            name = path.split("worksheets('")[1].split("')")[0].replace("%20", " ")
            return {"values": self.tabs[name]}
        return {}


def test_first_use_lays_out_each_heading_with_its_items_underneath():
    book = FakeBook()
    vals, fresh = asyncio.run(book.load())
    assert fresh and vals[0] == ["Checklist"] and vals[1][0] == "1. Product Foundation" and vals[2][0] == "Product name finalized"
    assert len(vals) == 1 + len(lc.ITEMS) + len(lc.SECTIONS)
    heads = [r[0] for r in vals if r[0][:2] in {f"{k}." for k in range(1, 9)}]
    assert len(heads) == 8 and len(book.tabs[lc.STAGES_TAB]) == 11


def test_a_new_product_gets_its_own_column_and_ticks_are_counted():
    book = FakeBook()
    vals, _ = asyncio.run(book.load())
    prods: list[str] = []
    added, changed = asyncio.run(book.apply(vals, ["DoseCircle"], [{"product": "dosecircle", "item": 9, "status": "Done"}, {"product": "DoseCircle", "item": 1, "status": "done"}, {"product": "Nope", "item": 2, "status": "Done"}], prods))
    assert added == ["DoseCircle"] and changed == 2
    sheet = book.tabs[lc.TAB]
    assert sheet[0][1] == "" and prods == ["DoseCircle"]  # the top row is never written
    row = {r[0]: r for r in sheet}
    assert row["Logo designed"][1] == "Done" and row["Product name finalized"][1] == "Done" and row["1. Product Foundation"][1] == ""
    done, total = lc.progress(sheet, prods)["DoseCircle"]
    assert done == 2 and total == len(lc.ITEMS)
    added, changed = asyncio.run(book.apply(vals, ["ParentCare"], [], prods))  # a second product is the next column
    assert added == ["ParentCare"] and prods == ["DoseCircle", "ParentCare"] and book.tabs[lc.TAB][0][2] == ""


def test_the_first_flat_layout_is_converted_and_the_ticks_are_kept():
    book = FakeBook()
    book.tabs[lc.TAB] = [["Section", "Item", "DoseCircle"], ["Product Foundation", "Product name finalized", "Done"], ["Branding & Identity", "Logo designed", ""]]
    book.tabs[lc.STAGES_TAB] = lc.STAGES
    vals, laid = asyncio.run(book.load())
    assert laid and vals[0] == ["Checklist", "DoseCircle"] and vals[1][0] == "1. Product Foundation"
    assert {r[0]: r for r in vals}["Product name finalized"][1] == "Done"


def test_claude_answer_is_parsed_even_with_extra_text():
    assert lc.parse('Sure! {"add_products":["A"],"updates":[]} done')["add_products"] == ["A"]
    assert lc.parse("no json") == {}


def test_create_checklist_writes_the_tabs_without_asking_claude(monkeypatch):
    book = FakeBook()
    monkeypatch.setattr(lc, "Checklist", lambda *a, **k: book)
    async def noop(): return None
    book.open_book = noop  # type: ignore[method-assign]
    agent = SimpleNamespace(claude=None)
    out = asyncio.run(lc.run(agent, SimpleNamespace(_http=None, excel_token=None), "u", "create checklist"))
    assert "wrote" in out and len(book.tabs[lc.TAB]) == len(lc.ITEMS) + len(lc.SECTIONS) + 1


def test_formatting_goes_out_as_a_few_batched_requests_not_one_call_per_cell():
    calls = []
    class Rec(FakeBook):
        async def _call(self, method, path, what, body=None):
            calls.append((method, path, body))
            return await super()._call(method, path, what, body)
    book = Rec()
    asyncio.run(book.load())
    batches = [c for c in calls if c[1] == "/$batch"]
    assert batches and all(len(b[2]["requests"]) <= 20 for b in batches)
    assert len(calls) < 25  # was about 100 single calls
    ids = [r["id"] for r in batches[0][2]["requests"]]
    assert batches[0][2]["requests"][1]["dependsOn"] == [ids[0]]  # one after another, so Excel never sees two edits at once


def test_create_checklist_on_an_existing_tab_repairs_its_look(monkeypatch):
    calls = []
    class Rec(FakeBook):
        async def _call(self, method, path, what, body=None):
            calls.append(path)
            return await super()._call(method, path, what, body)
    book = Rec()
    asyncio.run(book.load())
    monkeypatch.setattr(lc, "Checklist", lambda *a, **k: book)
    async def noop(): return None
    book.open_book = noop  # type: ignore[method-assign]
    calls.clear()
    out = asyncio.run(lc.run(SimpleNamespace(claude=None), SimpleNamespace(_http=None, excel_token=None), "u", "fix checklist"))
    assert "re-applied" in out and "/$batch" in calls


def test_a_value_for_a_checklist_item_is_recognised_without_the_word_checklist():
    yes = ["Talkwise product name is Talkwise", "talkwise: tagline is Speak smart", "Talkwise logo is ready", "for Talkwise the domain is talkwise.in", "ParentCare target audience: parents of adults"]
    no = ["What is the product name?", "which ideas are similar to DoseCircle", "hello", "Show me the logo", "status of DoseCircle?", "review the pull request"]
    assert all(lc.looks_like_checklist(t) for t in yes) and not any(lc.looks_like_checklist(t) for t in no)


class _Agent:
    def __init__(self, answer):
        self.claude = SimpleNamespace(run_custom=self._run)
        self.answer, self.prompts = answer, []

    async def _run(self, prompt, options, timeout=0):
        self.prompts.append(prompt)
        return self.answer

    def _options(self, system):
        return None


def _book(monkeypatch):
    book = FakeBook()
    monkeypatch.setattr(lc, "Checklist", lambda *a, **k: book)
    async def noop(): return None
    book.open_book = noop  # type: ignore[method-assign]
    return book


def test_a_value_is_written_at_once_and_shown_with_its_row(monkeypatch):
    book = _book(monkeypatch)
    agent = _Agent('{"add_products":["Talkwise"],"updates":[{"product":"Talkwise","item":1,"value":"Talkwise"}],"ask":""}')
    graph = SimpleNamespace(_http=None, excel_token=None)
    text, proposal = asyncio.run(lc.handle(agent, graph, "u", "Talkwise product name is Talkwise"))
    row = {r[0]: r for r in book.tabs[lc.TAB]}
    assert proposal is None and "I wrote this" in text and "Product name finalized -> Talkwise" in text
    assert row["Product name finalized"][1] == "Talkwise" and "change that to" in text


def test_a_change_after_writing_replaces_the_value_and_sees_the_conversation(monkeypatch):
    book = _book(monkeypatch)
    graph = SimpleNamespace(_http=None, excel_token=None)
    prods: list[str] = []  # the app remembers which column is which product, because the top row stays blank
    asyncio.run(lc.commit(graph, "u", ["Talkwise"], [{"product": "Talkwise", "item": 2, "value": "Old line"}], prods))
    agent = _Agent('{"add_products":[],"updates":[{"product":"Talkwise","item":2,"value":"Speak smart"}],"ask":""}')
    history = [SimpleNamespace(role="assistant", text="Written. 1 cell(s) updated. It is in the 'Launch Checklist' tab")]
    assert lc.continues_checklist(history, "change that to Speak smart") and not lc.continues_checklist(history, "which ideas are similar?")
    text, proposal = asyncio.run(lc.handle(agent, graph, "u", "change that to Speak smart", history, prods))
    assert "Written. 1 cell" in agent.prompts[0] and "Speak smart" in text
    assert {r[0]: r for r in book.tabs[lc.TAB]}["Product tagline / one-line description"][1] == "Speak smart"


def test_when_claude_cannot_tell_the_product_it_asks_instead_of_guessing(monkeypatch):
    _book(monkeypatch)
    agent = _Agent('{"add_products":[],"updates":[],"ask":"Which product is this for: Talkwise or ParentCare?"}')
    text, proposal = asyncio.run(lc.handle(agent, SimpleNamespace(_http=None, excel_token=None), "u", "logo is ready"))
    assert proposal is None and "Which product" in text


def test_a_listed_but_unreadable_tab_is_laid_out_again_instead_of_failing():
    from app.services.graph_teams import GraphError
    class Broken(FakeBook):
        async def _call(self, method, path, what, body=None):
            if "usedRange" in path and lc.TAB.replace(" ", "%20") in path and not self.tabs.get(lc.TAB):
                raise GraphError("The requested resource doesn't exist.", 404)
            return await super()._call(method, path, what, body)
    book = Broken()
    book.tabs[lc.TAB] = []  # listed by Microsoft but cannot be read
    vals, laid = asyncio.run(book.load())
    assert laid and vals[1][0] == "1. Product Foundation" and len(book.tabs[lc.TAB]) == len(vals)
