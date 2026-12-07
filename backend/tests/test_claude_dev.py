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


def test_clean_review_asks_admin_once_then_approve_merges():
    d = Dev()
    assert asyncio.run(d.claude_ask("App", "feature/1-x", "development")) == "asked"
    assert asyncio.run(d.claude_ask("App", "feature/1-x", "development")) == "already-asked"
    assert len(d.sent) == 1 and d.merged == []
    assert asyncio.run(d.claude_approve("App", 7)) == "merged"
    assert d.merged == [("feature/1-x", "development")] and asyncio.run(d.claude_approve("App", 7)) == "unknown"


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


def test_hours_clock_and_job_text(tmp_path):
    import time
    from tests.test_team_review import make
    t, m = make(tmp_path, live=True)
    t.add_project("Shop", "Claude", "", "shop", "a shop", 2, [{"title": "Login", "week": 1, "criteria": "Email login."}], "", 10)
    assert 9 < t.hours_left("Shop") <= 10
    assert asyncio.run(t.claude_clock("Shop")) == "ok"
    t.apps["Shop"]["deadlineTs"] = time.time() + 3600      # 1 of 10 hours left
    assert asyncio.run(t.claude_clock("Shop")) == "low" and asyncio.run(t.claude_clock("Shop")) == "low"
    assert len([x for x in m.sent if "running low" in x[0]]) == 1
    t.apps["Shop"]["deadlineTs"] = time.time() - 5
    assert asyncio.run(t.claude_clock("Shop")) == "over"
    assert t.status()["apps"]["Shop"]["hours"] == 10
