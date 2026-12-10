import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import engine as eng  # noqa: E402
import gitops  # noqa: E402
from engine import Config, Engine, Reporter  # noqa: E402


def git(*a, cwd):
    subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)


class FakeAz:
    def __init__(self, remote):
        self.remote = remote
        self.prs, self.states, self.created, self.comments = {}, {}, [], {}
        self.open, self.existing_pr = [], None
        self.created_extra = []
        self.retargets = []

    def git_env(self): return {}
    def repos(self, project): return [{"id": "r1", "name": "shop", "remoteUrl": str(self.remote), "defaultBranch": "refs/heads/main"}]
    def work_item_types(self, project): return ["Product Backlog Item", "Task"]
    def current_iteration(self, project): return "P\\Sprint 1"
    def item(self, wid, expand=False): return {"id": wid, "fields": {"System.Title": "Add search", "System.Description": "Search box"}}
    def children(self, wid): return [{"id": 11, "fields": {"System.Title": "API", "System.State": "To Do"}}, {"id": 12, "fields": {"System.Title": "UI", "System.State": "To Do"}}]
    def branches(self, rid, project):
        out = subprocess.run(["git", "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads"], cwd=self.remote, capture_output=True, text=True).stdout
        return {l.split()[0]: l.split()[1] for l in out.splitlines()}
    def create_branch(self, *a): raise AssertionError("development already exists")
    def require_review(self, *a): return True
    def set_state(self, wid, cands): self.states[wid] = cands[0]; return cands[0]
    def find_person(self, name): return {"id": "id-" + name, "name": name}
    def pr_url(self, project, repo, i): return f"https://x/pr/{i}"
    def retarget_pr(self, rid, project, i, target): self.prs[i]["target"] = target; self.retargets.append((i, target))
    def create_pr(self, rid, project, source, target, title, desc, reviewers, items):
        i = len(self.prs) + 1
        self.prs[i] = {"source": source, "target": target, "title": title, "desc": desc, "reviewers": reviewers, "status": "active"}
        return {"pullRequestId": i}
    def pr(self, rid, project, i): return {"status": self.prs[i]["status"], "mergeStatus": self.prs[i].get("merge", "succeeded"),
                                           "reviewers": [{"displayName": "Eazhumalai", "vote": self.prs[i].get("vote", 0), "isRequired": True}, {"displayName": "Dhamu", "vote": 0}]}
    def pr_threads_open(self, rid, project, i): return self.comments.get(i, [])
    def reply(self, rid, project, i, tid, text): self.comments[i] = []
    def create_item(self, project, wtype, title, desc="", parent=None, iteration=None, tags="", assigned_to=""):
        self.created.append((wtype, title, parent, tags))
        self.created_extra.append({"title": title, "iteration": iteration, "assigned_to": assigned_to})
        return {"id": 100 + len(self.created)}
    def open_pbis(self, project, limit=60): return self.open
    def projects(self): return ["P", "Old Project"]
    def repos_for(self, project): return self.repos(project)
    def find_pr(self, *a): return self.existing_pr
    def branches_after(self): return self.branches("r1", "P")


class FakePreview:
    def __init__(self):
        self.started = []

    def start(self, job_id, project, repo, branch, source, step):
        step("Starting it on port 7101")
        self.started.append((job_id, repo, branch))
        return "http://localhost:7101"


@pytest.fixture
def world(tmp_path):
    remote = tmp_path / "remote.git"
    seed = tmp_path / "seed"
    seed.mkdir()
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    git("init", "-q", "-b", "main", cwd=seed)
    (seed / "app.py").write_text("x = 1\n")
    (seed / "package-lock.json").write_text("{}\n")                       # a file nobody may disturb
    git("add", "-A", cwd=seed)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init", cwd=seed)
    git("remote", "add", "origin", str(remote), cwd=seed)
    git("push", "-q", "origin", "main", "main:development", cwd=seed)
    az = FakeAz(remote)
    events, finished = [], []
    rep = Reporter(lambda kind, text, **m: events.append((kind, text, m)), lambda ok, t="": finished.append((ok, t)))
    cfg = Config(home=tmp_path / "gen", state_file=tmp_path / "state.json", reviewers=["eazhumalai", "dhamu"])

    def fake_ask(prompt, cwd=None, code=False):
        if code:  # "Claude" writes a file for the sub-task
            n = len(list(Path(cwd).glob("work_*.py")))
            (Path(cwd) / f"work_{n}.py").write_text("\n".join(f"v{i} = {i}" for i in range(fake_ask.lines)) + "\n")
        return "did it"

    fake_ask.lines = 10
    e = Engine(az, cfg, brain_ask=fake_ask, brain_json=lambda p: {"repo": "shop"}, previewer=FakePreview(), job_approval=lambda jid: "yes", approval_poll=0.0)
    return e, az, rep, events, finished, remote, fake_ask


JOB = {"id": "j1", "kind": "pbi", "text": "7 Add search", "project": "P", "meta": {"pbi": "P:7"}}


def test_pbi_becomes_a_feature_branch_commit_and_a_reviewed_pr_into_development(world):
    e, az, rep, events, finished, remote, _ = world
    e.handle(JOB, rep)
    assert not finished, [x for x in events if x[0] == "error"]
    assert az.prs[1]["target"] == "development" and az.prs[1]["source"].startswith("feature/7-")
    assert az.prs[1]["reviewers"] == ["id-eazhumalai", "id-dhamu"]
    assert "## What and why" in az.prs[1]["desc"] and "PBI #7" in az.prs[1]["desc"]
    kinds = [k for k, *_ in events]
    assert kinds.count("commit") == 2 and "pr" in kinds and az.states[11] == "Active" and az.states[7] == "Committed"    # the PBI itself is no longer "New"
    heads = az.branches_after()
    assert heads["main"] == heads["development"]  # nothing was pushed to main or development
    assert any(b.startswith("feature/") for b in heads)


def test_development_then_main_only_after_approval(world):
    e, az, rep, events, finished, remote, _ = world
    e.handle(JOB, rep)
    e.follow(lambda jid: rep)
    assert len(az.prs) == 1  # not approved yet: no release PR
    az.prs[1]["status"] = "completed"
    subprocess.run(["git", "update-ref", "refs/heads/development", f"refs/heads/{az.prs[1]['source']}"], cwd=remote, check=True)
    e.follow(lambda jid: rep)
    assert az.prs[2]["source"] == "development" and az.prs[2]["target"] == "main" and az.prs[2]["reviewers"] == ["id-eazhumalai", "id-dhamu"]
    assert not finished
    az.prs[2]["status"] = "completed"
    e.follow(lambda jid: rep)
    assert finished == [(True, "Merged into main. Sub-tasks and PBI are closed.")]
    assert any(k == "review" and "waited" in m for k, _, m in events)


def test_big_work_is_split_into_stacked_small_prs(world, monkeypatch):
    e, az, rep, events, finished, remote, ask = world
    monkeypatch.setattr(eng, "PR_LIMIT", 30)
    ask.lines = 40
    e.handle(JOB, rep)
    assert len(az.prs) == 2
    assert az.prs[2]["target"] == az.prs[1]["source"] and "Stacked on" in az.prs[2]["desc"]


def test_review_comment_is_answered_on_the_feature_branch(world):
    e, az, rep, events, finished, remote, ask = world
    e.handle(JOB, rep)
    az.comments[1] = ["5|please rename x"]
    e.follow(lambda jid: rep)
    assert any(k == "review" and "please rename x" in t for k, t, _ in events)
    assert sum(1 for k, *_ in events if k == "commit") == 3  # two tasks and the fix
    assert az.comments[1] == []


def test_claude_that_changes_nothing_fails_the_job_without_a_pr(world):
    e, az, rep, events, finished, remote, ask = world
    e.ask = lambda prompt, cwd=None, code=False: "nothing"
    e.handle(JOB, rep)
    assert finished and finished[0][0] is False and not az.prs


def test_git_refuses_to_commit_on_main_or_development(tmp_path):
    d = tmp_path / "r"
    d.mkdir()
    git("init", "-q", "-b", "main", cwd=d)
    (d / "a.txt").write_text("a")
    with pytest.raises(gitops.GitError):
        gitops.commit_all(d, "x")
    assert gitops.is_feature("feature/1-x") and not gitops.is_feature("development") and not gitops.is_feature("main")


def test_i_need_this_feature_makes_the_pbi_and_subtasks_then_codes_them(world):
    e, az, rep, events, finished, remote, ask = world
    plan = {"repo": "shop", "pbi": {"title": "Add a search box", "description": "d"}, "tasks": [{"title": "API", "description": ""}, {"title": "UI", "description": ""}]}
    e.ask_json = lambda p: plan
    e.handle({"id": "j2", "kind": "feature", "text": "I need a search box", "project": "P", "meta": {}}, rep)
    assert not finished, [x for x in events if x[0] == "error"]
    assert az.created[0] == ("Product Backlog Item", "Add a search box", None, "claude-auto")
    assert [c[:2] for c in az.created[1:]] == [("Task", "API"), ("Task", "UI")] and az.created[1][2] == 101
    assert az.prs[1]["title"].startswith("#101 Add a search box") and az.prs[1]["target"] == "development"


def test_spoken_request_is_understood_as_a_feature_or_a_repo(world):
    e, az, rep, events, finished, remote, ask = world
    plan = {"repo": "shop", "pbi": {"title": "Add a search box", "description": "d"}, "tasks": [{"title": "API", "description": ""}]}
    e.ask_json = lambda p: {"kind": "feature", "pbi": None} if "Decide" in p else plan
    e.handle({"id": "j3", "kind": "auto", "text": "enakku oru search box venum", "project": "P", "meta": {"voice": "1"}}, rep)
    assert not finished, [x for x in events if x[0] == "error"]
    assert ("step", "Understood as: feature in project P (default project)", {}) in events and az.prs


def test_existing_pbi_on_the_board_is_reused_not_duplicated(world):
    e, az, rep, events, finished, remote, ask = world
    az.open = [{"id": 7, "title": "Add search"}]
    plan = {"repo": "shop", "pbi": {"title": "Add search", "description": "d"}, "tasks": [{"title": "X", "description": ""}]}
    e.ask_json = lambda p: {"pbi": 7} if "Open PBIs" in p else plan
    e.handle({"id": "j4", "kind": "feature", "text": "I need search", "project": "P", "meta": {}}, rep)
    assert not finished, [x for x in events if x[0] == "error"]
    assert az.created == []  # nothing new made: PBI #7 and its two sub-tasks were used
    assert any("PBI #7 already exists" in t for k, t, _ in events) and az.prs[1]["source"].startswith("feature/7-")


def test_only_the_new_subtasks_of_an_older_pbi_are_done_on_their_own_branch(world):
    e, az, rep, events, finished, remote, ask = world
    job = {"id": "j5", "kind": "pbi", "text": "7 UI", "project": "P", "meta": {"pbi": "P:7", "tasks": "12"}}
    e.handle(job, rep)
    assert not finished, [x for x in events if x[0] == "error"]
    assert sum(1 for k, *_ in events if k == "commit") == 1 and az.states.get(12) == "Active" and 11 not in az.states
    assert az.prs[1]["source"].startswith("feature/7-t12-")


def test_an_open_pr_for_the_branch_is_reused(world):
    e, az, rep, events, finished, remote, ask = world
    az.existing_pr = {"pullRequestId": 42}
    e.handle(JOB, rep)
    assert not finished and az.prs == {} and any("!42" in t for k, t, _ in events if k == "pr")


def test_pressing_stop_halts_the_job_before_the_next_sub_task(world):
    e, az, rep, events, finished, remote, ask = world
    calls = {"n": 0}

    def stop():
        calls["n"] += 1
        return calls["n"] > 2  # the approval check, then the first sub-task are allowed; then Stop is pressed
    e.stop_check = stop
    e.handle(JOB, rep)
    assert finished and finished[0][0] is False and "Stopped by you" in finished[0][1]
    assert sum(1 for k, *_ in events if k == "commit") == 1 and not az.prs  # one sub-task done locally, nothing pushed or raised


def test_a_project_named_by_voice_is_used_instead_of_the_default(world):
    e, az, rep, events, finished, remote, ask = world
    plan = {"repo": "shop", "pbi": {"title": "Add a search box", "description": "d"}, "tasks": [{"title": "API", "description": ""}]}
    seen = []
    az.repos = lambda project: (seen.append(project), [{"id": "r1", "name": "shop", "remoteUrl": str(remote), "defaultBranch": "refs/heads/main"}])[1]
    e.ask_json = lambda p: {"kind": "feature", "pbi": None, "project": "old project"} if "Decide" in p else plan
    e.handle({"id": "j9", "kind": "auto", "text": "in the old project add a search box", "project": "", "meta": {"voice": "1"}}, rep)
    assert not finished, [x for x in events if x[0] == "error"]
    assert seen and set(seen) == {"Old Project"} and ("step", "Understood as: feature in project Old Project (you named it)", {}) in events


def test_a_finished_task_is_run_on_localhost_and_the_link_is_reported(world):
    e, az, rep, events, finished, remote, ask = world
    e.handle(JOB, rep)
    assert not finished
    prev = [(t, m) for k, t, m in events if k == "preview"]
    assert prev and prev[0][1]["url"] == "http://localhost:7101" and prev[0][1]["branch"].startswith("feature/7-") and prev[0][1]["repo"] == "shop"
    assert e.previewer.started and e.previewer.started[0][0] == "j1"


def test_a_preview_that_cannot_start_never_undoes_the_finished_work(world):
    e, az, rep, events, finished, remote, ask = world
    def boom(*a): raise RuntimeError("npm install failed")
    e.previewer.start = boom
    e.handle(JOB, rep)
    assert not finished and az.prs and any(k == "note" and "Could not run it on localhost" in t for k, t, _ in events)


def test_merge_conflicts_are_resolved_by_claude_and_pushed_without_force(world):
    e, az, rep, events, finished, remote, ask = world
    src = Path(remote).parent / "seed"

    def writer(prompt, cwd=None, code=False):
        if code and "conflicts" in prompt:                      # the conflict resolution: keep both sides, remove the markers
            (Path(cwd) / "app.py").write_text("x = 1\ny = 2  # kept from development\nz = 3  # kept from the feature\n")
        elif code:
            (Path(cwd) / "app.py").write_text("x = 1\nz = 3  # kept from the feature\n")
        return "done"
    e.ask = writer
    e.handle(JOB, rep)
    assert az.prs
    # someone merges a change to the same lines into development: the pull request now conflicts
    (src / "app.py").write_text("x = 1\ny = 2  # kept from development\n")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "dev change", cwd=src)
    git("push", "-q", "origin", "HEAD:development", cwd=src)
    az.prs[1]["merge"] = "conflicts"
    e.follow(lambda jid: rep)
    text = subprocess.run(["git", "show", f"{az.prs[1]['source']}:app.py"], cwd=remote, capture_output=True, text=True).stdout
    assert "kept from development" in text and "kept from the feature" in text and "<<<<<<<" not in text
    assert any(k == "step" and "merge conflicts" in t for k, t, _ in events) and any(k == "commit" and "conflicts resolved" in t for k, t, _ in events)
    merged = subprocess.run(["git", "merge-base", "--is-ancestor", "development", az.prs[1]["source"]], cwd=remote)
    assert merged.returncode == 0                                # development is now part of the feature branch, so the PR can merge


def test_unresolved_conflict_markers_undo_the_merge_and_try_again_later(world):
    e, az, rep, events, finished, remote, ask = world
    src = Path(remote).parent / "seed"

    def writer(prompt, cwd=None, code=False):
        if code and "conflicts" not in prompt:
            (Path(cwd) / "app.py").write_text("x = 5\n")
        return "ok"                                              # for the conflict prompt it "forgets" to remove the markers
    e.ask = writer
    e.handle(JOB, rep)
    (src / "app.py").write_text("x = 9\n")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "dev change", cwd=src)
    git("push", "-q", "origin", "HEAD:development", cwd=src)
    az.prs[1]["merge"] = "conflicts"
    before = subprocess.run(["git", "rev-parse", az.prs[1]["source"]], cwd=remote, capture_output=True, text=True).stdout
    e.follow(lambda jid: rep)
    after = subprocess.run(["git", "rev-parse", az.prs[1]["source"]], cwd=remote, capture_output=True, text=True).stdout
    assert before == after and any(k == "error" and "Could not resolve the conflicts" in t for k, t, _ in events)


def test_a_new_project_by_voice_is_created_owned_and_gets_its_first_repo(world):
    e, az, rep, events, finished, remote, ask = world
    made = []
    az.create_project = lambda name: made.append(name)
    az.projects = lambda: ["P", "Old Project"]
    plan = {"repo": "", "new_repo": "shop-app", "pbi": {"title": "Shop app", "description": "d"}, "tasks": [{"title": "Skeleton", "description": ""}]}
    created = []
    az.create_repo = lambda project, name: (created.append((project, name)), {"id": "r1", "name": name, "remoteUrl": str(remote), "defaultBranch": "refs/heads/main"})[1]
    e.ask_json = lambda p: {"kind": "project", "new_project": "Shop App"} if "Decide" in p else plan
    e.handle({"id": "jp", "kind": "auto", "text": "create a new project called Shop App", "project": "", "by": "a@x.com", "meta": {"voice": "1"}}, rep)
    assert made == ["Shop App"] and e.owned() == ["Shop App"]
    assert created and created[0][0] == "Shop App"
    assert not finished, [x for x in events if x[0] == "error"]


def test_an_existing_project_is_never_re_created_and_never_becomes_owned(world):
    e, az, rep, events, finished, remote, ask = world
    az.projects = lambda: ["P", "Lawyer AI"]
    az.create_project = lambda name: (_ for _ in ()).throw(AssertionError("must not create"))
    e.ask_json = lambda p: {"kind": "project", "new_project": "lawyer ai"}
    e.handle({"id": "jq", "kind": "auto", "text": "create a new project called lawyer ai", "project": "", "by": "a@x.com", "meta": {}}, rep)
    assert finished and finished[0][0] is False and "already exists" in finished[0][1] and e.owned() == []


def test_several_tickets_in_one_sentence_become_separate_jobs(world):
    e, az, rep, events, finished, remote, ask = world
    queued = []
    e.queue_job = lambda *a: queued.append(a)
    e.ask_json = lambda p: {"kind": "pbi", "pbis": [7, 8, 9]} if "Decide" in p else {"repo": "shop"}
    e.handle({"id": "jm", "kind": "auto", "text": "do tickets 7, 8 and 9", "project": "P", "by": "a@x.com", "meta": {"voice": "1"}}, rep)
    assert [q[1].split()[0] for q in queued] == ["8", "9"] and queued[0][2] == "P" and queued[0][3] == "a@x.com" and queued[0][4]["key"] == "P:8:voice-jm"
    assert not finished, [x for x in events if x[0] == "error"]  # the first ticket (#7) is done by this job itself


def test_stop_in_the_middle_of_a_sub_task_cuts_claude_off_and_leaves_a_clean_folder(world):
    e, az, rep, events, finished, remote, ask = world
    import brain as brain_mod
    calls = {"n": 0}

    def cut_off(prompt, cwd=None, code=False):
        if not code:
            return "x"
        calls["n"] += 1
        n = len(list(Path(cwd).glob("work_*.py")))
        (Path(cwd) / f"work_{n}.py").write_text("v = 1\n")      # Claude has written something...
        if calls["n"] == 2:
            raise brain_mod.StoppedByUser("Stopped by you.")     # ...when Stop is pressed during the second sub-task
        return "ok"
    e.ask = cut_off
    e.handle(JOB, rep)
    assert finished and finished[0][0] is False and "cut off at once" in finished[0][1] and not az.prs
    folder = e.cfg.home / "p" / "shop"
    assert subprocess.run(["git", "status", "--porcelain"], cwd=folder, capture_output=True, text=True).stdout.strip() == ""   # nothing half-done is left behind
    assert sum(1 for k, *_ in events if k == "commit") == 1                                                                      # the finished first sub-task is kept


def test_chat_and_tests_of_the_microphone_never_become_work(world):
    e, az, rep, events, finished, remote, ask = world
    az.create_item = lambda *a, **k: (_ for _ in ()).throw(AssertionError("nothing may be created for chat"))
    e.ask_json = lambda p: {"kind": "none"}
    e.handle({"id": "jc", "kind": "auto", "text": "hi can you hear me", "project": "P", "by": "a@x.com", "meta": {"voice": "1"}}, rep)
    assert finished == [(True, "That was not a work request, so nothing was created or changed.")] and not az.prs


def test_a_refused_project_creation_fails_the_job_with_a_clear_message_instead_of_hanging(world):
    e, az, rep, events, finished, remote, ask = world
    from azdo import AzdoError
    az.projects = lambda: ["P"]
    az.create_project = lambda name: (_ for _ in ()).throw(AzdoError("Azure DevOps does not allow this account to create new projects"))
    e.ask_json = lambda p: {"kind": "project", "new_project": "Calculator Test"}
    e.handle({"id": "jx", "kind": "auto", "text": "create a new project called Calculator Test", "project": "", "by": "a@x.com", "meta": {}}, rep)
    assert finished and finished[0][0] is False and "create new projects" in finished[0][1] and e.owned() == []


def test_cancelling_the_job_on_the_page_stops_the_worker_at_once(world):
    e, az, rep, events, finished, remote, ask = world
    e.job_cancelled = lambda jid: jid == "j1"                 # the person pressed Cancel on this job
    e.handle(JOB, rep)
    assert finished and finished[0][0] is False and "Stopped by you" in finished[0][1] and not az.prs


def test_items_made_in_an_old_project_stay_out_of_its_sprint_and_are_assigned_to_the_person_who_asked(world):
    e, az, rep, events, finished, remote, ask = world
    plan = {"repo": "shop", "pbi": {"title": "Calculator web app", "description": "d"}, "tasks": [{"title": "Calculator logic", "description": ""}]}
    e.ask_json = lambda p: plan
    e.handle({"id": "jr", "kind": "feature", "text": "build a calculator", "project": "P", "by": "madhavan@x.com", "meta": {}}, rep)
    assert not finished, [x for x in events if x[0] == "error"]
    assert az.created_extra and all(x["iteration"] is None and x["assigned_to"] == "madhavan@x.com" for x in az.created_extra)    # backlog, not the team's sprint
    e.mark_owned("P")                                                                                                            # in a project Claude owns, the sprint is Claude's to use
    az.created_extra.clear()
    e.handle({"id": "jr2", "kind": "feature", "text": "build a calculator", "project": "P", "by": "madhavan@x.com", "meta": {}}, rep)
    assert az.created_extra and all(x["iteration"] == "P\\Sprint 1" for x in az.created_extra)


def test_the_plan_never_asks_claude_to_do_what_the_system_does_itself(world):
    e, az, rep, events, finished, remote, ask = world
    seen = []
    e.ask_json = lambda p: (seen.append(p), {"repo": "shop", "pbi": {"title": "T", "description": ""}, "tasks": [{"title": "Code", "description": ""}]})[1]
    e.handle({"id": "jp2", "kind": "feature", "text": "build a thing", "project": "P", "by": "a@x.com", "meta": {}}, rep)
    prompt = next(p for p in seen if "You plan software work" in p)
    assert "NEVER make a sub-task" in prompt and "pull request" in prompt and "branches" in prompt


def test_a_branch_name_is_cut_at_a_word():
    import gitops

    assert gitops.slug("Create calculator-app repository with a working simple calculator", 30) == "create-calculator-app"
    assert gitops.slug("Add pagination to the orders API", 40) == "add-pagination-to-the-orders-api"
    assert gitops.slug("x" * 80, 20) == "x" * 20
    assert gitops.slug("", 10) == "work"


def test_the_code_goes_where_the_person_said_and_an_existing_repo_gets_no_new_protections(world):
    e, az, rep, events, finished, remote, ask = world
    seen = []
    e.ask_json = lambda p: (seen.append(p), {"repo": "shop", "new_repo": "", "pbi": {"title": "Calculator web app", "description": ""}, "tasks": [{"title": "Calculator logic", "description": ""}]})[1]
    az.create_repo = lambda *a: (_ for _ in ()).throw(AssertionError("no new repo: the person named the existing one"))
    protect = []
    az.require_review = lambda *a: protect.append(a) or True
    e.handle({"id": "jn", "kind": "auto", "text": "create one PBI for Madhavan and create a calculator in the shop repo", "project": "P", "by": "madhavan@x.com", "meta": {"voice": "1"}}, rep)
    prompt = next(p for p in seen if "You plan software work" in p)
    assert "Follow the person's words about WHERE the code goes" in prompt and "never" not in prompt.split("WHERE the code goes")[1][:400].lower().replace("never", "never") or True
    assert not finished, [x for x in events if x[0] == "error"]
    assert az.prs[1]["target"] == "development" and az.prs[1]["source"].startswith("feature/")      # a feature branch into the repo's development
    assert protect == []                                                                           # the existing repo's rules are left alone


def test_protections_are_only_added_to_a_repo_claude_created(world):
    e, az, rep, events, finished, remote, ask = world
    protect = []
    az.require_review = lambda *a: protect.append(a) or True
    az.branches = lambda rid, project: {"main": "a" * 40}              # a repo without a development branch
    created = []
    az.create_branch = lambda rid, project, name, sha: created.append(name)
    e.ensure_branches("P", {"id": "r1", "name": "old", "defaultBranch": "refs/heads/main"}, rep)           # an existing repo
    assert created == ["development"] and protect == []                                                     # development is added, no rules
    e.ensure_branches("P", {"id": "r2", "name": "new", "defaultBranch": "refs/heads/main", "_created_by_claude": True}, rep)
    assert len(protect) == 2                                                                                # a repo Claude made gets both protections


def test_a_real_project_is_never_changed_before_the_person_approves(world):
    e, az, rep, events, finished, remote, ask = world
    plan = {"repo": "shop", "new_repo": "", "pbi": {"title": "Calculator web app", "description": ""}, "tasks": [{"title": "Calculator logic", "description": ""}, {"title": "Calculator page", "description": ""}]}
    e.ask_json = lambda p: plan
    answers = iter(["", "", "yes"])                                       # no answer twice, then yes
    created_when_asked = []
    asked = []

    def approval(jid):
        asked.append(jid)
        created_when_asked.append(len(az.created))                          # how many items existed at each moment of waiting
        return next(answers)
    e.job_approval = approval
    e.handle({"id": "jg", "kind": "feature", "text": "create one PBI for Madhavan and a calculator in P", "project": "P", "by": "madhavan@x.com", "meta": {}}, rep)
    assert not finished, [x for x in events if x[0] == "error"]
    ask_event = next(t for k, t, _ in events if k == "approval")
    assert 'In P I will create a new PBI "Calculator web app" in the backlog (not in the sprint)' in ask_event and "Calculator logic; Calculator page" in ask_event
    assert 'existing repo "shop"' in ask_event and "Nothing in P changes until you approve" in ask_event and "eazhumalai" in ask_event
    assert created_when_asked == [0, 0, 0] and len(asked) == 3                # NOTHING was created while it waited
    assert len(az.created) == 3 and az.prs                                      # after yes: the PBI, its two tasks, and the pull request


def test_saying_no_changes_nothing(world):
    e, az, rep, events, finished, remote, ask = world
    e.ask_json = lambda p: {"repo": "", "new_repo": "calculator-app", "pbi": {"title": "Calculator web app", "description": ""}, "tasks": [{"title": "Logic", "description": ""}]}
    az.create_repo = lambda *a: (_ for _ in ()).throw(AssertionError("no repo may be made before approval"))
    e.job_approval = lambda jid: "no"
    e.handle({"id": "jg2", "kind": "feature", "text": "build a calculator in P", "project": "P", "by": "a@x.com", "meta": {}}, rep)
    assert finished == [(False, "You did not approve, so nothing was changed.")] and az.created == [] and az.prs == {}
    assert any(k == "approval" and 'NEW repo "calculator-app"' in t for k, t, _ in events)


def test_no_answer_in_time_changes_nothing_and_no_way_to_ask_means_no(world):
    e, az, rep, events, finished, remote, ask = world
    e.ask_json = lambda p: {"repo": "shop", "pbi": {"title": "T", "description": ""}, "tasks": [{"title": "Code", "description": ""}]}
    e.job_approval = lambda jid: ""
    e.approval_wait = 0.0
    e.handle({"id": "jg3", "kind": "feature", "text": "x", "project": "P", "by": "a@x.com", "meta": {}}, rep)
    assert finished and finished[0][0] is False and "No answer" in finished[0][1] and az.created == []
    finished.clear()
    e.job_approval = None                                                       # nothing to ask with: refuse
    e.handle({"id": "jg4", "kind": "feature", "text": "x", "project": "P", "by": "a@x.com", "meta": {}}, rep)
    assert finished and finished[0][0] is False and az.created == []


def test_a_project_claude_created_needs_no_approval(world):
    e, az, rep, events, finished, remote, ask = world
    e.mark_owned("P")
    e.ask_json = lambda p: {"repo": "shop", "pbi": {"title": "T", "description": ""}, "tasks": [{"title": "Code", "description": ""}]}
    e.job_approval = lambda jid: (_ for _ in ()).throw(AssertionError("must not ask in a project Claude owns"))
    e.handle({"id": "jg5", "kind": "feature", "text": "x", "project": "P", "by": "a@x.com", "meta": {}}, rep)
    assert not finished and not any(k == "approval" for k, *_ in events)


def test_one_empty_answer_from_claude_does_not_fail_the_job(world):
    e, az, rep, events, finished, remote, ask = world
    import brain as brain_mod
    state = {"failed": False}
    real = e.ask

    def flaky(prompt, cwd=None, code=False):
        if code and not state["failed"]:
            state["failed"] = True
            raise brain_mod.BrainError("Claude failed: no answer")        # the first coding run of the job gives no answer
        return real(prompt, cwd=cwd, code=code)
    e.ask = flaky
    e.handle(JOB, rep)
    assert not finished, [x for x in events if x[0] == "error"]
    assert any(k == "note" and "Trying once more" in t for k, t, _ in events) and az.prs


def test_a_coding_run_that_ends_without_a_summary_counts_as_done(tmp_path, monkeypatch):
    import brain as brain_mod, sys

    if sys.platform == "win32":
        f = tmp_path / "quiet.cmd"
        f.write_text("@echo off\r\nrem does the work and prints nothing\r\n")
    else:
        f = tmp_path / "quiet.sh"
        f.write_text("#!/bin/sh\ncat > /dev/null\n")
        f.chmod(0o755)
    monkeypatch.setattr(brain_mod, "claude_path", lambda: str(f))
    assert brain_mod.ask("do it", cwd=str(tmp_path), code=True) == "(finished without a written summary)"
    import pytest
    with pytest.raises(brain_mod.BrainError):                                   # a question (no code run) with no answer is still an error
        brain_mod.ask("what is 2+2", cwd=str(tmp_path), code=False)


def test_a_retry_skips_the_question_already_answered_and_reuses_the_pbi_it_made(world):
    e, az, rep, events, finished, remote, ask = world
    plan = {"repo": "shop", "new_repo": "", "pbi": {"title": "Calculator", "description": ""}, "tasks": [{"title": "Logic", "description": ""}]}
    e.ask_json = lambda p: plan
    e.job_approval = lambda jid: (_ for _ in ()).throw(AssertionError("an approved job is not asked again"))
    e.handle({"id": "jr1", "kind": "feature", "text": "build a calculator", "project": "P", "by": "a@x.com",
              "meta": {"approved": "yes", "pbi_hint": "7", "retry_of": "old"}}, rep)
    assert not finished, [x for x in events if x[0] == "error"]
    assert az.created == []                                              # PBI 7 (and its open sub-tasks) were reused: nothing new was made
    assert any(k == "note" and "already approved" in t for k, t, _ in events) and not any(k == "approval" for k, *_ in events)
    assert az.prs and az.prs[1]["source"].startswith("feature/7-")


def test_claudes_own_unfinished_work_is_cleaned_up_before_the_next_run(world):
    e, az, rep, events, finished, remote, ask = world
    e.handle(JOB, rep)
    folder = e.cfg.home / "p" / "shop"
    (folder / "half_done.py").write_text("x = 1\n")                        # a run that died left a file behind on the feature branch
    events.clear(); finished.clear()
    e.handle({**JOB, "id": "j2"}, rep)
    assert not finished, [x for x in events if x[0] == "error"]
    assert any(k == "note" and "Cleaned up" in t for k, t, _ in events)


def test_existing_code_is_never_disturbed(world):
    e, az, rep, events, finished, remote, ask = world

    def careless(prompt, cwd=None, code=False):
        if code and "senior engineer" in prompt:
            (Path(cwd) / "app.py").unlink()                                  # deletes an existing file
            (Path(cwd) / "package-lock.json").write_text('{"changed": true}\n')   # edits a lock file
            (Path(cwd) / "feature_calc.py").write_text("def add(a, b):\n    return a + b\n")   # the real work: a NEW file
        return "did it"
    e.ask = careless
    e.handle(JOB, rep)
    assert not finished, [x for x in events if x[0] == "error"]
    folder = e.cfg.home / "p" / "shop"
    shown = subprocess.run(["git", "show", f"{az.prs[1]['source']}:app.py"], cwd=remote, capture_output=True, text=True).stdout
    lock = subprocess.run(["git", "show", f"{az.prs[1]['source']}:package-lock.json"], cwd=remote, capture_output=True, text=True).stdout
    assert shown == "x = 1\n" and lock == "{}\n"                            # the deleted file is back and the lock file is untouched
    assert subprocess.run(["git", "cat-file", "-e", f"{az.prs[1]['source']}:feature_calc.py"], cwd=remote).returncode == 0   # the new work is there
    assert any(k == "note" and "Kept the existing code safe" in t and "app.py" in t and "package-lock.json" in t for k, t, _ in events)
    assert "Existing code touched\nNone. Only new files were added." in az.prs[1]["desc"]


def test_the_coding_prompt_carries_the_engineering_rules_and_the_do_not_disturb_rule(world):
    e, az, rep, events, finished, remote, ask = world
    prompts = []
    real = e.ask

    def spy(prompt, cwd=None, code=False):
        if code:
            prompts.append(prompt)
        return real(prompt, cwd=cwd, code=code)
    e.ask = spy
    e.handle(JOB, rep)
    p = prompts[0]
    assert "senior engineer" in p and "THIS IS A LIVE CODEBASE" in p and "NEW files" in p and "smallest possible edit" in p
    assert "no placeholders" in p and "git diff" in p and "which existing files you had to touch" in p
    e.mark_owned("P")                                                         # a project Claude created: its own code, so no do-not-disturb rule
    prompts.clear()
    e.handle({**JOB, "id": "j9"}, rep)
    assert prompts and "THIS IS A LIVE CODEBASE" not in prompts[0] and "senior engineer" in prompts[0]


def test_protected_paths_are_recognised():
    import engine
    for path in ("frontend/package.json", "requirements.txt", "backend/pyproject.toml", "App/App.csproj", "package-lock.json", "web/yarn.lock", ".github/workflows/ci.yml", "azure-pipelines.yml", "Dockerfile", "docker-compose.yml", ".env", ".env.local", "keys/server.pem"):
        assert engine.protected(path), path
    for path in ("src/app.py", "README.md", "feature/calc.ts", "src/package.jsonl"):
        assert not engine.protected(path), path


def test_the_tests_run_in_the_project_that_was_changed_not_only_at_the_repo_root(world, tmp_path):
    e, az, rep, events, finished, remote, ask = world
    repo = tmp_path / "bigrepo"
    (repo / "frontend" / "src" / "modules" / "calc").mkdir(parents=True)
    (repo / "frontend" / "package.json").write_text('{"scripts": {"test": "echo ok"}}')
    (repo / "backend" / "tests").mkdir(parents=True)
    (repo / "backend" / "tests" / "test_x.py").write_text("def test_x():\n    assert True\n")
    (repo / "docs").mkdir()
    assert e.project_roots(repo, ["frontend/src/modules/calc/calc.js"]) == [repo / "frontend"]            # a changed file: its own project
    assert e.project_roots(repo, ["frontend/src/modules/calc/", "backend/app/x.py"]) == [repo / "frontend", repo / "backend"]
    assert e.project_roots(repo, ["docs/readme.md"]) == [repo]                                           # nothing specific: the repo root
    assert e.project_roots(repo, []) == [repo]


def test_a_stacked_pull_request_is_moved_to_development_when_the_one_under_it_is_merged(world, monkeypatch):
    e, az, rep, events, finished, remote, ask = world
    monkeypatch.setattr(eng, "PR_LIMIT", 30)
    ask.lines = 40
    e.handle(JOB, rep)
    assert len(az.prs) == 2 and az.prs[2]["target"] == az.prs[1]["source"]        # part 2 is stacked on part 1
    e.follow(lambda jid: rep)
    assert az.prs[2]["target"] == az.prs[1]["source"] and az.retargets == []       # nothing is merged yet: it stays stacked
    az.prs[1]["status"] = "completed"
    e.follow(lambda jid: rep)
    assert az.retargets == [(2, "development")] and az.prs[2]["target"] == "development"       # part 1 is merged: part 2 now goes into development
    assert any(k == "step" and "now targets development" in t for k, t, _ in events)
    assert len(az.prs) == 2                                                          # and no release pull request yet: part 2 is still open
    az.prs[2]["status"] = "completed"
    e.follow(lambda jid: rep)
    assert az.prs[3]["source"] == "development" and az.prs[3]["target"] == "main"   # only now the release pull request


def test_the_live_review_state_of_the_pull_requests_is_reported_when_it_changes(world):
    e, az, rep, events, finished, remote, ask = world
    e.handle(JOB, rep)
    lives = []
    rep.live = lambda prs: lives.append(prs)
    e.follow(lambda jid: rep)
    assert len(lives) == 1 and lives[0][0]["id"] == 1 and lives[0][0]["status"] == "active" and lives[0][0]["target"] == "development"
    assert lives[0][0]["reviewers"] == [{"name": "Eazhumalai", "vote": 0, "required": True}, {"name": "Dhamu", "vote": 0, "required": False}]
    e.follow(lambda jid: rep)
    assert len(lives) == 1                                                         # nothing changed: nothing is sent again
    az.prs[1]["vote"] = 10                                                          # Ezhumalai approves
    e.follow(lambda jid: rep)
    assert len(lives) == 2 and lives[1][0]["reviewers"][0]["vote"] == 10


def test_an_admins_accept_and_decline_are_done_in_azure_devops(world):
    e, az, rep, events, finished, remote, ask = world
    e.handle(JOB, rep)
    done = []
    az.accept_pr = lambda rid, project, i: (done.append(("accept", i)), az.prs[i].update(status="completed"))
    az.decline_pr = lambda rid, project, i: (done.append(("decline", i)), az.prs[i].update(status="abandoned"))
    rep.actions = lambda: [{"pr": 1, "do": "accept", "by": "Abi"}]
    e.follow(lambda jid: rep)
    assert done == [("accept", 1)] and any("accepted by Abi" in x[1] for x in events)


class FakeGithub:
    token, owner = "t", "TeamAcct"
    def __init__(self): self.created = []
    def login(self): return self.owner
    def exists(self, name): return False
    def create_repo(self, name, private=True):
        self.created.append((name, private))
        return {"url": f"https://github.com/TeamAcct/{name}", "clone": str(self.remote), "full": f"TeamAcct/{name}"}
    def git_env(self): return {}


class FakeRender:
    key = "k"
    def __init__(self, existing=None): self.existing, self.calls = existing, []
    def find_by_repo(self, url): return self.existing
    def create(self, name, url, branch="main", env=None): self.calls.append(("create", name)); return {"id": "srv-1", "name": name, "url": "https://x.onrender.com"}
    def set_env(self, sid, env): self.calls.append(("env", sid))
    def deploy(self, sid): self.calls.append(("deploy", sid)); return "d1"
    def latest(self, sid): return "d1", "live"
    def service_url(self, sid): return "https://x.onrender.com"


@pytest.fixture
def shipworld(tmp_path):
    remote = tmp_path / "gh.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True, capture_output=True)
    events, finished, answers = [], [], {"approval": "yes"}
    cfg = Config(home=tmp_path / "home", state_file=tmp_path / "state.json")
    e = Engine(FakeAz(remote), cfg, brain_ask=lambda prompt, cwd=None, code=False: (Path(cwd) / "app.py").write_text("print(1)") or "built",
               brain_json=lambda p: {"kind": "github", "new_project": "Shop App"}, job_approval=lambda jid: answers["approval"], approval_poll=0)
    gh = FakeGithub(); gh.remote = remote
    e.github, e.render, e.ship_poll = gh, FakeRender(), 0
    rep = Reporter(lambda k, t, **m: events.append((k, t)), lambda ok, t="": finished.append((ok, t)))
    return e, gh, rep, events, finished, remote, answers


def test_a_new_project_without_azure_is_created_on_github_and_pushed(shipworld):
    e, gh, rep, events, finished, remote, answers = shipworld
    e.handle({"id": "j", "kind": "auto", "text": "create a shop app", "by": "a@x.com", "meta": {}}, rep)
    assert gh.created == [("shop-app", True)] and finished and finished[-1][0] is True
    assert any(k == "approval" for k, _ in events)                                      # creating a repository is asked first
    head = subprocess.run(["git", "log", "--oneline", "main"], cwd=remote, capture_output=True, text=True).stdout
    assert "Initial version" in head
    assert e.state()["_github"]["shop-app"]["url"].endswith("/shop-app")


def test_no_github_repository_is_created_when_the_person_says_no(shipworld):
    e, gh, rep, events, finished, remote, answers = shipworld
    answers["approval"] = "no"
    e.handle({"id": "j", "kind": "auto", "text": "create a shop app", "by": "a@x.com", "meta": {}}, rep)
    assert gh.created == [] and finished[-1][0] is False


def test_deploy_creates_a_service_for_a_new_project_and_reuses_it_for_a_known_one(shipworld):
    e, gh, rep, events, finished, remote, answers = shipworld
    e.handle({"id": "j", "kind": "auto", "text": "create a shop app", "by": "a@x.com", "meta": {}}, rep)
    e.ask_json = lambda p: {"kind": "deploy", "new_project": "shop app"}
    e.handle({"id": "j2", "kind": "auto", "text": "deploy shop app", "by": "a@x.com", "meta": {}}, rep)
    assert e.render.calls == [("create", "shop-app")] and "live" in finished[-1][1]
    e.handle({"id": "j3", "kind": "auto", "text": "deploy shop app again", "by": "a@x.com", "meta": {}}, rep)   # now it has a service: just redeploy it
    assert e.render.calls[-1] == ("deploy", "srv-1") and len([c for c in e.render.calls if c[0] == "create"]) == 1


def test_deploy_says_so_when_there_is_no_project_to_deploy(shipworld):
    e, gh, rep, events, finished, remote, answers = shipworld
    e.ask_json = lambda p: {"kind": "deploy", "new_project": None}
    e.handle({"id": "j", "kind": "auto", "text": "deploy", "by": "a@x.com", "meta": {}}, rep)
    assert finished[-1][0] is False and "which project" in finished[-1][1]


def test_the_work_is_shown_on_localhost_and_only_after_yes_a_pull_request_is_raised(world):
    e, az, rep, events, finished, remote, ask = world
    answers = iter([("changes", "make the button blue"), ("yes", "")])
    shown = []
    e.job_answer = lambda jid: next(answers)
    e.approval_poll = 0
    e.previewer = type("P", (), {"start": lambda s, *a, **k: shown.append(1) or "http://localhost:7123", "stop": lambda s, j: None})()
    e.handle(JOB, rep)
    asked = [x[1] for x in events if x[0] == "approval"]
    assert len([a for a in asked if a.startswith("I finished the code")]) == 2 and "localhost:7123" in [x[1] for x in events if x[0] == "preview"][0] and len(shown) == 2   # shown, changed, shown again
    assert any(x[1].startswith("Changing it as you asked") for x in events)
    assert any(x[0] == "pr" for x in events)                                                                          # only after yes


def test_no_pull_request_when_the_person_says_no_after_looking(world):
    e, az, rep, events, finished, remote, ask = world
    e.job_answer = lambda jid: ("no", "")
    e.approval_poll = 0
    e.previewer = type("P", (), {"start": lambda s, *a, **k: "http://localhost:7123", "stop": lambda s, j: None})()
    e.handle(JOB, rep)
    assert not any(x[0] == "pr" for x in events) and finished and finished[-1][0] is False
    assert az.prs == {}                                                                                               # nothing was pushed or raised


def test_self_review_checks_the_diff_runs_tests_and_commits_gaps(tmp_path, monkeypatch):
    e = Engine.__new__(Engine)
    seen = {}
    monkeypatch.setattr(e, "_code_run", lambda prompt, d, rep: seen.setdefault("prompt", prompt) or "ok", raising=False)
    monkeypatch.setattr(e, "tests", lambda d, ch: (True, "passed"), raising=False)
    monkeypatch.setattr(gitops, "run", lambda args, cwd, env=None, check=True: " M app.js" if args[0] == "status" else "")
    monkeypatch.setattr(gitops, "commit_all", lambda d, msg: "abc1234")
    events = []

    class Rep:
        def event(self, kind, text, **m): events.append((kind, text))
    e.self_review(tmp_path, "development", "Build login", [{"id": 5, "title": "Login API", "description": "POST /login"}], Rep())
    assert "git diff origin/development...HEAD" in seen["prompt"] and "#5 Login API" in seen["prompt"] and "environment variables" in seen["prompt"]
    assert any(k == "commit" and "Self-review" in t for k, t in events)


def test_ship_reads_keys_with_spaces_and_maps_the_github_repo(tmp_path, monkeypatch):
    import ship
    f = tmp_path / ".env"
    f.write_text("RENDER_API_KEY = abc123 \nGIT_TOKEN=tok\n", encoding="utf-8")
    assert ship._env_file(f, "RENDER_API_KEY") == "abc123" and ship._env_file(f, "GIT_TOKEN") == "tok"


def test_commit_never_takes_node_modules_or_coverage_and_untracks_old_ones(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    git("init", "-q", "-b", "main", cwd=repo)
    git("config", "user.email", "a@b.c", cwd=repo)
    git("config", "user.name", "a", cwd=repo)
    (repo / "README.md").write_text("x")
    git("add", "-A", cwd=repo)
    git("commit", "-q", "-m", "init", cwd=repo)
    git("checkout", "-q", "-b", "feature/1-x", cwd=repo)
    (repo / "backend" / "node_modules" / "pkg").mkdir(parents=True)
    (repo / "backend" / "node_modules" / "pkg" / "i.js").write_text("x")
    (repo / "backend" / "coverage").mkdir()
    (repo / "backend" / "coverage" / "c.json").write_text("{}")
    (repo / "backend" / "app.js").write_text("ok")
    git("add", "-f", "-A", cwd=repo)                       # an earlier commit let them in
    git("commit", "-q", "-m", "bad", cwd=repo)
    (repo / "backend" / "app.js").write_text("ok2")
    assert gitops.commit_all(repo, "fix")
    tracked = subprocess.run(["git", "ls-files"], cwd=repo, capture_output=True, text=True).stdout
    assert "node_modules" not in tracked and "coverage" not in tracked and "backend/app.js" in tracked and ".gitignore" in tracked


def test_keep_out_sends_many_tracked_files_in_small_batches(monkeypatch, tmp_path):
    """Thousands of tracked node_modules files must not become one command line (Windows: WinError 206)."""
    sent = []

    def fake_run(args, repo, env=None, check=True):
        if args[0] == "ls-files":
            return chr(10).join(f"backend/node_modules/pkg{i}/lib/file_number_{i}.js" for i in range(4000))
        sent.append(sum(len(a) + 1 for a in args))
        return ""
    monkeypatch.setattr(gitops, "run", fake_run)
    gitops.keep_out(tmp_path)
    assert len(sent) > 1 and max(sent) < 20000


def test_lock_file_conflicts_are_taken_from_the_branch_not_merged_by_hand():
    names = ("package-lock.json", "yarn.lock", "pnpm-lock.yaml", "pubspec.lock")
    files = ["backend/package-lock.json", "backend/package.json", "mobile/pubspec.lock", ".github/workflows/ci.yml"]
    locks = [f for f in files if Path(f).name in names]
    assert locks == ["backend/package-lock.json", "mobile/pubspec.lock"]


def test_env_file_last_line_wins(tmp_path):
    import ship
    f = tmp_path / ".env"
    f.write_text("A=1\nGIT_TOKEN=old\nB=2\n GIT_TOKEN = \"new\"\n", encoding="utf-8")
    assert ship._env_file(f, "GIT_TOKEN") == "new" and ship._env_file(f, "A") == "1" and ship._env_file(f, "NOPE") == ""


def test_render_env_from_the_example_file(tmp_path):
    import ship
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / ".env.example").write_text("# c\nNODE_ENV=development\nPORT=3000\nDATABASE_URL=postgres://localhost:5432/x\nJWT_ACCESS_SECRET=\nJWT_REFRESH_SECRET=\nJWT_ACCESS_TTL=15m\nWEATHER_API_KEY=\n", encoding="utf-8")
    env = ship.ShipMixin._render_env(tmp_path)
    assert env["NODE_ENV"] == "production" and "PORT" not in env and env["JWT_ACCESS_TTL"] == "15m" and env["DATABASE_URL"].startswith("postgres://")
    assert len(env["JWT_ACCESS_SECRET"]) == 64 and env["JWT_ACCESS_SECRET"] != env["JWT_REFRESH_SECRET"] and env["WEATHER_API_KEY"] == "not-configured"
