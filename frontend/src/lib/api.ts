// Thin typed client for the local backend. Auth is a cookie; no token is ever visible here.

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

export interface User { name: string; email: string | null; tenantId: string | null }
export interface Organization { name: string; url?: string | null }
export interface Project { id: string; name: string; description?: string | null }
export interface Repository { id: string; name: string; defaultBranch?: string | null }
export interface Identity { id?: string | null; displayName: string; uniqueName?: string | null; imageUrl?: string | null }
export interface Reviewer extends Identity { vote: number; voteLabel: string; isRequired: boolean }
export interface PullRequestSummary {
  pullRequestId: number; title: string; status: string; isDraft: boolean;
  author: Identity; sourceBranch: string; targetBranch: string; creationDate?: string | null;
}
export interface PullRequestDetail extends PullRequestSummary {
  description?: string | null; reviewers: Reviewer[]; mergeStatus?: string | null;
  latestIterationId?: number | null; webUrl?: string | null;
}
export interface Commit { commitId: string; comment: string; authorName?: string | null; authorDate?: string | null }
export interface FileChange {
  path: string; changeType: string; originalPath?: string | null; isBinary: boolean;
  additions: number; deletions: number; diff?: string | null; diffSkippedReason?: string | null;
}
export interface Changes { iterationId: number | null; totalFiles: number; files: FileChange[]; filesTruncated: boolean }
export interface CommentThread {
  id: number; status?: string | null; filePath?: string | null; line?: number | null;
  comments: { id: number; author: string; content: string; publishedDate?: string | null }[];
}
export interface ChecklistProposal { add: string[]; updates: { product: string; item: number; row: string; value: string }[]; ask?: string }
export interface AskResponse {
  answer: string; pullRequestId?: number | null; filesAnalyzed: number; filesTotal: number; contextTruncated: boolean; proposal?: ChecklistProposal | null;
}
export interface ClaudeStatus { required: boolean; hasToken: boolean; source: string; pool: string[]; activeAccount?: string | null; isAdmin?: boolean }
export interface ClaudeAccountUsage { name: string; active: boolean; requests: number; errors: number; rateLimited: number; inputTokens: number; outputTokens: number; costUsd: number; lastUsed: number | null; requestsLastHour: number; limits?: { fiveHour: ClaudeWindow | null; sevenDay: ClaudeWindow | null } | null }
export interface ClaudeWindow { usedPercent: number; resetsAt: number | null; status: string }
export interface ClaudeTotals { requests: number; tokens: number; cost: number; rateLimited: number; errorRate: number }
export interface ClaudeLiveAccount extends ClaudeTotals {
  name: string; pool: boolean; active: boolean; inputTokens: number; outputTokens: number; rateLimited15m: number; lastUsed: number | null
  status: "Healthy" | "Warning" | "Critical"; health: number; limits?: { fiveHour: ClaudeWindow | null; sevenDay: ClaudeWindow | null } | null
}
export interface PoolApp {
  id: string; name: string; calls: number; tokens: number; inputTokens: number; outputTokens: number; cost: number
  failed: number; rateLimited: number; tokenShare: number; callShare: number; lastCall: number | null; lastAsked: number | null
  accounts: { name: string; calls: number }[]
}
export interface PoolApps { range: string; totalTokens: number; totalCalls: number; active: string | null; apps: PoolApp[]; since: number }

export interface ClaudeFeatureStat {
  name: string; calls: number; tokens: number; inputTokens: number; outputTokens: number; cost: number; share: number
  tokensPerCall: number; costPerCall: number; failRate: number; avgLatency: number; model: string
}
export interface ClaudeSwitch { ts: number; from: string | null; to: string | null; reason: string }
export interface VscodeDay { day: string; start: number; end: number; rise: number; since: number | null }
export interface VscodeAccount { name: string; email: string; signedIn: boolean; live: boolean; nowSeven: number | null; nowFive: number | null; fiveReset: string | null; five: { windowStart: number; firstSeen: number; atFirstSeen: number; now: number; rise: number; risePc: number } | null; sevenReset: string | null; recordedSince: number | null; days: VscodeDay[] }
export interface VscodePcDay { day: string; messages: number; tokens: number; activeMin: number; spans: [number, number][]; hours: number[] }
export interface VscodeEvent { ts: number; since: number; account: string; from: number; to: number; rise: number; pcMessages: number }
export interface VscodeUsageReport { events: VscodeEvent[]; pcUser: string; current: string | null; recordingSince: number | null; pcDays: VscodePcDay[]; accounts: VscodeAccount[]; pcTracked?: boolean }

export interface TeamTask { n: number; title: string; week: number; due: string; assignee: string; acceptance: string }
export interface TeamProject {
  owner: string; email: string; repo: string; repoUrl: string; builtIn: boolean; weeks: number; endDate: string; started: string; branches: number; busy: boolean;
  scores: { ts: number; score: number; areas: Record<string, number>; branch: string }[];
  items: Record<string, { id: number | null; title: string; due: string }>; violations: string[]; plan: TeamTask[];
  ai?: boolean; changes?: { kind: string; title: string; text: string; ts: number; hours: number }[]; hours?: number; hoursLeft?: number | null; deploy?: string; deployLinks?: { state: string; github: string; live: string; apk: string; note: string; id: string } | null; approvals?: { pr: number; src: string; tgt: string; title: string }[];
}
export interface TeamOutbox { ts: number; kind: string; app: string; subject: string; to: string[]; cc: string[]; sent: boolean; error: string; preview: string }
export interface TeamReviewStatus { live: boolean; manager: string; apps: Record<string, TeamProject>; outbox: TeamOutbox[] }
export interface TeamProjectIn { hours?: number; name: string; owner: string; email: string; repo: string; specText: string; weeks: number; endDate: string; tasks: { title: string; week: number; criteria: string }[]; createRepo: boolean; createItems: boolean; mailTasks: boolean }

export interface ClaudeDashboard {
  range: string; totals: ClaudeTotals; previous: ClaudeTotals; active: string | null; since: number
  series: { ts: number; requests: number; cost: number; input: number; output: number }[]
  features: ClaudeFeatureStat[]
  autoSwitch: boolean; switchPercent: number; switchLog: ClaudeSwitch[]; mailTo: string[]
  featureModels: Record<string, string>; defaultModels: Record<string, string>; models: { id: string; label: string }[]
  accounts: ClaudeLiveAccount[]
  jobs: { total: number; ok: number; failed: number; running: number }
}
export interface ClaudeUsage {
  autoSwitch: boolean; switchPercent: number; switchLog: ClaudeSwitch[]; mailTo: string[]
  features: string[]; featureModels: Record<string, string>; defaultModels: Record<string, string>; models: { id: string; label: string }[]; active: string | null; isAdmin: boolean; accounts: ClaudeLiveAccount[] }
export interface AzStatus { enabled: boolean; policy: string; policyText: string; signedIn: boolean; user?: string | null; managedByLogin?: boolean }
export interface ClaudeModel { id: string; label: string; note: string }
export interface ClaudeModels { models: ClaudeModel[]; default: string }
export const DEFAULT_ORG: string = (import.meta.env.VITE_AZURE_ORG as string | undefined) || "dteksoftware";
export interface AskScope { organization: string; project?: string; repository?: string }
export interface PrRef { organization: string; project: string; repository: string }

export interface TrendNews { title: string; url: string }
export interface TrendItem {
  id: string; geo: string; countries: string[]; title: string; category: string; traffic: string; increase: string;
  summary: string; news: TrendNews[]; startedAt: string; endedAt: string | null;
  pos: number; volume: number; increaseValue: number; related: string[];
}
export interface TrendsMeta { countries: string[]; world: string[]; windows: number[]; cacheSeconds: number; now: string }
export interface TrendQuery {
  geo: string; hours: number; status: string; category: string; q: string; sort: string; limit: number; offset: number;
}
export interface TrendList { items: TrendItem[]; total: number; fetchedAt: string; stale: boolean; categories: string[] }
export interface TrendStats {
  active: number; newLastHour: number; endedLastHour: number;
  topTrend: { title: string; traffic: string } | null; risingTrend: { title: string; increase: string } | null;
  categories: { name: string; count: number }[];
}
export interface MeetingSummary { id: string; title: string; organization: string; project: string; created_at: string; ended_at: string | null; lines: number; actions: number; source: string; auto?: boolean; hasVideo?: boolean }
export interface MeetingLine { id: number; t: string; speaker: string; text: string; offset?: number | null; translation?: string; lang?: string; to?: string }
export interface MeetingItem { id: number; type: string; title: string; parent: number | null; url: string }
export interface MeetingAction {
  id: string; line_id: number | ""; at: string; status: "working" | "created" | "failed" | "undone" | "skipped"; summary: string;
  items: MeetingItem[]; error: string; project: string;
}
export interface MeetingFull { id: string; title: string; organization: string; project: string; created_at: string; ended_at: string | null; lines: MeetingLine[]; actions: MeetingAction[]; source: string; stage: string; stage_error: boolean; hasVideo?: boolean; result?: string }
export interface TeamsMeeting {
  id: string; subject: string; start: string; end: string; joinUrl: string; isOrganizer: boolean; organizer: string;
  state: "finished" | "live" | "upcoming"; processedId: string | null;
}
export interface AutoStatus {
  available: boolean; enabled: boolean; project?: string; organization?: string; enabledAt?: string | null; lastCheck?: string | null; lastError?: string; processed?: number;
}
export interface MeetingsStatus { enabled: boolean; speech: boolean; ffmpeg: boolean; teams: boolean; whisper?: boolean }
export interface RadarSource { source_type?: string; title?: string; url: string; published_or_updated?: string | null; key_finding?: string; credibility?: string }
export interface RadarProblem {
  rank: number; title: string; technology?: string; problem_type?: string; severity?: string; confidence?: string; evidence_strength?: string;
  domain?: string; where_it_happens?: string; app_idea?: string; people_asked?: string; community_answer?: string; problem_summary?: string; why_important_today?: string; symptoms?: string[]; root_cause?: string; affected_versions_or_services?: string;
  problem_sources?: RadarSource[]; solution_sources?: RadarSource[]; sources?: RadarSource[];
  recommended_action?: { summary?: string; steps?: string[]; code_or_config?: string | null; risks?: string[]; verification_steps?: string[] };
  alternative_workarounds?: { summary?: string; when_to_use?: string; source_url?: string }[];
}
export interface RadarReport {
  key: string; report_date: string; slot: string; generated_at?: string; daily_summary: string; topics_selected: string[]; problems: RadarProblem[];
  low_priority_watchlist?: { title?: string; technology?: string; reason_to_watch?: string; source_url?: string }[];
  sources_reviewed?: { url: string; title?: string; source_type?: string; relevance?: string }[]; tomorrows_focus?: string[];
  emailed_at?: string | null; email_error?: string; query?: string; domain?: string;
}
export interface RadarSearch { status: "running" | "done" | "error"; query: string; domain: string; report: RadarReport | null; error: string }
export interface RadarStatus {
  running: boolean; startedAt: string | null; error: string; timezone: string; watchlist: string; currentKey: string; hasCurrent: boolean; nextRun: string;
  domains: string[]; schedule: { slot: string; hour: number }[]; keys: { key: string; date: string; slot: string }[]; email: { on: boolean; to: string[] };
}
export interface RadarKind { id: string; name: string; note: string; pattern: string; where: string; app: string; image: boolean; added: string; incident?: string; affected?: string; app_plan?: string }
export interface RadarControlState {
  isAdmin: boolean; hours: number[]; mailOn: boolean; mailTo: string[]; language: string; mailReady: boolean; kinds: RadarKind[];
  jobs: { id: string; status: "running" | "done" | "error"; name: string; error: string }[]; timezone: string; storage: string; nextRun: string; missed: string[]; running: boolean;
}
export interface GitBranch { name: string; from: string; commits: { sha: string; title: string }[]; pr: { id: number; url: string; target: string; lines: number; release?: boolean } | null }
export interface GitInfo { repo: string; project: string; branches: GitBranch[] }
export interface AutoEvent { t: number; kind: string; text: string; meta?: Record<string, string> }
export interface AutoJob {
  id: string; kind: string; text: string; project: string; by: string; state: string; created: number; started: number | null; ended: number | null;
  worker: string; branch: string; pr: string; events?: AutoEvent[]; eventCount?: number;
  stage?: number; progress?: number; approvalKind?: string; lastEvent?: string; approvalText?: string; chat?: boolean; git?: GitInfo; meta?: Record<string, string>;
  preview?: { url: string; repo: string; project: string; branch: string; t: number };
}
export interface MicroSummary {
  jobs: number; byState: Record<string, number>; errors: number; avgSeconds: number | null; commits: number; pushes: number; prs: number;
  slowest: { id: string; text: string; seconds: number }[];
  perPerson: { who: string; jobs: number; done: number; failed: number }[]; reviewWaitSeconds: number | null;
  workers: AutoWorker[]; range: { start: number; end: number };
  previews: { id: string; text: string; by: string; pr: string; state: string; url: string; repo: string; project: string; branch: string; t: number }[];
  stages: number[]; daily: { day: number; asked: number; done: number; failed: number }[];
  feed: { job: string; what: string; t: number; kind: string; text: string }[];
  serverTime: number; openPrs: LiveWork[];
  now: { id: string; text: string; progress: number; stage: number; started: number | null; last: string; branch?: string }[];
}
export interface LivePr { id: number; source: string; target: string; url: string; status: string; merge: string; created: number; stage: string; lines: number; threads: number; reviewers: { name: string; vote: number; required: boolean }[] }
export interface LiveWork { job: string; text: string; by: string; state: string; at: number; prs: LivePr[]; pending: number[] }
export interface AutoWorker { name: string; user: string; online: boolean; seen: number; enabled?: boolean }
export interface RadarOverview { status: RadarStatus; report: RadarReport | null }
export interface ExcelLink { available: boolean; url: string }
export interface ChatEvent { type: "status" | "delta" | "error" | "done"; text: string }
export interface ChatBody { geo: string; title: string; question: string; history: { role: "user" | "assistant"; text: string }[]; deep: boolean }
export type TrendPastResult =
  | { status: "ready"; items: TrendItem[]; note: string; source: TrendNews | null; fromGoogle: boolean }
  | { status: "loading" }
  | { status: "error"; error: string };

let unauthorizedHandler: (() => void) | null = null;
/** Called when any API call (other than the initial session check) returns 401, e.g. expired session. */
export const setUnauthorizedHandler = (fn: (() => void) | null) => { unauthorizedHandler = fn; };

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, { credentials: "same-origin", ...init });
  } catch {
    throw new ApiError("Cannot reach the backend. Is it running on port 8000?", 0);
  }
  if (res.status === 204) return undefined as T;
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    if (res.status === 401 && path !== "/auth/me") unauthorizedHandler?.();
    const detail = typeof body?.detail === "string" ? body.detail : `Request failed (HTTP ${res.status})`;
    throw new ApiError(detail, res.status);
  }
  return body as T;
}

// ---- Sales: products, leads from public posts, their stage and next step
export interface SalesProduct { id: string; name: string; description: string; audience: string }
export interface SalesLead {
  id: string; url: string; profile_url: string; name: string; platform: string; country: string; posted: string; need: string; expected_product: string; quote: string;
  product: string; intent: "high" | "medium" | "low"; why_fit: string; suggested_reply: string; stage: string; owner: string; next_step: string; due: string; notes: string;
  found_at: string; emailed_at: string;
  contacted_at?: string; checked_at?: string; reply?: string; follow_up?: string;
}
export interface SalesAuto { on: boolean; email: boolean; minutes: number; last: string }
export interface SalesWish {
  id: string; url: string; profile_url: string; name: string; platform: string; country: string; posted: string; wanted: string; category: string;
  subscription: string; price: string; quote: string; found_at: string; emailed_at: string;
  suggested_reply?: string; contacted_at?: string;
}
export interface SalesJob {
  kind: "leads" | "wishes" | "replies"; auto: boolean; id: string; status: "running" | "done" | "error"; title: string; countries: string[]; found: number; summary: string;
  demand: { idea: string; who: string; example_url: string }[]; error: string; mail: string; started: string;
}
export interface SalesOverview { products: SalesProduct[]; leads: SalesLead[]; jobs: SalesJob[]; stages: string[]; countries: string[]; mailTo: string[]; mailReady: boolean; isAdmin: boolean; myEmail: string; auto: SalesAuto; wishes: SalesWish[]; wishMailState: { last: string; note: string } }

// ---- GIT SHIELD: every GitHub repository the monitoring token can reach. Nothing is shown until the owner allows it.
export type GsAccess = "owner" | "approved" | "pending" | "denied" | "none";
export interface GsStatus {
  available: boolean; configured?: boolean; enabled?: boolean; access?: GsAccess; ownerConfigured?: boolean; isOwner?: boolean;
  pendingRequests?: number; syncing?: boolean; intervalMinutes?: number;
  storage?: { kind: string; persistent: boolean };
  connection?: { label: string; login: string | null; status: string; tokenExpiresAt: string | null; expiryWarning: string | null;
    rateLimitRemaining: number | null; rateLimitResetAt: string | null; lastValidatedAt: string | null; lastError: string | null } | null;
  lastSync?: { status: string; startedAt: string | null; finishedAt: string | null; repositories: number; error: string | null;
    warnings: string[]; newRepositories: string[]; changes: string[] } | null;
  metrics?: GsMetrics;
  totals?: { accounts: number; repositories: number; public: number; private: number; internal: number; archived: number; forks: number; flagged: number; monitored: number };
}
export interface GsMetrics {
  monitoredRepositories: number; lastCheckedAt: string | null; openSecrets: number; lastScanAt: string | null;
  newForks14d: number; newCollaborators14d: number;
  alerts: { open: number; info: number; low: number; medium: number; high: number; critical: number };
  traffic: { available: boolean; clones14d?: number; views14d?: number; series?: { day: string; clones: number; views: number }[] };
  coverage: Record<string, { unavailable: number; checked: number }>;
}
export interface GsAlert {
  id: string; uid: string; title: string; severity: "info" | "low" | "medium" | "high" | "critical"; provenance: string; status: string; rule: string;
  repository: string | null; actor: string | null; recommendedAction: string | null; occurredAt: string | null; evidence: Record<string, unknown>;
}
export interface AskProgress { steps: { id: string; label: string; state: "running" | "done" | "failed" }[]; writing: boolean; finished: boolean }
export interface GsTouches {
  events: { id: string; title: string; rule: string; severity: GsAlert["severity"]; actor: string | null; status: string; occurredAt: string | null; repository: string | null }[];
  referrers: { name: string; count: number; uniques: number }[]; paths: { name: string; count: number; uniques: number }[];
  coverage: Record<string, { unavailable: number; checked: number }>;
}
export interface GsActivity { id: number; at: string; person: string | null; action: string; what: string | null; access: string | null }
export interface GsRepo {
  id: string; fullName: string; name: string; account: { login: string; type: string }; visibility: string; description: string | null;
  defaultBranch: string | null; archived: boolean; fork: boolean; flagged: boolean; stars: number; forks: number; openIssues: number;
  pushedAt: string | null; yourAccess: string; monitoring: boolean; securityStatus: string; securityScore: number | null;
  firstSeenAt: string | null; lastSyncedAt: string | null; traffic: null;
}
export interface GsAccount { login: string; type: string; isAdmin: boolean; monitoringEnabled: boolean; autoRegisterNewRepos: boolean; repositories: number; auditLog: string; lastSyncedAt: string | null }
export interface GsAccessRequest { id: string; person: string; name: string | null; message: string | null; status: string; requestedAt: string; decidedBy: string | null; decidedAt: string | null; expiresAt: string | null }
export interface GsRepoQuery { visibility?: string; archived?: boolean; flagged?: boolean; q?: string; limit: number; offset: number }

const qs = (params: Record<string, string>) => new URLSearchParams(params).toString();
const prQs = (r: PrRef) => qs({ organization: r.organization, project: r.project, repository: r.repository });
const prPath = (id: number, r: PrRef, sub = "") => `/api/azure/pull-requests/${id}${sub}?${prQs(r)}`;

export const api = {
  me: () => request<User>("/auth/me"),
  logout: () => request<void>("/auth/logout", { method: "POST" }),
  azStatus: () => request<AzStatus>("/api/az/status"),
  azLogin: () => request<{ code: string; url: string }>("/api/az/login", { method: "POST" }),
  azLogout: () => request<void>("/api/az/login", { method: "DELETE" }),
  vscodeUsage: (days: number) => request<VscodeUsageReport>(`/api/claude/vscode-usage?days=${days}`),
  teamStatus: () => request<TeamReviewStatus>("/api/team-review/status"),
  teamPost: (path: string, body: unknown) => request<Record<string, unknown>>(`/api/team-review/${path}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  teamAdd: (b: TeamProjectIn) => request<Record<string, unknown>>("/api/team-review/projects", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(b) }),
  teamRemove: (name: string) => request<Record<string, unknown>>(`/api/team-review/projects/${encodeURIComponent(name)}`, { method: "DELETE" }),
  teamLive: (live: boolean) => request<Record<string, unknown>>("/api/team-review/live", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ live }) }),
  claudeStatus: () => request<ClaudeStatus>("/api/claude/status"),
  poolApps: (range: string) => request<PoolApps>(`/api/pool/apps?range=${range}`),
  claudeDashboard: (range: string, account: string) => request<ClaudeDashboard>(`/api/claude/dashboard?range=${range}&account=${encodeURIComponent(account)}`),
  setFeatureModel: (feature: string, model: string | null) =>
    request<void>("/api/claude/feature-model", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ feature, model }) }),
  setClaudeAuto: (enabled: boolean) =>
    request<void>("/api/claude/auto", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled }) }),
  claudeUsage: () => request<ClaudeUsage>("/api/claude/usage"),
  setActiveClaudeAccount: (account: string | null) =>
    request<void>("/api/claude/active", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ account }) }),
  claudeModels: () => request<ClaudeModels>("/api/claude/models"),
  saveClaudeToken: (token: string) =>
    request<void>("/api/claude/token", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token }),
    }),
  setClaudeSource: (source: string) =>
    request<void>("/api/claude/source", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source }),
    }),
  removeClaudeToken: () => request<void>("/api/claude/token", { method: "DELETE" }),
  trendsMeta: () => request<TrendsMeta>("/api/trends/meta"),
  trends: (p: TrendQuery) =>
    request<TrendList>(
      `/api/trends?${qs({ geo: p.geo, hours: String(p.hours), status: p.status, sort: p.sort, limit: String(p.limit), offset: String(p.offset),
        ...(p.category ? { category: p.category } : {}), ...(p.q ? { q: p.q } : {}) })}`,
    ),
  meetingsStatus: () => request<MeetingsStatus>("/api/meetings/status"),
  autoStatus: () => request<AutoStatus>("/api/meetings/auto"),
  setAuto: (enabled: boolean, organization: string, project: string) =>
    request<AutoStatus>("/api/meetings/auto", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled, organization, project }) }),
  radar: () => request<RadarOverview>("/api/radar"),
  sales: () => request<SalesOverview>("/api/sales"),
  salesSearch: (body: { product_id: string; countries: string[]; note: string; email: boolean }) =>
    request<{ id: string }>("/api/sales/search", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  salesWishSearch: () => request<{ id: string }>("/api/sales/wishes/search", { method: "POST" }),
  salesWishEmail: () => request<{ entries: number; sentTo: number }>("/api/sales/wishes/email", { method: "POST" }),
  salesWishReply: (id: string) => request<{ reply: string }>(`/api/sales/wishes/${encodeURIComponent(id)}/reply`, { method: "POST" }),
  salesWishContact: (id: string) => request<SalesLead>(`/api/sales/wishes/${encodeURIComponent(id)}/contact`, { method: "POST" }),
  salesWishDelete: (id: string) => request<void>(`/api/sales/wishes/${encodeURIComponent(id)}`, { method: "DELETE" }),
  salesReplyCheck: () => request<{ id: string }>("/api/sales/replies/check", { method: "POST" }),
  salesTestMail: () => request<{ sentTo: string }>("/api/sales/test-mail", { method: "POST" }),
  salesAutoSave: (body: { on: boolean; minutes: number; email: boolean }) =>
    request<SalesAuto>("/api/sales/auto", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  salesProductSave: (id: string, body: { name: string; description: string; audience: string }) =>
    request<SalesProduct>(id ? `/api/sales/products/${encodeURIComponent(id)}` : "/api/sales/products", { method: id ? "PUT" : "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  salesProductDelete: (id: string) => request<void>(`/api/sales/products/${encodeURIComponent(id)}`, { method: "DELETE" }),
  salesLeadSave: (id: string, body: Partial<Pick<SalesLead, "stage" | "owner" | "next_step" | "due" | "notes">>) =>
    request<SalesLead>(`/api/sales/leads/${encodeURIComponent(id)}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  salesLeadDelete: (id: string) => request<void>(`/api/sales/leads/${encodeURIComponent(id)}`, { method: "DELETE" }),
  salesEmail: (lead_ids: string[]) => request<{ sentTo: number }>("/api/sales/email", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ lead_ids }) }),
  gsStatus: () => request<GsStatus>("/api/gitshield/status"),
  gsRepos: (f: GsRepoQuery) => {
    const p = new URLSearchParams({ limit: String(f.limit), offset: String(f.offset) });
    if (f.visibility) p.set("visibility", f.visibility);
    if (f.archived !== undefined) p.set("archived", String(f.archived));
    if (f.flagged !== undefined) p.set("flagged", String(f.flagged));
    if (f.q) p.set("q", f.q);
    return request<{ total: number; items: GsRepo[] }>(`/api/gitshield/repositories?${p}`);
  },
  gsAlerts: (status = "open") => request<{ total: number; items: GsAlert[] }>(`/api/gitshield/alerts?status=${status}&limit=100`),
  gsAlertSet: (id: string, status: "investigating" | "resolved" | "false_positive" | "open") =>
    request<{ status: string }>(`/api/gitshield/alerts/${id}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ status }) }),
  gsTouches: () => request<GsTouches>("/api/gitshield/touches"),
  gsActivity: () => request<{ items: GsActivity[] }>("/api/gitshield/activity"),
  gsAccounts: () => request<{ items: GsAccount[] }>("/api/gitshield/accounts"),
  gsSync: () => request<{ status: string; error?: string }>("/api/gitshield/sync", { method: "POST" }),
  gsAsk: (message: string) => request<{ status: string }>("/api/gitshield/access/request", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ message }) }),
  gsRequests: () => request<{ items: GsAccessRequest[] }>("/api/gitshield/access/requests"),
  gsDecide: (id: string, decision: "approve" | "deny" | "revoke", hours?: 1 | 24 | 168) =>
    request<{ status: string }>(`/api/gitshield/access/requests/${id}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ decision, hours: hours ?? null }) }),
  radarSearch: (query: string, domain: string) =>
    request<{ id: string }>("/api/radar/search", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ query, domain }) }),
  radarSearchState: (id: string) => request<RadarSearch>(`/api/radar/search/${id}`),
  radarReport: (key: string) => request<RadarReport>(`/api/radar/${key}`),
  radarControl: () => request<RadarControlState>("/api/radar/control/settings"),
  radarControlSave: (body: { hours: number[]; mail_to: string[]; mail_on: boolean; language: string }) =>
    request<RadarControlState>("/api/radar/control/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  radarKindAdd: (body: { name: string; text: string; image_b64: string; mime: string }) =>
    request<{ id: string }>("/api/radar/control/kinds", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  radarKindDelete: (id: string) => request<void>(`/api/radar/control/kinds/${encodeURIComponent(id)}`, { method: "DELETE" }),
  radarTestMail: () => request<{ sentTo: number }>("/api/radar/control/test-mail", { method: "POST" }),
  radarRun: () => request<{ status: string }>("/api/radar/control/run", { method: "POST" }),
  autoTalk: (text: string, history: { role: "user" | "claude"; text: string }[] = []) =>
    request<{ task: boolean; reply: string; reply_ta?: string; summary?: string }>("/api/automation/talk", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text, history }) }),
  autoSpeak: async (text: string, lang: "ta" | "en"): Promise<Blob> => {
    const res = await fetch("/api/automation/speak", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text, lang }) });
    if (!res.ok) throw new ApiError("Could not make the voice.", res.status);
    return res.blob();
  },
  autoTranscribe: (audio: Blob) =>
    request<{ text: string; language: string }>("/api/automation/transcribe", { method: "POST", headers: { "Content-Type": audio.type || "audio/webm" }, body: audio }),
  autoJobs: () => request<{ jobs: AutoJob[] }>("/api/automation/jobs"),
  autoJob: (id: string) => request<AutoJob>(`/api/automation/jobs/${encodeURIComponent(id)}`),
  autoCreate: (kind: string, text: string, project: string, meta?: Record<string, string>) =>
    request<AutoJob>("/api/automation/jobs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ kind, text, project, meta }) }),
  autoApprove: (id: string, yes: boolean, note = "") =>
    request<AutoJob>(`/api/automation/jobs/${encodeURIComponent(id)}/approve`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ yes, note }) }),
  autoRetry: (id: string) => request<AutoJob>(`/api/automation/jobs/${encodeURIComponent(id)}/retry`, { method: "POST" }),
  autoPr: (id: string, pr: number, doIt: "accept" | "decline") => request<{ status: string }>(`/api/automation/jobs/${encodeURIComponent(id)}/pr/${pr}/${doIt}`, { method: "POST" }),
  autoDelete: (id: string) => request<{ status: string }>(`/api/automation/jobs/${encodeURIComponent(id)}`, { method: "DELETE" }),
  autoCancel: (id: string) => request<AutoJob>(`/api/automation/jobs/${encodeURIComponent(id)}/cancel`, { method: "POST" }),
  autoWorkers: () => request<{ workers: AutoWorker[]; enabled: boolean; isAdmin?: boolean }>("/api/automation/status"),
  autoSwitch: (enabled: boolean) => request<{ enabled: boolean }>("/api/automation/switch", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled }) }),
  autoMicro: (start?: number, end?: number) =>
    request<{ summary: MicroSummary; jobs: AutoJob[] }>(`/api/automation/micro?${qs({ ...(start != null ? { start: String(start) } : {}), ...(end != null ? { end: String(end) } : {}), tzo: String(new Date().getTimezoneOffset()) })}`),
  excelLink: () => request<ExcelLink>("/api/meetings/excel"),
  setExcelLink: (url: string) =>
    request<ExcelLink>("/api/meetings/excel", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ url }) }),
  teamsCalendar: () => request<TeamsMeeting[]>("/api/meetings/teams/calendar"),
  askMeeting: (id: string, question: string) =>
    request<{ answer: string }>(`/api/meetings/${id}/ask`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ question }) }),
  fillExcelAgain: (id: string) => request<{ started: boolean }>(`/api/meetings/${id}/fill-excel`, { method: "POST" }),
  importTeams: (joinUrl: string, subject: string, organization: string, project: string, start = "", end = "") =>
    request<MeetingFull>("/api/meetings/teams/import", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ joinUrl, subject, organization, project, start, end }) }),
  importFile: (file: File, organization: string, project: string) =>
    request<MeetingFull>(`/api/meetings/import?${qs({ filename: file.name, organization, project })}`, { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: file }),
  translateMeeting: (id: string, target: "auto" | "ta" | "en") =>
    request<{ started: boolean }>(`/api/meetings/${id}/translate`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ target }) }),
  meetings: () => request<MeetingSummary[]>("/api/meetings"),
  meeting: (id: string) => request<MeetingFull>(`/api/meetings/${id}`),
  newMeeting: (title: string, organization: string, project: string) =>
    request<MeetingFull>("/api/meetings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ title, organization, project }) }),
  deleteMeeting: (id: string) => request<{ deleted: boolean }>(`/api/meetings/${id}`, { method: "DELETE" }),
  endMeeting: (id: string) => request<{ ended: boolean }>(`/api/meetings/${id}/end`, { method: "POST" }),
  setMeetingProject: (id: string, project: string) =>
    request<{ project: string }>(`/api/meetings/${id}/project`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ project }) }),
  addMeetingLine: (id: string, speaker: string, text: string) =>
    request<MeetingLine>(`/api/meetings/${id}/lines`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ speaker, text }) }),
  undoMeetingAction: (id: string, actionId: string) => request<MeetingAction>(`/api/meetings/${id}/actions/${actionId}/undo`, { method: "POST" }),
  trendSeries: (geo: string, hours: number, title: string) =>
    request<{ t0: string | null; t1: string | null; values: number[] | null }>(`/api/trends/series?${qs({ geo, hours: String(hours), title })}`),
  trendPhoto: (title: string) => request<{ url: string | null; title: string | null; source: string | null; pending: boolean }>(`/api/trends/photo?${qs({ title })}`),
  trendStats: (geo: string, hours: number) => request<TrendStats>(`/api/trends/stats?${qs({ geo, hours: String(hours) })}`),
  refreshTrends: (geo: string, hours: number) =>
    request<{ fetchedAt: string; stale: boolean }>(`/api/trends/refresh?${qs({ geo, hours: String(hours) })}`, { method: "POST" }),
  /** Ask Claude about one trend. Events arrive as they happen: status (what it is doing), delta (answer text), done / error. */
  trendChat: async (body: ChatBody, onEvent: (e: ChatEvent) => void, signal: AbortSignal): Promise<void> => {
    const res = await fetch("/api/trends/chat", {
      method: "POST", credentials: "same-origin", signal,
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    if (!res.ok || !res.body) {
      const j = await res.json().catch(() => null);
      throw new ApiError(typeof j?.detail === "string" ? j.detail : `Request failed (HTTP ${res.status})`, res.status);
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let i: number;
      while ((i = buf.indexOf("\n\n")) >= 0) {
        const chunk = buf.slice(0, i);
        buf = buf.slice(i + 2);
        if (chunk.startsWith("data: ")) {
          try { onEvent(JSON.parse(chunk.slice(6)) as ChatEvent); } catch { /* ignore a broken line */ }
        }
      }
    }
  },
  trendPast: (geo: string, from: string, to: string) =>
    request<TrendPastResult>(`/api/trends/past?${qs({ geo, from, to })}`, { method: "POST" }),
  organizations: () => request<Organization[]>("/api/azure/organizations"),
  projects: (organization: string) => request<Project[]>(`/api/azure/projects?${qs({ organization })}`),
  repositories: (organization: string, project: string) =>
    request<Repository[]>(`/api/azure/repositories?${qs({ organization, project })}`),
  pullRequests: (r: PrRef) => request<PullRequestSummary[]>(`/api/azure/pull-requests?${prQs(r)}`),
  pullRequest: (id: number, r: PrRef) => request<PullRequestDetail>(prPath(id, r)),
  changes: (id: number, r: PrRef) => request<Changes>(prPath(id, r, "/changes")),
  commits: (id: number, r: PrRef) => request<Commit[]>(prPath(id, r, "/commits")),
  comments: (id: number, r: PrRef) => request<CommentThread[]>(prPath(id, r, "/comments")),
  /** Ask about a PR (repository + pullRequestId), a repository, or the whole project. */
  /** Attach a file to the chat (kept 24 hours, only you can use it). */
  uploadFile: async (file: File): Promise<{ id: string; name: string; size: number }> => {
    const form = new FormData();
    form.append("file", file);
    return request("/api/files/upload-one", { method: "POST", body: form });
  },
  clarify: (question: string, project?: string | null, repository?: string | null, history: { role: string; text: string }[] = []) =>
    request<{ status: "clear" | "doubt"; question: string; source: "sheet" | "azure" | "teampulse" | "checklist" | "tracker" | "general" | null; options: string[] }>("/api/ask/clarify", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ question, project: project ?? undefined, repository: repository ?? undefined, history }) }),
  askProgress: (id: string) => request<AskProgress>(`/api/ask/progress/${id}`),
  checklistApply: (p: ChecklistProposal) =>
    request<AskResponse>("/api/ask/checklist/apply", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ add: p.add, updates: p.updates.map((u) => ({ product: u.product, item: u.item, value: u.value })) }) }),
  ask: (scope: AskScope, pullRequestId: number | null, question: string, model?: string, progressId?: string, history: { role: "user" | "assistant"; text: string }[] = [], uploads: string[] = [], source?: string | null) =>
    request<AskResponse>("/api/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...scope, pullRequestId: pullRequestId ?? undefined, question, model: model || undefined, progressId, history, uploads, source: source || undefined }),
    }),
};
