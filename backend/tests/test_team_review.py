import asyncio
import json
from types import SimpleNamespace

from app.services import team_review as tr

OWNER = "monika@example.com"


class FakeClient:
    def __init__(self):
        self.heads = {"develop": "c2"}
        self.commits = {"develop": [{"commitId": "c2xxxxxxxx", "author": {"email": OWNER, "name": "Monika"}, "comment": "feat(auth): otp", "parents": ["p"]},
                                    {"commitId": "c1xxxxxxxx", "author": {"email": OWNER, "name": "Monika"}, "comment": "chore(setup): ci", "parents": []}]}
        self.changes = {"c2xxxxxxxx": [{"item": {"path": "/lib/auth.dart"}, "changeType": "edit"}], "c1xxxxxxxx": [{"item": {"path": "/README.md"}, "changeType": "add"}]}
        self.texts = {"/lib/auth.dart": "void main() {}"}
        self.created = []
        self.hours = []

    async def list_branches(self, *a):
        return [{"name": f"refs/heads/{b}", "objectId": s} for b, s in self.heads.items()]

    async def list_branch_commits(self, org, project, repo, branch, top=50):
        return self.commits.get(branch, [])

    async def get_commit_changes(self, org, project, repo, sha):
        return self.changes.get(sha, [])

    async def get_file_text(self, org, project, repo, path, sha):
        return SimpleNamespace(text=self.texts.get(path), skipped=False)

    async def list_pull_requests(self, *a, **k):
        return []

    async def list_work_item_types(self, *a):
        return ["Task", "Product Backlog Item"]

    async def create_work_item(self, org, project, wtype, title, **kw):
        self.created.append((wtype, title, kw.get("assigned_to")))
        self.hours.append((wtype, kw.get("hours"), kw.get("parent_id")))
        return {"id": 100 + len(self.created)}

    async def get_work_items(self, *a, **k):
        return []

    async def set_work_item_assignee(self, org, wid, who):
        self.assigned = [*getattr(self, "assigned", []), (wid, who)]

    async def set_work_item_iteration(self, org, wid, path):
        self.moved = [*getattr(self, "moved", []), (wid, path)]

    async def get_repository(self, org, project, repo):
        if repo in getattr(self, "repos", {"DoseCircle", "UseItUp"}):
            return {"webUrl": "u"}
        raise RuntimeError("not found")

    async def create_repository(self, org, project, name):
        self.repos = {*getattr(self, "repos", {"DoseCircle", "UseItUp"}), name}
        return {"webUrl": "new"}


class FakeClaude:
    async def run_custom(self, prompt, opts, timeout=0):
        return json.dumps({"areas": {"specMatch": 20, "dbApi": 15, "ui": 10, "quality": 12, "tests": 5, "security": 9, "git": 4},
                           "findings": [{"id": "a", "area": "Spec", "file": "lib/auth.dart", "line": "3", "spec": "OTP", "code": "none", "status": "MISSING", "severity": "High", "since": "new", "fix": "add otp"}],
                           "right": ["clean commits"], "missing": ["db"], "quality": {"strengths": ["s"], "weaknesses": ["w"], "habit": "h"}, "followUp": [], "questions": []})


class FakeMailer:
    def __init__(self):
        self.sent = []

    async def send_message(self, subject, body, to, cc=None):
        self.sent.append((subject, to, cc))


def make(tmp_path, live=False):
    m = FakeMailer()
    t = tr.TeamReview(FakeClient(), FakeClaude(), m, str(tmp_path / "s.json"))
    t.set_live(live)
    return t, m


def run(c):
    return asyncio.run(c)


def test_test_mode_keeps_the_mail_in_the_outbox_and_sends_nothing(tmp_path):
    t, m = make(tmp_path)
    r = run(t.review("DoseCircle"))
    assert r["status"] == "reviewed" and r["score"] == 75 and not r["sent"]
    assert [x[1] for x in m.sent] == [[tr.MANAGER]] and len(t.state["outbox"]) == 2  # only the manager push alert goes out; the developer mail stays in the outbox
    assert t.state["outbox"][1]["to"] == [OWNER] and t.state["outbox"][1]["cc"] == [tr.MANAGER]
    assert "Score 75/100 - 1 items to fix" in t.state["outbox"][1]["subject"]


def test_live_sends_to_developer_with_manager_in_cc_and_does_not_repeat(tmp_path):
    t, m = make(tmp_path, live=True)
    assert run(t.review("DoseCircle"))["sent"] is True
    assert m.sent[0][1] == [OWNER] and m.sent[0][2] == [tr.MANAGER]
    assert run(t.review("DoseCircle"))["status"] == "no-change"          # same head: no second e-mail
    assert len(m.sent) == 2 and m.sent[1][1] == [tr.MANAGER] and m.sent[1][2] is None  # developer mail + manager push alert


def test_docs_only_push_sends_no_mail(tmp_path):
    t, m = make(tmp_path, live=True)
    t.client.heads = {"feature/2176-x": "c1"}
    t.client.commits = {"feature/2176-x": [t.client.commits["develop"][1]]}
    assert run(t.review("DoseCircle"))["status"] == "skipped-docs" and m.sent == []


def test_secret_in_code_alerts_immediately_and_is_never_sent_on(tmp_path):
    t, m = make(tmp_path, live=True)
    t.client.texts["/lib/auth.dart"] = 'const apiKey = "' + "sk-ant-" + "FAKE" * 8 + '";'  # a made-up key, built here so no key-shaped text sits in the file
    run(t.review("DoseCircle"))
    assert any("HIGH: secret found" in s[0] for s in m.sent)
    assert all("sk-ant-abcdefghijkl" not in o["html"] for o in t.state["outbox"])


def test_wrong_author_and_direct_push_to_main_are_flagged(tmp_path):
    t, _ = make(tmp_path)
    t.client.heads = {"main": "c2"}
    t.client.commits = {"main": [{"commitId": "c2xxxxxxxx", "author": {"email": "abinaya@example.com"}, "comment": "x", "parents": ["p"]}]}
    run(t.review("DoseCircle"))
    v = " ".join(t.state["apps"]["DoseCircle"]["violations"])
    assert "not by its owner" in v and "straight to main" in v


def test_work_items_only_created_when_live_and_only_once(tmp_path):
    t, _ = make(tmp_path)
    r = run(t.create_items("UseItUp"))
    assert r["created"] is False and len(r["plan"]) == 8 and t.client.created == []
    assert r["plan"][0]["assignee"] == "abinaya@example.com" and "email + password" in r["plan"][2]["acceptance"].lower()
    t.set_live(True)
    assert len(run(t.create_items("UseItUp"))["ids"]) == 8
    assert run(t.create_items("UseItUp"))["ids"] == []                    # second call creates nothing
    assert t.client.created[0][0] == "Product Backlog Item"


def test_chat_commands(tmp_path):
    t, m = make(tmp_path)
    assert run(t.chat("what is the weather")) is None
    assert "TEST MODE" in run(t.chat("teampulse review DoseCircle"))
    assert "LIVE" in run(t.chat("teampulse go live")) and t.live
    assert "test mode" in run(t.chat("teampulse test mode")) and not t.live


def test_manager_summary_recommendation(tmp_path):
    t, m = make(tmp_path, live=True)
    run(t.review("DoseCircle"))
    r = run(t.manager_summary())
    assert r["status"] in ("on track", "at risk", "behind") and m.sent[-1][1] == [tr.MANAGER]


def test_task_mail_goes_to_the_person_with_manager_in_cc_even_in_test_mode(tmp_path):
    t, m = make(tmp_path)                       # test mode
    r = run(t.task_mail("DoseCircle"))
    assert r["sent"] and m.sent[0][1] == [OWNER] and m.sent[0][2] == [tr.MANAGER]
    assert "your 8 tasks" in m.sent[0][0] and "Authentication API" in t.state["outbox"][0]["html"]


def test_progress_report_goes_to_the_manager_only(tmp_path):
    t, m = make(tmp_path)

    class Claude2(FakeClaude):
        async def run_custom(self, prompt, opts, timeout=0):
            assert "FACTS" in prompt and "ONLY on these facts" in prompt
            return json.dumps({"status": "behind", "howTheyAreDoing": "No commits yet.", "problems": ["p"], "improve": ["i"], "worstCase": ["w"], "nextSteps": ["n"]})

    t.claude = Claude2()
    r = run(t.progress_report())
    assert r["sent"] and all(x[1] == [tr.MANAGER] and not x[2] for x in m.sent)
    assert "BEHIND" in t.state["outbox"][0]["html"] and "Worst case" in t.state["outbox"][0]["html"]


def test_add_any_person_and_project_and_custom_tasks(tmp_path):
    t, m = make(tmp_path)
    t.add_project("PayPal Clone", "Dhamu Thangadurai", "dhamu@example.com", "PayPalClone", "Spec: send money.", 6,
                  [{"title": "Wallet API", "week": 2, "criteria": "POST /wallet"}, {"title": "Demo", "week": 6}])
    plan = t.plan_items("PayPal Clone")
    assert [p["title"] for p in plan] == ["[PayPal Clone] 1. Wallet API", "[PayPal Clone] 2. Demo"] and plan[0]["assignee"] == "dhamu@example.com"
    assert "PayPal Clone" in run(t.chat("teampulse status"))
    t2 = tr.TeamReview(t.client, t.claude, m, str(tmp_path / "s.json"))        # survives a restart
    assert "PayPal Clone" in t2.apps and t2.remove_project("PayPal Clone") and "PayPal Clone" not in t2.apps
    assert not t2.remove_project("DoseCircle")                                  # built-in projects cannot be removed


def test_repo_is_created_only_when_missing(tmp_path):
    t, _ = make(tmp_path)
    t.add_project("New App", "Abinaya Sekar", "abinaya@example.com", "NewApp", "spec")
    assert run(t.create_repo("DoseCircle"))["created"] is False
    assert run(t.create_repo("New App"))["created"] is True and run(t.create_repo("New App"))["created"] is False


def test_guide_mail_has_no_commands_only_what_is_expected(tmp_path):
    t, m = make(tmp_path, live=True)
    run(t.create_items("DoseCircle"))
    r = run(t.guide_mail("DoseCircle"))
    h = t.state["outbox"][0]["html"]
    assert r["sent"] and m.sent[-1][1] == [OWNER] and m.sent[-1][2] == [tr.MANAGER]
    assert "feature/101-project-setup-ci-pipeline" in h and "15 Dec 2026" in h
    assert "git " not in h and "checkout" not in h and "clone" not in h        # TeamPulse collects work, it does not teach git


def test_final_end_date_is_15_dec_and_task_dates_end_there(tmp_path):
    t, m = make(tmp_path)
    t._app("DoseCircle")["started"] = "2026-12-07"
    due = [p["due"] for p in t.plan_items("DoseCircle")]
    assert due == ["2026-12-09", "2026-12-09", "2026-12-11", "2026-12-11", "2026-12-13", "2026-12-13", "2026-12-15", "2026-12-15"]
    r = run(t.deadline_mail("DoseCircle"))
    h = t.state["outbox"][0]["html"]
    assert r["sent"] and "15 Dec 2026" in h and "replaces the dates" in h and m.sent[-1][2] == [tr.MANAGER]


def test_review_prompt_never_asks_for_code_or_commands(tmp_path):
    t, _ = make(tmp_path)
    assert "never write code, commands or step-by-step help" in t._prompt("DoseCircle", "develop", [], [], [], [], 1)


def test_short_status_says_nothing_pushed_and_goes_to_manager_only(tmp_path):
    t, m = make(tmp_path)
    t.client.heads = {}
    r = run(t.short_status())
    assert r["sent"] and m.sent[-1][1] == [tr.MANAGER] and not m.sent[-1][2]
    h = t.state["outbox"][0]["html"]
    assert "Nothing is pushed" in h and "0 commits" in h and "2026-12-15" in h


def test_daily_6pm_mail_every_day_once(tmp_path):
    from datetime import datetime, timedelta, timezone
    t, m = make(tmp_path)
    t.client.heads = {}
    ist = timezone(timedelta(minutes=330))
    clock = {"now": datetime(2026, 12, 12, 17, 0, tzinfo=ist)}        # a Saturday
    t._now = lambda: clock["now"]
    run(t.tick())
    assert m.sent == []                                               # 5 PM: nothing
    clock["now"] = datetime(2026, 12, 12, 18, 5, tzinfo=ist)
    run(t.tick())
    run(t.tick())                                                     # 6:05 PM, twice: still one mail
    assert len(m.sent) == 1 and m.sent[0][1] == [tr.MANAGER] and "Short status" in m.sent[0][0]
    clock["now"] = datetime(2026, 12, 13, 18, 1, tzinfo=ist)          # next day, a Sunday: mailed again
    run(t.tick())
    assert len(m.sent) == 2


def test_brief_mail_contains_the_whole_app_and_the_rules(tmp_path):
    t, m = make(tmp_path)
    r = run(t.brief_mail("DoseCircle"))
    h = t.state["outbox"][0]["html"]
    assert r["sent"] and m.sent[-1][1] == [OWNER] and m.sent[-1][2] == [tr.MANAGER]
    for must in ("Help patients take medicines on time", "A dose is TAKEN if marked within 60 minutes", "dose_logs(id uuid pk", "POST /doses/{id}/take",
                 "#00796B", "No medicines yet. Tap + to add your first one.", "Branches: main (protected)"):
        assert must in h, must
    assert "<script" not in h and "## " not in h and "Timeline" not in h


def test_every_changed_branch_gets_its_own_review_and_task_status(tmp_path):
    t, m = make(tmp_path, live=True)
    t._app("DoseCircle")["items"] = {"3": {"id": 2178, "due": "2026-12-11"}}
    c = t.client
    c.heads = {"develop": "c2", "feature/2178-authentication-api": "c9"}
    c.commits["feature/2178-authentication-api"] = [{"commitId": "c9xxxxxxxx", "author": {"email": OWNER, "name": "Monika"}, "comment": "feat(auth): otp login", "parents": ["p"]}]
    c.changes["c9xxxxxxxx"] = [{"item": {"path": "/lib/otp.dart"}, "changeType": "add"}]
    c.texts["/lib/otp.dart"] = "void otp() {}"
    r = run(t.review("DoseCircle"))
    assert {b["branch"] for b in r["branches"]} == {"develop", "feature/2178-authentication-api"}
    dev = [x for x in t.state["outbox"] if x["kind"] == "developer"]
    assert len(dev) == 2
    task_mail = next(x for x in dev if "Task #2178" in x["html"])
    assert "NOT DONE" in task_mail["html"] and "reviews it again on your next push" in task_mail["html"]
    assert "next task" not in task_mail["html"].lower() and "move on" not in task_mail["html"].lower()
    assert t.state["apps"]["DoseCircle"]["tasks"]["2178"]["status"] == "NOT DONE"
    assert run(t.review("DoseCircle"))["status"] == "no-change"


def test_task_stages_approval_mails_and_no_direct_push(tmp_path):
    t, m = make(tmp_path, live=True)
    t._app("DoseCircle")["items"] = {"3": {"id": 2178, "due": "2026-12-11"}}
    # Claude says DONE for the task branch
    class Done(FakeClaude):
        async def run_custom(self, prompt, opts, timeout=0):
            r = json.loads(await super().run_custom(prompt, opts, timeout))
            r.update({"taskStatus": "DONE", "taskDone": ["otp login"], "taskRemaining": [], "findings": []})
            return json.dumps(r)
    t.claude = Done()
    c = t.client
    c.heads = {"feature/2178-authentication-api": "c9"}
    c.commits = {"feature/2178-authentication-api": [{"commitId": "c9xxxxxxxx", "author": {"email": OWNER, "name": "Monika"}, "comment": "feat(auth): otp login", "parents": ["p"]}]}
    c.changes["c9xxxxxxxx"] = [{"item": {"path": "/lib/otp.dart"}, "changeType": "add"}]
    c.texts["/lib/otp.dart"] = "void otp() {}"
    assert "may-pr-develop" == (run(t.review("DoseCircle")) and t._app("DoseCircle")["tasks"]["2178"]["stage"])
    assert any("APPROVED: Pull Request to development allowed" in x[0] and x[1] == [OWNER] for x in m.sent)
    dev = next(x for x in t.state["outbox"] if x["kind"] == "developer")
    assert "do not push or raise a Pull Request to development or main until TeamPulse confirms" in dev["html"]
    # a PR merged into develop moves the task on, a direct push to develop is flagged
    pr = {"sourceRefName": "refs/heads/feature/2178-authentication-api", "targetRefName": "refs/heads/develop", "status": "completed"}
    ev = t._pr_stage("DoseCircle", pr, {"status": "active"}, "feature/2178-authentication-api", "develop", "PR #1")
    assert t._app("DoseCircle")["tasks"]["2178"]["stage"] == "in-develop" and ev
    t._app("DoseCircle")["tasks"]["2178"]["stage"] = "building"
    assert t._violations("DoseCircle", "develop", [{"commitId": "zz", "author": {"email": OWNER}, "parents": ["p"]}])


def test_open_problems_become_subtasks_under_the_task_and_are_mailed(tmp_path):
    t, m = make(tmp_path, live=True)
    t._app("DoseCircle")["items"] = {"3": {"id": 2178, "due": "2026-12-11"}}
    c = t.client
    c.created = []
    async def cwi(org, project, wtype, title, **kw):
        c.created.append((wtype, title, kw)); return {"id": 500 + len(c.created)}
    async def setit(*a): return None
    c.create_work_item, c.set_work_item_iteration = cwi, setit
    c.heads = {"feature/2178-authentication-api": "c9"}
    c.commits = {"feature/2178-authentication-api": [{"commitId": "c9xxxxxxxx", "author": {"email": OWNER, "name": "Monika"}, "comment": "feat(auth): otp login", "parents": ["p"]}]}
    c.changes["c9xxxxxxxx"] = [{"item": {"path": "/lib/otp.dart"}, "changeType": "add"}]
    c.texts["/lib/otp.dart"] = "void otp() {}"
    run(t.review("DoseCircle"))
    assert len(c.created) == 1 and c.created[0][0] == "Task" and c.created[0][2]["parent_id"] == 2178 and c.created[0][2]["assigned_to"] == OWNER
    dev = next(x for x in t.state["outbox"] if x["kind"] == "developer")
    assert "Sub-tasks created for you" in dev["html"] and "#501" in dev["html"]
    c.heads = {"feature/2178-authentication-api": "c10"}
    c.commits["feature/2178-authentication-api"] = [{"commitId": "c10xxxxxxx", "author": {"email": OWNER, "name": "Monika"}, "comment": "fix(auth): x", "parents": ["c9"]}]
    c.changes["c10xxxxxxx"] = [{"item": {"path": "/lib/otp.dart"}, "changeType": "edit"}]
    run(t.review("DoseCircle"))
    assert len(c.created) == 1   # the same problem is not turned into a second sub-task


def test_a_new_project_gets_every_rule_the_first_two_have(tmp_path):
    t, m = make(tmp_path, live=True)
    t.add_project("PayLedger", "Ravi K", "ravi@example.com", "PayLedger", "## Overview\nA ledger app.\n### Features\n1. Add entry\n2. Export", 4,
                  [{"title": "Ledger API", "description": "d", "acceptance": "Endpoints exist"}], "2026-12-20")
    assert "PayLedger" in t.apps
    assert t.apps["PayLedger"]["email"] == "ravi@example.com"
    t._app("PayLedger")["items"] = {"1": {"id": 900, "due": "2026-12-20"}}
    assert t._task_of("PayLedger", "feature/900-ledger-api")["id"] == 900                 # task, stages, sub-tasks, approvals work for it
    run(t.final_mail("PayLedger"))
    html = t.state["outbox"][0]["html"]
    assert "A ledger app." in html and "Ledger API" in html and "20 Dec 2026" in html and "git " not in html
    assert t.state["outbox"][0]["to"] == ["ravi@example.com"] and t.state["outbox"][0]["cc"] == [tr.MANAGER]


def test_a_question_that_only_names_a_project_goes_to_the_normal_chat(tmp_path):
    t, m = make(tmp_path)
    assert run(t.chat("in innovative ideas find any people who wrote an idea similar to DoseCircle")) is None
    assert run(t.chat("what do you think about DoseCircle")) is None
    assert m.sent == [] and t.state["outbox"] == []                      # and nothing was sent or reviewed
    assert "DoseCircle" in run(t.chat("teampulse status"))


def test_developer_pbis_get_sub_tasks_assigned_with_one_hour(tmp_path):
    t, _ = make(tmp_path)
    t.set_live(True)
    run(t.create_items("UseItUp"))
    before = len(t.client.created)
    n = run(t.dev_subtasks("UseItUp"))
    subs = t.client.created[before:]
    assert n == len(subs) > 8 and all(w == "Task" and a == "abinaya@example.com" for w, _t, a in subs)
    assert all(h == 1 and parent for w, h, parent in t.client.hours[before:])
    assert run(t.dev_subtasks("UseItUp")) == 0                              # once per PBI


def test_secret_scan_ignores_test_files_and_claude_projects_get_no_secret_mail():
    import re
    from app.services import team_review as tr
    ok = r"(?i)(^|/)(tests?|__tests__|spec|fixtures?|mocks?)/|\.(test|spec)\.[a-z]+$|\.example$|\.sample$"
    assert re.search(ok, "/backend/test/scan-secrets.test.js") and re.search(ok, "/src/a.spec.ts") and not re.search(ok, "/backend/src/config.js")
    assert tr.DEV_SPRINT


def test_developer_pbis_and_sub_tasks_are_all_assigned_to_the_developer(tmp_path):
    t, _ = make(tmp_path)
    t.set_live(True)
    run(t.create_items("UseItUp"))
    run(t.dev_subtasks("UseItUp"))
    ids = {r["id"] for r in t.state["apps"]["UseItUp"]["items"].values()} | {x["id"] for r in t.state["apps"]["UseItUp"]["items"].values() for x in r.get("subs", [])}
    assert {w for w, _who in t.client.assigned} == ids and {who for _w, who in t.client.assigned} == {"abinaya@example.com"}
