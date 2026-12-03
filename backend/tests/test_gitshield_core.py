"""GIT SHIELD building blocks: credential encryption/redaction, audit trail, database + migrations."""
import logging
import uuid

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError, StatementError

from app.gitshield.audit import GENESIS_HASH, append_audit, verify_chain
from app.gitshield.crypto import CryptoError, decrypt_secret, encrypt_secret, mask_secret, rotate_secret
from app.gitshield.db import GitShieldDB, normalize_url, resolve_url
from app.gitshield.models import GithubAccount, GithubConnection, Repository
from app.gitshield.models.enums import AccountType, Visibility
from app.gitshield.redact import RedactingFilter, redact

PAT = "github_pat_11ABCDEFG0123456789abcdefghijklmnop"
CLASSIC = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3"   # deliberately NOT 36 chars: a fake, and must not look like a real token to push protection

REQUIRED_TABLES = {"github_connections", "repositories", "repository_traffic", "repository_events", "collaborators",
                   "security_alerts", "threat_assessments", "security_scans", "incidents", "incident_actions",
                   "audit_logs", "synchronization_jobs", "response_policies"}
ACCOUNT_LEVEL = {"github_accounts", "integrations", "repository_webhooks", "global_settings", "scan_findings", "incident_alerts"}


# ---- crypto / redaction ------------------------------------------------------------------------
def test_encrypt_roundtrip_hides_plaintext_and_is_nondeterministic():
    t = encrypt_secret(PAT)
    assert PAT not in t and decrypt_secret(t) == PAT
    assert encrypt_secret(PAT) != t


def test_derived_key_follows_session_secret(monkeypatch):
    from app.config import get_settings
    t = encrypt_secret(PAT)
    monkeypatch.setenv("SESSION_SECRET", "a-different-secret")
    get_settings.cache_clear()
    with pytest.raises(CryptoError):
        decrypt_secret(t)


def test_no_session_secret_refuses_to_store_credentials(monkeypatch):
    monkeypatch.delenv("SESSION_SECRET", raising=False)
    with pytest.raises(CryptoError):
        encrypt_secret("x")


def test_wrong_and_malformed_keys_fail_cleanly():
    t = encrypt_secret(PAT)
    with pytest.raises(CryptoError):
        decrypt_secret(t, keys=Fernet.generate_key().decode())
    with pytest.raises(CryptoError):
        encrypt_secret("x", keys=" ")
    with pytest.raises(CryptoError):
        encrypt_secret("x", keys="not-a-key")


def test_key_rotation_keeps_old_data_readable():
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    t = encrypt_secret(PAT, keys=old)
    both = f"{new},{old}"
    assert decrypt_secret(t, keys=both) == PAT
    assert decrypt_secret(rotate_secret(t, keys=both), keys=new) == PAT


def test_mask_never_reveals_more_than_tail():
    assert mask_secret("abcd1234") == "********"
    m = mask_secret(PAT)
    assert m.endswith(PAT[-4:]) and PAT[:-4] not in m


@pytest.mark.parametrize("text_", [f"token {PAT} used", f"got {CLASSIC}", f"Authorization: Bearer {PAT}",
                                   'password="hunter2hunter2"', "api_key=abcdef123456"])
def test_redact_removes_credentials(text_):
    out = redact(text_)
    assert "[REDACTED]" in out
    assert not any(s in out for s in (PAT, CLASSIC, "hunter2hunter2", "abcdef123456"))


def test_logging_filter_redacts_formatted_args(caplog):
    lg = logging.getLogger("gs.t")
    lg.addFilter(RedactingFilter())
    with caplog.at_level(logging.INFO, logger="gs.t"):
        lg.info("calling github with %s", PAT)
    assert PAT not in caplog.text and "[REDACTED]" in caplog.text


# ---- database ----------------------------------------------------------------------------------
def test_url_handling(tmp_path):
    assert normalize_url("postgres://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalize_url("postgresql://u:p@h/db?sslmode=require") == "postgresql+psycopg://u:p@h/db?sslmode=require"
    assert resolve_url("", tmp_path).startswith("sqlite:///")
    assert resolve_url("postgresql://u:p@h/db", tmp_path).startswith("postgresql+psycopg://")


def test_migration_creates_all_tables_and_is_idempotent(gs):
    gs.init()                                           # second run must be a no-op
    names = set(inspect(gs.engine).get_table_names())
    assert REQUIRED_TABLES <= names and ACCOUNT_LEVEL <= names
    assert "users" not in names                         # sign-in is Team-Pulse's Microsoft login, not ours
    idx = {i["name"] for i in inspect(gs.engine).get_indexes("repository_events")}
    assert {"ix_repository_events_repo_time", "ix_repository_events_account_time"} <= idx


def _seed(s, gid=10):
    conn = GithubConnection(owner_email="a@x.com", label="main", token_encrypted="cipher")
    s.add(conn); s.flush()
    acct = GithubAccount(connection_id=conn.id, github_id=1, login="me", type=AccountType.USER)
    s.add(acct); s.flush()
    repo = Repository(account_id=acct.id, github_id=gid, full_name="me/r", name="r", visibility=Visibility.PRIVATE)
    s.add(repo); s.flush()
    return acct, repo


def test_repository_unique_per_account_and_enum_validated(gs):
    with gs.session() as s:
        acct, repo = _seed(s)
        s.add(Repository(account_id=acct.id, github_id=repo.github_id, full_name="me/dup", name="d", visibility=Visibility.PUBLIC))
        with pytest.raises(IntegrityError):
            s.flush()
        s.rollback()
    with gs.session() as s:
        acct, _ = _seed(s, gid=99)
        with pytest.raises((LookupError, StatementError)):
            s.add(Repository(account_id=acct.id, github_id=5, full_name="me/x", name="x", visibility="secret"))
            s.flush()
        s.rollback()


def test_deleting_a_connection_cascades(gs):
    with gs.session() as s:
        acct, _ = _seed(s)
        s.execute(text("DELETE FROM github_connections"))
    with gs.session() as s:
        assert s.execute(text("SELECT count(*) FROM repositories")).scalar() == 0


# ---- audit trail -------------------------------------------------------------------------------
def test_audit_chain_links_verifies_and_scrubs_tokens(gs):
    with gs.session() as s:
        a = append_audit(s, action="x.one", actor_id="u", details={"msg": f"used {PAT}", "n": [{"p": "password=supersecret99"}]})
        b = append_audit(s, action="x.two")
        assert a.prev_hash == GENESIS_HASH and b.prev_hash == a.entry_hash
        assert PAT not in str(a.details) and "supersecret99" not in str(a.details)
        assert verify_chain(s) == (True, None)


def test_audit_chain_detects_tampering(gs):
    with gs.session() as s:
        append_audit(s, action="a")
        victim = append_audit(s, action="b", details={"k": "v"})
        append_audit(s, action="c")
        vid = victim.id
    with gs.engine.begin() as c:                        # a privileged user edits history directly
        c.execute(text("UPDATE audit_logs SET details = :d WHERE id = :i"), {"d": '{"k": "forged"}', "i": vid})
    with gs.session() as s:
        ok, bad = verify_chain(s)
        assert ok is False and bad == vid


# ---- PostgreSQL-only guarantees: set GITSHIELD_TEST_PG_URL to an empty scratch database --------
@pytest.fixture
def pg():
    import os
    url = os.getenv("GITSHIELD_TEST_PG_URL")
    if not url:
        pytest.skip("set GITSHIELD_TEST_PG_URL to run the PostgreSQL-specific tests")
    db = GitShieldDB(normalize_url(url))
    db.init()
    yield db
    db.dispose()


def test_pg_audit_log_is_append_only(pg):
    with pg.session() as s:
        e = append_audit(s, action=f"immutable.{uuid.uuid4()}")
        eid = e.id
    for sql in ("UPDATE audit_logs SET action = 'x' WHERE id = :i", "DELETE FROM audit_logs WHERE id = :i"):
        with pytest.raises(DBAPIError, match="append-only"):
            with pg.engine.begin() as c:
                c.execute(text(sql), {"i": eid})
    with pytest.raises(DBAPIError, match="append-only"):
        with pg.engine.begin() as c:
            c.execute(text("TRUNCATE audit_logs"))
