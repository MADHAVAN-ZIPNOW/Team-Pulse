import enum


class StrEnum(str, enum.Enum):
    def __str__(self) -> str:
        return self.value


class Provenance(StrEnum):
    """What kind of claim a record represents (see ARCHITECTURE section 1)."""
    CONFIRMED_EVENT = "confirmed_event"
    AGGREGATE_METRIC = "aggregate_metric"
    SUSPICIOUS_INDICATOR = "suspicious_indicator"
    UNAVAILABLE = "unavailable"


class AuthType(StrEnum):
    PAT = "pat"
    GITHUB_APP = "github_app"


class ConnectionStatus(StrEnum):
    ACTIVE = "active"
    INVALID = "invalid"
    EXPIRED = "expired"
    REVOKED = "revoked"


class AccountType(StrEnum):
    USER = "user"
    ORGANIZATION = "organization"


class Visibility(StrEnum):
    PUBLIC = "public"
    PRIVATE = "private"
    INTERNAL = "internal"


class SecurityStatus(StrEnum):
    UNKNOWN = "unknown"
    HEALTHY = "healthy"
    AT_RISK = "at_risk"
    CRITICAL = "critical"


class TrafficMetric(StrEnum):
    CLONES = "clones"
    VIEWS = "views"


class EventSource(StrEnum):
    WEBHOOK = "webhook"
    API_POLL = "api_poll"
    AUDIT_LOG = "audit_log"
    STATE_DIFF = "state_diff"


class Severity(StrEnum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class AlertStatus(StrEnum):
    OPEN = "open"
    INVESTIGATING = "investigating"
    RESOLVED = "resolved"
    FALSE_POSITIVE = "false_positive"


class AssessmentMethod(StrEnum):
    RULES = "rules"
    LLM = "llm"


class Scanner(StrEnum):
    GITLEAKS = "gitleaks"
    SEMGREP = "semgrep"
    TRIVY = "trivy"
    CONFIG = "config"
    GITHUB = "github"


class ScanStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class ScanTrigger(StrEnum):
    NEW_REPOSITORY = "new_repository"
    SCHEDULED = "scheduled"
    MANUAL = "manual"
    PUSH = "push"


class FindingStatus(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"
    IGNORED = "ignored"


class IncidentStatus(StrEnum):
    OPEN = "open"
    INVESTIGATING = "investigating"
    CONTAINED = "contained"
    RESOLVED = "resolved"
    CLOSED = "closed"


class ActionStatus(StrEnum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXECUTING = "executing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"


class ResponseMode(StrEnum):
    DISABLED = "disabled"
    RECOMMEND = "recommend"              # read-only default
    REQUIRE_APPROVAL = "require_approval"
    AUTOMATIC = "automatic"              # only when the owner opts in per policy


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"


class AccessStatus(StrEnum):
    """Someone asking to open the GIT SHIELD dashboard. Default for everybody but the owner: no access."""
    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    REVOKED = "revoked"
