import asyncio
import json

from app.services import azure_ops as ao


class Resp:
    def __init__(self, code=200, text="{}"):
        self.status_code, self.text = code, text


class Http:
    def __init__(self):
        self.sent = []

    async def request(self, method, url, headers=None, json=None, follow_redirects=False, timeout=0):
        self.sent.append((method, url, json))
        return Resp(200, '{"id": 7}')


async def token():
    return "t"


def make(plans):
    http, queue = Http(), list(plans)

    async def ask(prompt):
        return queue.pop(0)
    return ao.AzureOps(http, token, ask, {"Monika": "m@example.com"}), http


def test_it_only_talks_to_the_org_and_blocks_destruction():
    ops, http = make([])
    run = asyncio.run
    assert run(ops.call("GET", "https://evil.example.com/x"))[0] == 0
    assert run(ops.call("DELETE", ao.ORG_URL + "/_apis/projects/abc"))[0] == 0
    assert run(ops.call("DELETE", ao.ORG_URL + "/Lawyer%20AI/_apis/git/repositories/r1"))[0] == 0
    assert run(ops.call("DELETE", ao.ORG_URL + "/Lawyer%20AI/_apis/wit/workitems/5?destroy=true"))[0] == 0
    assert run(ops.call("PATCH", ao.ORG_URL + "/_apis/graph/users/1"))[0] == 0
    assert http.sent == []
    status, _ = run(ops.call("DELETE", "/Lawyer%20AI/_apis/wit/workitems/5"))   # a normal delete goes to the recycle bin
    assert status == 200 and http.sent[0][0] == "DELETE" and "api-version=7.1" in http.sent[0][1]


def test_it_plans_runs_reads_back_and_reports():
    ops, http = make([
        {"calls": [{"method": "POST", "url": ao.ORG_URL + "/HRMS%20Portal/_apis/wit/classificationnodes/iterations", "body": {"name": "Sprint 2"}}], "done": False},
        {"calls": [{"method": "GET", "url": ao.ORG_URL + "/HRMS%20Portal/_apis/wit/classificationnodes/iterations?$depth=1"}], "done": True, "say": "Created Sprint 2 (id 7)."},
    ])
    assert asyncio.run(ops.run("create sprint 2 for HRMS")) == "Created Sprint 2 (id 7)."
    assert [m for m, _u, _b in http.sent] == ["POST", "GET"]


def test_wants_azure_needs_an_action_and_an_object():
    assert ao.wants_azure("create a new sprint 2 for the HRMS project and add that PBI")
    assert ao.wants_azure("how many hours does Monika have in this sprint")
    assert ao.wants_azure("delete the sub-tasks of PBI 2194")
    assert not ao.wants_azure("review DoseCircle")
    assert not ao.wants_azure("hello")


def test_pgstore_reads_a_key_from_the_database_only_once():
    import threading
    from app.services.radar_store import PgStore
    s = PgStore.__new__(PgStore)
    s.table, s._lock, s._cache, s.url, s._conn = "t", threading.Lock(), {}, "", None
    calls = []

    class Cur:
        def fetchone(self):
            return ('{"a": 1}',)

    class Conn:
        def execute(self, sql, params=None):
            calls.append(sql.split()[0])
            return Cur()
    s._run = lambda fn: fn(Conn())
    first = s.get("k")
    first["a"] = 99                       # a caller changing what it read must not change the stored copy
    assert s.get("k") == {"a": 1} and s.get("k") == {"a": 1}
    assert calls == ["SELECT"]
    s.put("k", {"a": 2})
    assert s.get("k") == {"a": 2} and calls == ["SELECT", "INSERT"]
    s.delete("k")
    assert "k" not in s._cache


def test_calendar_intent_and_graph_guard():
    assert ao.wants_calendar("reschedule pr call at 5:30 to 6:00")
    assert ao.wants_calendar("create one 30 min meeting every day at 4:00 for the technical demo")
    assert not ao.wants_calendar("delete the sub-tasks of PBI 2194")
    g = ao.GraphOps(Http(), token, None)
    run = asyncio.run
    assert run(g.call("GET", "https://graph.microsoft.com/v1.0/me/messages"))[0] == 0          # mail is not reachable
    assert run(g.call("GET", "https://graph.microsoft.com/v1.0/users"))[0] == 0
    assert run(g.call("PATCH", "/me/events/abc", {"subject": "x"}))[0] == 200
