import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from watcher import watch  # noqa: E402

ME = "me@x.com"


def task(i, parent, tags=""):
    return {"id": i, "title": f"Task {i}", "tags": tags, "parent": parent}


class Az:
    def __init__(self):
        self.tasks, self.tagged, self.pbis = [task(1, 10), task(2, 10)], [], [{"id": 10, "title": "Old", "tags": "", "children": 2}]

    def new_tasks(self, project, me): return list(self.tasks)
    def new_pbis(self, project): return list(self.pbis)
    def add_tag(self, wid, tag): self.tagged.append((wid, tag))


def run(az, seen, queued, now=0.0):
    q = lambda kind, text, project, by, meta: queued.append((kind, text, project, by, meta)) or {"id": "j"}
    return watch(az, ["P"], ME, q, lambda m: None, seen, now)


def test_sub_tasks_already_on_the_board_are_left_alone_and_new_ones_are_picked_up():
    az, queued, seen = Az(), [], {}
    assert run(az, seen, queued) == 0                         # first look: only remembered
    az.tasks += [task(3, 10), task(4, 10), task(5, 20)]       # three new sub-tasks: two under PBI 10 (an OLD PBI), one under PBI 20
    assert run(az, seen, queued) == 2                         # one job per PBI
    by_pbi = {q[4]["pbi"]: q[4] for q in queued}
    assert by_pbi["10"]["tasks"] == "3,4" and by_pbi["20"]["tasks"] == "5" and by_pbi["10"]["key"] == "P:10:3,4"
    assert sorted(az.tagged) == [(3, "claude-picked"), (4, "claude-picked"), (5, "claude-picked")]
    assert run(az, seen, queued) == 0                         # never twice


def test_claude_own_and_unlinked_sub_tasks_are_not_picked():
    az, queued, seen = Az(), [], {}
    run(az, seen, queued)
    az.tasks += [task(6, 10, tags="claude-auto"), task(7, None)]
    assert run(az, seen, queued) == 0
    az.tasks[-1]["parent"] = 10                               # the person links it to a PBI a minute later
    assert run(az, seen, queued) == 1 and queued[0][4]["tasks"] == "7"


def test_a_new_pbi_without_sub_tasks_is_planned_by_claude_after_a_short_wait():
    az, queued, seen = Az(), [], {}
    run(az, seen, queued, 0)
    az.pbis.append({"id": 30, "title": "Add search", "tags": "", "children": 0})
    assert run(az, seen, queued, 10) == 0          # just created: the person may still add their own sub-tasks
    assert run(az, seen, queued, 60) == 0
    assert run(az, seen, queued, 200) == 1         # still empty after two minutes: Claude plans it
    assert queued[0][:3] == ("pbi", "30 Add search", "P") and queued[0][4]["key"] == "P:30:plan" and (30, "claude-picked") in az.tagged
    assert run(az, seen, queued, 400) == 0


def test_a_new_pbi_that_gets_sub_tasks_is_left_to_the_sub_task_watcher():
    az, queued, seen = Az(), [], {}
    run(az, seen, queued, 0)
    az.pbis.append({"id": 31, "title": "Login", "tags": "", "children": 0})
    run(az, seen, queued, 10)
    az.pbis[-1]["children"] = 2
    az.tasks += [task(8, 31), task(9, 31)]
    assert run(az, seen, queued, 500) == 1 and queued[0][4]["tasks"] == "8,9"  # one job for its sub-tasks, none for the PBI itself


def test_a_burst_of_old_looking_sub_tasks_starts_nothing():
    az, queued, seen = Az(), [], {"P": [10]}  # an old memory kept under the bare project name must not count as the sub-task memory
    run(az, seen, queued)                      # first look at sub-tasks: only remembered
    az.tasks += [task(100 + i, 200 + i) for i in range(6)]  # six PBIs get new sub-tasks in one go
    assert run(az, seen, queued) == 0 and queued == []
    assert run(az, seen, queued) == 0


def test_old_projects_are_never_watched_even_when_started_or_listed():
    class OldAz(Az):
        def new_tasks(self, project, me): raise AssertionError("the board of an old project must not even be read")
        def new_pbis(self, project): raise AssertionError("the board of an old project must not even be read")
    queued = []
    q = lambda *a, **k: queued.append(a) or {"id": "j"}
    for name in ("Lawyer AI", "WeCare4U", "lawyer ai"):
        assert watch(OldAz(), [name], ME, q, lambda m: None, {}, 0.0) == 0
    assert queued == []
