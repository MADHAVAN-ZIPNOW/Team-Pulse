import { useEffect, useRef, useState, type ReactNode } from "react";
import { api, type LiveWork, type MicroSummary } from "../lib/api";
import { useAsync } from "../hooks/useAsync";
import { ErrorState, Spinner } from "../components/common";
import { Pager } from "../components/Pager";
import { GitFlow } from "../components/GitFlow";
import { STAGES, STAGE_COLOR, STATE_LABEL, ago, clock, duration, took } from "./autoShared";

/* Micro Management: a live, colourful view of what Claude is doing. Every number comes from the real jobs the worker reported; nothing is sample data. */

const KIND_STYLE: Record<string, { icon: string; color: string }> = {
  start: { icon: "▶", color: "#6366f1" }, prompt: { icon: "💬", color: "#8b5cf6" }, step: { icon: "•", color: "#06b6d4" }, error: { icon: "⚠", color: "#ef4444" },
  commit: { icon: "✔", color: "#10b981" }, push: { icon: "⬆", color: "#0ea5e9" }, pr: { icon: "🔀", color: "#f59e0b" }, review: { icon: "👀", color: "#a855f7" },
  done: { icon: "🏁", color: "#10b981" }, note: { icon: "ℹ", color: "#94a3b8" },
};
const STATE_COLOR: Record<string, string> = { queued: "#94a3b8", working: "#06b6d4", needs_approval: "#f97316", waiting_review: "#f59e0b", done: "#10b981", failed: "#ef4444", cancelled: "#cbd5e1" };

function Timeline({ id, per }: { id: string; per: number }) {
  const job = useAsync(() => api.autoJob(id), [id]);
  const [page, setPage] = useState(0);
  useEffect(() => {
    const t = setInterval(() => job.reload(), 6000);
    return () => clearInterval(t);
  }, [job.reload]);
  if (job.loading && !job.data) return <Spinner label="Loading…" />;
  if (job.error) return <ErrorState message={job.error} onRetry={job.reload} />;
  const evs = (job.data?.events ?? []).filter((e) => e.kind !== "prompt" || e.text.length < 900);
  const t0 = job.data?.started ?? evs[0]?.t ?? 0;
  const pages = Math.max(1, Math.ceil(evs.length / per));
  const at = Math.min(page, pages - 1);
  return (
    <div className="flex h-full flex-col gap-2">
      {at === 0 && <div className="shrink-0 rounded-xl border border-slate-800 p-3"><div className="mb-1 text-xs font-bold text-slate-400">🌿 Where the work is</div><GitFlow git={job.data?.git} /></div>}
      <ol className="ml-2 flex min-h-0 flex-1 flex-col gap-2 overflow-hidden border-l-2 border-slate-800 pl-4 text-sm">
        {evs.length === 0 && <li className="text-slate-400">No steps yet.</li>}
        {evs.slice(at * per, (at + 1) * per).map((e, i) => {
          const k = KIND_STYLE[e.kind] ?? KIND_STYLE.note;
          return (
            <li key={i} className="relative">
              <span className="absolute -left-[27px] flex h-5 w-5 items-center justify-center rounded-full text-[10px] text-white" style={{ background: k.color }} aria-hidden>{k.icon}</span>
              <div className="text-xs text-slate-400"><b style={{ color: k.color }}>{e.kind}</b> · +{duration(e.t - t0)} · {clock(e.t)}</div>
              <div className="line-clamp-2 break-words" style={e.kind === "error" ? { color: "#dc2626" } : undefined}>{e.text}</div>
              {e.meta?.url && <a href={e.meta.url} target="_blank" rel="noreferrer" className="text-xs text-sky-600 underline">Open the pull request{e.meta.lines ? ` (${e.meta.lines} lines)` : ""}</a>}
            </li>
          );
        })}
      </ol>
      {pages > 1 && (
        <div className="flex items-center justify-center gap-3 text-xs">
          <button onClick={() => setPage(Math.max(0, at - 1))} disabled={at === 0} className="rounded border border-slate-800 px-3 py-1 disabled:opacity-40">‹ Earlier</button>
          <span className="text-slate-400">steps {at * per + 1}–{Math.min(evs.length, (at + 1) * per)} of {evs.length}</span>
          <button onClick={() => setPage(Math.min(pages - 1, at + 1))} disabled={at === pages - 1} className="rounded border border-slate-800 px-3 py-1 disabled:opacity-40">Later ›</button>
        </div>
      )}
    </div>
  );
}

function CountUp({ value }: { value: number }) {
  const [shown, setShown] = useState(value);
  const from = useRef(value);
  useEffect(() => {
    const a = from.current, t0 = performance.now();
    if (a === value) return;
    let raf = 0;
    const step = (t: number) => {
      const k = Math.min(1, (t - t0) / 700);
      setShown(Math.round(a + (value - a) * (1 - Math.pow(1 - k, 3))));
      if (k < 1) raf = requestAnimationFrame(step); else from.current = value;
    };
    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
  }, [value]);
  return <>{shown}</>;
}

const VOTE: Record<number, { icon: string; text: string; color: string }> = {
  10: { icon: "✅", text: "approved", color: "#10b981" }, 5: { icon: "👍", text: "approved with suggestions", color: "#10b981" }, 0: { icon: "⏳", text: "has not reviewed yet", color: "#f59e0b" },
  [-5]: { icon: "✋", text: "waiting for the author", color: "#f97316" }, [-10]: { icon: "⛔", text: "rejected", color: "#ef4444" },
};

function ReviewBox({ work, admin, now, onChanged, compact }: { work: LiveWork[]; admin: boolean; now: number; onChanged: () => void; compact?: boolean }) {
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  const act = async (job: string, pr: number, what: "accept" | "decline") => {
    if (!window.confirm(what === "accept" ? `Accept (merge) pull request !${pr} in Azure DevOps?` : `Decline (abandon) pull request !${pr} in Azure DevOps?`)) return;
    setBusy(`${job}${pr}`); setErr("");
    try { await api.autoPr(job, pr, what); onChanged(); } catch (e) { setErr(e instanceof Error ? e.message : "Could not do that."); } finally { setBusy(""); }
  };
  if (!work.length) return <div className="m-auto text-center text-sm text-slate-400"><div className="text-4xl" aria-hidden>🌿</div>No pull request is open right now.</div>;
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      <p className="rounded-xl bg-amber-500/10 p-3 text-xs leading-relaxed text-amber-200">
        <b>Waiting for review needs nothing from you.</b> The reviewers (Ezhumalai and Dhamu) review and merge in Azure DevOps. Claude sees it, answers their comments, and raises the release pull request to main by itself.
        {admin ? " As an admin you can also accept or decline here." : ""}
      </p>
      {err && <p role="alert" className="text-xs text-red-400">{err}</p>}
      <ul className="flex min-h-0 flex-1 flex-col gap-3 overflow-hidden">
        {work.slice(0, compact ? 1 : 3).map((w) => (
          <li key={w.job} className="rounded-xl border border-slate-800 p-3">
            <div className="truncate text-sm font-semibold">{w.text}</div>
            {w.prs.filter((p) => p.status === "active").slice(0, 3).map((p) => (
              <div key={p.id} className="mt-2 rounded-lg bg-slate-950 p-2.5 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                  <a href={p.url} target="_blank" rel="noreferrer" className="font-bold text-sky-400 underline">!{p.id}</a>
                  <span className="truncate text-slate-300">{p.source} → <b>{p.target}</b></span>
                  <span className="text-slate-500">{p.lines ? `${p.lines} lines · ` : ""}open {duration(now - p.created)}</span>
                  {p.merge === "conflicts" && <span className="rounded-full bg-red-500/20 px-2 py-0.5 text-red-300">conflicts: Claude is fixing</span>}
                  {p.threads > 0 && <span className="rounded-full bg-violet-500/20 px-2 py-0.5 text-violet-300">💬 {p.threads} open comment{p.threads === 1 ? "" : "s"}</span>}
                </div>
                <ul className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1">
                  {p.reviewers.map((r) => { const v = VOTE[r.vote] ?? VOTE[0]; return <li key={r.name} style={{ color: v.color }} title={`${r.name} ${v.text}`}>{v.icon} {r.name.split(" ")[0]} <span className="text-slate-500">{v.text}</span></li>; })}
                </ul>
                {admin && (
                  <div className="mt-2 flex gap-2">
                    {w.pending.includes(p.id) ? <span className="text-amber-300">⏳ Claude is doing it in Azure DevOps…</span> : (
                      <>
                        <button disabled={!!busy} onClick={() => void act(w.job, p.id, "accept")} className="rounded-lg bg-emerald-600 px-3 py-1 font-bold text-white disabled:opacity-50">✔ Accept</button>
                        <button disabled={!!busy} onClick={() => void act(w.job, p.id, "decline")} className="rounded-lg bg-red-600 px-3 py-1 font-bold text-white disabled:opacity-50">✖ Decline</button>
                      </>
                    )}
                  </div>
                )}
              </div>
            ))}
          </li>
        ))}
      </ul>
    </div>
  );
}

function Kpi({ label, value, hint, from, to, icon, spark }: { label: string; value: ReactNode; hint?: string; from: string; to: string; icon: string; spark?: number[] }) {
  const max = Math.max(1, ...(spark ?? [0]));
  return (
    <div className="relative overflow-hidden rounded-2xl p-4 text-white shadow-md" style={{ background: `linear-gradient(135deg, ${from}, ${to})` }}>
      <div className="flex items-center justify-between text-xs font-semibold uppercase tracking-wide opacity-90"><span>{label}</span><span className="text-lg" aria-hidden>{icon}</span></div>
      <div className="mt-1 text-3xl font-bold leading-tight">{typeof value === "number" ? <CountUp value={value} /> : value}</div>
      {hint && <div className="text-xs opacity-90">{hint}</div>}
      {spark && spark.some((v) => v > 0) && (
        <svg viewBox="0 0 100 24" className="mt-2 h-6 w-full" preserveAspectRatio="none" aria-hidden>
          <polyline fill="none" stroke="rgba(255,255,255,.9)" strokeWidth="2" strokeLinejoin="round" strokeLinecap="round"
            points={spark.map((v, i) => `${(i / Math.max(1, spark.length - 1)) * 100},${22 - (v / max) * 20}`).join(" ")} />
        </svg>
      )}
    </div>
  );
}

function Panel({ title, children, accent = "#6366f1", full, right }: { title: string; children: ReactNode; accent?: string; full?: boolean; right?: ReactNode }) {
  return (
    <section className={`flex flex-col overflow-hidden rounded-2xl border border-slate-800 bg-slate-900 shadow-sm ${full ? "h-full" : ""}`}>
      <h2 className="flex items-center justify-between gap-2 px-4 py-2.5 text-sm font-bold text-white" style={{ background: `linear-gradient(90deg, ${accent}, ${accent}cc)` }}><span className="truncate">{title}</span>{right}</h2>
      <div className="flex min-h-0 flex-1 flex-col overflow-hidden p-4">{children}</div>
    </section>
  );
}

function Donut({ s }: { s: MicroSummary }) {
  const entries = Object.entries(s.byState).filter(([, n]) => n > 0);
  const total = entries.reduce((a, [, n]) => a + n, 0);
  if (!total) return <div className="m-auto text-center text-sm text-slate-400"><div className="text-4xl" aria-hidden>🍩</div>No requests yet.</div>;
  let acc = 0;
  const R = 42, C = 2 * Math.PI * R;
  return (
    <div className="m-auto flex flex-wrap items-center justify-center gap-6">
      <svg viewBox="0 0 100 100" className="h-48 w-48 -rotate-90" role="img" aria-label="Requests by state">
        <circle cx="50" cy="50" r={R} fill="none" stroke="#f3f2f1" strokeWidth="14" />
        {entries.map(([k, n]) => {
          const len = (n / total) * C;
          const el = <circle key={k} cx="50" cy="50" r={R} fill="none" stroke={STATE_COLOR[k]} strokeWidth="14" strokeDasharray={`${len} ${C - len}`} strokeDashoffset={-acc} />;
          acc += len;
          return el;
        })}
        <text x="50" y="50" transform="rotate(90 50 50)" textAnchor="middle" dominantBaseline="central" fontSize="20" fontWeight="700" fill="#201f1e">{total}</text>
      </svg>
      <ul className="flex flex-col gap-1 text-sm">
        {entries.map(([k, n]) => <li key={k} className="flex items-center gap-2"><span className="h-3 w-3 rounded-full" style={{ background: STATE_COLOR[k] }} />{STATE_LABEL[k] ?? k}: <b>{n}</b></li>)}
      </ul>
    </div>
  );
}

function Pipeline({ s }: { s: MicroSummary }) {
  const max = Math.max(1, ...s.stages);
  return (
    <ol className="flex h-full flex-col gap-2">
      {STAGES.map((name, i) => (
        <li key={name} className="flex min-h-0 flex-1 items-center gap-3 text-sm">
          <span className="w-24 shrink-0 text-right text-xs font-semibold text-slate-400">{name}</span>
          <div className="h-full max-h-12 flex-1 overflow-hidden rounded-lg bg-slate-950">
            {s.stages[i] > 0 && <div className="flex h-full items-center justify-end rounded-md px-2 text-xs font-bold text-white transition-all duration-700" style={{ width: `${Math.max(8, (s.stages[i] / max) * 100)}%`, background: STAGE_COLOR[i] }}>{s.stages[i]}</div>}
          </div>
        </li>
      ))}
    </ol>
  );
}

function Daily({ s }: { s: MicroSummary }) {
  const max = Math.max(1, ...s.daily.map((d) => Math.max(d.asked, d.done, d.failed)));
  if (!s.daily.some((d) => d.asked || d.done || d.failed)) return <div className="m-auto text-center text-sm text-slate-400"><div className="text-4xl" aria-hidden>📅</div>Nothing in this date range.</div>;
  return (
    <div className="flex h-full flex-col justify-between">
      <div className="flex h-full max-h-72 min-h-36 items-end gap-0.5 sm:gap-1.5" role="img" aria-label="Requests per day in the chosen dates">
        {s.daily.map((d, i) => (
          <div key={d.day} className="flex h-full flex-1 flex-col items-center justify-end gap-0.5" title={`${new Date(d.day * 1000).toLocaleDateString()}: ${d.asked} asked, ${d.done} done, ${d.failed} failed`}>
            <div className="flex h-full w-full items-end justify-center gap-0.5">
              {[[d.asked, "#6366f1"], [d.done, "#10b981"], [d.failed, "#ef4444"]].map(([v, c], i) => (
                <div key={i} className="w-full max-w-[10px] rounded-t" style={{ height: `${(Number(v) / max) * 100}%`, minHeight: Number(v) ? 3 : 0, background: String(c) }} />
              ))}
            </div>
            <span className="text-[10px] text-slate-400">{s.daily.length <= 16 || i % Math.ceil(s.daily.length / 14) === 0 ? new Date(d.day * 1000).getDate() : ""}</span>
          </div>
        ))}
      </div>
      <div className="mt-2 flex gap-4 text-xs text-slate-400"><span><b style={{ color: "#6366f1" }}>■</b> asked</span><span><b style={{ color: "#10b981" }}>■</b> done</span><span><b style={{ color: "#ef4444" }}>■</b> failed</span></div>
    </div>
  );
}

function Ring({ pct, color }: { pct: number; color: string }) {
  const R = 26, C = 2 * Math.PI * R;
  return (
    <svg viewBox="0 0 64 64" className="h-16 w-16 shrink-0 -rotate-90" aria-hidden>
      <circle cx="32" cy="32" r={R} fill="none" stroke="#f3f2f1" strokeWidth="7" />
      <circle cx="32" cy="32" r={R} fill="none" stroke={color} strokeWidth="7" strokeLinecap="round" strokeDasharray={`${(pct / 100) * C} ${C}`} className="transition-all duration-700" />
      <text x="32" y="32" transform="rotate(90 32 32)" textAnchor="middle" dominantBaseline="central" fontSize="14" fontWeight="700" fill="#201f1e">{pct}%</text>
    </svg>
  );
}

type Preset = "today" | "7" | "14" | "30" | "custom";
const dayStart = (d: Date) => { const x = new Date(d); x.setHours(0, 0, 0, 0); return x; };
const iso = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

export function MicroPage() {
  const [preset, setPreset] = useState<Preset>(() => { try { return (localStorage.getItem("pra_micro_range") as Preset) || "14"; } catch { return "14"; } });
  const [from, setFrom] = useState(() => iso(new Date(Date.now() - 6 * 86400000)));
  const [to, setTo] = useState(() => iso(new Date()));
  const pick = (p: Preset) => { setPreset(p); try { localStorage.setItem("pra_micro_range", p); } catch { /* storage may be blocked */ } };
  // the range in epoch seconds: whole days of the person's own time zone, ending now for the presets
  const [startS, endS] = (() => {
    const now = new Date();
    if (preset === "custom") {
      const a = dayStart(new Date(from + "T00:00:00")), b = new Date(to + "T23:59:59");
      return [Math.floor(a.getTime() / 1000), Math.floor(b.getTime() / 1000)];
    }
    const days = preset === "today" ? 0 : Number(preset) - 1;
    return [Math.floor(dayStart(new Date(now.getTime() - days * 86400000)).getTime() / 1000), Math.floor(now.getTime() / 1000) + 3600];
  })();
  const rangeLabel = preset === "custom" ? `${from} to ${to}` : preset === "today" ? "today" : `last ${preset} days`;
  const bad = preset === "custom" && (!from || !to || from > to);
  const me = useAsync(() => api.autoWorkers(), []);
  const [flip, setFlip] = useState(false);
  const running = me.data?.enabled === true;
  const toggle = async () => { setFlip(true); try { await api.autoSwitch(!running); me.reload(); data.reload(); } finally { setFlip(false); } };
  const data = useAsync(() => api.autoMicro(startS - (startS % 60), preset === "custom" ? endS : undefined), [preset, from, to, startS - (startS % 60)], !bad);
  const [open, setOpen] = useState("");
  const [height, setHeight] = useState(() => window.innerHeight);
  const [tick, setTick] = useState(() => Date.now());
  const [fresh, setFresh] = useState(() => Date.now());
  useEffect(() => { const t = setInterval(() => setTick(Date.now()), 1000); return () => clearInterval(t); }, []);
  useEffect(() => {
    const f = () => setHeight(window.innerHeight);
    window.addEventListener("resize", f);
    const t = setInterval(() => { data.reload(); me.reload(); }, 3000);
    return () => { window.removeEventListener("resize", f); clearInterval(t); };
  }, [data.reload, me.reload]);
  // keep showing the last numbers while new dates load, so the date bar never disappears
  const lastGood = useRef(data.data);
  if (data.data) lastGood.current = data.data;
  useEffect(() => { if (data.data) setFresh(Date.now()); }, [data.data]);
  const current = data.data ?? lastGood.current;
  if (!current) return <div className="p-4">{data.error ? <ErrorState message={data.error} onRetry={data.reload} /> : <Spinner label="Loading…" />}</div>;
  const { summary: s, jobs } = current;
  const online = s.workers.filter((w) => w.online);
  const stopped = s.workers.length > 0 && s.workers.every((w) => !w.enabled);
  const merged = s.byState.done ?? 0;
  const perHistory = Math.max(2, Math.min(8, Math.floor((height - 330) / 60)));
  const historyPages = Math.max(1, Math.ceil(jobs.length / perHistory));
  const perSteps = Math.max(2, Math.min(7, Math.floor((height - 380) / 78)));
  const feedMax = Math.max(3, Math.min(9, Math.floor((height - 400) / 52)));
  const openJob = jobs.find((j) => j.id === open);
  const nowS = tick / 1000;
  const secAgo = Math.max(0, Math.round((tick - fresh) / 1000));
  const isAdmin = me.data?.isAdmin === true;
  const openPrs = s.openPrs ?? [];

  const slides: ReactNode[] = [];
  const titles: string[] = [];

  titles.push("Overview");
  slides.push(
    <div className="flex h-full flex-col gap-3">
      <header className="shrink-0 rounded-2xl p-4 text-white shadow-lg" style={{ background: "linear-gradient(120deg,#4f46e5,#7c3aed 45%,#ec4899)" }}>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="flex items-center gap-3 text-xl font-extrabold">Micro Management
              <span className="flex items-center gap-1.5 rounded-full bg-black/25 px-2.5 py-0.5 text-[11px] font-bold tracking-wider"><span className="h-2 w-2 animate-ping rounded-full bg-emerald-300" />LIVE · updated {secAgo}s ago</span></h1>
            <p className="text-sm opacity-90">Everything Claude does for the team: what you asked, each step, how long it took.</p>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <span className="flex items-center gap-2 rounded-full bg-white/20 px-4 py-1.5 text-sm font-semibold backdrop-blur">
              <span className={`h-2.5 w-2.5 rounded-full ${stopped ? "bg-amber-300" : online.length ? "animate-pulse bg-emerald-300" : "bg-slate-300"}`} />
              {stopped ? "Claude is STOPPED · press Start on the Automation page" : online.length ? `Claude online · ${online.map((w) => w.user.split("@")[0]).join(", ")}` : s.workers.length ? `Worker offline · seen ${ago(Math.max(...s.workers.map((w) => w.seen)))}` : "No worker has connected yet"}
            </span>
            <button onClick={toggle} disabled={flip} className="rounded-full px-6 py-2 text-sm font-bold text-white shadow-lg disabled:opacity-60" style={{ background: running ? "#dc2626" : "#059669" }}>
              {flip ? "…" : running ? "■ Stop Claude" : "▶ Start Claude"}
            </button>
          </div>
        </div>
      </header>
      <div className="grid shrink-0 grid-cols-2 gap-3 lg:grid-cols-4">
        <Kpi label="Requests" value={s.jobs} hint={`${s.byState.working ?? 0} working now`} from="#6366f1" to="#8b5cf6" icon="📥" spark={s.daily.map((d) => d.asked)} />
        <Kpi label="Merged to main" value={merged} hint={s.jobs ? `${Math.round((merged / s.jobs) * 100)}% of requests` : "–"} from="#10b981" to="#059669" icon="🚀" spark={s.daily.map((d) => d.done)} />
        <Kpi label="Average time" value={s.avgSeconds == null ? "–" : duration(s.avgSeconds)} hint="per finished request" from="#06b6d4" to="#0891b2" icon="⏱" />
        <Kpi label="Errors" value={s.errors} hint={`${s.byState.failed ?? 0} requests failed`} from="#f43f5e" to="#e11d48" icon="⚠" spark={s.daily.map((d) => d.failed)} />
        <Kpi label="Waiting for review" value={s.byState.waiting_review ?? 0} hint="pull requests open" from="#f59e0b" to="#d97706" icon="👀" />
        <Kpi label="Review wait" value={s.reviewWaitSeconds == null ? "–" : duration(s.reviewWaitSeconds)} hint="average until merged" from="#a855f7" to="#9333ea" icon="⏳" />
        <Kpi label="Commits" value={s.commits} hint={`${s.pushes} pushes`} from="#0ea5e9" to="#2563eb" icon="✔" />
        <Kpi label="Pull requests" value={s.prs} hint="raised by Claude" from="#ec4899" to="#db2777" icon="🔀" />
      </div>
      <div className="grid min-h-0 flex-1 gap-3 lg:grid-cols-2">
      <Panel title="⚡ Working right now" accent="#06b6d4" full>
        {!s.now.length ? (
          <div className="flex h-full flex-col justify-between gap-3">
            <div className="flex flex-1 flex-col items-center justify-center gap-2 text-center">
              <div className="text-5xl" aria-hidden>{stopped ? "⏸" : "😌"}</div>
              <div className="text-lg font-bold text-slate-200">{stopped ? "Claude is stopped" : "Claude is idle"}</div>
              <p className="max-w-sm text-sm text-slate-400">{stopped ? "Press Start on the Automation page. Until then nothing is done and nothing is touched in Azure DevOps." : "Say a task on the Automation page, or add a sub-task or PBI on the board. It shows up here live, with a progress ring."}</p>
            </div>
            {jobs.length > 0 && (
              <div className="border-t border-slate-800 pt-2 text-sm">
                <div className="mb-1 text-xs font-bold text-slate-400">Latest requests</div>
                {jobs.slice(0, 3).map((j) => (
                  <div key={j.id} className="flex items-center justify-between gap-2 py-0.5">
                    <span className="min-w-0 flex-1 truncate">{j.meta?.voice ? "🎙 " : ""}{j.text}</span>
                    <span className="rounded-full px-2 py-0.5 text-[11px] font-semibold text-white" style={{ background: STATE_COLOR[j.state] }}>{STATE_LABEL[j.state] ?? j.state}</span>
                  </div>
                ))}
              </div>
            )}
          </div>
        ) : (
          <ul className="grid gap-3">
            {s.now.slice(0, 3).map((n) => (
              <li key={n.id} className="flex items-center gap-3 rounded-xl border border-slate-800 p-3">
                <Ring pct={n.progress} color={STAGE_COLOR[n.stage]} />
                <div className="min-w-0 text-sm">
                  <div className="truncate font-semibold">{n.text}</div>
                  <div className="text-xs font-semibold" style={{ color: STAGE_COLOR[n.stage] }}>{STAGES[n.stage]}{n.started ? ` · ${duration(Date.now() / 1000 - n.started)}` : ""}</div>
                  {n.branch && <div className="truncate text-xs text-slate-400">🌿 {n.branch}</div>}
                  <div className="truncate text-xs text-slate-400">{n.last}</div>
                </div>
              </li>
            ))}
          </ul>
        )}
      </Panel>
      <Panel title={`👀 Waiting for review · live${openPrs.length ? ` (${openPrs.reduce((n, w) => n + w.prs.filter((p) => p.status === "active").length, 0)})` : ""}`} accent="#f59e0b" full><ReviewBox work={openPrs} admin={isAdmin} now={nowS} onChanged={data.reload} compact /></Panel>
      </div>
    </div>
  );

  titles.push("Charts");
  slides.push(
    <div className="grid h-full gap-3 lg:grid-cols-3">
      <Panel title="🧭 Where every request is" accent="#6366f1" full><Pipeline s={s} /></Panel>
      <Panel title="🍩 Requests by state" accent="#10b981" full><Donut s={s} /></Panel>
      <Panel title={`📅 Requests per day · ${rangeLabel}`} accent="#f59e0b" full><Daily s={s} /></Panel>
    </div>
  );

  titles.push("Reviews");
  slides.push(<Panel title="👀 Pull requests waiting for review · live" accent="#f59e0b" full><ReviewBox work={openPrs} admin={isAdmin} now={nowS} onChanged={data.reload} /></Panel>);

  titles.push("Activity");
  slides.push(
    <div className="grid h-full gap-3 lg:grid-cols-2">
      <Panel title="📡 Live activity" accent="#ec4899" full>
        {!s.feed.length ? <p className="m-auto text-sm text-slate-400">No activity yet. Steps show up here as Claude works.</p> : (
          <ul className="flex flex-col gap-2 text-sm">
            {s.feed.slice(0, feedMax).map((f, i) => {
              const k = KIND_STYLE[f.kind] ?? KIND_STYLE.note;
              return <li key={i} className="flex gap-2"><span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-[10px] text-white" style={{ background: k.color }} aria-hidden>{k.icon}</span>
                <span className="min-w-0"><span className="text-xs text-slate-400">{ago(f.t)} · {f.what}</span><br /><span className="line-clamp-1 break-words">{f.text}</span></span></li>;
            })}
          </ul>
        )}
      </Panel>
      <Panel title="🏆 Per person" accent="#8b5cf6" full>
        {!s.perPerson.length ? <p className="m-auto text-sm text-slate-400">Nobody has asked Claude for anything yet.</p> : (
          <ul className="flex flex-col gap-2 text-sm">
            {s.perPerson.slice(0, 6).map((p) => (
              <li key={p.who} className="flex items-center gap-3">
                <span className="flex h-8 w-8 items-center justify-center rounded-full bg-gradient-to-br from-indigo-500 to-pink-500 text-xs font-bold text-white">{p.who.slice(0, 2).toUpperCase()}</span>
                <span className="min-w-0 flex-1 truncate">{p.who}</span>
                <span className="text-xs text-slate-400">{p.jobs} requests · <b style={{ color: "#10b981" }}>{p.done} done</b> · <b style={{ color: "#ef4444" }}>{p.failed} failed</b></span>
              </li>
            ))}
          </ul>
        )}
        {s.slowest.length > 0 && (
          <div className="mt-4 border-t border-slate-800 pt-3 text-sm"><div className="mb-1 text-xs font-bold text-slate-400">🐢 Slowest finished</div>
            {s.slowest.slice(0, 3).map((x) => <div key={x.id} className="flex justify-between py-0.5"><span className="truncate">{x.text}</span><b>{duration(x.seconds)}</b></div>)}
          </div>
        )}
      </Panel>
    </div>
  );

  // one panel for the request that is open (its full timeline), otherwise the list of everything Claude did, a few per panel
  if (openJob) {
    titles.push("Timeline");
    slides.push(
      <Panel title={`📜 ${openJob.meta?.voice ? "🎙 " : ""}${openJob.text.slice(0, 90)}`} accent="#0ea5e9" full
        right={<button onClick={() => setOpen("")} className="rounded bg-white/25 px-3 py-0.5 text-xs font-semibold">← Back to the list</button>}>
        <Timeline id={openJob.id} per={perSteps} />
      </Panel>
    );
  } else {
    for (let p = 0; p < historyPages; p++) {
      titles.push(historyPages > 1 ? `History ${p + 1}/${historyPages}` : "History");
      slides.push(
        <Panel title="📜 Everything Claude did (tap one to see every step)" accent="#0ea5e9" full>
          {!jobs.length ? <div className="m-auto text-center text-sm text-slate-400"><div className="text-4xl" aria-hidden>📜</div>Nothing yet. Ask Claude on the Automation page.</div> : (
            <ul className="flex flex-col divide-y divide-slate-800">
              {jobs.slice(p * perHistory, (p + 1) * perHistory).map((j) => (
                <li key={j.id} className="py-2">
                  <button onClick={() => setOpen(j.id)} className="flex w-full flex-wrap items-center justify-between gap-2 text-left text-sm">
                    <span className="min-w-0 flex-1 truncate font-medium">{j.meta?.voice ? "🎙 " : ""}{j.text}
                      {j.git?.branches?.length ? <span className="ml-2 rounded-full bg-slate-950 px-2 py-0.5 text-[11px] font-normal text-slate-400">🌿 {j.git.branches[j.git.branches.length - 1].name} ← {j.git.branches[j.git.branches.length - 1].from || "…"}</span> : null}
                    </span>
                    <span className="text-xs text-slate-400">{clock(j.created)} · took {took(j)} · {j.eventCount ?? 0} steps · {j.progress ?? 0}%</span>
                    <span className="rounded-full px-2.5 py-0.5 text-xs font-semibold text-white" style={{ background: STATE_COLOR[j.state] }}>{STATE_LABEL[j.state] ?? j.state}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </Panel>
      );
    }
  }

  // the last panel: every finished task that is running on localhost, with its link
  titles.push("Localhost");
  const shown = s.previews.slice(0, 6);
  slides.push(
    <Panel title="🖥 Running on localhost" accent="#10b981" full>
      {!shown.length ? (
        <div className="m-auto text-center text-sm text-slate-400"><div className="text-4xl" aria-hidden>🖥</div>
          When Claude finishes a task it runs the project on this PC and the link appears here, and is e-mailed to you.</div>
      ) : (
        <div className="grid min-h-0 flex-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {shown.map((p) => (
            <div key={p.id} className="flex flex-col justify-between gap-2 rounded-xl border border-slate-800 p-3">
              <div className="min-w-0">
                <div className="line-clamp-2 text-sm font-semibold">{p.text}</div>
                <div className="mt-1 text-xs text-slate-400">{p.project} · {p.repo}<br />🌿 {p.branch}<br />{ago(p.t)}</div>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <a href={p.url} target="_blank" rel="noreferrer" className="rounded-lg bg-emerald-600 px-3 py-1.5 text-sm font-bold text-white">Open {p.url.replace("http://", "")}</a>
                <button onClick={() => void navigator.clipboard?.writeText(p.url)} className="rounded-lg border border-slate-800 px-3 py-1.5 text-xs font-semibold">Copy link</button>
                {p.pr && <a href={p.pr} target="_blank" rel="noreferrer" className="text-xs text-sky-600 underline">Pull request</a>}
              </div>
            </div>
          ))}
        </div>
      )}
      <p className="pt-2 text-center text-xs text-slate-400">These links open on the PC where Claude works. Only the 5 newest keep running; older ones are stopped.</p>
    </Panel>
  );

  return (
    <div className="flex h-full w-full flex-col gap-2 overflow-hidden p-4">
      <div className="flex shrink-0 flex-wrap items-center gap-2 text-sm" role="group" aria-label="Date range">
        <span className="font-semibold text-slate-300">📆 Show</span>
        {([["today", "Today"], ["7", "Last 7 days"], ["14", "Last 14 days"], ["30", "Last 30 days"], ["custom", "Pick dates"]] as const).map(([id, label]) => (
          <button key={id} onClick={() => pick(id)} aria-pressed={preset === id}
            className={`rounded-full border px-4 py-1 ${preset === id ? "border-sky-600 bg-sky-600 font-semibold text-white" : "border-slate-800 text-slate-300 hover:bg-slate-950"}`}>{label}</button>
        ))}
        {preset === "custom" && (
          <span className="flex items-center gap-2">
            <input type="date" value={from} max={to || undefined} onChange={(e) => setFrom(e.target.value)} className="rounded border border-slate-800 bg-transparent px-2 py-1" aria-label="From date" />
            <span className="text-slate-400">to</span>
            <input type="date" value={to} min={from || undefined} max={iso(new Date())} onChange={(e) => setTo(e.target.value)} className="rounded border border-slate-800 bg-transparent px-2 py-1" aria-label="To date" />
          </span>
        )}
        {bad && <span role="alert" className="text-red-500">Choose a start date that is not after the end date.</span>}
        <span className="ml-auto text-xs text-slate-400">{s.jobs} request{s.jobs === 1 ? "" : "s"} · {rangeLabel}</span>
      </div>
      <div className="min-h-0 flex-1">
        <Pager titles={titles} index={open ? titles.length - 2 : undefined} onIndex={() => undefined}>{slides}</Pager>
      </div>
    </div>
  );
}
