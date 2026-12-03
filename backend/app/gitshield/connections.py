"""GitHub connection lifecycle: validate, store, refresh status, expiry warnings.

Two sources of a credential:
  * "env"    - GIT_TOKEN in the server environment (Render env var / local .env). Nothing is stored; the
               connection row only records status, login, expiry and rate limit.
  * "stored" - added later through the app; kept only as Fernet ciphertext.
"""
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .audit import append_audit
from .client import GitHubAuthError, GitHubClient, GitHubError
from .crypto import decrypt_secret, encrypt_secret
from .models import GithubConnection
from .models.enums import AuthType, ConnectionStatus

ClientFactory = Callable[[str], GitHubClient]
EXPIRY_WARN_DAYS = 14
ENV_LABEL = "Server environment (GIT_TOKEN)"


def default_client_factory(token: str) -> GitHubClient:
    return GitHubClient(token)


def token_for(conn: GithubConnection, env_token: str) -> str:
    if conn.token_source == "env":
        if not env_token:
            raise GitHubError("GIT_TOKEN is no longer set on the server")
        return env_token
    if not conn.token_encrypted:
        raise GitHubError("connection has no stored token")
    return decrypt_secret(conn.token_encrypted)


def client_for(conn: GithubConnection, env_token: str, factory: ClientFactory = default_client_factory) -> GitHubClient:
    return factory(token_for(conn, env_token))


def _apply_client_state(conn: GithubConnection, client: GitHubClient) -> None:
    conn.rate_limit_remaining = client.rate.remaining
    conn.rate_limit_reset_at = client.rate.reset_at
    if client.token_expires_at:
        conn.token_expires_at = client.token_expires_at


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def expiry_warning(conn: GithubConnection, now: datetime | None = None) -> str | None:
    """Warning text if the token expired / expires soon; None if fine or GitHub did not say."""
    if conn.token_expires_at is None:
        return None
    now = now or datetime.now(UTC)
    exp = _aware(conn.token_expires_at)
    if exp <= now:
        return "The token has expired. Create a new one and replace GIT_TOKEN."
    days = (exp - now).days
    if days < EXPIRY_WARN_DAYS:
        return f"The token expires in {days} day(s). Replace it before then."
    return None


def validate_connection(db: Session, conn: GithubConnection, client: GitHubClient) -> GithubConnection:
    """GET /user; update status, login, expiry, rate limit. A bad token is recorded, not raised."""
    now = datetime.now(UTC)
    try:
        conn.github_login = client.get("/user")["login"]
        conn.status = ConnectionStatus.ACTIVE
        conn.last_error = None
    except GitHubAuthError as exc:
        conn.status = ConnectionStatus.INVALID
        conn.last_error = str(exc)
    conn.last_validated_at = now
    _apply_client_state(conn, client)
    if conn.status == ConnectionStatus.ACTIVE and conn.token_expires_at and _aware(conn.token_expires_at) <= now:
        conn.status = ConnectionStatus.EXPIRED
    db.flush()
    return conn


def ensure_env_connection(db: Session, env_token: str, owner_email: str = "system") -> GithubConnection | None:
    """The single connection backed by GIT_TOKEN (created once, reused afterwards)."""
    if not env_token:
        return None
    conn = db.scalar(select(GithubConnection).where(GithubConnection.token_source == "env"))
    if conn is None:
        conn = GithubConnection(owner_email=owner_email, label=ENV_LABEL, auth_type=AuthType.PAT,
                                token_source="env", status=ConnectionStatus.ACTIVE)
        db.add(conn)
        db.flush()
        append_audit(db, action="connection.created", actor_type="system", entity_type="github_connection",
                     entity_id=str(conn.id), details={"label": ENV_LABEL, "source": "env"})
    return conn


def create_pat_connection(db: Session, owner_email: str, label: str, token: str,
                          factory: ClientFactory = default_client_factory) -> GithubConnection:
    """Validate first (nothing is stored for a bad token), then store only ciphertext."""
    token = token.strip()
    with factory(token) as client:
        me = client.get("/user")                      # raises GitHubAuthError on a bad token
        conn = GithubConnection(
            owner_email=owner_email, label=label, auth_type=AuthType.PAT, token_source="stored",
            token_encrypted=encrypt_secret(token), github_login=me["login"],
            status=ConnectionStatus.ACTIVE, last_validated_at=datetime.now(UTC))
        _apply_client_state(conn, client)
    db.add(conn)
    db.flush()
    append_audit(db, action="connection.created", actor_type="user", actor_id=owner_email,
                 entity_type="github_connection", entity_id=str(conn.id),
                 details={"label": label, "github_login": conn.github_login,
                          "token_expires_at": conn.token_expires_at.isoformat() if conn.token_expires_at else None})
    return conn
