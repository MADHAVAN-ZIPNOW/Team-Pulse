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
        if "usedRange" in path:
            name = path.split("worksheets('")[1].split("')")[0].replace("%20", " ")
            return {"values": self.tabs[name]}
        return {}


def test_first_use_creates_both_tabs_with_every_item():
    book = FakeBook()
    vals, fresh = asyncio.run(book.load())
    assert fresh and len(vals) == len(lc.ITEMS) + 1 and vals[1] == ["Product Foundation", "Product name finalized"]
    assert len(book.tabs[lc.STAGES_TAB]) == 11


def test_a_new_product_gets_its_own_column_and_ticks_are_counted():
    book = FakeBook()
    vals, _ = asyncio.run(book.load())
    added, changed = asyncio.run(book.apply(vals, ["DoseCircle"], [{"product": "dosecircle", "item": 9, "status": "Done"}, {"product": "DoseCircle", "item": 1, "status": "done"}, {"product": "Nope", "item": 2, "status": "Done"}]))
    assert added == ["DoseCircle"] and changed == 2
    assert book.tabs[lc.TAB][0][2] == "DoseCircle" and book.tabs[lc.TAB][9][2] == "Done"
    done, total = lc.progress(book.tabs[lc.TAB])["DoseCircle"]
    assert done == 2 and total == len(lc.ITEMS)
    added, changed = asyncio.run(book.apply(vals, ["ParentCare"], []))  # a second product is a second column
    assert added == ["ParentCare"] and book.tabs[lc.TAB][0][3] == "ParentCare"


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
    assert "wrote" in out and len(book.tabs[lc.TAB]) == len(lc.ITEMS) + 1
