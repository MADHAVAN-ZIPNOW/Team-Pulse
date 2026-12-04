# GIT SHIELD — architecture and plan

An **account-level** GitHub security dashboard inside Team Pulse. One engine watches every repository, organization and integration the
monitoring token can reach; nothing is set up per repository.

## How it fits Team Pulse (merged, not a separate app)

| Concern | Decision |
|---|---|
| Sign-in | Team Pulse's existing Microsoft sign-in, untouched. No separate users/passwords. |
| Owner | `ADMIN_EMAILS`. The owner is always in; everyone else must be approved (`access_requests`), default deny, approvals expire/revoke. |
| Storage | `DATABASE_URL` (the free Postgres already used by Radar) via SQLAlchemy; a local SQLite file when it is not set. Schema = Alembic migrations in `backend/app/gitshield/migrations`, applied automatically at start-up. |
| Background work | In-process `run_forever` task started in the app lifespan, like Radar/Trends (Render free plan: one service; no Redis/Celery). |
| Credential | `GIT_TOKEN` env var. Never stored in the DB, returned by an API, shown in the UI or logged (log redaction + audit scrubbing). Tokens added later are Fernet-encrypted (key derived from `SESSION_SECRET`, or `GITSHIELD_ENCRYPTION_KEYS`). |
| UI | `GitShieldPage.tsx`, one screen, no scrolling, Team Pulse's light theme. |
| Cost | Free/open-source only. |

## Honesty contract
Every datum is one of: **confirmed event** (GitHub told us / state compared), **aggregate metric** (traffic totals, no identities),
**suspicious indicator** (a rule fired; not proof), or **unavailable** (GitHub does not expose it with this credential/plan).
The UI shows "Not collected yet" / "Unavailable" instead of a number it does not have. It never labels a person or IP an attacker from one
event, never claims to stop public clones/screenshots, and never stores a secret value (fingerprint + masked preview only).

## Two kinds of "access control"
1. **Access to this dashboard** (built): the approval gate above. Enforced on the server for every data route.
2. **Access to the GitHub repositories themselves** (cannot be gated by an app): GIT SHIELD *detects* new collaborators, invitations,
   permission/visibility changes, forks and installed apps (Phase 4–5) and raises alerts; defensive actions (remove a collaborator,
   protect a branch) need explicit approval and a token with write/admin scope. Anyone can view or clone a **public** repo; no tool prevents it.

## Data sources (what GitHub actually exposes)
| Capability | Source | Needs | Otherwise |
|---|---|---|---|
| Repos, visibility, forks, stars | `/user/repos` (affiliation owner, collaborator, organization_member) | repo metadata read | — |
| Organizations and your role | `/user/memberships/orgs` | — | warning, orgs found via their repos |
| Traffic clones/views (14-day aggregate) | `/repos/.../traffic/*` | push access | unavailable |
| Collaborators / permissions | `/repos/.../collaborators` | admin on repo | unavailable |
| Branch/permission/workflow/webhook changes | webhooks + state diffing | webhooks configured | diff-only, delayed |
| Org audit log (actor, IP) | `/orgs/{o}/audit-log` | org owner; full API on Enterprise Cloud | unavailable |
| Secret/Dependabot/code-scanning alerts | alert endpoints | scopes + plan | unavailable |
| Personal-account OAuth app / PAT events | not exposed | — | unavailable |
| Token expiry | `github-authentication-token-expiration` header | fine-grained PAT | unknown |

Rate limits: `x-ratelimit-*` read on every call; sleeps until reset (bounded) or raises; `retry-after` honoured; 5xx retried; pagination via `Link`.

## Schema (20 tables)
`github_connections → github_accounts (user|organization) → repositories → repository_traffic / repository_events / collaborators /
repository_webhooks / security_scans → scan_findings`; `security_alerts → threat_assessments`; `incidents ↔ incident_alerts`,
`incident_actions`, `response_policies`; `integrations`; `synchronization_jobs`; `global_settings`; `access_requests`;
`audit_logs` (append-only by DB trigger on Postgres **and** hash-chained, so edits by a privileged user are detectable).
Policy lives on `github_accounts`, so a newly discovered repository inherits it.

## Plan
| # | Phase | Status |
|---|---|---|
| 1 | Structure, schema, crypto, audit trail | done |
| 2 | GitHub client, discovery of every account/org/repo, new-repo registration, token expiry, sync loop, access gate, dashboard shell | done |
| 3 | Traffic (clones/views, aggregate) + chart | done (needs push access; else shown Unavailable) |
| 4 | Webhook receiver (HMAC, dedupe), collaborators/permissions/apps/webhooks snapshots + diffs, access-request on new collaborator | |
| 5 | Detection rules + alert model (`monitor.py`, polled each sync) | done: see below; webhook receiver for instant events still open |
| 6 | Secret scanning (Gitleaks) + Semgrep/Trivy, masked findings, new-repo scan | |
| 7 | Incident response, 120 s target, approval-gated actions across repositories | |
| 8 | Notifications (e-mail via the existing mailer, Teams/Slack) | |
| 9 | Hardening, backups, GitHub App migration | |

## Tests
`backend/tests/test_gitshield_*.py` (client with a fake GitHub, discovery, service, access gate over HTTP, audit chain, migrations).
`GITSHIELD_TEST_PG_URL=postgresql://… pytest` also runs the Postgres-only append-only checks.

## Detection (what runs every sync)
`backend/app/gitshield/monitor.py` polls GitHub's read APIs per repository (least-recently-checked first, stops before the rate limit)
and raises a `security_alert` + rule-based `threat_assessment` + audit entry. The first observation of each capability only sets a
baseline, so there is no alert storm on first run. A capability GitHub refuses for this token is recorded as *unavailable* (retried every
6 h) and the dashboard says so.

| Rule | Source | Severity |
|---|---|---|
| Made public / visibility change, new repository | discovery diff | critical / medium, low |
| Branch deleted, collaborator added, fork | repo events | high (default branch) or medium, high, low |
| Force push / history rewrite | default-branch SHA + `compare` | high (indicator) |
| Sensitive file name committed (`.env`, `*.pem`, `id_rsa`, `*.tfstate`...) / workflow file changed | `compare` file list (names only) | high / medium (indicators) |
| Branch protection removed; unprotected public default branch | protection endpoint | high / low |
| New collaborator, admin promotion, new invitation | collaborators + invitations | high-medium |
| Webhook added / changed (host + hash stored, never the URL path or secret) | hooks | high / medium |
| GitHub secret-scanning and Dependabot critical/high alerts | alert endpoints (admin + plan) | critical / high; secret value never stored |
| Clone spike (>=20 and >5x the daily average) | traffic (aggregate) | medium (indicator) |

Alerts are **recommendations only**: nothing is changed on GitHub. The owner can mark an alert investigating / resolved / not a threat
(audited). Polling means minutes of delay, not instant; instant needs the webhook receiver (not built).
