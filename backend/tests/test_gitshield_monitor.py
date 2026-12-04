"""Detection layer: each rule fires on the right change, stays quiet on baseline, and degrades honestly."""
import asyncio
import json

import pytest
from sqlalchemy import select

from app.gitshield.audit import verify_chain
from app.gitshield.models import ScanFinding, SecurityAlert, ThreatAssessment
from app.gitshield.monitor import sensitive_file
from app.gitshield.service import GitShieldService
from tests.gitshield_fakes import TOKEN, ME, default_state, factory_for, repo

R = "/repos/me/private-app"
SHA1, SHA2, SHA3 = "a" * 40, "b" * 40, "c" * 40


def api_ok(st, **over):
    """A healthy repo as GitHub reports it at the baseline."""
    api = {
        f"{R}/events": [{"id": "100", "type": "PushEvent", "actor": {"login": "me"}, "payload": {}}],
        f"{R}/branches/main": {"commit": {"sha": SHA1}},
        f"{R}/branches/main/protection": {"enabled": True},
        f"{R}/collaborators": [{"login": "me", "permissions": {"admin": True, "push": True}}],
        f"{R}/invitations": [],
        f"{R}/hooks": [{"id": 1, "active": True, "events": ["push"], "config": {"url": "https://ci.example.com/hook/abc"}}],
        f"{R}/secret-scanning/alerts": [],
        f"{R}/dependabot/alerts": [],
    }
    api.update(over)
    st["api"].update(api)


@pytest.fixture
def env(gs):
    st = default_state()
    st["repos"] = [repo(10, ME, "private-app")]
    svc = GitShieldService(gs, TOKEN, 15, factory_for(st))
    sync = lambda: asyncio.run(svc.sync_now())  # noqa: E731
    return st, svc, gs, sync


def alerts(gs):
    with gs.session() as s:
        return [(a.rule_id, a.severity.value, a.title) for a in s.scalars(select(SecurityAlert).order_by(SecurityAlert.created_at))]


def rules(gs):
    return sorted(r for r, _, _ in alerts(gs))


def test_first_run_sets_baseline_and_raises_nothing(env):
    st, svc, gs, sync = env
    api_ok(st)
    out = sync()
    assert out["status"] == "ok" and out["monitoring"]["checked"] == 1
    assert alerts(gs) == []
    sync()
    assert alerts(gs) == []                                   # unchanged state stays quiet


def test_events_branch_delete_member_fork_public(env):
    st, svc, gs, sync = env
    api_ok(st); sync()
    api_ok(st, **{f"{R}/events": [
        {"id": "105", "type": "DeleteEvent", "actor": {"login": "eve"}, "payload": {"ref_type": "branch", "ref": "main"}},
        {"id": "104", "type": "MemberEvent", "actor": {"login": "me"}, "payload": {"member": {"login": "bob"}, "action": "added"}},
        {"id": "103", "type": "ForkEvent", "actor": {"login": "zed"}, "payload": {"forkee": {"full_name": "zed/private-app"}}},
        {"id": "102", "type": "PublicEvent", "actor": {"login": "me"}, "payload": {}},
        {"id": "100", "type": "PushEvent", "actor": {"login": "me"}, "payload": {}}]})
    sync()
    assert rules(gs) == ["branch.deleted", "collaborator.added", "repository.forked", "repository.made_public"]
    got = {r: s for r, s, _ in alerts(gs)}
    assert got["branch.deleted"] == "high" and got["repository.made_public"] == "critical"
    sync()
    assert len(alerts(gs)) == 4                               # no duplicates on the next poll


def test_force_push_and_sensitive_file_and_workflow(env):
    st, svc, gs, sync = env
    api_ok(st); sync()
    api_ok(st, **{f"{R}/branches/main": {"commit": {"sha": SHA2}},
                  f"{R}/compare/{SHA1}...{SHA2}": {"status": "ahead", "commits": [{"author": {"login": "eve"}}],
                                                   "files": [{"filename": "config/.env"}, {"filename": ".env.example"},
                                                             {"filename": ".github/workflows/ci.yml"}, {"filename": "a.py"}]}})
    sync()
    assert rules(gs) == ["sensitive.file_committed", "workflow.changed"]
    with gs.session() as s:
        sens = s.scalar(select(SecurityAlert).where(SecurityAlert.rule_id == "sensitive.file_committed"))
        assert sens.evidence["files"] == ["config/.env"]      # .env.example is not flagged; contents never read
    api_ok(st, **{f"{R}/branches/main": {"commit": {"sha": SHA3}},
                  f"{R}/compare/{SHA2}...{SHA3}": {"status": "diverged", "commits": [], "files": []}})
    sync()
    assert "history.rewritten" in rules(gs)
    api_ok(st, **{f"{R}/branches/main": {"commit": {"sha": "d" * 40}}})       # compare 404 => old commit is gone
    sync()
    assert rules(gs).count("history.rewritten") == 2


def test_protection_removed_collaborators_invitations_webhooks(env):
    st, svc, gs, sync = env
    api_ok(st); sync()
    api_ok(st, **{
        f"{R}/branches/main/protection": (404, {"message": "Branch not protected"}),
        f"{R}/collaborators": [{"login": "me", "permissions": {"admin": True}}, {"login": "mallory", "permissions": {"admin": True}}],
        f"{R}/invitations": [{"id": 9, "invitee": {"login": "trent"}, "inviter": {"login": "me"}, "permissions": "write"}],
        f"{R}/hooks": [{"id": 1, "active": True, "events": ["push"], "config": {"url": "https://ci.example.com/hook/abc"}},
                       {"id": 2, "active": True, "events": ["*"], "config": {"url": "https://evil.example.net/steal?token=zzz"}}]})
    sync()
    assert rules(gs) == ["branch.protection_removed", "collaborator.invited", "collaborator.new", "webhook.added"]
    sev = {r: s for r, s, _ in alerts(gs)}
    assert sev["collaborator.new"] == "high" and sev["webhook.added"] == "high"
    with gs.session() as s:                                   # only the host is kept; never the path or query token
        dump = json.dumps([a.evidence for a in s.scalars(select(SecurityAlert))]) + json.dumps(
            [r.config_snapshot for r in s.scalars(select(__import__("app.gitshield.models", fromlist=["Repository"]).Repository))])
        assert "zzz" not in dump and "steal" not in dump and "evil.example.net" in dump


def test_native_secret_and_dependabot_alerts_never_store_the_value(env):
    st, svc, gs, sync = env
    api_ok(st); sync()
    api_ok(st, **{
        f"{R}/secret-scanning/alerts": [{"number": 3, "secret_type": "github_pat", "secret_type_display_name": "GitHub PAT",
                                         "secret": "ghp_THISMUSTNEVERBESTORED"}],
        f"{R}/dependabot/alerts": [{"number": 8, "security_advisory": {"severity": "critical", "ghsa_id": "GHSA-x"},
                                    "dependency": {"package": {"name": "lodash"}}}]})
    sync()
    assert rules(gs) == ["dependency.vulnerable", "secret.exposed"]
    with gs.session() as s:
        f = s.scalar(select(ScanFinding))
        assert f.fingerprint == "gh-secret-3" and f.category == "secret"
        assert "THISMUSTNEVERBESTORED" not in json.dumps([f.message, f.masked_preview, f.fingerprint,
                                                         [a.evidence for a in s.scalars(select(SecurityAlert))]])
    sync()
    assert len(alerts(gs)) == 2


def test_traffic_stored_spike_flagged_and_unavailable_is_honest(env):
    st, svc, gs, sync = env
    api_ok(st)
    days = lambda counts: [{"timestamp": f"2026-12-0{i + 1}T00:00:00Z", "count": c, "uniques": 1} for i, c in enumerate(counts)]  # noqa: E731
    api_ok(st, **{f"{R}/traffic/clones": {"clones": days([2, 3, 2, 3, 80])}, f"{R}/traffic/views": {"views": days([5, 5, 5, 5, 5])}})
    sync()
    assert rules(gs) == ["traffic.clone_spike"]
    m = svc.status()["metrics"]
    assert m["traffic"]["available"] and m["traffic"]["clones14d"] == 90 and len(m["traffic"]["series"]) == 5
    assert m["alerts"]["open"] == 1 and m["alerts"]["medium"] == 1


def test_unavailable_capabilities_are_reported_not_invented(env):
    st, svc, gs, sync = env
    api_ok(st, **{f"{R}/hooks": (403, {"message": "Must have admin rights"})})
    sync()
    m = svc.status()["metrics"]
    assert m["coverage"]["webhooks"]["unavailable"] == 1 and m["coverage"]["events"]["unavailable"] == 0
    assert m["traffic"] == {"available": False} and alerts(gs) == []


def test_visibility_flip_and_new_repo_alerts_but_not_on_first_sync(env):
    st, svc, gs, sync = env
    api_ok(st); sync()
    assert alerts(gs) == []                                   # first sync: the 1 repo is baseline, not "new"
    st["repos"][0]["visibility"], st["repos"][0]["private"] = "public", False
    st["repos"].append(repo(11, ME, "fresh"))
    sync()
    got = {r: s for r, s, _ in alerts(gs)}
    assert got["repository.made_public"] == "critical" and got["repository.created"] == "low"


def test_alert_workflow_is_audited_and_assessed(env):
    st, svc, gs, sync = env
    api_ok(st); sync()
    api_ok(st, **{f"{R}/invitations": [{"id": 9, "invitee": {"login": "t"}, "inviter": {"login": "me"}, "permissions": "read"}]})
    sync()
    listing = svc.alerts()
    assert listing["total"] == 1 and listing["items"][0]["severity"] == "medium"
    aid = listing["items"][0]["id"]
    svc.set_alert_status(aid, "resolved", "owner@x.com")
    assert svc.alerts()["total"] == 0 and svc.alerts(status="resolved")["total"] == 1
    with pytest.raises(LookupError):
        svc.set_alert_status("not-a-uuid", "resolved", "o")
    with pytest.raises(ValueError):
        svc.set_alert_status(aid, "deleted", "o")
    with gs.session() as s:
        assert s.scalar(select(ThreatAssessment).where(ThreatAssessment.risk_score == 50)) is not None
        assert verify_chain(s) == (True, None)


@pytest.mark.parametrize("path,flag", [(".env", True), ("a/b/id_rsa", True), ("deploy.pem", True), (".env.example", False),
                                       ("README.md", False), ("src/app.py", False), ("key.pub", False), ("x/terraform.tfstate", True)])
def test_sensitive_file_names(path, flag):
    assert sensitive_file(path) is flag


def test_who_touched_my_github_automation_and_people(env):
    st, svc, gs, sync = env
    api_ok(st, **{f"{R}/keys": [], f"{R}/actions/runs": {"workflow_runs": [{"id": 5, "name": "ci", "event": "push", "actor": {"login": "me"}}]},
                  f"{R}/stargazers": [{"login": "fan1"}], f"{R}/subscribers": [], "/user/installations": {"installations": []},
                  f"{R}/traffic/popular/referrers": [], f"{R}/traffic/popular/paths": []})
    sync()
    assert alerts(gs) == []                                   # baseline
    api_ok(st, **{f"{R}/keys": [{"id": 3, "title": "prod-server", "read_only": False}],
                  f"{R}/actions/runs": {"workflow_runs": [{"id": 6, "name": "deploy", "event": "pull_request", "actor": {"login": "stranger-bot"}},
                                                          {"id": 5, "name": "ci", "event": "push", "actor": {"login": "me"}},
                                                          {"id": 7, "name": "ci", "event": "push", "triggering_actor": {"login": "me"}}]},
                  f"{R}/stargazers": [{"login": "fan1"}, {"login": "fan2"}], f"{R}/subscribers": [{"login": "watcher9"}],
                  "/user/installations": {"installations": [{"id": 77, "app_slug": "sketchy-app", "repository_selection": "all", "permissions": {"contents": "write"}}]},
                  f"{R}/traffic/popular/referrers": [{"referrer": "google.com", "count": 9, "uniques": 4}],
                  f"{R}/traffic/popular/paths": [{"path": "/me/private-app", "count": 9, "uniques": 4, "title": "x"}]})
    sync()
    assert rules(gs) == ["app.installed", "deploy_key.added", "repository.starred", "repository.watched", "workflow.unknown_actor"]
    t = svc.touches()
    assert {e["actor"] for e in t["events"]} >= {"fan2", "watcher9", "stranger-bot"}
    assert t["referrers"][0]["name"] == "google.com" and t["paths"][0]["count"] == 9
    sync()
    assert len(alerts(gs)) == 5                               # no duplicates; account-level alert has no repo and still works
