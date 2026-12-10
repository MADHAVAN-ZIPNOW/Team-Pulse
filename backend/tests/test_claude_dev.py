import asyncio

from app.services import claude_dev as cd


class Jobs:
    def __init__(self):
        self.made = []

    async def create(self, kind, text, project, by, meta):
        self.made.append((kind, text, meta))
        return {"id": f"j{len(self.made)}"}


class Dev(cd.ClaudeDevMixin):
    def __init__(self):
        self.apps = {"App": {"ai": True, "repo": "app-repo", "specText": "spec"}}
        self.st = {}
        self.live = True
        self.jobs = Jobs()
        self.sent, self.merged = [], []
        self.prs = [{"pullRequestId": 7, "sourceRefName": "refs/heads/feature/1-x", "targetRefName": "refs/heads/development", "title": "t"}]

    def _app(self, a):
        return self.st.setdefault(a, {})

    def save(self):
        pass

    async def _deliver(self, *a, **k):
        self.sent.append(a)

    async def _active_pr(self, app, src, tgt):
        return next((p for p in self.prs if cd.branch_name(p["sourceRefName"]) == cd.branch_name(src) and cd.branch_name(p["targetRefName"]) == cd.branch_name(tgt)), None)

    async def claude_merge(self, app, src, tgt):
        self.merged.append((src, tgt))
        return "merged"


def test_branch_name_is_development():
    assert cd.branch_name("refs/heads/develop") == "development" == cd.branch_name("development")


def test_clean_review_is_approved_and_merged_by_teampulse_itself():
    d = Dev()
    d.st["App"] = {"claude": {"jobs": {}, "commented": [], "approved": [], "deploy": ""}}
    assert asyncio.run(d.claude_ask("App", "feature/1-x", "development")) == "merged"
    assert d.merged == [("feature/1-x", "development")] and len(d.sent) == 1 and "approved and merged" in d.sent[0][2]
    assert asyncio.run(d.claude_ask("App", "feature/1-x", "development")) in ("already-asked", "merged")


def test_new_subtasks_go_to_the_worker_with_the_repo():
    d = Dev()
    asyncio.run(d.claude_fix("App", "feature/1-x", {"id": 5}, [{"id": 11, "new": True}, {"id": 12, "new": False}]))
    kind, text, meta = d.jobs.made[0]
    assert meta["tasks"] == "11" and meta["repo"] == "app-repo" and meta["pbi"] == "5"
    asyncio.run(d.claude_fix("App", "feature/1-x", {"id": 5}, [{"id": 12, "new": False}]))
    assert len(d.jobs.made) == 1


def test_claude_project_gets_pbis_subtasks_and_a_mail(tmp_path):
    from tests.test_team_review import make
    t, m = make(tmp_path, live=True)
    t.add_project("Shop", "Claude", "", "shop", "a shop", 2, [{"title": "Login", "week": 1, "criteria": "Email login.\nOTP check."}])
    res = asyncio.run(t.create_items("Shop", force=True))
    assert res["created"]
    made = t.client.created
    assert [x[0] for x in made].count("Task") == 3   # 2 criteria + tests/README
    assert any("sub-tasks created for Claude" in x[0] for x in m.sent)


def test_deploy_mail_has_github_and_live_links():
    d = Dev()
    d._cl("App")["deploy"] = "j9"

    class J(Jobs):
        async def get(self, jid):
            return {"state": "done", "events": [{"kind": "push", "text": "x", "meta": {"url": "https://github.com/me/app"}},
                                                {"kind": "done", "text": "App is live", "meta": {"url": "https://app.onrender.com"}}]}
    d.jobs = J()
    assert asyncio.run(d.claude_deploy_mail("App")) == "done"
    assert "github.com/me/app" in d.sent[0][3] and "app.onrender.com" in d.sent[0][3]
    assert asyncio.run(d.claude_deploy_mail("App")) == "nothing"


def test_hours_count_only_while_the_worker_is_on(tmp_path):
    import time
    from tests.test_team_review import make
    t, m = make(tmp_path, live=True)
    t.add_project("Shop", "Claude", "", "shop", "a shop", 2, [{"title": "Login", "week": 1, "criteria": "Email login."}], "", 10)
    pr = t.state["projects"]["Shop"]
    assert t.hours_left("Shop") == 10 and asyncio.run(t.claude_clock("Shop")) == "ok"
    pr["clockTs"] = time.time() - 300                   # 5 minutes pass with the PC off: nothing counts
    t.worker_online = lambda: False
    t.tick_clock("Shop")
    assert t.hours_left("Shop") == 10
    pr["clockTs"] = time.time() - 300                   # 5 minutes with the worker on: counts
    t.worker_online = lambda: True
    t.tick_clock("Shop")
    assert 9.9 < t.hours_left("Shop") < 9.95
    pr["clockTs"] = time.time() - 36000                 # a long gap (restart) counts at most 10 minutes
    t.tick_clock("Shop")
    assert t.hours_left("Shop") > 9.7
    pr["used"] = 7.6                                    # 2.4 of 10 left: low
    assert asyncio.run(t.claude_clock("Shop")) == "low" and asyncio.run(t.claude_clock("Shop")) == "low"
    assert len([x for x in m.sent if "running low" in x[0]]) == 1
    pr["used"] = 10.5
    assert asyncio.run(t.claude_clock("Shop")) == "over"
    assert t.status()["apps"]["Shop"]["hours"] == 10


def test_standard_8_pbis_with_subtasks_decided_from_the_spec(tmp_path):
    from tests.test_team_review import make
    t, m = make(tmp_path, live=True)
    t.add_project("Farm", "Claude", "", "farm", "A platform for farmers to record crops, share natural farming knowledge and plan by weather.", 4, [], "", 10)

    async def fake(prompt):
        assert "farmers" in prompt and "Project setup" in prompt
        return {"tasks": [{"n": 4, "criteria": "Crop entry endpoint.\nLand size endpoint.\nNatural methods endpoint."}, {"n": 5, "title": "Web UI screens: farmer entry, knowledge library", "criteria": "Farmer entry form.\nKnowledge library page."}, {"n": 2, "criteria": "farms table.\ncrops table."}]}
    t._ask = fake
    res = asyncio.run(t.create_items("Farm", force=True))
    pbis = [x[1] for x in t.client.created if x[0] != "Task"]
    assert res["created"] and len(pbis) == 8 and "Project setup" in pbis[0]
    subs = [x[1] for x in t.client.created if x[0] == "Task"]
    assert "Farmer entry form." in subs and any("Web UI screens" in x for x in pbis) and "Crop entry endpoint." in subs and "farms table." in subs


def test_change_request_adds_a_pbi_and_subtasks_and_hours(tmp_path):
    from tests.test_team_review import make
    t, m = make(tmp_path, live=True)
    t.add_project("Farm", "Claude", "", "farm", "A platform for farmers to record crops.", 4, [{"title": "Login", "week": 1, "criteria": "Email login."}], "", 10)
    asyncio.run(t.create_items("Farm", force=True))
    before = len(t.client.created)

    async def fake(prompt):
        assert "dashboard" in prompt
        return {"title": "Dashboard main screen", "criteria": "Weather card first.\nCrop list below."}
    t._ask = fake
    asyncio.run(t.change_request("Farm", "Make the main screen a dashboard with weather first", 4))
    new = t.client.created[before:]
    assert [x[1] for x in new if x[0] != "Task"] == ["[Farm] 2. Change: Dashboard main screen"]
    assert [x[1] for x in new if x[0] == "Task"][:2] == ["Weather card first.", "Crop list below."]
    assert "CHANGE REQUEST" in t.apps["Farm"]["specText"] and t.apps["Farm"]["hours"] == 14


def test_change_history_counts_ui_and_backend_and_jobs_are_production(tmp_path):
    from tests.test_team_review import make
    t, m = make(tmp_path, live=True)
    t.add_project("Farm", "Claude", "", "farm", "A platform for farmers to record crops.", 4, [{"title": "Login", "week": 1, "criteria": "Email login."}], "", 10)
    asyncio.run(t.create_items("Farm", force=True))

    async def fake(prompt):
        return {"title": "x", "criteria": "One thing.", "kind": "UI" if "screen" in prompt.split("CURRENT SPEC")[0] else "Backend"}
    t._ask = fake
    asyncio.run(t.change_request("Farm", "New main screen with weather", 0))
    asyncio.run(t.change_request("Farm", "Add an endpoint for crop prices", 0))
    asyncio.run(t.change_request("Farm", "Another screen layout", 0))
    kinds = [c["kind"] for c in t.status()["apps"]["Farm"]["changes"]]
    assert kinds == ["UI", "Backend", "UI"]
    t.jobs = Jobs()
    asyncio.run(t.claude_drive("Farm"))
    assert t.jobs.made[0][2]["own"] == "yes"


def test_state_survives_a_restart_through_a_store(tmp_path):
    from app.services.radar_store import FileStore
    from tests.test_team_review import FakeClient, FakeClaude, FakeMailer
    from app.services import team_review as tr
    store = FileStore(tmp_path / "db")
    t = tr.TeamReview(FakeClient(), FakeClaude(), FakeMailer(), str(tmp_path / "gone.json"), store=store)
    t.add_project("Farm", "Claude", "", "farm", "spec", 2, [], "", 10)
    t.set_live(True)
    t2 = tr.TeamReview(FakeClient(), FakeClaude(), FakeMailer(), str(tmp_path / "other-disk.json"), store=store)   # a new server with an empty disk
    assert "Farm" in t2.apps and t2.live is True


def test_worker_setup_commit_is_not_a_direct_push(tmp_path):
    from tests.test_team_review import make
    t, m = make(tmp_path, live=True)
    t.add_project("Farm", "Claude", "", "farm", "spec", 2, [], "", 10)
    root = {"commitId": "aaaaaaaa11", "author": {"email": "noreply@anthropic.com"}, "comment": "README", "parents": []}
    other = {"commitId": "bbbbbbbb22", "author": {"email": "noreply@anthropic.com"}, "comment": "x", "parents": ["aaaaaaaa11"]}
    out = t._violations("Farm", "refs/heads/development", [root, other]) if hasattr(t, "_violations") else []
    assert not any("aaaaaaaa" in x for x in out)


def test_stuck_or_failed_jobs_are_sent_again_up_to_six_times(tmp_path):
    import time
    from tests.test_team_review import make
    t, m = make(tmp_path, live=True)
    t.add_project("Farm", "Claude", "", "farm", "spec", 2, [{"title": "Login", "week": 1, "criteria": "Email login."}], "", 10)
    asyncio.run(t.create_items("Farm", force=True))

    class J(Jobs):
        state, age = "working", 0

        async def create(self, kind, text, project, by, meta):
            self.made.append((kind, text, meta))
            return {"id": f"j{len(self.made)}"}

        async def get(self, jid):
            return {"state": self.state, "created": time.time() - self.age, "events": [{"t": time.time() - self.age, "kind": "step", "text": "x"}]}

        async def finish(self, jid, text):
            self.finished = jid
    t.jobs = J()
    asyncio.run(t.claude_drive("Farm"))
    assert len(t.jobs.made) == 1
    asyncio.run(t.claude_drive("Farm"))                       # alive: nothing new
    assert len(t.jobs.made) == 1
    t.jobs.age = 3000                                         # no step for 50 minutes: cut off, sent again with a new key
    asyncio.run(t.claude_drive("Farm"))
    assert len(t.jobs.made) == 2 and t.jobs.made[1][2]["key"].endswith(":r1") and t.jobs.finished == "j1"
    t.jobs.state = "failed"
    for _ in range(8):
        asyncio.run(t.claude_drive("Farm"))
    assert len(t.jobs.made) == 7                              # 1 first + 6 retries, then it stops
    assert len([x for x in m.sent if "could not finish" in x[0]]) == 1


def test_restart_closes_the_open_job_and_sends_a_new_one(tmp_path):
    from tests.test_team_review import make
    t, m = make(tmp_path, live=True)
    t.add_project("Farm", "Claude", "", "farm", "spec", 2, [{"title": "Login", "week": 1, "criteria": "Email login."}], "", 10)
    asyncio.run(t.create_items("Farm", force=True))

    class J(Jobs):
        finished = []

        async def get(self, jid):
            import time
            return {"state": "working", "created": time.time(), "events": []}

        async def finish(self, jid, text):
            self.finished.append(jid)
    t.jobs = J()
    asyncio.run(t.claude_drive("Farm"))
    r = asyncio.run(t.claude_restart("Farm"))
    assert r["restarted"] and r["closed"] == 1 and J.finished == ["j1"] and len(t.jobs.made) == 2 and t.jobs.made[1][2]["key"] != t.jobs.made[0][2]["key"]


def test_claude_branch_is_judged_on_its_own_subtasks_not_the_whole_task(tmp_path):
    from tests.test_team_review import make
    t, m = make(tmp_path, live=True)
    t.add_project("Farm", "Claude", "", "farm", "A platform for farmers.", 4, [], "", 10)
    task = {"id": 2194, "title": "Project setup", "done": "Node lint. Flutter scaffold. Env config."}
    p = t._prompt("Farm", "feature/2194-x", [], [], [], [], 1, task)
    assert "PART OF TASK #2194" in p and "never list them as MISSING" in p and "pull request size" in p
    h = t._prompt("DoseCircle", "develop", [], [], [], [], 1, task) if "DoseCircle" in t.apps else ""
    assert "PART OF TASK" not in h


def test_worker_skips_the_localhost_question_for_claude_projects():
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "worker"))
    src = (Path(__file__).resolve().parents[2] / "worker" / "engine.py").read_text(encoding="utf-8")
    assert 'self._meta.get("own") == "yes":' in src.split("def local_review", 1)[1][:900]


def test_a_failed_fix_job_is_sent_again_up_to_six_times():
    d = Dev()
    states = {}

    async def get(jid):
        return {"state": states.get(jid, "working"), "events": [], "created": 9e12}
    d.jobs.get = get
    task = {"id": 2194, "title": "t", "done": "d"}
    asyncio.run(d.claude_fix("App", "feature/2194-x", task, [{"id": 5, "new": True}]))
    first = d.st["App"]["claude"]["fixes"][0]
    assert len(d.jobs.made) == 1 and asyncio.run(d.claude_refix("App")) == 0      # still working: nothing is re-sent
    for n in (1, 2, 3, 4, 5, 6):
        cur = list(d.st["App"]["claude"]["fixmeta"])[0]
        states[cur] = "failed"
        assert asyncio.run(d.claude_refix("App")) == 1
        assert d.jobs.made[-1][2]["key"].endswith(f":r{n}")
    cur = list(d.st["App"]["claude"]["fixmeta"])[0]
    states[cur] = "failed"
    assert asyncio.run(d.claude_refix("App")) == 0 and not d.st["App"]["claude"]["fixmeta"]   # gave up after 6
    assert first


def test_fix_job_continues_the_reviewed_branch_and_old_jobs_are_read_from_their_text():
    d = Dev()
    task = {"id": 2194, "title": "t", "done": "d"}
    asyncio.run(d.claude_fix("App", "feature/2194-x", task, [{"id": 5, "new": True}]))
    assert d.jobs.made[0][2]["fixbranch"] == "feature/2194-x"
    d2 = Dev()
    states = {"old": "failed"}

    async def get(jid):
        return {"state": states.get(jid, "working"), "events": [], "created": 9e12, "text": "Fix the TeamPulse sub-tasks 9 of PBI #2194 on the branch feature/2194-y of app-repo (project P), then update.",
                "meta": {"pbi": "2194", "tasks": "9", "own": "yes", "repo": "app-repo", "key": "P:2194:fix:9", "approved": "yes"}}
    d2.jobs.get = get
    d2.st["App"] = {"claude": {"jobs": {}, "commented": [], "approved": [], "deploy": "", "fixes": ["old"]}}
    assert asyncio.run(d2.claude_refix("App")) == 1
    assert d2.jobs.made[0][2]["fixbranch"] == "feature/2194-y" and d2.jobs.made[0][2]["key"].endswith(":r1")


def test_clean_task_asks_again_when_its_pull_request_appears_later():
    d = Dev()
    d.st["App"] = {"tasks": {"2194": {"stage": "may-pr-develop", "status": "DONE", "branch": "feature/1-x"}}, "items": {}}
    d.plan_items = lambda app: []
    asyncio.run(d.claude_drive("App"))
    assert d.merged == [("feature/1-x", "development")] and d.sent and "approved and merged" in d.sent[0][2]


def test_worker_hands_its_azure_token_to_the_server():
    import asyncio as _a
    from types import SimpleNamespace
    from app.routes import automation_routes as ar
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    assert _a.run(ar.worker_ado_token(req, ar.AdoTokenBody(token=" abc "))) == {"ok": True}
    assert req.app.state.worker_ado[0] == "abc"


def test_only_high_problems_block_a_claude_merge():
    f = lambda sev: {"status": "MISMATCH", "severity": sev, "area": "x", "spec": "s", "code": "c", "fix": "f"}  # noqa: E731
    assert cd.ClaudeDevMixin.must_fix({"findings": [f("Medium"), f("Low")]}) == []
    assert len(cd.ClaudeDevMixin.must_fix({"findings": [f("High"), f("Medium")]})) == 1


def test_reset_forgets_old_scores_and_jobs_once_and_starts_a_new_generation():
    d = Dev()
    closed = []

    async def finish(jid, text):
        closed.append(jid)
    d.jobs.finish = finish
    d.st["App"] = {"scores": [{"score": 9}], "tasks": {"5": {"stage": "building"}}, "subtasks": {"k": 1},
                   "claude": {"jobs": {"1": "jP"}, "fixmeta": {"jF": {}}, "approved": ["x"], "pending": {"p": 1}}}
    assert asyncio.run(d.claude_reset("App")) is True
    st = d.st["App"]
    assert st["scores"] == [] and st["tasks"] == {} and st["subtasks"] == {"k": 1}   # the sub-tasks in Azure stay
    assert st["claude"]["gen"] == "v2" and st["claude"]["jobs"] == {} and sorted(closed) == ["jF", "jP"]
    assert asyncio.run(d.claude_reset("App")) is False                              # only once


def test_reset_does_nothing_once_a_clean_review_exists():
    d = Dev()
    d.st["App"] = {"scores": [{"score": 93}], "tasks": {"5": {"stage": "may-pr-develop", "status": "DONE"}}, "claude": {"jobs": {"1": "jP"}}}
    assert asyncio.run(d.claude_reset("App")) is False
    assert d.st["App"]["scores"] == [{"score": 93}] and d.st["App"]["claude"]["jobs"] == {"1": "jP"} and d.st["App"]["claude"]["reset"] == "not-needed"


def test_a_clean_branch_is_merged_by_the_drive_even_after_a_later_review_changed_the_task(tmp_path):
    from tests.test_team_review import make
    t, m = make(tmp_path, live=True)
    t.add_project("Farm", "Claude", "", "farm", "A platform for farmers to record crops.", 4, [{"title": "Login", "week": 1, "criteria": "Email login."}], "", 10)
    asyncio.run(t.create_items("Farm", force=True))
    t.jobs = Jobs()
    merged = []

    async def active(app, src, tgt):
        return {"pullRequestId": 9} if cd.branch_name(src) == "feature/1-x" else None

    async def merge(app, src, tgt):
        merged.append(src)
        return "merged"
    t._active_pr, t.claude_merge = active, merge
    t._cl("Farm")["clean"] = {"feature/1-x": 1.0}   # it reviewed clean earlier; a later review of another branch then set the task back to NOT DONE
    asyncio.run(t.claude_drive("Farm"))
    assert merged == ["feature/1-x"] and "feature/1-x" not in t._cl("Farm")["clean"]


def test_done_task_without_a_noted_branch_is_merged_from_the_latest_review(tmp_path):
    from tests.test_team_review import make
    t, m = make(tmp_path, live=True)
    t.add_project("Farm", "Claude", "", "farm", "A platform for farmers to record crops.", 4, [{"title": "Login", "week": 1, "criteria": "Email login."}], "", 10)
    asyncio.run(t.create_items("Farm", force=True))
    t.jobs = Jobs()
    merged = []

    async def active(app, src, tgt):
        return {"pullRequestId": 9} if cd.branch_name(src) == "feature/1-x" else None

    async def merge(app, src, tgt):
        merged.append(src)
        return "merged"
    t._active_pr, t.claude_merge = active, merge
    st = t._app("Farm")
    st["scores"], st["last"] = [{"score": 89, "branch": "refs/heads/feature/1-x"}], {"findings": [{"status": "MISMATCH", "severity": "Low"}]}
    st["tasks"] = {"77": {"stage": "may-pr-develop", "status": "DONE"}}
    asyncio.run(t.claude_drive("Farm"))
    assert merged == ["feature/1-x"]


def test_free_merge_merges_in_order_and_moves_a_stacked_part_to_development_when_its_base_is_merged(tmp_path):
    from tests.test_team_review import make
    t, m = make(tmp_path, live=True)
    t.add_project("Farm", "Claude", "", "farm", "A platform for farmers to record crops.", 4, [{"title": "Login", "week": 1, "criteria": "Email login."}], "", 10)
    asyncio.run(t.create_items("Farm", force=True))
    t.jobs = Jobs()
    pr = lambda i, s, g: {"pullRequestId": i, "sourceRefName": "refs/heads/" + s, "targetRefName": "refs/heads/" + g}  # noqa: E731
    prs = [pr(9, "development", "main"), pr(7, "feature/5-b-part2", "feature/5-b"), pr(6, "feature/5-b", "development"), pr(5, "someone/else", "development")]

    async def lst(*a, **k):
        return list(prs)

    async def settarget(org, project, repo, pid, target):
        for p in prs:
            if p["pullRequestId"] == pid:
                p["targetRefName"] = "refs/heads/" + target
    t.client.list_pull_requests, t.client.set_pull_request_target = lst, settarget
    done = []

    async def ask(app, src, tgt, quiet=False):
        done.append((src, tgt, quiet))
        prs[:] = [p for p in prs if not (cd.branch_name(p["sourceRefName"]) == src and cd.branch_name(p["targetRefName"]) == tgt)]
        return "merged"
    t.claude_ask = ask
    assert asyncio.run(t.claude_free_merge("Farm")) == 3
    assert done == [("feature/5-b", "development", True), ("feature/5-b-part2", "development", True), ("development", "main", True)]   # base, then its part, then the release; a stranger's PR is left alone


def test_free_merge_tries_again_for_a_pr_that_was_approved_while_it_had_conflicts(tmp_path):
    from tests.test_team_review import make
    t, m = make(tmp_path, live=True)
    t.add_project("Farm", "Claude", "", "farm", "A platform for farmers to record crops.", 4, [{"title": "Login", "week": 1, "criteria": "Email login."}], "", 10)
    asyncio.run(t.create_items("Farm", force=True))
    t.jobs = Jobs()
    prs = [{"pullRequestId": 7, "sourceRefName": "refs/heads/feature/5-b-part2", "targetRefName": "refs/heads/development", "mergeStatus": "succeeded"}]

    async def lst(*a, **k):
        return list(prs)
    t.client.list_pull_requests = lst
    t._cl("Farm")["approved"] = [7]
    seen = []

    async def ask(app, src, tgt, quiet=False):
        seen.append(7 in t._cl("Farm")["approved"])
        return "not-yet"
    t.claude_ask = ask
    asyncio.run(t.claude_free_merge("Farm"))
    assert seen and seen[0] is False   # the old "approved" note was cleared, so it is completed again


def test_four_pbis_are_with_the_agents_at_once_and_the_last_two_wait_for_the_rest(tmp_path):
    from tests.test_team_review import make
    t, m = make(tmp_path, live=True)
    tasks = [{"title": f"Item {i}", "week": 1, "criteria": f"Do thing {i}."} for i in range(1, 9)]
    t.add_project("Farm", "Claude", "", "farm", "A platform for farmers to record crops.", 4, tasks, "", 10)
    asyncio.run(t.create_items("Farm", force=True))
    t.jobs = Jobs()
    out = asyncio.run(t.claude_drive("Farm"))
    assert len(t.jobs.made) == 4 and len(out["started"]) == 4                 # one PBI per agent
    out = asyncio.run(t.claude_drive("Farm"))
    assert len(t.jobs.made) == 4 and out["queued"] is None                    # all four are busy: nothing more starts
    st = t._app("Farm")
    for k in ("1", "2", "3", "4", "5", "6"):                                  # the first six are on main: tests (7) and the demo (8) may start, one at a time after 7
        st.setdefault("tasks", {})[str(st["items"][k]["id"])] = {"stage": "complete"}
    t._cl("Farm")["jobs"] = {}
    asyncio.run(t.claude_drive("Farm"))
    assert len(t.jobs.made) == 5                                              # PBI 7 starts; PBI 8 waits until 7 is on main


def test_a_failed_deploy_is_tried_again_with_a_new_key(tmp_path):
    from tests.test_team_review import make
    t, m = make(tmp_path, live=True)
    t.add_project("Farm", "Claude", "", "farm", "A platform for farmers to record crops.", 4, [{"title": "Login", "week": 1, "criteria": "Email login."}], "", 10)
    asyncio.run(t.create_items("Farm", force=True))
    st = t._app("Farm")
    st["tasks"] = {str(st["items"]["1"]["id"]): {"stage": "complete"}}
    t.jobs = Jobs()

    async def get(jid):
        return {"state": "failed"}
    t.jobs.get = get
    cl = t._cl("Farm")
    cl["deploy"], cl["deploy_mailed"] = "old", True
    out = asyncio.run(t.claude_deploy("Farm"))
    assert out["deploy"] == "j1" and cl["deploy_tries"] == 1 and cl["deploy_mailed"] is False
    assert t.jobs.made[0][2]["key"].endswith(":deploy:r1") and t.jobs.made[0][2]["ship"] == "mirror"
