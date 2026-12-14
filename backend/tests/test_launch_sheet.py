import json

import pytest

from app.services import launch_sheet as ls

GRID = [
    ["Checklist", "", ""],
    ["1. Product Foundation", "", ""],
    ["Product name finalized", "Talkwise", "DoseCircle"],
    ["Product tagline", "Talk smart", ""],
    ["2. Branding", "", ""],
    ["Logo designed", "", "Done"],
]


class FakeScript:
    """Stands in for the Google script: keeps a grid, refuses a cell whose column A differs from expectKey."""
    grid = [r[:] for r in GRID]
    sent = []

    def __init__(self, *a, **k):
        pass

    async def call(self, action, **data):
        if action == "read":
            return {"ok": True, "values": [r[:] for r in FakeScript.grid]}
        FakeScript.sent = data["cells"]
        out = []
        for c in data["cells"]:
            key = FakeScript.grid[c["row"] - 1][0]
            if c.get("expectKey") is not None and key.strip().lower() != c["expectKey"].strip().lower():
                raise ls.SheetError(f'Row {c["row"]} holds "{key}", not "{c["expectKey"]}". Nothing was written.')
        for c in data["cells"]:
            row = FakeScript.grid[c["row"] - 1]
            row += [""] * (c["col"] - len(row))
            row[c["col"] - 1] = str(c["value"])
            out.append({"row": c["row"], "col": c["col"], "value": row[c["col"] - 1]})
        return {"ok": True, "written": out}

    async def read(self):
        sheet = ls.Sheet((await self.call("read"))["values"])
        return sheet

    async def write(self, cells):
        return (await self.call("write", cells=cells))["written"]


@pytest.fixture(autouse=True)
def fake(monkeypatch):
    FakeScript.grid = [r[:] for r in GRID]
    FakeScript.sent = []
    monkeypatch.setattr(ls, "Script", FakeScript)


def test_reads_keys_products_and_skips_headings():
    s = ls.Sheet(GRID)
    assert s.name_row == 3
    assert s.products == {"Talkwise": 2, "DoseCircle": 3}
    assert [(r, k) for r, k, _ in s.items] == [(3, "Product name finalized"), (4, "Product tagline"), (6, "Logo designed")]
    assert s.items[2][2] == "2. Branding"


async def test_value_goes_to_the_exact_row_and_column():
    msg = await ls.commit([], [{"product": "DoseCircle", "item": 4, "value": "Take it right"}])
    assert FakeScript.grid[3][2] == "Take it right" and FakeScript.grid[3][1] == "Talk smart"
    assert FakeScript.sent == [{"row": 4, "col": 3, "expectKey": "Product tagline", "value": "Take it right"}]
    assert "Written and checked" in msg


async def test_a_wrong_row_is_refused_and_nothing_is_written():
    FakeScript.grid[5][0] = "Something else"           # the sheet changed under us
    sheet = ls.Sheet(GRID)                              # but we planned from the old picture
    with pytest.raises(ls.SheetError):
        await ls.commit([], [{"product": "Talkwise", "item": 6, "value": "Done"}, {"product": "Talkwise", "item": 4, "value": "X"}], sheet)
    assert FakeScript.grid[3][1] == "Talk smart"


async def test_new_product_gets_the_next_free_column_and_its_name_beside_the_name_key():
    await ls.commit(["ParentCare"], [{"product": "ParentCare", "item": 6, "value": "Done"}])
    assert FakeScript.grid[2][3] == "ParentCare" and FakeScript.grid[5][3] == "Done"


async def test_renaming_a_product_writes_the_name_cell_of_its_own_column():
    await ls.commit([], [{"product": "Talkwise", "item": 3, "value": "Talkwise Pro"}])
    assert FakeScript.grid[2][1] == "Talkwise Pro" and FakeScript.grid[2][2] == "DoseCircle"
    assert "Talkwise Pro" in ls.Sheet(FakeScript.grid).products


class Claude:
    def __init__(self, answer):
        self.answer = answer

    async def run_custom(self, prompt, options, timeout=0):
        self.prompt = prompt
        return self.answer


class Agent:
    def __init__(self, answer):
        self.claude = Claude(answer)

    def _options(self, system):
        return system


async def test_chat_note_is_planned_from_the_real_keys_and_written():
    agent = Agent(json.dumps({"add_products": [], "updates": [{"product": "DoseCircle", "item": 4, "value": "Meds on time"}], "ask": ""}))
    text, proposal = await ls.handle(agent, "DoseCircle tagline is Meds on time")
    assert "4: 1. Product Foundation / Product tagline" in agent.claude.prompt
    assert FakeScript.grid[3][2] == "Meds on time" and proposal is None and "I wrote this" in text


async def test_a_row_number_that_is_not_a_key_is_dropped():
    agent = Agent(json.dumps({"add_products": [], "updates": [{"product": "DoseCircle", "item": 2, "value": "x"}], "ask": ""}))
    text, _ = await ls.handle(agent, "DoseCircle foundation is x")
    assert "nothing was written" in text and FakeScript.sent == []


# ---- the same exact-cell rules against the SharePoint Excel (Microsoft Graph) ----
import re as _re


class _NotFound(Exception):
    status_code = 404


class FakeBook:
    def __init__(self, grid):
        self.grid, self.calls = grid, []

    async def open_book(self):
        pass

    def _sheet(self, name):
        return f"/sheet/{name}"

    async def _batch(self, reqs):
        self.calls += [("look", u) for _m, u, _b in reqs]

    async def _call(self, method, path, what, body=None):
        m = _re.search(r"range\(address='([A-Z]+)(\d*)(?::([A-Z]+)(\d+))?'\)", path)
        if method == "GET" and m:
            if m.group(3):   # the whole block
                return {"text": [r[:] + [""] * (40 - len(r)) for r in self.grid]}
            c = ord(m.group(1)) - 64
            return {"text": [[(self.grid[int(m.group(2)) - 1] + [""] * 40)[c - 1]]]}
        if method == "PATCH" and m and body and "values" in body:
            r, c = int(m.group(2)), ord(m.group(1)) - 64
            row = self.grid[r - 1]
            row += [""] * (c - len(row))
            row[c - 1] = body["values"][0][0]
            self.calls.append(("write", m.group(1) + m.group(2)))
        return {}


def _excel(grid):
    x = ls.Excel.__new__(ls.Excel)
    x.book, x.tab, x._open = FakeBook(grid), "Launch Checklist", True
    return x


BLANK_TOP = [[""] * 3] + [r[:] for r in GRID[1:]]   # the person's rule: the top row stays empty


async def test_excel_reads_the_tab_with_an_empty_top_row_and_writes_the_exact_cell():
    x = _excel([r[:] for r in BLANK_TOP])
    sheet = await x.read()
    assert sheet.products == {"Talkwise": 2, "DoseCircle": 3}
    msg = await ls.commit([], [{"product": "Talkwise", "item": 6, "value": "Done"}], sheet, x)
    assert x.book.grid[5][1] == "Done" and x.book.grid[3][1] == "Talk smart" and x.book.grid[0] == [""] * 3
    assert [c for c in x.book.calls if c[0] == "write"] == [("write", "B6")] and "Written and checked" in msg


async def test_excel_refuses_a_row_whose_key_changed():
    x = _excel([r[:] for r in BLANK_TOP])
    stale = await x.read()
    x.book.grid[5][0] = "Another key"
    with pytest.raises(ls.SheetError):
        await ls.commit([], [{"product": "Talkwise", "item": 6, "value": "Done"}], stale, x)
    assert x.book.grid[5][1] == ""


async def test_excel_with_a_missing_tab_says_so():
    x = _excel([])

    async def boom(*a, **k):
        raise _NotFound()
    x.book._call = boom
    with pytest.raises(ls.SheetError, match="no tab named"):
        await x.read()


# ---- a long pasted document is read in parts and every value is kept whole ----
def test_parts_cut_a_long_text_at_blank_lines():
    text = "\n\n".join(f"Paragraph {i} " + "x" * 800 for i in range(20))
    parts = ls._parts(text, size=3000)
    assert len(parts) > 3 and all(len(p) <= 3200 for p in parts) and "".join(parts).count("Paragraph") == 20


class Claude2:
    """Answers each part of a long message: part 1 names the product, later parts only give values."""
    def __init__(self):
        self.prompts = []

    async def run_custom(self, prompt, options, timeout=0):
        self.prompts.append(prompt)
        if len(self.prompts) == 1:
            return json.dumps({"add_products": [], "updates": [{"product": "DoseCircle", "item": 4, "value": "Meds on time"}], "ask": ""})
        return json.dumps({"add_products": [], "updates": [{"product": "DoseCircle", "item": 6, "value": "L" * 3000}], "ask": ""})


async def test_a_long_message_is_planned_in_parts_with_the_same_product_and_full_values():
    agent = Agent("")
    agent.claude = Claude2()
    note = "1. Product foundation\nDoseCircle tagline is Meds on time\n\n" + "\n\n".join("2. Branding\n" + "y" * 900 for _ in range(8))
    text, _ = await ls.handle(agent, note)
    assert len(agent.claude.prompts) > 1
    assert "part 2 of" in agent.claude.prompts[1] and "DoseCircle" in agent.claude.prompts[1]
    assert FakeScript.grid[5][2] == "L" * 3000 and FakeScript.grid[3][2] == "Meds on time"
    assert "I wrote this" in text and "L" * 100 not in text


# ---- "Product tagline" is an ordinary item, and "which rows are blank?" is answered from the sheet ----
THREE = [
    ["Checklist", "", "", "", ""],
    ["1. Product foundation", "", "", "", ""],
    ["Product name finalized", "Iyampal", "Happy Pages", "Dhisai", ""],
    ["Product tagline", "Learn", "Every book", "Find power", ""],
    ["Product category defined", "", "", "Maps", ""],
    ["2. Branding", "", "", "", ""],
    ["Logo designed", "", "Done", "", ""],
    ["Brand colors selected", "", "", "", ""],
    ["Domain name finalized", "n/a", "n/a", "n/a", ""],
]


def test_only_the_name_key_is_the_name_row_and_tagline_counts_as_an_item():
    s = ls.Sheet(THREE)
    assert s.name_row == 3 and s.products == {"Iyampal": 2, "Happy Pages": 3, "Dhisai": 4}
    assert s.progress() == {"Iyampal": (1, 4), "Happy Pages": (2, 4), "Dhisai": (2, 4)}   # tagline, category, logo, colours are the 4 items; n/a rows leave the total


def test_gaps_are_read_from_the_real_sheet():
    assert ls.asks_gaps("all three columns which row left c? blank") and ls.asks_gaps("which rows are still empty in the checklist")
    assert not ls.asks_gaps("Dhisai logo is compass arrow") and not ls.asks_gaps("what is the weather")
    text = ls.gaps_report(ls.Sheet(THREE), "all three columns which row left blank")
    assert "Blank in all 3 columns: 1 row(s)" in text and "row 8: Brand colors selected" in text   # only colours is empty everywhere
    assert "Dhisai: 2 blank of 4" in text and "Domain name" not in text                           # n/a rows are not gaps
    one = ls.gaps_report(ls.Sheet(THREE), "what is left blank for Dhisai")
    assert "row 7: Logo designed" in one and "Iyampal" not in one and "Happy Pages" not in one


async def test_a_gaps_question_is_answered_without_claude_or_writing(monkeypatch):
    FakeScript.grid = [r[:] for r in THREE]
    text, proposal = await ls.handle(object(), "all three columns which row left blank?")
    assert proposal is None and "Blank in all 3 columns" in text and FakeScript.sent == []
