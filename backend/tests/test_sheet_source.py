import asyncio
import io

import httpx
from openpyxl import Workbook

from app.services.sheet_source import SheetSource, sheet_id

URL = "https://docs.google.com/spreadsheets/d/TESTSHEETIDTESTSHEETID123456/edit?gid=0"


def xlsx() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Staff"
    ws.append(["Name", "Role", "Salary"])
    ws.append(["Monika", "Developer", 50000])
    ws.append(["Abinaya", "Developer", 52000])
    ws2 = wb.create_sheet("Empty")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def make(tmp_path, handler):
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return SheetSource(http, str(tmp_path / "sheets.json"), [("Team sheet", URL)])


def test_sheet_id_and_default_is_saved(tmp_path):
    assert sheet_id(URL) == "TESTSHEETIDTESTSHEETID123456"
    s = make(tmp_path, lambda r: httpx.Response(200))
    assert len(s.items) == 1 and (tmp_path / "sheets.json").exists()


def test_reads_every_tab_and_gives_the_text_to_the_chat(tmp_path):
    s = make(tmp_path, lambda r: httpx.Response(200, content=xlsx(), headers={"content-type": "application/vnd.openxmlformats"}))
    text = asyncio.run(s.context("how much does Abinaya earn"))
    assert "tab 'Staff'" in text and "Abinaya | Developer | 52000" in text


def test_private_sheet_is_reported_not_guessed(tmp_path):
    s = make(tmp_path, lambda r: httpx.Response(401, text="<html>sign in</html>", headers={"content-type": "text/html"}))
    text = asyncio.run(s.context("anything"))
    assert "private" in text and "Anyone with the link" in text
    assert asyncio.run(s.status())[0]["error"]


def test_add_and_remove(tmp_path):
    s = make(tmp_path, lambda r: httpx.Response(200))
    s.add("https://docs.google.com/spreadsheets/d/AAAAAAAAAAAAAAAAAAAAAAAA/edit", "Leaves")
    assert len(s.items) == 2 and s.remove("leaves") == 1
    try:
        s.add("https://example.com/x")
        assert False
    except ValueError:
        pass


def test_an_unwritable_folder_never_stops_startup(tmp_path):
    blocker = tmp_path / "file-not-folder"
    blocker.write_text("x")
    s = SheetSource(httpx.AsyncClient(), str(blocker / "sheets.json"), [("Team sheet", URL)])   # the folder cannot be created
    assert len(s.items) == 1
