import asyncio
import time
from datetime import datetime, timedelta, timezone

from app.services import usage_sheet as us

IST = timezone(timedelta(hours=5, minutes=30))


class FakeLimits:
    def __init__(self, data):
        self.data = data

    async def get(self, http, label, token, force=False):
        return self.data.get(label)


class FakeRes:
    def __init__(self, body, status=200):
        self._b, self.status_code = body, status

    def json(self):
        return self._b


class FakeHttp:
    def __init__(self, body=None, status=200):
        self.calls, self.body, self.status = [], body if body is not None else {"ok": True, "results": []}, status

    async def post(self, url, json=None, **kw):
        self.calls.append((url, json, kw))
        return FakeRes(self.body, self.status)


LIM = {
    "Abinaya": {"fiveHour": {"usedPercent": 102.0, "resetsAt": 1}, "sevenDay": {"usedPercent": 71.0, "resetsAt": 1796400000}},
    "Monika": {"fiveHour": {"usedPercent": 30.0}, "sevenDay": {"usedPercent": 7.0, "resetsAt": 1796500000}},
    "Dhamu": None,                                              # could not be read: left out, not written as zero
}


def make(http=None, hour=17):
    return us.UsageSheet(http or FakeHttp(), FakeLimits(LIM), {"Abinaya": "t1", "Monika": "t2", "Dhamu": "t3"}, "https://script.google.com/x/exec", "sheet-secret", hour, "Asia/Kolkata")


def test_items_hold_percentages_and_the_weekly_reset_only():
    items = us.build_items("2026-12-03", LIM)
    assert items == [{"date": "2026-12-03", "account": "Abinaya", "daily": 102.0, "weekly": 71.0, "reset": 1796400000},
                     {"date": "2026-12-03", "account": "Monika", "daily": 30.0, "weekly": 7.0, "reset": 1796500000}]
    assert "t1" not in str(items)                               # a token never leaves the server


def test_it_fires_once_a_day_after_the_hour():
    s = make()
    at = lambda h, d=3: datetime(2026, 12, d, h, 0, tzinfo=IST)
    assert not s.due(at(16)) and s.due(at(17)) and s.due(at(23))
    s.last_sent = "2026-12-03"
    assert not s.due(at(18)) and s.due(at(17, 4))                 # sent today: no; a new day: yes
    assert not us.UsageSheet(FakeHttp(), FakeLimits(LIM), {}, "https://x", "s").due(at(18))   # no accounts: off
    assert not us.UsageSheet(FakeHttp(), FakeLimits(LIM), {"A": "t"}, "", "s").due(at(18))    # no sheet address: off


def test_send_posts_the_report_and_remembers_the_day():
    http = FakeHttp({"ok": True, "results": [{"account": "Abinaya", "row": 101}]})
    s = make(http)
    out = asyncio.run(s.send(datetime(2026, 12, 3, 17, 5, tzinfo=IST)))
    url, body, kw = http.calls[0]
    assert url.endswith("/exec") and body["secret"] == "sheet-secret" and body["action"] == "limits" and body["dryRun"] is False
    assert [i["account"] for i in body["items"]] == ["Abinaya", "Monika"] and kw["follow_redirects"] is True
    assert s.last_sent == "2026-12-03" and out["accounts"] == ["Abinaya", "Monika"] and out["results"][0]["row"] == 101


def test_a_refusing_sheet_is_an_error_and_is_retried_later():
    s = make(FakeHttp({"ok": False, "error": "bad secret"}))
    try:
        asyncio.run(s.send(datetime(2026, 12, 3, 17, 5, tzinfo=IST)))
    except RuntimeError as exc:
        assert "bad secret" in str(exc)
    else:
        raise AssertionError("should have raised")
    assert s.last_sent == ""                                     # nothing was written, so it is not marked as done
    s._failed_at = time.time()
    assert not s.due(datetime(2026, 12, 3, 18, 0, tzinfo=IST))   # waits a few minutes before trying again


def test_a_dry_run_changes_nothing_and_nothing_readable_is_an_error():
    http = FakeHttp()
    s = make(http)
    asyncio.run(s.send(datetime(2026, 12, 3, 17, 5, tzinfo=IST), dry_run=True))
    assert http.calls[0][1]["dryRun"] is True and s.last_sent == ""
    empty = us.UsageSheet(FakeHttp(), FakeLimits({}), {"A": "t"}, "https://x", "s")
    try:
        asyncio.run(empty.send())
    except RuntimeError as exc:
        assert "no Claude account" in str(exc)
    else:
        raise AssertionError("should have raised")
