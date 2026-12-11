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
