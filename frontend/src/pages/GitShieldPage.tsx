import { useEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import { Bar, BarChart, Cell, Pie, PieChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api, type GsAccount, type GsAccessRequest, type GsAlert, type GsActivity, type GsTouches, type GsRepo, type GsStatus } from "../lib/api";
import { useAsync } from "../hooks/useAsync";
import { Badge, ErrorState, Spinner } from "../components/common";
import { Pager } from "../components/Pager";
import { formatWhen } from "../lib/time";

// GIT SHIELD: one screen, no scrolling. Tiles stay on top; the panels below slide with Previous / Next.
// Nothing is invented: a number GitHub (or a feature not built yet) cannot give is shown as "Not collected yet" / "Unavailable".
const POLL_INSIDE_MS = 60_000;
const POLL_WAITING_MS = 10_000;
const VIS_COLOR: Record<string, string> = { public: "#d83b01", private: "#107c10", internal: "#8764b8" };

function useHeight(): [RefObject<HTMLDivElement | null>, number] {
  const ref = useRef<HTMLDivElement>(null);
  const [h, setH] = useState(0);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setH(el.clientHeight));
    ro.observe(el);
    setH(el.clientHeight);
    return () => ro.disconnect();
  }, []);
  return [ref, h];
}

const fit = (height: number, reserved: number, rowH: number, min = 2, max = 14) => Math.max(min, Math.min(max, Math.floor((height - reserved) / rowH)));
const when = (iso: string | null | undefined) => (iso ? formatWhen(iso) : "never");

function Panel({ title, children, right }: { title: string; children: ReactNode; right?: ReactNode }) {
  return (
    <section className="flex min-h-0 min-w-0 flex-col overflow-hidden rounded-lg border border-slate-800 bg-white shadow-sm">
      <div className="flex shrink-0 items-center justify-between gap-2 border-b border-slate-800 px-3 py-2">
        <h2 className="truncate text-sm font-semibold text-slate-200">{title}</h2>
        {right}
      </div>
      <div className="flex min-h-0 flex-1 flex-col p-3">{children}</div>
    </section>
  );
}

// ------------------------------------------------------------------------------------------------ page
export function GitShieldPage() {
  const status = useAsync(() => api.gsStatus(), []);
  const s = status.data;
  const inside = s?.access === "owner" || s?.access === "approved";
  useEffect(() => {
    const t = setInterval(status.reload, inside ? POLL_INSIDE_MS : POLL_WAITING_MS); // while waiting, the page notices the owner's decision by itself
    return () => clearInterval(t);
  }, [inside, status.reload]);

  if (!s) return <div className="flex h-full items-center justify-center p-6">{status.error ? <ErrorState message={status.error} onRetry={status.reload} /> : <Spinner label="Opening GIT SHIELD…" />}</div>;
  if (!s.available) return <Off s={s} />;
  if (!inside) return <AccessGate s={s} onChanged={status.reload} />;
  return <Dashboard s={s} reload={status.reload} />;
}

function Centered({ children }: { children: ReactNode }) {
  return <div className="flex h-full items-center justify-center p-6"><div className="w-full max-w-lg rounded-lg border border-slate-800 bg-white p-6 shadow-sm">{children}</div></div>;
}

function ShieldMark({ locked }: { locked?: boolean }) {
  return (
    <svg width="36" height="36" viewBox="0 0 24 24" fill="none" stroke="#0078d4" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      <path d="M12 3l8 3v6c0 4.5-3.2 8.2-8 9-4.8-.8-8-4.5-8-9V6l8-3Z" />
      {locked ? <><rect x="9" y="10.5" width="6" height="4.5" rx="1" /><path d="M10.2 10.5V9a1.8 1.8 0 0 1 3.6 0v1.5" /></> : <path d="M9 12l2 2 4-4" />}
    </svg>
  );
}

function Off({ s }: { s: GsStatus }) {
  return (
    <Centered>
      <ShieldMark />
      <h1 className="mt-2 text-lg font-semibold text-slate-100">GIT SHIELD is not running</h1>
      <p className="mt-2 text-sm text-slate-400">
        {!s.configured
          ? "No GitHub token is set on the server. Add GIT_TOKEN (a read-only, fine-grained GitHub token) to the server's environment and restart."
          : !s.enabled
            ? "It is switched off by GITSHIELD_ENABLED on the server."
            : "It could not start. The rest of the app is fine; check the server log for the reason."}
      </p>
    </Centered>
  );
}

// ------------------------------------------------------------------------------------------------ the gate
function AccessGate({ s, onChanged }: { s: GsStatus; onChanged: () => void }) {
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const ask = async () => {
    setBusy(true); setErr(null);
    try { await api.gsAsk(message.trim()); onChanged(); } catch (e) { setErr(e instanceof Error ? e.message : "Could not send the request."); } finally { setBusy(false); }
  };
  const a = s.access;
  return (
    <Centered>
      <ShieldMark locked />
      <h1 className="mt-2 text-lg font-semibold text-slate-100">GIT SHIELD is locked</h1>
      <p className="mt-1 text-sm text-slate-400">Nobody can see the repositories, accounts or alerts until the owner allows it.</p>
      {s.ownerConfigured === false ? (
        <p className="mt-4 rounded border border-amber-400/40 bg-amber-950 px-3 py-2 text-sm text-amber-300">No owner is set on this server (ADMIN_EMAILS), so nobody can open GIT SHIELD yet.</p>
      ) : a === "pending" ? (
        <p className="mt-4 rounded border border-sky-400/40 bg-sky-950 px-3 py-2 text-sm text-sky-300" role="status">Your request is with the owner. This page opens by itself the moment it is allowed.</p>
      ) : (
        <div className="mt-4 space-y-2">
          {a === "denied" && <p className="rounded border border-red-400/40 bg-red-950 px-3 py-2 text-sm text-red-300">The owner declined your last request. You can ask again.</p>}
          <label className="block text-xs font-semibold text-slate-400" htmlFor="gs-why">Why do you need access? (optional)</label>
          <textarea id="gs-why" value={message} onChange={(e) => setMessage(e.target.value.slice(0, 300))} rows={3} className="w-full rounded border border-slate-700 bg-white px-3 py-2 text-sm text-slate-200" placeholder="e.g. I need to check the API repository" />
          <button onClick={ask} disabled={busy} className="rounded-lg bg-sky-600 px-5 py-2 text-sm font-semibold text-white disabled:opacity-50">{busy ? "Sending…" : "Request access"}</button>
          {err && <p role="alert" className="text-sm text-red-300">{err}</p>}
        </div>
      )}
    </Centered>
  );
}

// ------------------------------------------------------------------------------------------------ the dashboard
const SHORT = "[@media(max-height:759px)]";
const TINY = "[@media(max-height:639px)]"; // short browser windows (typical laptops) get a denser layout so nothing is ever cut off

function Tile({ label, value, note }: { label: string; value: number | string | null; note?: string }) {
  return (
    <div className={`min-w-0 rounded-lg border border-slate-800 bg-white px-3 py-2 shadow-sm ${SHORT}:py-1 ${TINY}:flex ${TINY}:items-baseline ${TINY}:justify-between ${TINY}:gap-1 ${TINY}:py-0.5`} title={value === null ? `${label}: not collected yet` : undefined}>
      <p className={`truncate text-[11px] font-semibold uppercase tracking-wide text-slate-500 ${SHORT}:text-[10px]`}>{label}</p>
      {value === null
        ? <p className={`mt-0.5 text-sm font-semibold text-slate-500 ${SHORT}:mt-0 ${SHORT}:text-xs`}><span className={`${SHORT}:hidden`}>Not collected yet</span><span className={`hidden ${SHORT}:inline`}>Not yet</span></p>
        : <p className={`mt-0.5 text-xl font-semibold text-slate-100 ${SHORT}:mt-0 ${SHORT}:text-base`}>{value}</p>}
      {note && <p className={`truncate text-[11px] text-slate-500 ${SHORT}:hidden`}>{note}</p>}
    </div>
  );
}

function Dashboard({ s, reload }: { s: GsStatus; reload: () => void }) {
  const t = s.totals;
  const owner = s.isOwner === true;
  const accounts = useAsync(() => api.gsAccounts(), [s.lastSync?.finishedAt]);
  const [syncing, setSyncing] = useState(false);
  const [syncMsg, setSyncMsg] = useState<string | null>(null);
  const conn = s.connection;
  const sync = async () => {
    setSyncing(true); setSyncMsg(null);
    try {
      const r = await api.gsSync();
      setSyncMsg(r.status === "ok" ? "Synced." : r.status === "already_running" ? "A sync is already running." : r.error ? `Sync failed: ${r.error}` : `Sync: ${r.status}`);
      reload();
    } catch (e) { setSyncMsg(e instanceof Error ? e.message : "Sync failed."); } finally { setSyncing(false); }
  };
  if (!t) return <div className="p-6"><ErrorState message="No data yet." onRetry={reload} /></div>;
  const m = s.metrics;
  const has = (cap: string) => !!m && m.monitoredRepositories > 0 && (m.coverage[cap]?.unavailable ?? 0) < (m.coverage[cap]?.checked ?? 0);
  const pending = s.pendingRequests ?? 0;
  const ok = conn?.status === "active";

  const panels: ReactNode[] = [
    <OverviewPanel key="o" s={s} accounts={accounts.data?.items ?? []} />,
    <AlertsPanel key="al" owner={owner} refreshKey={s.metrics?.lastCheckedAt ?? ""} onChanged={reload} />,
    <TouchesPanel key="t" refreshKey={s.metrics?.lastCheckedAt ?? ""} />,
    <HealthPanel key="h" s={s} />,
    <ReposPanel key="r" total={t.repositories} />,
    <AccountsPanel key="a" accounts={accounts.data?.items ?? null} error={accounts.error} />,
    <AccessPanel key="x" owner={owner} onChanged={reload} />,
    ...(owner ? [<ActivityPanel key="act" refreshKey={`${pending}-${s.lastSync?.finishedAt ?? ""}`} />] : []),
    <CoveragePanel key="c" />,
  ];
  const titles = ["Overview", `Alerts${m && m.alerts.open ? ` (${m.alerts.open})` : ""}`, "Who touched my GitHub", "Connection & traffic", "Repositories", "Accounts & organizations", owner ? `Access requests${pending ? ` (${pending})` : ""}` : "Access", ...(owner ? ["Dashboard activity"] : []), "What GIT SHIELD can see"];

  return (
    <div className="flex h-full min-h-0 flex-col gap-3 overflow-hidden p-4">
      <header className="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-1">
        <ShieldMark />
        <h1 className="text-lg font-semibold text-slate-100">GIT SHIELD</h1>
        <Badge tone={ok ? "green" : "red"}>{ok ? `Connected as ${conn?.login ?? "?"}` : `Token ${conn?.status ?? "not checked"}`}</Badge>
        {s.syncing && <Badge tone="sky">Syncing…</Badge>}
        {conn?.expiryWarning && <Badge tone="amber">{conn.expiryWarning}</Badge>}
        {s.storage && !s.storage.persistent && <Badge tone="amber">Local file: history lost on restart</Badge>}
        <span className="ml-auto text-xs text-slate-500" title={`Re-read every ${s.intervalMinutes} minutes`}>Last sync {when(s.lastSync?.finishedAt)}</span>
        {pending > 0 && owner && <Badge tone="amber">{pending} waiting for approval</Badge>}
        {owner && <button onClick={sync} disabled={syncing || s.syncing} className="rounded-lg border border-slate-700 px-3 py-1 text-xs font-semibold text-slate-200 disabled:opacity-50">{syncing ? "Syncing…" : "Sync now"}</button>}
        {syncMsg && <span role="status" className="text-xs text-slate-500">{syncMsg}</span>}
      </header>

      <div className="grid shrink-0 grid-cols-3 gap-2 sm:grid-cols-5 lg:grid-cols-7">
        <Tile label="Repositories" value={t.repositories} note={`${t.monitored} monitored`} />
        <Tile label="Public" value={t.public} />
        <Tile label="Private" value={t.private} note={t.internal ? `${t.internal} internal` : undefined} />
        <Tile label="Clones" value={m?.traffic.available ? m.traffic.clones14d ?? 0 : null} note="last 14 days" />
        <Tile label="Views" value={m?.traffic.available ? m.traffic.views14d ?? 0 : null} note="last 14 days" />
        <Tile label="Unique visitors" value={null} />
        <Tile label="New forks" value={has("events") ? m!.newForks14d : null} note="last 14 days" />
        <Tile label="New collaborators" value={has("collaborators") ? m!.newCollaborators14d : null} note="last 14 days" />
        <Tile label="Open alerts" value={m && m.monitoredRepositories > 0 ? m.alerts.open : null} />
        <Tile label="Suspicious events" value={m && m.monitoredRepositories > 0 ? m.alerts.high + m.alerts.critical : null} note="high + critical" />
        <Tile label="Exposed secrets" value={has("secret_scanning") ? m!.openSecrets : null} note="GitHub scanning" />
        <Tile label="Last security scan" value={m?.lastScanAt ? when(m.lastScanAt) : null} />
        <Tile label="Security score" value={null} />
        <Tile label="Accounts / orgs" value={t.accounts} />
      </div>

      <div className="min-h-0 flex-1"><Pager titles={titles}>{panels}</Pager></div>
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ panels
function OverviewPanel({ s, accounts }: { s: GsStatus; accounts: GsAccount[] }) {
  const t = s.totals!;
  const vis = (["public", "private", "internal"] as const).map((k) => ({ name: k, value: t[k] })).filter((d) => d.value > 0);
  const byAccount = [...accounts].sort((a, b) => b.repositories - a.repositories).slice(0, 6).map((a) => ({ name: a.login, repositories: a.repositories }));
  return (
    <div className="grid h-full min-h-0 grid-cols-1 gap-3 md:grid-cols-2">
      <Panel title="Public vs private">
        {vis.length === 0 ? <p className="text-sm text-slate-500">No repositories found yet.</p> : (
          <div className="flex min-h-0 flex-1 items-center gap-3">
            <div className="h-full min-h-0 w-1/2"><ResponsiveContainer width="100%" height="100%">
              <PieChart><Pie data={vis} dataKey="value" nameKey="name" innerRadius="55%" outerRadius="90%" paddingAngle={2} isAnimationActive={false}>
                {vis.map((d) => <Cell key={d.name} fill={VIS_COLOR[d.name]} />)}</Pie><Tooltip /></PieChart>
            </ResponsiveContainer></div>
            <ul className="space-y-1 text-sm text-slate-300">
              {vis.map((d) => <li key={d.name} className="flex items-center gap-2"><span className="inline-block h-3 w-3 rounded-sm" style={{ background: VIS_COLOR[d.name] }} /><span className="capitalize">{d.name}</span><strong>{d.value}</strong></li>)}
              {t.archived > 0 && <li className="text-xs text-slate-500">{t.archived} archived</li>}
            </ul>
          </div>
        )}
      </Panel>
      <Panel title="Repositories per account / organization">
        {byAccount.length === 0 ? <p className="text-sm text-slate-500">No accounts yet.</p> : (
          <div className="min-h-0 flex-1"><ResponsiveContainer width="100%" height="100%">
            <BarChart data={byAccount} layout="vertical" margin={{ left: 8, right: 16 }}>
              <XAxis type="number" allowDecimals={false} tick={{ fontSize: 11 }} /><YAxis type="category" dataKey="name" width={90} tick={{ fontSize: 11 }} interval={0} />
              <Tooltip /><Bar dataKey="repositories" fill="#0078d4" isAnimationActive={false} />
            </BarChart>
          </ResponsiveContainer></div>
        )}
      </Panel>
    </div>
  );
}

const SEV_TONE = { critical: "red", high: "red", medium: "amber", low: "sky", info: "sky" } as const;

function AlertsPanel({ owner, refreshKey, onChanged }: { owner: boolean; refreshKey: string; onChanged: () => void }) {
  const [ref, h] = useHeight();
  const list = useAsync(() => api.gsAlerts("open"), [refreshKey]);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const rows = fit(h, 90, 58, 2, 12);
  const mark = async (a: GsAlert, st: "investigating" | "resolved" | "false_positive") => {
    setBusy(a.id); setErr(null);
    try { await api.gsAlertSet(a.id, st); list.reload(); onChanged(); } catch (e) { setErr(e instanceof Error ? e.message : "Failed."); } finally { setBusy(null); }
  };
  const items = list.data?.items ?? [];
  return (
    <div ref={ref} className="h-full min-h-0">
      <Panel title="Open alerts" right={<span className="text-xs text-slate-500">rule-based indicators, not proof of an attack</span>}>
        {list.error ? <ErrorState message={list.error} onRetry={list.reload} /> : !list.data ? <Spinner /> : items.length === 0
          ? <p className="text-sm text-slate-300">No open alerts. GIT SHIELD checks every repository each sync; tiles show Unavailable where GitHub does not allow a check.</p>
          : <ul className="min-h-0 flex-1 space-y-1.5 overflow-hidden">
            {items.slice(0, rows).map((a) => (
              <li key={a.id} className="rounded border border-slate-800 px-2.5 py-1">
                <div className="flex items-center gap-2">
                  <Badge tone={SEV_TONE[a.severity]}>{a.severity}</Badge>
                  <span className="min-w-0 flex-1 truncate text-sm font-semibold text-slate-200" title={a.title}>{a.title}</span>
                  <span className="shrink-0 text-xs text-slate-500">{when(a.occurredAt)}</span>
                  {owner && <>
                    <button disabled={busy === a.id} onClick={() => mark(a, "resolved")} className="shrink-0 rounded border border-slate-700 px-2 py-0.5 text-xs font-semibold text-slate-200 disabled:opacity-50">Resolve</button>
                    <button disabled={busy === a.id} onClick={() => mark(a, "false_positive")} className="shrink-0 rounded border border-slate-700 px-2 py-0.5 text-xs text-slate-400 disabled:opacity-50">Not a threat</button>
                  </>}
                </div>
                {a.recommendedAction && <p className="line-clamp-1 text-xs text-slate-500" title={a.recommendedAction}>{a.actor ? `By ${a.actor}. ` : ""}{a.recommendedAction}</p>}
              </li>))}
            {items.length > rows && <li className="text-xs text-slate-500">+{items.length - rows} more (make the window taller to see them)</li>}
          </ul>}
        {err && <p role="alert" className="mt-1 text-xs text-red-300">{err}</p>}
      </Panel>
    </div>
  );
}

const TOUCH_LABEL: Record<string, string> = {
  "deploy_key.added": "Deploy key", "workflow.unknown_actor": "Automation run", "app.installed": "App installed", "repository.starred": "Starred",
  "repository.watched": "Watching", "collaborator.new": "Collaborator", "collaborator.added": "Collaborator", "collaborator.invited": "Invitation",
  "webhook.added": "Webhook", "repository.forked": "Fork",
};
const TOUCH_CAPS: [string, string][] = [["apps", "Apps"], ["deploy_keys", "Deploy keys"], ["workflows", "Automation runs"], ["stargazers", "Stars"], ["watchers", "Watchers"], ["referrers", "Referrers"]];

function TouchesPanel({ refreshKey }: { refreshKey: string }) {
  const [ref, h] = useHeight();
  const t = useAsync<GsTouches>(() => api.gsTouches(), [refreshKey]);
  const rows = fit(h, 120, 34, 2, 12);
  const d = t.data;
  return (
    <div ref={ref} className="h-full min-h-0">
      <div className="grid h-full min-h-0 grid-cols-1 gap-3 md:grid-cols-[3fr_2fr]">
        <Panel title="People and automation that touched your GitHub" right={<span className="text-xs text-slate-500">newest first</span>}>
          {t.error ? <ErrorState message={t.error} onRetry={t.reload} /> : !d ? <Spinner /> : d.events.length === 0
            ? <p className="text-sm text-slate-300">Nothing new seen. This lists new collaborators, invitations, deploy keys, installed apps, automation runs by someone else, stars, watchers, forks and webhooks.</p>
            : <ul className="min-h-0 flex-1 space-y-1 overflow-hidden">
              {d.events.slice(0, rows).map((e) => (
                <li key={e.id} className="flex items-center gap-2 rounded border border-slate-800 px-2.5 py-1">
                  <Badge tone={e.severity === "high" || e.severity === "critical" ? "red" : e.severity === "medium" ? "amber" : "sky"}>{TOUCH_LABEL[e.rule] ?? e.rule}</Badge>
                  <span className="min-w-0 flex-1 truncate text-sm text-slate-200" title={e.title}>{e.title}</span>
                  <span className="shrink-0 text-xs text-slate-500">{when(e.occurredAt)}</span>
                </li>))}
              {d.events.length > rows && <li className="text-xs text-slate-500">+{d.events.length - rows} older</li>}
            </ul>}
        </Panel>
        <Panel title="Where visitors come from (aggregate)">
          {d && d.referrers.length > 0 ? <ul className="space-y-0.5 text-sm">{d.referrers.slice(0, Math.max(2, Math.floor(rows / 2))).map((r) => <li key={r.name} className="flex justify-between gap-2"><span className="truncate text-slate-200">{r.name}</span><span className="shrink-0 text-slate-500">{r.count} views · {r.uniques} unique</span></li>)}</ul>
            : <p className="text-sm text-slate-300">Unavailable for this token (needs push access).</p>}
          <p className="mt-2 text-xs text-slate-500">GitHub never reveals <strong>who</strong> viewed or cloned a repo, only totals and referring sites. Login attempts and token use are only in GitHub → Settings → Security log.</p>
          {d && <p className="mt-1 line-clamp-2 text-xs text-slate-500">{TOUCH_CAPS.map(([k, n]) => { const c = d.coverage[k]; return `${n}: ${!c || c.checked === 0 ? "not checked yet" : c.unavailable >= c.checked ? "unavailable" : c.unavailable ? "partly" : "ok"}`; }).join(" · ")}</p>}
        </Panel>
      </div>
    </div>
  );
}

function ActivityPanel({ refreshKey }: { refreshKey: string }) {
  const [ref, h] = useHeight();
  const a = useAsync<{ items: GsActivity[] }>(() => api.gsActivity(), [refreshKey]);
  const rows = fit(h, 90, 30, 3, 14);
  const label = (x: GsActivity) => x.action === "gate.denied" ? `tried ${x.what} — blocked` : x.action === "gate.opened" ? "opened GIT SHIELD (locked out)"
    : x.action === "gate.viewed" ? `viewed ${x.what}` : x.action === "access.requested" ? "asked for access" : x.action.replace("access.", "access ");
  return (
    <div ref={ref} className="h-full min-h-0">
      <Panel title="Who opened this dashboard and what they tried" right={<span className="text-xs text-slate-500">you are not listed</span>}>
        {a.error ? <ErrorState message={a.error} onRetry={a.reload} /> : !a.data ? <Spinner /> : a.data.items.length === 0
          ? <p className="text-sm text-slate-300">No one else has opened or probed GIT SHIELD yet.</p>
          : <ul className="min-h-0 flex-1 space-y-1 overflow-hidden">
            {a.data.items.slice(0, rows).map((x) => (
              <li key={x.id} className="flex items-center gap-2 rounded border border-slate-800 px-2.5 py-1 text-sm">
                <Badge tone={x.action === "gate.denied" ? "red" : x.action === "gate.viewed" ? "green" : "sky"}>{x.action === "gate.denied" ? "Blocked" : x.action === "gate.viewed" ? "Allowed" : "Request"}</Badge>
                <span className="shrink-0 font-semibold text-slate-200">{x.person ?? "?"}</span>
                <span className="min-w-0 flex-1 truncate text-slate-400" title={label(x)}>{label(x)}</span>
                <span className="shrink-0 text-xs text-slate-500">{when(x.at)}</span>
              </li>))}
          </ul>}
      </Panel>
    </div>
  );
}

function HealthPanel({ s }: { s: GsStatus }) {
  const conn = s.connection;
  const sync = s.lastSync;
  return (
    <div className="grid h-full min-h-0 grid-cols-1 gap-3 md:grid-cols-2">
      <Panel title="Connection & last sync">
        <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
          <dt className="text-slate-500">Token</dt><dd className="text-slate-200">{conn ? `${conn.status} · ${conn.label}` : "not checked"}</dd>
          <dt className="text-slate-500">Expires</dt><dd className="text-slate-200">{conn?.tokenExpiresAt ? new Date(conn.tokenExpiresAt).toLocaleDateString() : "GitHub did not say"}</dd>
          <dt className="text-slate-500">API budget</dt><dd className="text-slate-200">{conn?.rateLimitRemaining != null ? `${conn.rateLimitRemaining} requests left this hour` : "unknown"}</dd>
          <dt className="text-slate-500">Last sync</dt><dd className="text-slate-200">{sync ? `${sync.status}, ${sync.repositories} repositories, ${when(sync.finishedAt)}` : "none yet"}</dd>
        </dl>
        {(sync?.error || conn?.lastError) && <p role="alert" className="mt-2 line-clamp-2 text-sm text-red-300">{sync?.error ?? conn?.lastError}</p>}
        {sync && sync.newRepositories.length > 0 && <p className="mt-2 line-clamp-1 text-sm text-emerald-300" title={sync.newRepositories.join(", ")}>New repositories registered: {sync.newRepositories.join(", ")}</p>}
        {sync && sync.changes.length > 0 && <p className="mt-1 line-clamp-1 text-sm text-amber-300" title={sync.changes.join("; ")}>Changed since last sync: {sync.changes.join("; ")}</p>}
        {sync && sync.warnings.length > 0 && <p className="mt-1 line-clamp-2 text-xs text-slate-500">{sync.warnings.join(" ")}</p>}
      </Panel>
      <Panel title="Traffic (clones, views, unique visitors)">
        {s.metrics?.traffic.available && s.metrics.traffic.series?.length ? (
          <div className="h-full min-h-[90px] flex-1">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={s.metrics.traffic.series} margin={{ top: 4, right: 4, bottom: 0, left: -20 }}>
                <XAxis dataKey="day" tick={{ fontSize: 10 }} tickFormatter={(d: string) => d.slice(5)} /><YAxis tick={{ fontSize: 10 }} allowDecimals={false} />
                <Tooltip /><Bar dataKey="clones" fill="#0078d4" /><Bar dataKey="views" fill="#8764b8" />
              </BarChart>
            </ResponsiveContainer>
          </div>
        ) : <p className="text-sm text-slate-300">Unavailable for this token. GitHub gives traffic only to tokens with push access.</p>}
        <p className="mt-2 line-clamp-3 text-xs text-slate-500">Aggregate daily totals, last 14 days. GitHub never says who cloned or visited a public repository, so GIT SHIELD cannot identify or stop anonymous visitors.</p>
      </Panel>
    </div>
  );
}

const FILTERS = [
  { id: "all", label: "All" }, { id: "public", label: "Public" }, { id: "private", label: "Private" },
  { id: "archived", label: "Archived" }, { id: "flagged", label: "Flagged" },
] as const;
type FilterId = (typeof FILTERS)[number]["id"];

function ReposPanel({ total }: { total: number }) {
  const [ref, h] = useHeight();
  const rows = fit(h, 166, 34, 2, 15);
  const [filter, setFilter] = useState<FilterId>("all");
  const [q, setQ] = useState("");
  const [qNow, setQNow] = useState("");
  const [page, setPage] = useState(0);
  useEffect(() => { const t = setTimeout(() => { setQNow(q.trim()); setPage(0); }, 300); return () => clearTimeout(t); }, [q]);
  const list = useAsync(() => api.gsRepos({
    limit: rows, offset: page * rows, q: qNow || undefined,
    visibility: filter === "public" || filter === "private" ? filter : undefined,
    archived: filter === "archived" ? true : undefined, flagged: filter === "flagged" ? true : undefined,
  }), [filter, qNow, page, rows, total], h > 0);
  const pages = Math.max(1, Math.ceil((list.data?.total ?? 0) / rows));
  return (
    <div ref={ref} className="h-full min-h-0">
      <Panel title="All repositories" right={
        <div className="flex items-center gap-1" role="tablist" aria-label="Filter">
          {FILTERS.map((f) => (
            <button key={f.id} role="tab" aria-selected={filter === f.id} onClick={() => { setFilter(f.id); setPage(0); }}
              className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${filter === f.id ? "bg-sky-600 text-white" : "bg-slate-800 text-slate-300"}`}>{f.label}</button>
          ))}
        </div>}>
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search name or description" aria-label="Search repositories" className="mb-2 w-full shrink-0 rounded border border-slate-700 bg-white px-3 py-1.5 text-sm text-slate-200" />
        <div className="min-h-0 flex-1 overflow-hidden">
          {list.error ? <ErrorState message={list.error} onRetry={list.reload} /> : !list.data ? <Spinner label="Loading…" /> : list.data.items.length === 0 ? (
            <p className="p-3 text-sm text-slate-500">No repositories match.</p>
          ) : (
            <table className="w-full table-fixed text-left text-sm">
              <thead className="text-[11px] uppercase text-slate-500"><tr>
                <th className="w-[34%] py-1 font-semibold">Repository</th><th className="w-[11%] font-semibold">Visibility</th><th className="w-[10%] font-semibold">Your access</th>
                <th className="w-[7%] font-semibold">Stars</th><th className="w-[7%] font-semibold">Forks</th><th className="w-[14%] font-semibold">Last push</th><th className="w-[17%] font-semibold">Security</th></tr></thead>
              <tbody>{list.data.items.map((r) => <RepoRow key={r.id} r={r} />)}</tbody>
            </table>
          )}
        </div>
        <div className="mt-2 flex shrink-0 items-center justify-between text-xs text-slate-500">
          <span>{list.data ? `${list.data.total === 0 ? 0 : page * rows + 1}–${Math.min(list.data.total, (page + 1) * rows)} of ${list.data.total}` : ""}</span>
          <span className="flex items-center gap-2">
            <button onClick={() => setPage((p) => Math.max(0, p - 1))} disabled={page === 0} className="rounded border border-slate-700 px-2 py-0.5 font-semibold disabled:opacity-40">‹ Prev</button>
            <span>{page + 1} / {pages}</span>
            <button onClick={() => setPage((p) => Math.min(pages - 1, p + 1))} disabled={page >= pages - 1} className="rounded border border-slate-700 px-2 py-0.5 font-semibold disabled:opacity-40">Next ›</button>
          </span>
        </div>
      </Panel>
    </div>
  );
}

function RepoRow({ r }: { r: GsRepo }) {
  return (
    <tr className="border-t border-slate-800 align-middle">
      <td className="truncate py-1.5 pr-2" title={r.description ?? r.fullName}>
        <span className="font-semibold text-slate-200">{r.fullName}</span>
        {(r.archived || r.fork) && <span className="ml-1 text-[11px] text-slate-500">{[r.archived && "archived", r.fork && "fork"].filter(Boolean).join(" · ")}</span>}
      </td>
      <td><Badge tone={r.visibility === "public" ? "amber" : "green"}>{r.visibility}</Badge></td>
      <td className="text-slate-400">{r.yourAccess}</td>
      <td className="text-slate-400">{r.stars}</td>
      <td className="text-slate-400">{r.forks}</td>
      <td className="truncate text-slate-400">{when(r.pushedAt)}</td>
      <td>{r.securityStatus === "unknown" ? <span className="text-xs text-slate-500">Not scanned yet</span> : <Badge tone={r.securityStatus === "healthy" ? "green" : r.securityStatus === "critical" ? "red" : "amber"}>{r.securityStatus.replace("_", " ")}</Badge>}</td>
    </tr>
  );
}

function AccountsPanel({ accounts, error }: { accounts: GsAccount[] | null; error: string | null }) {
  const [ref, h] = useHeight();
  const rows = fit(h, 130, 36, 2, 12);
  const shown = (accounts ?? []).slice(0, rows);
  return (
    <div ref={ref} className="h-full min-h-0">
      <Panel title="Accounts & organizations found with this token">
        {error ? <ErrorState message={error} /> : !accounts ? <Spinner label="Loading…" /> : accounts.length === 0 ? <p className="text-sm text-slate-500">None yet.</p> : (
          <>
            <table className="w-full table-fixed text-left text-sm">
              <thead className="text-[11px] uppercase text-slate-500"><tr>
                <th className="w-[26%] py-1 font-semibold">Name</th><th className="w-[14%] font-semibold">Type</th><th className="w-[14%] font-semibold">Your role</th>
                <th className="w-[12%] font-semibold">Repos</th><th className="w-[18%] font-semibold">Audit log</th><th className="w-[16%] font-semibold">Last synced</th></tr></thead>
              <tbody>{shown.map((a) => (
                <tr key={a.login} className="border-t border-slate-800">
                  <td className="truncate py-1.5 font-semibold text-slate-200">{a.login}</td>
                  <td className="text-slate-400">{a.type}</td>
                  <td>{a.isAdmin ? <Badge tone="green">admin / owner</Badge> : <Badge>member</Badge>}</td>
                  <td className="text-slate-400">{a.repositories}</td>
                  <td className="text-xs text-slate-500">{a.type === "user" ? "Not exposed by GitHub" : a.auditLog === "unknown" ? "Not checked yet" : a.auditLog}</td>
                  <td className="truncate text-slate-400">{when(a.lastSyncedAt)}</td>
                </tr>))}</tbody>
            </table>
            {accounts.length > shown.length && <p className="mt-2 text-xs text-slate-500">+ {accounts.length - shown.length} more. Make the window taller to see them.</p>}
            <p className="mt-auto pt-2 text-xs text-slate-500">New accounts, organizations and repositories are found automatically on every sync, and each one is registered and monitored with the account's default policy.</p>
          </>
        )}
      </Panel>
    </div>
  );
}

const HOURS: { label: string; hours?: 1 | 24 | 168 }[] = [{ label: "1 hour", hours: 1 }, { label: "1 day", hours: 24 }, { label: "7 days", hours: 168 }, { label: "Until I revoke" }];

function AccessPanel({ owner, onChanged }: { owner: boolean; onChanged: () => void }) {
  const [ref, h] = useHeight();
  const list = useAsync(() => api.gsRequests(), [owner], owner);
  const [err, setErr] = useState<string | null>(null);
  const decide = async (id: string, d: "approve" | "deny" | "revoke", hours?: 1 | 24 | 168) => {
    setErr(null);
    try { await api.gsDecide(id, d, hours); list.reload(); onChanged(); } catch (e) { setErr(e instanceof Error ? e.message : "Could not save the decision."); }
  };
  const items = list.data?.items ?? [];
  const active = items.filter((r) => r.status === "pending" || r.status === "approved");
  const rows = fit(h, 135, 84, 1, 6);
  return (
    <div ref={ref} className="h-full min-h-0">
      <Panel title="Who may open GIT SHIELD">
        <p className="shrink-0 rounded border border-sky-400/30 bg-sky-950 px-3 py-2 text-xs text-sky-300">
          Default is <strong>no access</strong> for everyone except you. Anybody else must ask, and you allow or decline. This protects this dashboard and its data. It cannot stop anyone from opening a <em>public</em> repository on GitHub itself.
        </p>
        {!owner ? <p className="mt-3 text-sm text-slate-400">You were allowed in by the owner. You can look at everything here; only the owner can sync or approve other people.</p> : (
          <div className="mt-2 min-h-0 flex-1 overflow-hidden">
            {err && <p role="alert" className="mb-1 text-sm text-red-300">{err}</p>}
            {list.error ? <ErrorState message={list.error} onRetry={list.reload} /> : !list.data ? <Spinner label="Loading…" /> : active.length === 0 ? <p className="text-sm text-slate-500">No one is waiting and no one has been allowed in.</p> : (
              <ul className="space-y-2">
                {active.slice(0, rows).map((r) => <RequestRow key={r.id} r={r} onDecide={decide} />)}
              </ul>
            )}
            {active.length > rows && <p className="mt-1 text-xs text-slate-500">+ {active.length - rows} more (handle these first, then the rest appear).</p>}
          </div>
        )}
      </Panel>
    </div>
  );
}

function RequestRow({ r, onDecide }: { r: GsAccessRequest; onDecide: (id: string, d: "approve" | "deny" | "revoke", hours?: 1 | 24 | 168) => void }) {
  return (
    <li className="rounded border border-slate-800 px-3 py-2">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-semibold text-slate-200">{r.name ?? r.person}</span><span className="text-xs text-slate-500">{r.person}</span>
        <Badge tone={r.status === "pending" ? "amber" : "green"}>{r.status === "pending" ? "waiting" : "allowed"}</Badge>
        <span className="text-xs text-slate-500">asked {when(r.requestedAt)}{r.expiresAt ? ` · until ${new Date(r.expiresAt).toLocaleString()}` : r.status === "approved" ? " · until revoked" : ""}</span>
      </div>
      {r.message && <p className="mt-0.5 line-clamp-1 text-sm text-slate-400">“{r.message}”</p>}
      <div className="mt-1.5 flex flex-wrap gap-1.5">
        {r.status === "pending" ? <>
          {HOURS.map((o) => <button key={o.label} onClick={() => onDecide(r.id, "approve", o.hours)} className="rounded bg-sky-600 px-2.5 py-1 text-xs font-semibold text-white">Allow · {o.label}</button>)}
          <button onClick={() => onDecide(r.id, "deny")} className="rounded border border-red-400/60 px-2.5 py-1 text-xs font-semibold text-red-300">Decline</button>
        </> : <button onClick={() => onDecide(r.id, "revoke")} className="rounded border border-red-400/60 px-2.5 py-1 text-xs font-semibold text-red-300">Revoke access</button>}
      </div>
    </li>
  );
}

const COVERAGE: { name: string; state: "live" | "next" | "needs" | "never"; note: string }[] = [
  { name: "Repositories, visibility, stars, forks", state: "live", note: "Every sync, for every account and organization the token reaches." },
  { name: "Visibility / rename / default-branch changes", state: "live", note: "Noticed on each sync (confirmed state; exact time and person are not given)." },
  { name: "New repositories", state: "live", note: "Found and registered automatically; scans come with the scanner build." },
  { name: "Clones and views (aggregate)", state: "live", note: "Aggregate 14-day totals; shows Unavailable without push access. Unique visitors are not collected." },
  { name: "New collaborators, invitations, admin promotions", state: "live", note: "Checked every sync; needs admin access on the repository." },
  { name: "Branch deletes, force pushes, forks, made-public", state: "live", note: "Detected by polling GitHub events/commits each sync (minutes, not instant)." },
  { name: "Sensitive files and workflow changes in new commits", state: "live", note: "File names only; contents are never read." },
  { name: "Branch protection removed, new/changed webhooks", state: "live", note: "Needs admin access; shown Unavailable otherwise." },
  { name: "GitHub secret scanning + Dependabot alerts", state: "needs", note: "Shown only where GitHub provides them (admin + plan). Secret values are never stored." },
  { name: "Own scanning (Gitleaks / Semgrep / Trivy)", state: "next", note: "Later build." },
  { name: "Organization audit log (actor, IP)", state: "needs", note: "Organization owner; the full API needs GitHub Enterprise Cloud." },
  { name: "Authorized GitHub Apps on an organization", state: "needs", note: "Organization admin." },
  { name: "OAuth apps / token events of a personal account", state: "never", note: "GitHub does not expose these through its API." },
  { name: "Who anonymously cloned or viewed a public repo", state: "never", note: "GitHub does not tell anyone, and it cannot be prevented." },
];
const STATE_BADGE = { live: ["green", "Live"], next: ["sky", "Next build"], needs: ["amber", "Needs more access"], never: ["red", "Not available"] } as const;

function CoveragePanel() {
  const [ref, h] = useHeight();
  const compact = h < 420;
  const cols = compact ? "md:grid-cols-3" : "md:grid-cols-2";
  return (
    <div ref={ref} className="h-full min-h-0">
      <Panel title="What GIT SHIELD can and cannot see — no guessing, no made-up numbers">
        <ul className={`grid min-h-0 flex-1 grid-cols-1 content-start gap-x-4 gap-y-1.5 overflow-hidden ${cols}`}>
          {COVERAGE.map((c) => (
            <li key={c.name} title={c.note} className="min-w-0 rounded border border-slate-800 px-2.5 py-1">
              <div className="flex items-center justify-between gap-2"><span className="truncate text-sm font-semibold text-slate-200">{c.name}</span><Badge tone={STATE_BADGE[c.state][0]}>{STATE_BADGE[c.state][1]}</Badge></div>
              {!compact && <p className="line-clamp-1 text-xs text-slate-500">{c.note}</p>}
            </li>
          ))}
        </ul>
      </Panel>
    </div>
  );
}
