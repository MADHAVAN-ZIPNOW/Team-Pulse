import { useEffect, useState } from "react";
import { api, type AutoJob } from "../lib/api";
import { useAsync } from "../hooks/useAsync";
import { Empty, ErrorState, Spinner } from "../components/common";
import { VoiceOrb } from "../components/VoiceOrb";
import { STAGES, STAGE_COLOR, STATE_LABEL, ago, clock, took } from "./autoShared";

function Request({ job }: { job: AutoJob }) {
  if (job.chat) {  // only talking: no progress bar, no stages, nothing that looks like work
    return (
      <li className="rounded-xl border border-slate-800 p-3 opacity-80" style={{ borderLeft: "5px solid #cbd5e1" }}>
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="min-w-0 flex-1">
            <div className="text-xs text-slate-400">💬 You said · {clock(job.created)} · {ago(job.created)}</div>
            <div className="mt-0.5 line-clamp-2 text-base text-slate-200">“{job.text}”</div>
          </div>
          <span className="rounded-full bg-slate-700 px-3 py-0.5 text-xs font-semibold text-white">Just chat</span>
        </div>
        <div className="mt-1 text-xs text-slate-400">That was only talking. Nothing was created, built or changed.</div>
      </li>
    );
  }
  const stage = job.stage ?? 0;
  const failed = job.state === "failed" || job.state === "cancelled";
  const color = failed ? "#ef4444" : STAGE_COLOR[stage];
  const pct = job.progress ?? 0;
  return (
    <li className="rounded-xl border border-slate-800 p-3" style={{ borderLeft: `5px solid ${color}` }}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 flex-1">
          <div className="text-xs text-slate-400">{job.meta?.source === "test" ? "🧪 Test run by Claude (not spoken by you)" : job.meta?.voice ? "🎙 You said" : "⌨ You typed"} · {clock(job.created)} · {ago(job.created)}</div>
          <div className="mt-0.5 line-clamp-2 text-base font-semibold text-slate-200">“{job.text}”</div>
        </div>
        <span className="rounded-full px-3 py-0.5 text-xs font-semibold text-white" style={{ background: color }}>{STATE_LABEL[job.state] ?? job.state}</span>
      </div>
      {job.state === "needs_approval" && (
        <div className="mt-3 rounded-xl border-2 p-3" style={{ borderColor: "#f97316", background: "#fff7ed" }} role="alert">
          <div className="text-sm font-semibold" style={{ color: "#c2410c" }}>{job.approvalKind === "review" ? "Check it on localhost, then decide about the pull request. Nothing is pushed yet." : "Claude is waiting for your OK. Nothing has been changed yet."}</div>
          <p className="mt-1 text-sm text-slate-200">{job.approvalText}</p>
          {job.approvalKind === "review" && job.preview && <a href={job.preview.url} target="_blank" rel="noreferrer" className="mt-1 inline-block rounded-lg bg-emerald-600 px-4 py-1 text-sm font-bold text-white">🖥 Open {job.preview.url.replace("http://", "")}</a>}
          <div className="mt-2 flex flex-wrap gap-2">
            <button onClick={() => api.autoApprove(job.id, true).then(() => window.dispatchEvent(new Event("auto-reload")))} className="rounded-lg bg-emerald-600 px-5 py-1.5 text-sm font-bold text-white">{job.approvalKind === "review" ? "Yes, raise the pull request" : "Approve"}</button>
            <button onClick={() => api.autoApprove(job.id, false).then(() => window.dispatchEvent(new Event("auto-reload")))} className="rounded-lg bg-red-600 px-5 py-1.5 text-sm font-bold text-white">{job.approvalKind === "review" ? "No, do not raise it" : "No, cancel"}</button>
          </div>
          {job.approvalKind === "review" && (
            <form className="mt-2 flex gap-2" onSubmit={(e) => { e.preventDefault(); const f = e.currentTarget; const v = (f.elements.namedItem("change") as HTMLInputElement).value.trim(); if (v) void api.autoApprove(job.id, false, v).then(() => { f.reset(); window.dispatchEvent(new Event("auto-reload")); }); }}>
              <input name="change" maxLength={500} placeholder="…or tell Claude what to change, then press Change" className="min-w-0 flex-1 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm text-slate-800" />
              <button className="rounded-lg bg-sky-600 px-4 py-1.5 text-sm font-bold text-white">Change</button>
            </form>
          )}
        </div>
      )}
      <div className="mt-3 h-2.5 overflow-hidden rounded-full bg-slate-950" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
        <div className="h-full rounded-full transition-all duration-700" style={{ width: `${pct}%`, background: `linear-gradient(90deg, ${STAGE_COLOR[1]}, ${color})` }} />
      </div>
      <ol className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-xs">
        {STAGES.map((s, i) => (
          <li key={s} className="flex items-center gap-1" style={{ color: i <= stage && !failed ? STAGE_COLOR[i] : "#a19f9d", fontWeight: i === stage ? 700 : 400 }}>
            <span aria-hidden>{i < stage || job.state === "done" ? "●" : i === stage ? (job.state === "working" ? "◉" : "●") : "○"}</span>{s}
          </li>
        ))}
      </ol>
      <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-slate-400">
        <span>{pct}% · {took(job)}</span>
        {job.git?.branches?.length ? <span title="the branch Claude works on, and the branch it was cut from">🌿 {job.git.branches[job.git.branches.length - 1].name} ← {job.git.branches[job.git.branches.length - 1].from || "…"}{job.git.repo ? ` · ${job.git.repo}` : ""}</span> : job.branch ? <span>🌿 {job.branch}</span> : null}
        {job.preview && <a href={job.preview.url} target="_blank" rel="noreferrer" className="font-semibold text-emerald-600 underline">🖥 Open on localhost</a>}
        {job.pr && <a href={job.pr} target="_blank" rel="noreferrer" className="text-sky-600 underline">Open the pull request</a>}
        {job.lastEvent && <span className="min-w-0 truncate">Now: {job.lastEvent}</span>}
        {(job.state === "failed" || job.state === "cancelled") && (
          <button onClick={() => api.autoRetry(job.id).then(() => window.dispatchEvent(new Event("auto-reload")))} className="rounded-lg bg-sky-600 px-4 py-1 text-xs font-bold text-white" title="Continue from where it stopped; what is done and what you approved is reused">↻ Retry</button>
        )}
        {job.state !== "working" && (
          <button onClick={() => { if (window.confirm("Delete this request from the list? Nothing already made in Azure DevOps or GitHub is removed.")) void api.autoDelete(job.id).then(() => window.dispatchEvent(new Event("auto-reload"))); }}
            className="rounded-lg border border-red-300 px-3 py-1 text-xs font-semibold text-red-600" title="Remove this request from the list">🗑 Delete</button>
        )}
        {(job.state === "queued" || job.state === "working") && (
          <button onClick={() => api.autoCancel(job.id).then(() => window.dispatchEvent(new Event("auto-reload")))} className="underline">Cancel</button>
        )}
      </div>
    </li>
  );
}

export function AutomationPage() {
  const jobs = useAsync(() => api.autoJobs(), []);
  const workers = useAsync(() => api.autoWorkers(), []);

  useEffect(() => {
    const reload = () => { jobs.reload(); workers.reload(); };
    const t = setInterval(reload, 6000);
    window.addEventListener("auto-reload", reload);
    return () => { clearInterval(t); window.removeEventListener("auto-reload", reload); };
  }, [jobs.reload, workers.reload]);
  const online = (workers.data?.workers ?? []).filter((w) => w.online);
  const on = workers.data?.enabled === true;
  const [flipping, setFlipping] = useState(false);
  const toggle = async () => {
    setFlipping(true);
    try { await api.autoSwitch(!on); workers.reload(); } finally { setFlipping(false); }
  };
  const list = jobs.data?.jobs ?? [];
  const active = list.filter((j) => ["queued", "working", "needs_approval", "waiting_review"].includes(j.state)).length;

  // No scrolling anywhere: the page is a row of panels you move through with Previous / Next. Slide 1 is the orb; the rest are your requests, a few per panel.
  const [height, setHeight] = useState(() => window.innerHeight);
  useEffect(() => {
    const f = () => setHeight(window.innerHeight);
    window.addEventListener("resize", f);
    return () => window.removeEventListener("resize", f);
  }, []);
  const perPanel = Math.max(1, Math.min(4, Math.floor((height - 330) / 150)));
  const reqPanels = Math.max(1, Math.ceil(list.length / perPanel));
  const total = 1 + reqPanels;
  const [idx, setIdx] = useState(0);
  const at = Math.min(idx, total - 1);
  const go = (n: number) => setIdx(Math.max(0, Math.min(total - 1, n)));
  const titles = ["🎙 Talk to Claude", ...Array.from({ length: reqPanels }, (_, i) => `📋 My requests${reqPanels > 1 ? ` ${i + 1}/${reqPanels}` : ""}${i === 0 && active ? ` (${active} active)` : ""}`)];

  return (
    <div className="flex h-full w-full flex-col gap-3 overflow-hidden p-4">
      <div role="status" className="flex flex-wrap items-center justify-between gap-3 rounded-xl border px-4 py-3 text-sm"
        style={{ borderColor: on ? "#10b981" : "#f59e0b", background: on ? "#ecfdf5" : "#fffbeb" }}>
        <div className="min-w-0">
          <div className="text-base font-bold" style={{ color: on ? "#047857" : "#b45309" }}>{on ? "● Claude is RUNNING" : "■ Claude is STOPPED"}</div>
          <div className="text-slate-300">
            {on ? "It does what you say to the orb, in any project. Only in projects Claude created itself does it also pick up items you add on the board; Lawyer AI and WeCare4U are voice-only." : "Claude does nothing and does not touch Azure DevOps until you press Start, or until you speak to the orb: speaking starts it."}
            {" "}{online.length ? `Worker online: ${online.map((w) => w.name).join(", ")}.` : `Worker PC is offline${(workers.data?.workers ?? []).length ? ` (last seen ${ago(Math.max(...workers.data!.workers.map((w) => w.seen)))})` : ""}.`}
          </div>
        </div>
        <button onClick={toggle} disabled={flipping} className="rounded-lg px-6 py-2 text-sm font-bold text-white shadow disabled:opacity-60" style={{ background: on ? "#dc2626" : "#059669" }}>
          {flipping ? "…" : on ? "Stop Claude" : "Start Claude"}
        </button>
      </div>
      <div className="relative min-h-0 flex-1 overflow-hidden" aria-live="polite">
        <div className="flex h-full transition-transform duration-500 ease-in-out" style={{ width: `${total * 100}%`, transform: `translateX(-${(at * 100) / total}%)` }}>
          <section className="flex h-full min-w-0 flex-col overflow-hidden px-1" style={{ width: `${100 / total}%` }} aria-hidden={at !== 0}>
            <div className="flex h-full min-h-0 flex-col overflow-hidden rounded-2xl border border-slate-800 shadow-sm" style={{ background: "#fcfaf8" }}>
              <div className="min-h-0 flex-1"><VoiceOrb running={on} pending={list.find((j) => j.state === "needs_approval") ? { id: list.find((j) => j.state === "needs_approval")!.id, review: list.find((j) => j.state === "needs_approval")!.approvalKind === "review" } : null} onStarted={() => workers.reload()} active={at === 0} onSent={() => { jobs.reload(); }} /></div>
              <p className="px-4 pb-2 text-center text-xs text-slate-400">Say it like you would tell a teammate: “I need a login page with password reset”, or “create a repo for the shop app”. Claude makes the PBI and sub-tasks, codes them and raises pull requests. It never changes main or development directly.</p>
            </div>
          </section>
          {Array.from({ length: reqPanels }, (_, p) => (
            <section key={p} className="flex h-full min-w-0 flex-col gap-3 overflow-hidden px-1" style={{ width: `${100 / total}%` }} aria-hidden={at !== p + 1}>
              <h2 className="text-sm font-bold text-slate-200">{titles[p + 1]}</h2>
              {jobs.loading && !jobs.data ? <Spinner label="Loading…" /> : jobs.error ? <ErrorState message={jobs.error} onRetry={jobs.reload} /> : !list.length ? (
                <Empty>You have not asked for anything yet. Go back and tap the orb to say what you need.</Empty>
              ) : (
                <ul className="flex flex-col gap-3">{list.slice(p * perPanel, (p + 1) * perPanel).map((j) => <Request key={j.id} job={j} />)}</ul>
              )}
            </section>
          ))}
        </div>
      </div>
      <div className="flex shrink-0 items-center justify-between gap-3">
        <button onClick={() => go(at - 1)} disabled={at === 0} className="rounded-lg border border-slate-800 px-5 py-2 text-sm font-semibold text-slate-200 disabled:opacity-40">← Previous</button>
        <div className="flex items-center gap-2" role="tablist" aria-label="Panels">
          {titles.map((t, i) => <button key={i} role="tab" aria-selected={at === i} aria-label={t} onClick={() => go(i)} className="h-2.5 rounded-full transition-all" style={{ width: at === i ? 26 : 10, background: at === i ? "#0078d4" : "#c8c6c4" }} />)}
        </div>
        <button onClick={() => go(at + 1)} disabled={at === total - 1} className="rounded-lg bg-sky-600 px-5 py-2 text-sm font-semibold text-white disabled:opacity-40">Next →</button>
      </div>
    </div>
  );
}
