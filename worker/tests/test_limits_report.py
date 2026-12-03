import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import limits_report as lr  # noqa: E402

H = {"Anthropic-Ratelimit-Unified-5h-Utilization": "0.34", "anthropic-ratelimit-unified-5h-reset": "1796000000",
     "anthropic-ratelimit-unified-7d-utilization": "0.1234", "anthropic-ratelimit-unified-7d-reset": "1796400000"}


def test_limits_are_read_from_the_answer_headers():
    got = lr.read_limits(H)
    assert got == {"daily": 34.0, "weekly": 12.3, "reset": 1796400000}      # the weekly reset is the one the sheet shows
    assert lr.read_limits({"content-type": "json"}) is None                  # an answer without limit headers means nothing was read


def test_accounts_are_parsed_and_bad_entries_skipped():
    raw = "Abinaya=sk-ant-1;Monika=sk-ant-2;broken;=nothing;Dhamu=sk-ant-3"
    assert lr.parse_accounts(raw) == [("Abinaya", "sk-ant-1"), ("Monika", "sk-ant-2"), ("Dhamu", "sk-ant-3")]
    assert lr.parse_accounts("") == []


def test_one_item_per_readable_account_and_failures_are_named():
    answers = {"t1": {"daily": 0.0, "weekly": 1.0, "reset": 5}, "t3": {"daily": 100.0, "weekly": 34.0, "reset": 9}}
    items, failed = lr.build_items([("Abinaya", "t1"), ("Monika", "t2"), ("Dhamu", "t3")], "2026-12-03", prober=answers.get)
    assert [i["account"] for i in items] == ["Abinaya", "Dhamu"] and failed == ["Monika"]
    assert items[1] == {"date": "2026-12-03", "account": "Dhamu", "daily": 100.0, "weekly": 34.0, "reset": 9}
    assert "token" not in str(items)                                         # no token ever travels to the sheet


def test_settings_come_from_the_environment_before_the_files(tmp_path):
    f = tmp_path / ".env"
    f.write_text('SHARED_CLAUDE_TOKENS="Abinaya=a"\n# comment\nUSAGE_SHEET_URL=https://x/exec\n', encoding="utf-8")
    cfg = lr.load_settings({"SHARED_CLAUDE_TOKENS": "Monika=m"}, [f])
    assert cfg["SHARED_CLAUDE_TOKENS"] == "Monika=m" and cfg["USAGE_SHEET_URL"] == "https://x/exec"


def test_a_refusing_sheet_is_an_error_not_silence(monkeypatch):
    class Res:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b'{"ok": false, "error": "bad secret"}'
    monkeypatch.setattr(lr.urllib.request, "urlopen", lambda *a, **k: Res())
    try:
        lr.post({"url": "https://x/exec", "secret": "s"}, [])
    except RuntimeError as exc:
        assert "bad secret" in str(exc)
    else:
        raise AssertionError("should have raised")
