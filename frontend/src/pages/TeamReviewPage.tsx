import { useEffect, useState } from "react";
import { api, type TeamOutbox, type TeamProject, type TeamProjectIn, type TeamReviewStatus } from "../lib/api";

// Team Reviews (admins only). Give TeamPulse a person + a project + what it must build; it creates the tasks, reads every push,
// scores it against the spec and e-mails feedback. Fixed to the viewport: lists are paged with prev / next.
// Test mode = nothing is sent automatically. The task mail, the progress report and "create work items" are sent when you press them.

const GREEN = "#107c10", AMBER = "#b87a00", RED = "#d13438", GREY = "#605e5c";
const dt = (t: number) => new Date(t * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
const btn = "rounded-md border border-[#c8c6c4] bg-white px-3 py-1.5 text-[12px] font-semibold text-[#323130] hover:bg-[#f3f2f1] disabled:opacity-40";
const inp = "w-full rounded border border-[#c8c6c4] px-2 py-1.5 text-[13px]";
const primary = "rounded-md bg-[#0078d4] px-3 py-1.5 text-[12px] font-semibold text-white hover:bg-[#106ebe] disabled:opacity-40";
const scoreColor = (n: number | undefined) => (n == null ? GREY : n >= 80 ? GREEN : n >= 60 ? AMBER : RED);

function Pager({ page, pages, set }: { page: number; pages: number; set: (n: number) => void }) {
  return (
    <div className="flex items-center gap-2 text-[12px]">
      <button className={btn} disabled={page <= 0} onClick={() => set(page - 1)}>‹ Prev</button>
      <span className="text-[#605e5c]">{page + 1} / {pages}</span>
      <button className={btn} disabled={page >= pages - 1} onClick={() => set(page + 1)}>Next ›</button>
    </div>
  );
}

const EMPTY: TeamProjectIn = { name: "", owner: "Claude", email: "", repo: "", specText: "", weeks: 4, endDate: "", tasks: [], createRepo: true, createItems: true, mailTasks: true };

function AddForm({ onClose, onDone }: { onClose: () => void; onDone: (msg: string) => void }) {
  const [f, setF] = useState<TeamProjectIn>(EMPTY);
  const [tasks, setTasks] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const submit = async () => {
    setBusy(true); setErr("");
    // one task per line:  week | title | done when
    const list = tasks.split("\n").map((l) => l.trim()).filter(Boolean).map((l) => {
      const [w, t, c] = l.split("|").map((x) => x.trim());
      return /^\d+$/.test(w) && t ? { week: Number(w), title: t, criteria: c ?? "" } : { week: 1, title: l, criteria: "" };
    });
    try { const r = await api.teamAdd({ ...f, repo: f.repo || f.name.replace(/\s+/g, ""), tasks: list }); onDone(`Added ${f.name}: ${((r.did as string[]) ?? []).join(", ")}.`); }
    catch (e) { setErr(e instanceof Error ? e.message : "Could not add"); setBusy(false); }
  };
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-6">
      <div className="grid max-h-full w-full max-w-[900px] grid-cols-2 gap-x-5 gap-y-2 overflow-hidden rounded-lg bg-white p-5 shadow-xl">
        <h2 className="col-span-2 text-[16px] font-semibold">Give someone a project</h2>
        <label className="text-[12px]">Project name<input className={inp} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} placeholder="e.g. DoseCircle" /></label>
        <label className="text-[12px]">Repo name in Azure (project Lawyer AI)<input className={inp} value={f.repo} onChange={(e) => setF({ ...f, repo: e.target.value })} placeholder="defaults to the project name" /></label>
        <label className="text-[12px]">Person (Claude = the Automation worker builds it)<input className={inp} value={f.owner} onChange={(e) => setF({ ...f, owner: e.target.value })} /></label>
        <label className="text-[12px]">Person's e-mail (not needed for Claude)<input className={inp} value={f.email} onChange={(e) => setF({ ...f, email: e.target.value })} /></label>
        <label className="col-span-2 text-[12px]">What it needs: the full spec (features, rules, database, API, UI texts...)
          <textarea className={`${inp} h-[150px]`} value={f.specText} onChange={(e) => setF({ ...f, specText: e.target.value })} /></label>
        <label className="text-[12px]">Tasks, one per line: <i>week | title | done when</i> (empty = the standard 8 tasks)
          <textarea className={`${inp} h-[110px]`} value={tasks} onChange={(e) => setTasks(e.target.value)} placeholder={"1 | Project setup | CI runs lint and tests\n2 | Database schema | matches the spec"} /></label>
        <div className="flex flex-col gap-2 text-[12px]">
          {f.owner.trim().toLowerCase() === "claude" && (
            <label>Hours for Claude (counted only while the worker PC is on; no end date needed)<input type="number" min={1} className={inp} value={f.hours ?? ""} placeholder="e.g. 10" onChange={(e) => setF({ ...f, hours: Number(e.target.value) })} /></label>)}
          <label>Final end date<input type="date" className={inp} value={f.endDate} onChange={(e) => setF({ ...f, endDate: e.target.value })} /></label>
          <label className="flex items-center gap-2"><input type="checkbox" checked={f.createRepo} onChange={(e) => setF({ ...f, createRepo: e.target.checked })} />Create the empty repo in Azure DevOps</label>
          <label className="flex items-center gap-2"><input type="checkbox" checked={f.createItems} onChange={(e) => setF({ ...f, createItems: e.target.checked })} />Create the tasks in Azure Boards, assigned to them</label>
          <label className="flex items-center gap-2"><input type="checkbox" checked={f.mailTasks} onChange={(e) => setF({ ...f, mailTasks: e.target.checked })} />Mail them the full brief, rules and tasks now (copy to you)</label>
          <div className="text-[11px] text-[#605e5c]">Saving starts watching at once: every push is read, scored against this spec and mailed (previewed only while in test mode).</div>
          {err && <div className="rounded bg-[#fde7e9] p-2 text-[#a4262c]">{err}</div>}
        </div>
        <div className="col-span-2 flex justify-end gap-2"><button className={btn} onClick={onClose}>Cancel</button>
          <button className={primary} disabled={busy || !f.name || !f.owner || (!f.email && f.owner.trim().toLowerCase() !== "claude") || (!f.endDate && !(f.owner.trim().toLowerCase() === "claude" && (f.hours ?? 0) > 0))} onClick={submit}>{busy ? "Adding…" : "Add and start watching"}</button></div>
      </div>
    </div>
  );
}

export function TeamReviewPage() {
  const [st, setSt] = useState<TeamReviewStatus | null>(null);
  const [sel, setSel] = useState<string | null>(null);
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const [chg, setChg] = useState("");
  const [chgHours, setChgHours] = useState("");
  const [adding, setAdding] = useState(false);
  const [taskPage, setTaskPage] = useState(0);
  const [mailPage, setMailPage] = useState(0);
  const [view, setView] = useState<TeamOutbox | null>(null);
  const [error, setError] = useState("");
  const [seenDone, setSeenDone] = useState<string>(() => localStorage.getItem("tp-done-seen") ?? "");

  const load = () => api.teamStatus().then((d) => { setSt(d); setError(""); }).catch((e) => setError(e instanceof Error ? e.message : "Could not load"));
  useEffect(() => { load(); const t = setInterval(load, 15000); return () => clearInterval(t); }, []);

  const names = Object.keys(st?.apps ?? {});
  const name = sel && names.includes(sel) ? sel : names[0];
  const p: TeamProject | undefined = name ? st?.apps[name] : undefined;
  const last = p?.scores[p.scores.length - 1];
  const created = p ? Object.keys(p.items).length : 0;
  const mails = (st?.outbox ?? []).filter((o) => o.app === name || o.app === "both" || o.app.includes(name ?? "\u0000"));
  const tasks = p?.plan ?? [];

  const act = async (label: string, fn: () => Promise<unknown>) => {
    setBusy(true); setMsg(`${label}…`);
    try { await fn(); setMsg(`${label}: done.`); await load(); } catch (e) { setMsg(`${label}: ${e instanceof Error ? e.message : "failed"}`); }
    setBusy(false);
  };

  return (
    <div className="flex h-full min-h-0 flex-col gap-3 bg-[#faf9f8] p-5">
      <div className="flex shrink-0 items-start justify-between gap-4">
        <div>
          <h1 className="text-[24px] font-semibold text-[#201f1e]">Team Reviews</h1>
          <p className="text-[12px] text-[#605e5c]">Give a person a project and what it needs. TeamPulse makes the tasks, reads every push, scores it against the spec and mails the feedback. You can also ask in the chat: "review DoseCircle", "send me the progress report".</p>
        </div>
        <div className="flex items-center gap-3">
          <span className={`rounded-full px-3 py-1 text-[12px] font-semibold ${st?.live ? "bg-[#dff6dd] text-[#0e700e]" : "bg-[#fff4ce] text-[#7a5200]"}`}>{st?.live ? "● LIVE: reviews are mailed automatically" : "● TEST MODE: reviews are only previewed"}</span>
          <button className={btn} disabled={!st || busy} onClick={() => { if (window.confirm(st?.live ? "Go back to test mode? Automatic review mails will stop." : "Go live? Every review will be mailed to the person and copied to you, and work items will be created automatically.")) act("Mode", () => api.teamLive(!st?.live)); }}>{st?.live ? "Back to test mode" : "Go live"}</button>
        </div>
      </div>
      {error && <div className="rounded border border-[#d13438] bg-[#fde7e9] p-2 text-[12px] text-[#a4262c]">{error}</div>}
      {!st && !error && <div className="rounded border border-[#e1dfdd] bg-white p-6 text-[14px] text-[#605e5c]">Loading…</div>}

      {st && (
        <div className="grid min-h-0 flex-1 grid-cols-[270px_1fr] gap-4">
          <aside className="flex min-h-0 flex-col gap-2 overflow-y-auto pr-1">
            <button className={primary} onClick={() => setAdding(true)}>+ Give someone a project</button>
            {names.map((n) => {
              const a = st.apps[n], s = a.scores[a.scores.length - 1];
              return (
                <button key={n} onClick={() => { setSel(n); setTaskPage(0); setMailPage(0); }} className={`shrink-0 rounded-lg border bg-white p-3 text-left ${n === name ? "border-[#0078d4] shadow" : "border-[#e1dfdd] hover:border-[#c8c6c4]"}`}>
                  <div className="flex items-center justify-between"><b className="truncate text-[13px]">{n}</b><span className="text-[15px] font-semibold" style={{ color: scoreColor(s?.score) }}>{s ? `${s.score}/100` : "–"}</span></div>
                  <div className="truncate text-[12px] text-[#605e5c]">{a.owner}</div>
                  <div className="text-[11px] text-[#605e5c]">{Object.keys(a.items).length} of {a.plan.length} work items created · {a.branches} branches</div>
                </button>
              );
            })}
          </aside>

          {p && name && (
            <section className="grid min-h-0 min-w-0 grid-rows-[auto_minmax(0,1fr)_auto] gap-3">
              <div className="rounded-lg border border-[#e1dfdd] bg-white p-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <h2 className="text-[18px] font-semibold">{name} <span className="text-[13px] font-normal text-[#605e5c]">· {p.owner} · {p.email}</span></h2>
                    <div className="text-[12px] text-[#605e5c]">Repo <a className="text-[#0078d4] underline" href={p.repoUrl} target="_blank" rel="noreferrer">{p.repo}</a> · started {p.started} · <b>ends {p.endDate}</b> · {created ? `${created} work items in Azure Boards` : "work items not created yet"}
                      {last ? ` · last score ${last.score}/100 (${dt(last.ts)})` : " · not reviewed yet (nothing pushed)"}</div>
                    {p.ai && (p.approvals ?? []).map((a) => (
                      <div key={a.pr} className="mt-2 flex flex-wrap items-center gap-2 rounded border border-[#c7e0f4] bg-[#eff6fc] px-3 py-2 text-[13px]">
                        <span>TeamPulse reviewed Claude's pull request <b>!{a.pr}</b> ({a.src} → {a.tgt}) and it is clean. Approve and merge it?</span>
                        <button className={btn} disabled={busy} onClick={() => act("Approve", () => api.teamPost(`projects/${encodeURIComponent(name)}/approve/${a.pr}`, {}))}>Yes, approve</button>
                      </div>))}
                    {p.ai && p.hours ? <div className="mt-1 text-[12px] text-[#605e5c]">Claude's hours: <b>{p.hoursLeft != null && p.hoursLeft > 0 ? `${p.hoursLeft} of ${p.hours} h left (counts while the worker is on)` : `${p.hours} h used up`}</b></div> : null}
                    {p.ai && (
                      <details className="mt-2 text-[13px]">
                        <summary className="cursor-pointer text-[#0078d4]">Change requests ({(p.changes ?? []).length}: UI {(p.changes ?? []).filter((c) => c.kind === "UI").length}, backend {(p.changes ?? []).filter((c) => c.kind === "Backend").length}, other {(p.changes ?? []).filter((c) => c.kind === "Other").length}) - send as many as you like</summary>
                        <ol className="mt-1 max-w-[640px] list-decimal pl-5 text-[12px] text-[#605e5c]">
                          {(p.changes ?? []).map((c, i) => <li key={i}><b>{c.kind}</b> · {dt(c.ts)} · {c.text.slice(0, 120)}</li>)}
                        </ol>
                        <div className="mt-1 grid max-w-[640px] gap-2">
                          <textarea className={`${inp} h-[80px]`} value={chg} onChange={(e) => setChg(e.target.value)} placeholder="e.g. Make the main screen a dashboard: weather first, then my crops." />
                          <div className="flex items-center gap-2">
                            <input type="number" min={0} className={`${inp} !w-[90px]`} value={chgHours} onChange={(e) => setChgHours(e.target.value)} placeholder="+ hours" />
                            <button className={btn} disabled={busy || chg.trim().length < 5} onClick={() => act("Change request", async () => { await api.teamPost(`projects/${encodeURIComponent(name)}/change`, { text: chg, hours: Number(chgHours) || 0 }); setChg(""); setChgHours(""); })}>Send to Claude</button>
                          </div>
                        </div>
                      </details>)}
                    {p.ai && p.deploy && <div className="mt-1 text-[12px] text-[#107c10]">Deploy to Render started by the worker (job {p.deploy}).</div>}
                    {p.violations.length > 0 && <div className="mt-1 text-[12px] text-[#a4262c]">⚠ {p.violations[p.violations.length - 1]}</div>}
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <button className={btn} disabled={busy} onClick={() => act("Review", () => api.teamPost("run", { app: name, force: true }))}>Review now</button>
                    {p.ai && <button className={btn} disabled={busy} onClick={() => { if (window.confirm("Restart Claude's work on " + name + "? The stuck job is closed and the worker gets the work again.")) act("Restart Claude", () => api.teamPost(`projects/${encodeURIComponent(name)}/restart`, {})); }}>Restart Claude's work</button>}
                    <button className={btn} disabled={busy} onClick={() => act("Create work items", () => api.teamPost("work-items", { app: name }))}>Create work items</button>
                    <button className={btn} disabled={busy} onClick={() => { if (window.confirm(`Mail ${p.owner} their ${tasks.length} tasks (copy to you)?`)) act("Mail tasks", () => api.teamPost("task-mail", { app: name })); }}>Mail tasks to {p.owner.split(" ")[0]}</button>
                    <button className={btn} disabled={busy} onClick={() => { if (window.confirm(`Mail ${p.owner} the full description of ${name} (what the app is, features, rules, database, API, UI)? Copy to you.`)) act("Mail app brief", () => api.teamPost("brief-mail", { app: name })); }}>Mail app brief</button>
                    <button className={btn} disabled={busy} onClick={() => { if (window.confirm(`Mail ${p.owner} the branch and pull request setup guide? Copy to you.`)) act("Mail setup guide", () => api.teamPost("guide-mail", { app: name })); }}>Mail setup guide</button>
                    <button className={primary} disabled={busy} onClick={() => act("Progress report", () => api.teamPost("progress-report", { app: name }))}>Send me the progress report</button>
                    {!p.builtIn && <button className={btn} disabled={busy} onClick={() => { if (window.confirm(`Stop watching ${name}? Its repo and work items are not touched.`)) act("Remove", () => api.teamRemove(name)); }}>Remove</button>}
                  </div>
                </div>
                {msg && <div className="mt-2 text-[12px] text-[#323130]">{msg}</div>}
              </div>

              <div className="flex min-h-0 flex-col rounded-lg border border-[#e1dfdd] bg-white p-4">
                <div className="mb-2 flex shrink-0 items-center justify-between">
                  <h3 className="text-[14px] font-semibold">Tasks ({tasks.length})</h3>
                  <Pager page={taskPage} pages={Math.max(1, Math.ceil(tasks.length / 8))} set={setTaskPage} />
                </div>
                <table className="w-full text-left text-[12px]">
                  <thead><tr className="border-b border-[#e1dfdd] text-[11px] uppercase text-[#605e5c]"><th className="py-1.5">#</th><th>Task</th><th>Week / due</th><th>Done when</th><th>Azure Boards</th></tr></thead>
                  <tbody>
                    {tasks.slice(taskPage * 8, taskPage * 8 + 8).map((t) => (
                      <tr key={t.n} className="border-b border-[#f3f2f1] align-top">
                        <td className="py-1.5">{t.n}</td><td className="font-medium">{t.title.split(". ").slice(1).join(". ")}</td><td>Wk {t.week} · {t.due}</td>
                        <td className="max-w-[420px] truncate" title={t.acceptance}>{t.acceptance.split("\n")[0]}</td>
                        <td>{p.items[String(t.n)]?.id ? `#${p.items[String(t.n)].id}` : <span className="text-[#605e5c]">not created</span>}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <div className="rounded-lg border border-[#e1dfdd] bg-white p-4">
                <div className="mb-2 flex items-center justify-between">
                  <h3 className="text-[14px] font-semibold">Mails for {name} ({mails.length})</h3>
                  <Pager page={mailPage} pages={Math.max(1, Math.ceil(mails.length / 3))} set={setMailPage} />
                </div>
                {mails.length === 0 && <div className="py-3 text-[12px] text-[#605e5c]">No mail yet. Reviews appear here (previewed in test mode, sent when live).</div>}
                {mails.slice(mailPage * 3, mailPage * 3 + 3).map((o, i) => (
                  <div key={i} className="flex items-center justify-between gap-3 border-t border-[#f3f2f1] py-1.5 text-[12px]">
                    <div className="min-w-0"><div className="truncate font-medium">{o.subject}</div>
                      <div className="text-[#605e5c]">{dt(o.ts)} · to {o.to.join(", ")}{o.cc.length ? ` · cc ${o.cc.join(", ")}` : ""}</div></div>
                    <div className="flex shrink-0 items-center gap-2">
                      <span className="rounded-full px-2 py-0.5 text-[11px] font-semibold" style={{ background: o.sent ? "#dff6dd" : o.error ? "#fde7e9" : "#fff4ce", color: o.sent ? "#0e700e" : o.error ? "#a4262c" : "#7a5200" }}>{o.sent ? "SENT" : o.error ? "NOT SENT" : "PREVIEW"}</span>
                      <button className={btn} onClick={() => setView(o)}>View</button>
                    </div>
                  </div>
                ))}
              </div>
            </section>
          )}
        </div>
      )}

      {adding && <AddForm onClose={() => setAdding(false)} onDone={(m) => { setAdding(false); setMsg(m); load(); }} />}
      {p?.ai && p.deployLinks && seenDone !== `${name}:${p.deployLinks.id}` && (
        <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 p-6">
          <div className="w-full max-w-[560px] rounded-lg bg-white p-6 shadow-xl">
            <div className="mb-3 text-[18px] font-semibold">{p.deployLinks.state === "done" ? `${name} is done and deployed` : `${name}: the deploy did not finish`}</div>
            {p.deployLinks.state === "done" ? (
              <div className="space-y-2 text-[13px]">
                {p.deployLinks.live && <div><b>Live app:</b> <a className="text-[#0078d4] underline" href={p.deployLinks.live} target="_blank" rel="noreferrer">{p.deployLinks.live}</a></div>}
                {p.deployLinks.github && <div><b>GitHub:</b> <a className="text-[#0078d4] underline" href={p.deployLinks.github} target="_blank" rel="noreferrer">{p.deployLinks.github}</a></div>}
                {p.deployLinks.apk && <div><b>Android APK (download on the phone):</b> <a className="text-[#0078d4] underline" href={p.deployLinks.apk} target="_blank" rel="noreferrer">{p.deployLinks.apk}</a></div>}
                <div className="text-[12px] text-[#605e5c]">The same links were mailed to you.</div>
              </div>
            ) : (
              <div className="space-y-2 text-[13px]"><div>{p.deployLinks.note}</div>{p.deployLinks.github && <div><b>GitHub:</b> <a className="text-[#0078d4] underline" href={p.deployLinks.github} target="_blank" rel="noreferrer">{p.deployLinks.github}</a></div>}</div>
            )}
            <div className="mt-4 text-right"><button className={primary} onClick={() => { const k = `${name}:${p.deployLinks?.id}`; localStorage.setItem("tp-done-seen", k); setSeenDone(k); }}>Close</button></div>
          </div>
        </div>
      )}
      {view && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-6" onClick={() => setView(null)}>
          <div className="flex h-full max-h-[640px] w-full max-w-[860px] flex-col rounded-lg bg-white p-4 shadow-xl" onClick={(e) => e.stopPropagation()}>
            <div className="mb-2 flex items-center justify-between"><b className="truncate text-[14px]">{view.subject}</b><button className={btn} onClick={() => setView(null)}>Close</button></div>
            {view.error && <div className="mb-2 rounded bg-[#fde7e9] p-2 text-[12px] text-[#a4262c]">Not sent: {view.error}</div>}
            <iframe title="mail" sandbox="" srcDoc={view.preview} className="min-h-0 flex-1 rounded border border-[#e1dfdd]" />
          </div>
        </div>
      )}
    </div>
  );
}
