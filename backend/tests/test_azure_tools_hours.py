"""search_work_items returns hours and per-person totals (so 'total work hours in Sprint 4' can be answered from real data)."""
import asyncio

from app.claude.azure_tools import build_tools


class FakeClient:
    def __init__(self):
        self.wiql = None

    async def query_work_item_ids(self, org, project, wiql, top):
        self.wiql = wiql
        return [1, 2, 3]

    async def get_work_items(self, org, ids, fields):
        assert "Microsoft.VSTS.Scheduling.CompletedWork" in fields
        who = {"displayName": "Madhavan V"}
        sch = "Microsoft.VSTS.Scheduling."
        return [{"id": 1, "fields": {"System.WorkItemType": "Task", "System.State": "Done", "System.Title": "a", "System.AssignedTo": who, sch + "OriginalEstimate": 4, sch + "CompletedWork": 3.5, sch + "RemainingWork": 0}},
                {"id": 2, "fields": {"System.WorkItemType": "Task", "System.State": "Active", "System.Title": "b", "System.AssignedTo": who, sch + "CompletedWork": 2}},
                {"id": 3, "fields": {"System.WorkItemType": "Product Backlog Item", "System.State": "New", "System.Title": "c", "System.AssignedTo": who}}]


def test_search_reports_hours_and_totals_and_honest_gaps():
    c = FakeClient()
    tool = next(t for t in build_tools(c, "org", "Lawyer AI", None) if t.name == "search_work_items")
    out = asyncio.run(tool.handler({"assigned_to": "Madhavan", "iteration": "Lawyer AI\Sprint 4", "state": "ANY"}))["content"][0]["text"]
    assert "UNDER 'Lawyer AI\Sprint 4'" in c.wiql and "System.State" not in c.wiql
    assert "completed 3.5h" in out and "no hours set" in out
    assert "Madhavan V: estimate 4h, completed 5.5h, remaining 0h (2 of 3 items have hours)" in out


def test_project_can_be_given_per_call_when_none_is_selected():
    c = FakeClient()
    tool = next(t for t in build_tools(c, "org", "", None) if t.name == "search_work_items")      # no default project in the session
    assert "project" in tool.input_schema["properties"]
    out = asyncio.run(tool.handler({"project": "Lawyer AI", "assigned_to": "Madhavan", "iteration": r"Lawyer AI\Sprint 4", "state": "ANY"}))
    assert not out.get("is_error") and "HOURS TOTALS" in out["content"][0]["text"]
    bad = asyncio.run(tool.handler({"assigned_to": "Madhavan"}))
    assert bad.get("is_error") and "project" in bad["content"][0]["text"].lower()
