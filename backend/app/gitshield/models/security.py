"""Events, alerts, assessments, scans, incidents, audit trail, jobs, policies and global settings."""
import uuid
from datetime import datetime

from sqlalchemy import (BigInteger, Boolean, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from app.gitshield.base import Base, JsonType, Timestamps, TZDateTime, UUIDPk
from app.gitshield.models.account import enum_col
from app.gitshield.models.enums import (AccessStatus, ActionStatus, AlertStatus, AssessmentMethod, EventSource,
                              FindingStatus, IncidentStatus, JobStatus, Provenance, ResponseMode,
                              ScanStatus, ScanTrigger, Scanner, Severity)


class RepositoryEvent(UUIDPk, Base):
    """Normalized event from a webhook, API poll, audit log or state diff. `payload` holds a
    sanitized subset (no tokens, no secret values)."""
    __tablename__ = "repository_events"
    __table_args__ = (
        Index("ix_repository_events_repo_time", "repository_id", "occurred_at"),
        Index("ix_repository_events_account_time", "account_id", "occurred_at"),
    )
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("github_accounts.id", ondelete="CASCADE"))
    repository_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("repositories.id", ondelete="CASCADE"))     # NULL for account/org-level events
    delivery_id: Mapped[str | None] = mapped_column(String(64), unique=True)  # webhook dedupe
    source: Mapped[EventSource] = mapped_column(enum_col(EventSource, "event_source"))
    provenance: Mapped[Provenance] = mapped_column(enum_col(Provenance, "provenance"))
    event_type: Mapped[str] = mapped_column(String(80), index=True)
    action: Mapped[str | None] = mapped_column(String(80))
    actor_login: Mapped[str | None] = mapped_column(String(100))
    actor_ip: Mapped[str | None] = mapped_column(String(64))           # only when GitHub supplies it
    user_agent: Mapped[str | None] = mapped_column(String(300))
    occurred_at: Mapped[datetime] = mapped_column(TZDateTime)
    received_at: Mapped[datetime] = mapped_column(TZDateTime)
    payload: Mapped[dict | None] = mapped_column(JsonType)


class SecurityAlert(UUIDPk, Timestamps, Base):
    __tablename__ = "security_alerts"
    __table_args__ = (
        Index("ix_security_alerts_account_status", "account_id", "status", "severity"),
        Index("ix_security_alerts_repo_time", "repository_id", "occurred_at"),
    )
    event_uid: Mapped[str] = mapped_column(String(32), unique=True)    # human id, e.g. GSA-20261203-00042
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("github_accounts.id", ondelete="CASCADE"))
    repository_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("repositories.id", ondelete="CASCADE"))
    repository_event_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("repository_events.id", ondelete="SET NULL"))
    rule_id: Mapped[str] = mapped_column(String(80), index=True)
    event_type: Mapped[str] = mapped_column(String(80))
    severity: Mapped[Severity] = mapped_column(enum_col(Severity, "severity"))
    provenance: Mapped[Provenance] = mapped_column(enum_col(Provenance, "provenance"))
    title: Mapped[str] = mapped_column(String(300))
    actor_login: Mapped[str | None] = mapped_column(String(100))
    source_ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(300))
    evidence: Mapped[dict | None] = mapped_column(JsonType)
    recommended_action: Mapped[str | None] = mapped_column(Text)
    status: Mapped[AlertStatus] = mapped_column(enum_col(AlertStatus, "alert_status"), default=AlertStatus.OPEN)
    dedupe_key: Mapped[str | None] = mapped_column(String(200), index=True)
    occurred_at: Mapped[datetime] = mapped_column(TZDateTime)


class ThreatAssessment(UUIDPk, Base):
    __tablename__ = "threat_assessments"
    alert_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("security_alerts.id", ondelete="CASCADE"), index=True)
    method: Mapped[AssessmentMethod] = mapped_column(enum_col(AssessmentMethod, "assessment_method"))
    risk_score: Mapped[int] = mapped_column(Integer)                  # 0-100
    risk_level: Mapped[Severity] = mapped_column(enum_col(Severity, "severity"))
    summary: Mapped[str] = mapped_column(Text)
    reasoning: Mapped[dict | None] = mapped_column(JsonType)
    model: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(TZDateTime)


class SecurityScan(UUIDPk, Base):
    __tablename__ = "security_scans"
    __table_args__ = (Index("ix_security_scans_repo_time", "repository_id", "started_at"),)
    repository_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("repositories.id", ondelete="CASCADE"))
    scanner: Mapped[Scanner] = mapped_column(enum_col(Scanner, "scanner"))
    trigger: Mapped[ScanTrigger] = mapped_column(enum_col(ScanTrigger, "scan_trigger"))
    status: Mapped[ScanStatus] = mapped_column(enum_col(ScanStatus, "scan_status"), default=ScanStatus.QUEUED)
    commit_sha: Mapped[str | None] = mapped_column(String(64))
    started_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    findings_count: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)


class ScanFinding(UUIDPk, Timestamps, Base):
    """A scanner finding. For secrets only a fingerprint and masked preview are stored; the
    secret value itself never touches the database or logs."""
    __tablename__ = "scan_findings"
    __table_args__ = (UniqueConstraint("repository_id", "fingerprint"),)
    scan_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("security_scans.id", ondelete="CASCADE"), index=True)
    repository_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("repositories.id", ondelete="CASCADE"), index=True)
    scanner: Mapped[Scanner] = mapped_column(enum_col(Scanner, "scanner"))
    rule_id: Mapped[str] = mapped_column(String(120))
    category: Mapped[str] = mapped_column(String(40))                  # secret | code | dependency | config
    severity: Mapped[Severity] = mapped_column(enum_col(Severity, "severity"))
    file_path: Mapped[str | None] = mapped_column(String(1000))
    line: Mapped[int | None] = mapped_column(Integer)
    commit_sha: Mapped[str | None] = mapped_column(String(64))
    fingerprint: Mapped[str] = mapped_column(String(128))
    masked_preview: Mapped[str | None] = mapped_column(String(64))
    message: Mapped[str | None] = mapped_column(Text)
    remediation: Mapped[str | None] = mapped_column(Text)
    status: Mapped[FindingStatus] = mapped_column(
        enum_col(FindingStatus, "finding_status"), default=FindingStatus.OPEN)


class Incident(UUIDPk, Timestamps, Base):
    """Account-wide incident; may span many repositories through its alerts."""
    __tablename__ = "incidents"
    __table_args__ = (Index("ix_incidents_account_status", "account_id", "status"),)
    public_id: Mapped[str] = mapped_column(String(32), unique=True)    # INC-20261203-0007
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("github_accounts.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(300))
    summary: Mapped[str | None] = mapped_column(Text)
    status: Mapped[IncidentStatus] = mapped_column(
        enum_col(IncidentStatus, "incident_status"), default=IncidentStatus.OPEN)
    risk_level: Mapped[Severity] = mapped_column(enum_col(Severity, "severity"))
    evidence: Mapped[dict | None] = mapped_column(JsonType)
    first_event_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    opened_at: Mapped[datetime] = mapped_column(TZDateTime)
    contained_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    closed_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    response_seconds: Mapped[int | None] = mapped_column(Integer)      # event -> alert+recommendation (120 s target)
    assigned_to: Mapped[str | None] = mapped_column(String(320))         # sign-in email


class IncidentAlert(Base):
    __tablename__ = "incident_alerts"
    incident_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("incidents.id", ondelete="CASCADE"), primary_key=True)
    alert_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("security_alerts.id", ondelete="CASCADE"), primary_key=True)


class ResponsePolicy(UUIDPk, Timestamps, Base):
    """Per-action response policy. Default mode is `recommend` (read-only)."""
    __tablename__ = "response_policies"
    __table_args__ = (UniqueConstraint("account_id", "action_type"),)
    account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("github_accounts.id", ondelete="CASCADE"))          # NULL = global default
    action_type: Mapped[str] = mapped_column(String(64))               # e.g. protect_branch, remove_collaborator
    mode: Mapped[ResponseMode] = mapped_column(
        enum_col(ResponseMode, "response_mode"), default=ResponseMode.RECOMMEND)
    min_severity: Mapped[Severity] = mapped_column(enum_col(Severity, "severity"), default=Severity.HIGH)
    conditions: Mapped[dict | None] = mapped_column(JsonType)          # rule ids, repo scope
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class IncidentAction(UUIDPk, Timestamps, Base):
    __tablename__ = "incident_actions"
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    repository_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("repositories.id", ondelete="SET NULL"))
    policy_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("response_policies.id", ondelete="SET NULL"))
    action_type: Mapped[str] = mapped_column(String(64))
    params: Mapped[dict | None] = mapped_column(JsonType)
    requires_approval: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[ActionStatus] = mapped_column(
        enum_col(ActionStatus, "action_status"), default=ActionStatus.PROPOSED)
    proposed_by: Mapped[str] = mapped_column(String(64), default="system")
    approved_by: Mapped[str | None] = mapped_column(String(320))         # sign-in email
    approved_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    executed_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    result: Mapped[dict | None] = mapped_column(JsonType)
    error: Mapped[str | None] = mapped_column(Text)


class AuditLog(Base):
    """Append-only, hash-chained. UPDATE/DELETE/TRUNCATE are rejected by DB triggers (PostgreSQL)."""
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"),
                                    primary_key=True, autoincrement=True)
    occurred_at: Mapped[datetime] = mapped_column(TZDateTime, index=True)
    actor_type: Mapped[str] = mapped_column(String(16))                # user | system | github
    actor_id: Mapped[str | None] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(100), index=True)
    entity_type: Mapped[str | None] = mapped_column(String(64))
    entity_id: Mapped[str | None] = mapped_column(String(64))
    account_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(64))
    details: Mapped[dict | None] = mapped_column(JsonType)
    prev_hash: Mapped[str] = mapped_column(String(64))
    entry_hash: Mapped[str] = mapped_column(String(64), unique=True)


class SynchronizationJob(UUIDPk, Base):
    __tablename__ = "synchronization_jobs"
    __table_args__ = (Index("ix_sync_jobs_connection_time", "connection_id", "started_at"),)
    connection_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("github_connections.id", ondelete="CASCADE"))
    account_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("github_accounts.id", ondelete="CASCADE"))
    job_type: Mapped[str] = mapped_column(String(40))                  # discovery|traffic|collaborators|...
    status: Mapped[JobStatus] = mapped_column(enum_col(JobStatus, "job_status"), default=JobStatus.QUEUED)
    started_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    items_processed: Mapped[int] = mapped_column(Integer, default=0)
    rate_limit_remaining: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict | None] = mapped_column(JsonType)


class GlobalSettings(UUIDPk, Timestamps, Base):
    """The single central settings record (Settings page). One team, one row: key is always "global"."""
    __tablename__ = "global_settings"
    key: Mapped[str] = mapped_column(String(16), unique=True, default="global")
    account_wide_monitoring: Mapped[bool] = mapped_column(Boolean, default=True)
    auto_discovery: Mapped[bool] = mapped_column(Boolean, default=True)
    discovery_interval_minutes: Mapped[int] = mapped_column(Integer, default=15)
    organization_monitoring: Mapped[bool] = mapped_column(Boolean, default=True)
    default_repo_policy: Mapped[dict | None] = mapped_column(JsonType)
    alert_config: Mapped[dict | None] = mapped_column(JsonType)
    secret_scan_policy: Mapped[dict | None] = mapped_column(JsonType)
    incident_policy: Mapped[dict | None] = mapped_column(JsonType)


class AccessRequest(UUIDPk, Timestamps, Base):
    """A person (Microsoft sign-in) asking the owner for access to GIT SHIELD. Nobody except the owner
    can see any GIT SHIELD data until the owner approves; approvals can expire or be revoked."""
    __tablename__ = "access_requests"
    __table_args__ = (Index("ix_access_requests_identity_status", "identity", "status"),)
    identity: Mapped[str] = mapped_column(String(320))                # sign-in email (lower case)
    display_name: Mapped[str | None] = mapped_column(String(200))
    message: Mapped[str | None] = mapped_column(String(300))
    status: Mapped[AccessStatus] = mapped_column(
        enum_col(AccessStatus, "access_status"), default=AccessStatus.PENDING)
    requested_at: Mapped[datetime] = mapped_column(TZDateTime)
    decided_by: Mapped[str | None] = mapped_column(String(320))
    decided_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    expires_at: Mapped[datetime | None] = mapped_column(TZDateTime)   # NULL = until revoked
