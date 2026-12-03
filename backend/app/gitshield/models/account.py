"""GitHub connections, discovered accounts/organizations, repositories and access data."""
import uuid
from datetime import date, datetime

from sqlalchemy import (BigInteger, Boolean, Date, Enum, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.gitshield.base import Base, JsonType, Timestamps, TZDateTime, UUIDPk
from app.gitshield.models.enums import (AccountType, AuthType, ConnectionStatus, SecurityStatus,
                              TrafficMetric, Visibility)


def enum_col(enum_cls, name: str) -> Enum:
    """Portable string-backed enum (VARCHAR) so migrations never need ALTER TYPE."""
    return Enum(enum_cls, name=name, native_enum=False, length=32,
                values_callable=lambda e: [i.value for i in e], validate_strings=True)


class GithubConnection(UUIDPk, Timestamps, Base):
    """One GitHub credential: a PAT now, a GitHub App installation later. Many per user."""
    __tablename__ = "github_connections"
    owner_email: Mapped[str] = mapped_column(String(320), index=True)   # the Microsoft sign-in that created it
    token_source: Mapped[str] = mapped_column(String(16), default="stored")  # "env" = GIT_TOKEN in the server environment (nothing stored)
    label: Mapped[str] = mapped_column(String(120))
    auth_type: Mapped[AuthType] = mapped_column(enum_col(AuthType, "auth_type"), default=AuthType.PAT)
    token_encrypted: Mapped[str | None] = mapped_column(Text)        # Fernet ciphertext only
    app_id: Mapped[int | None] = mapped_column(BigInteger)
    installation_id: Mapped[int | None] = mapped_column(BigInteger)
    private_key_encrypted: Mapped[str | None] = mapped_column(Text)
    github_login: Mapped[str | None] = mapped_column(String(100))
    scopes: Mapped[dict | list | None] = mapped_column(JsonType)
    token_expires_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    status: Mapped[ConnectionStatus] = mapped_column(
        enum_col(ConnectionStatus, "connection_status"), default=ConnectionStatus.ACTIVE)
    last_validated_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    rate_limit_remaining: Mapped[int | None] = mapped_column(Integer)
    rate_limit_reset_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    last_error: Mapped[str | None] = mapped_column(Text)

    accounts: Mapped[list["GithubAccount"]] = relationship(back_populates="connection")


class GithubAccount(UUIDPk, Timestamps, Base):
    """A GitHub owner scope: the personal account or an organization. Policy lives here so newly
    discovered repositories inherit it automatically."""
    __tablename__ = "github_accounts"
    __table_args__ = (UniqueConstraint("connection_id", "github_id"),)
    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("github_connections.id", ondelete="CASCADE"), index=True)
    github_id: Mapped[int] = mapped_column(BigInteger)
    login: Mapped[str] = mapped_column(String(100), index=True)
    type: Mapped[AccountType] = mapped_column(enum_col(AccountType, "account_type"))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    monitoring_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    auto_register_new_repos: Mapped[bool] = mapped_column(Boolean, default=True)
    default_repo_policy: Mapped[dict | None] = mapped_column(JsonType)
    # NULL = not yet probed; False = GitHub/plan/scope does not expose it.
    audit_log_available: Mapped[bool | None] = mapped_column(Boolean)
    last_synced_at: Mapped[datetime | None] = mapped_column(TZDateTime)

    connection: Mapped[GithubConnection] = relationship(back_populates="accounts")
    repositories: Mapped[list["Repository"]] = relationship(back_populates="account")


class Repository(UUIDPk, Timestamps, Base):
    __tablename__ = "repositories"
    __table_args__ = (
        UniqueConstraint("account_id", "github_id"),
        Index("ix_repositories_account_visibility", "account_id", "visibility"),
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("github_accounts.id", ondelete="CASCADE"), index=True)
    github_id: Mapped[int] = mapped_column(BigInteger)
    full_name: Mapped[str] = mapped_column(String(200), index=True)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(Text)
    visibility: Mapped[Visibility] = mapped_column(enum_col(Visibility, "visibility"))
    default_branch: Mapped[str | None] = mapped_column(String(255))
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False)
    is_fork: Mapped[bool] = mapped_column(Boolean, default=False)
    is_flagged: Mapped[bool] = mapped_column(Boolean, default=False)
    stars: Mapped[int] = mapped_column(Integer, default=0)
    forks_count: Mapped[int] = mapped_column(Integer, default=0)
    open_issues: Mapped[int] = mapped_column(Integer, default=0)
    pushed_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    github_updated_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    permissions: Mapped[dict | None] = mapped_column(JsonType)        # caller's permissions
    monitoring_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    security_status: Mapped[SecurityStatus] = mapped_column(
        enum_col(SecurityStatus, "security_status"), default=SecurityStatus.UNKNOWN)
    security_score: Mapped[int | None] = mapped_column(Integer)       # NULL until scanned
    traffic_available: Mapped[bool | None] = mapped_column(Boolean)   # NULL unknown, False no push access
    config_snapshot: Mapped[dict | None] = mapped_column(JsonType)    # branch protection, features
    first_seen_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    registered_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    last_synced_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    last_scan_at: Mapped[datetime | None] = mapped_column(TZDateTime)

    account: Mapped[GithubAccount] = relationship(back_populates="repositories")


class RepositoryTraffic(UUIDPk, Base):
    """Aggregate daily numbers from GitHub (14-day window). Never per-person data."""
    __tablename__ = "repository_traffic"
    __table_args__ = (UniqueConstraint("repository_id", "metric", "day"),)
    repository_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("repositories.id", ondelete="CASCADE"), index=True)
    metric: Mapped[TrafficMetric] = mapped_column(enum_col(TrafficMetric, "traffic_metric"))
    day: Mapped[date] = mapped_column(Date)
    count: Mapped[int] = mapped_column(Integer)
    uniques: Mapped[int] = mapped_column(Integer)
    collected_at: Mapped[datetime] = mapped_column(TZDateTime)


class Collaborator(UUIDPk, Base):
    __tablename__ = "collaborators"
    __table_args__ = (UniqueConstraint("repository_id", "github_id"),)
    repository_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("repositories.id", ondelete="CASCADE"), index=True)
    github_id: Mapped[int] = mapped_column(BigInteger)
    login: Mapped[str] = mapped_column(String(100), index=True)
    permission: Mapped[str] = mapped_column(String(32))               # read/triage/write/maintain/admin
    role_name: Mapped[str | None] = mapped_column(String(64))
    is_outside_collaborator: Mapped[bool | None] = mapped_column(Boolean)
    first_seen_at: Mapped[datetime] = mapped_column(TZDateTime)
    last_seen_at: Mapped[datetime] = mapped_column(TZDateTime)
    removed_at: Mapped[datetime | None] = mapped_column(TZDateTime)


class RepositoryWebhook(UUIDPk, Base):
    """Snapshot of webhooks configured on a repo, for change detection. Only host + config hash
    are kept; URL paths/query strings and secrets are never stored."""
    __tablename__ = "repository_webhooks"
    __table_args__ = (UniqueConstraint("repository_id", "github_hook_id"),)
    repository_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("repositories.id", ondelete="CASCADE"), index=True)
    github_hook_id: Mapped[int] = mapped_column(BigInteger)
    url_host: Mapped[str | None] = mapped_column(String(255))
    events: Mapped[list | None] = mapped_column(JsonType)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    config_hash: Mapped[str | None] = mapped_column(String(64))
    first_seen_at: Mapped[datetime] = mapped_column(TZDateTime)
    last_seen_at: Mapped[datetime] = mapped_column(TZDateTime)
    removed_at: Mapped[datetime | None] = mapped_column(TZDateTime)


class Integration(UUIDPk, Base):
    """Authorized GitHub Apps / OAuth apps / deploy keys on an account, where GitHub exposes them."""
    __tablename__ = "integrations"
    __table_args__ = (UniqueConstraint("account_id", "kind", "external_id"),)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("github_accounts.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(32))                     # github_app | oauth_app | deploy_key
    external_id: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200))
    permissions: Mapped[dict | None] = mapped_column(JsonType)
    repository_selection: Mapped[str | None] = mapped_column(String(16))   # all | selected
    suspended: Mapped[bool] = mapped_column(Boolean, default=False)
    first_seen_at: Mapped[datetime] = mapped_column(TZDateTime)
    last_seen_at: Mapped[datetime] = mapped_column(TZDateTime)
    removed_at: Mapped[datetime | None] = mapped_column(TZDateTime)
