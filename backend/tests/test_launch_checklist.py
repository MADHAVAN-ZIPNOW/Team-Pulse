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
    added, changed = asyncio.run(book.apply(vals, ["DoseCircle"], [{"product": "dosecircle", "item": 9, "status": "Done"}, {"product": "DoseCircle", "item": 1, "status": "done"}, {"product": "Nope", "item": 2, "status": "Done"}]))
    assert added == ["DoseCircle"] and changed == 2
    sheet = book.tabs[lc.TAB]
    assert sheet[0][1] == "DoseCircle"
    row = {r[0]: r for r in sheet}
    assert row["Logo designed"][1] == "Done" and row["Product name finalized"][1] == "Done" and row["1. Product Foundation"][1] == ""
    done, total = lc.progress(sheet)["DoseCircle"]
    assert done == 2 and total == len(lc.ITEMS)
    added, changed = asyncio.run(book.apply(vals, ["ParentCare"], []))  # a second product is a second column
    assert added == ["ParentCare"] and book.tabs[lc.TAB][0][2] == "ParentCare"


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
