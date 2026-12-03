"""GitHub client (pagination, rate limits, expiry), discovery of every account/repo, and the sync service."""
import asyncio
import json
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import select

from app.gitshield.audit import verify_chain
from app.gitshield.client import (GitHubAuthError, GitHubClient, GitHubPermissionError, RateLimitExceeded, parse_expiry)
from app.gitshield.connections import ensure_env_connection, expiry_warning
from app.gitshield.discovery import sync_connection
from app.gitshield.models import AuditLog, GithubAccount, GithubConnection, Repository, RepositoryEvent, SynchronizationJob
from app.gitshield.models.enums import ConnectionStatus, JobStatus, Visibility
from app.gitshield.service import GitShieldService
from tests.gitshield_fakes import ME, TOKEN, default_state, factory_for, make_transport, repo


def _client(state, **kw):
    return GitHubClient(TOKEN, transport=make_transport(state), sleep=lambda s: None, **kw)


# ---- client -------------------------------------------------------------------------------------
def test_pagination_follows_link_header_across_pages():
    st = default_state()
    with _client(st) as c:
        names = [r["name"] for r in c.paginate("/user/repos")]
    assert names == ["private-app", "public-site", "api", "shared"]       # 2 pages of 2


def test_token_expiry_and_rate_limit_are_read_from_headers():
    st = default_state()
    with _client(st) as c:
        c.get("/user")
        assert c.token_expires_at == datetime(2099, 1, 1, tzinfo=UTC)
        assert c.rate.remaining == 4990 and c.rate.limit == 5000
    assert parse_expiry("2026-03-01 00:00:00 UTC") == datetime(2026, 3, 1, tzinfo=UTC)
    assert parse_expiry("garbage") is None and parse_expiry(None) is None


def test_primary_rate_limit_sleeps_until_reset_then_retries():
    calls, sleeps = [], []

    def handler(req):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(403, json={"message": "API rate limit exceeded"},
                                  headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1000"})
        return httpx.Response(200, json={"ok": True})

    c = GitHubClient(TOKEN, transport=httpx.MockTransport(handler), sleep=sleeps.append, clock=lambda: 990.0)
    assert c.get("/x") == {"ok": True}
    assert len(calls) == 2 and sleeps == [11.0]                             # reset - now + 1s


def test_rate_limit_too_far_away_raises_instead_of_hanging():
    h = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "99999999999"}
    c = GitHubClient(TOKEN, transport=httpx.MockTransport(lambda r: httpx.Response(403, json={"message": "x"}, headers=h)),
                     sleep=lambda s: None, max_wait=60, clock=lambda: 0.0)
    with pytest.raises(RateLimitExceeded):
        c.get("/x")


def test_retry_after_header_is_honoured_and_5xx_retried():
    calls, sleeps = [], []

    def handler(req):
        calls.append(1)
        return httpx.Response([429, 502, 200][len(calls) - 1], json={}, headers={"retry-after": "7"} if len(calls) == 1 else {})

    c = GitHubClient(TOKEN, transport=httpx.MockTransport(handler), sleep=sleeps.append)
    c.get("/x")
    assert sleeps[0] == 7.0 and len(calls) == 3


def test_401_is_auth_error_403_is_permission_error_and_token_never_leaks():
    st = default_state()
    st["fail_status"] = 401
    with _client(st) as c:
        with pytest.raises(GitHubAuthError) as e:
            c.get("/user")
    assert TOKEN not in str(e.value) and TOKEN not in repr(c)
    p = GitHubClient(TOKEN, transport=httpx.MockTransport(lambda r: httpx.Response(403, json={"message": "Resource not accessible"})))
    with pytest.raises(GitHubPermissionError):
        p.get("/x")


# ---- discovery ----------------------------------------------------------------------------------
def _conn(s):
    return ensure_env_connection(s, TOKEN)


def test_first_sync_discovers_personal_org_and_collaborator_repositories(gs):
    st = default_state()
    with gs.session() as s, _client(st) as c:
        conn = _conn(s)
        r = sync_connection(s, conn, c)
        assert (r.accounts, r.repositories) == (3, 4)                       # me, acme, friend
        assert sorted(r.new_repositories) == ["acme/api", "friend/shared", "me/private-app", "me/public-site"]
        accts = {a.login: a for a in s.scalars(select(GithubAccount))}
        assert accts["me"].is_admin and accts["acme"].is_admin and not accts["friend"].is_admin
        assert accts["acme"].type.value == "organization"
        repos = {x.full_name: x for x in s.scalars(select(Repository))}
        assert repos["me/public-site"].visibility == Visibility.PUBLIC and repos["me/private-app"].visibility == Visibility.PRIVATE
        assert repos["me/private-app"].monitoring_enabled and repos["me/private-app"].registered_at
        assert repos["me/private-app"].security_status.value == "unknown"   # never claims "healthy" before scanning
        assert conn.github_login == "me" and conn.token_expires_at and conn.rate_limit_remaining == 4990
        job = s.scalar(select(SynchronizationJob))
        assert job.status == JobStatus.SUCCEEDED and job.items_processed == 4
        assert verify_chain(s) == (True, None)


def test_second_sync_is_idempotent_and_detects_new_repo_and_visibility_change(gs):
    st = default_state()
    with gs.session() as s, _client(st) as c:
        conn = _conn(s)
        sync_connection(s, conn, c)
        again = sync_connection(s, conn, c)
        assert again.new_repositories == [] and again.changed == []
        assert s.query(Repository).count() == 4
        st["repos"][0]["visibility"], st["repos"][0]["private"] = "public", False          # someone made it public
        st["repos"].append(repo(14, ME, "brand-new"))                                     # a repo created since
        r = sync_connection(s, conn, c)
        assert r.new_repositories == ["me/brand-new"]
        assert r.changed == ["me/private-app: visibility private -> public"]
        ev = s.scalars(select(RepositoryEvent)).all()
        assert [(e.event_type, e.payload["old"], e.payload["new"]) for e in ev] == [("repository.visibility_changed", "private", "public")]
        assert ev[0].provenance.value == "confirmed_event" and ev[0].source.value == "state_diff"
        assert any(a.action == "repository.registered" for a in s.scalars(select(AuditLog)))


def test_unknown_visibility_fails_closed_to_private(gs):
    st = default_state()
    st["repos"] = [repo(10, ME, "odd", visibility="weird")]
    with gs.session() as s, _client(st) as c:
        sync_connection(s, _conn(s), c)
        assert s.scalar(select(Repository)).visibility == Visibility.PRIVATE


def test_revoked_token_marks_connection_invalid_and_records_failed_job(gs):
    st = default_state()
    st["fail_status"] = 401
    with gs.session() as s, _client(st) as c:
        conn = _conn(s)
        with pytest.raises(GitHubAuthError):
            sync_connection(s, conn, c)
        assert conn.status == ConnectionStatus.INVALID
        assert s.scalar(select(SynchronizationJob)).status == JobStatus.FAILED


def test_missing_org_permission_is_a_warning_not_a_failure(gs):
    st = default_state()
    st["memberships_status"] = 403
    with gs.session() as s, _client(st) as c:
        r = sync_connection(s, _conn(s), c)
        assert r.repositories == 4 and r.warnings
        assert s.scalar(select(SynchronizationJob)).status == JobStatus.PARTIAL


def test_expiry_warning_text():
    c = GithubConnection(owner_email="x", label="l")
    assert expiry_warning(c) is None
    c.token_expires_at = datetime(2020, 1, 1, tzinfo=UTC)
    assert "expired" in expiry_warning(c)
    c.token_expires_at = datetime(2026, 12, 10, tzinfo=UTC)
    assert "expires in" in expiry_warning(c, now=datetime(2026, 12, 3, tzinfo=UTC))
    c.token_expires_at = datetime(2027, 6, 1, tzinfo=UTC)
    assert expiry_warning(c, now=datetime(2026, 12, 3, tzinfo=UTC)) is None


# ---- service ------------------------------------------------------------------------------------
def test_service_sync_status_and_listing_never_expose_the_token(gs):
    st = default_state()
    svc = GitShieldService(gs, TOKEN, 15, factory_for(st))
    out = asyncio.run(svc.sync_now())
    assert out["status"] == "ok" and out["repositories"] == 4

    status = svc.status()
    assert status["totals"] == {"accounts": 3, "repositories": 4, "public": 1, "private": 3, "internal": 0,
                                "archived": 0, "forks": 0, "flagged": 0, "monitored": 4}
    assert status["connection"]["login"] == "me" and status["connection"]["status"] == "active"
    assert status["lastSync"]["status"] == "succeeded" and status["storage"] == {"kind": "sqlite", "persistent": False}

    public = svc.repositories(visibility="public")
    assert [r["fullName"] for r in public["items"]] == ["me/public-site"] and public["total"] == 1
    assert [r["fullName"] for r in svc.repositories(q="API")["items"]] == ["acme/api"]
    assert svc.repositories(account="friend")["items"][0]["yourAccess"] == "write"
    assert svc.repositories(limit=1, offset=1)["items"][0]["fullName"] == "friend/shared" and svc.repositories(limit=1)["total"] == 4
    assert all(r["traffic"] is None for r in svc.repositories()["items"])    # not collected -> not invented

    blob = json.dumps([status, svc.accounts(), svc.repositories()])
    assert TOKEN not in blob and "github_pat_" not in blob
    with gs.session() as s:
        assert s.scalar(select(GithubConnection)).token_encrypted is None   # env token is never written to the DB


def test_service_without_token_is_not_configured_and_failed_sync_is_reported(gs):
    assert asyncio.run(GitShieldService(gs, "", 15, factory_for(default_state())).sync_now()) == {"status": "not_configured"}
    st = default_state()
    st["fail_status"] = 401
    out = asyncio.run(GitShieldService(gs, TOKEN, 15, factory_for(st)).sync_now())
    assert out["status"] == "failed" and TOKEN not in json.dumps(out)
