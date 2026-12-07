import { useEffect, useState } from "react";
import { api, type VscodeAccount, type VscodeUsageReport } from "../lib/api";

// Claude on this PC (admins only): only the two numbers that matter, for each Claude account.
//  - the 5-hour session %, and how much of it rose while this PC was working
//  - the weekly (7-day) %, and how much of it rose while this PC was working
// Everything is measured: the % is read live from Anthropic every minute and saved; "used on this PC" is only a rise
// that was seen while this PC was working. What happened before recording began is never guessed.

const BLUE = "#0078d4", GREY = "#8a8886", GREEN = "#107c10", AMBER = "#b87a00", RED = "#d13438";
const p1 = (n: number | null | undefined) => (n == null ? "–" : `${n >= 10 || n === 0 ? Math.round(n) : n.toFixed(1)}%`);
const tone = (n: number | null) => (n == null ? GREY : n >= 90 ? RED : n >= 70 ? AMBER : GREEN);
const uid = (a: VscodeAccount) => a.email || `name:${a.name}`;
const fmtAt = (t: number) => new Date(t).toLocaleString([], { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });

function Card({ title, pct, pc, reset, note, who }: { title: string; pct: number | null; pc: number | null; reset: number | null; note: string; who: string }) {
  return (
    <div className="flex min-h-0 flex-col justify-between rounded-xl border border-[#e1dfdd] bg-white p-5">
      <div className="text-[13px] font-semibold uppercase tracking-wide text-[#605e5c]">{title}</div>
      <div className="grid grid-cols-2 gap-6">
        <div>
          <div className="text-[64px] font-semibold leading-none" style={{ color: tone(pct) }}>{p1(pct)}</div>
          <div className="mt-1 text-[13px] text-[#605e5c]">used on the whole account</div>
        </div>
        <div>
          {pc == null
            ? <><div className="text-[28px] font-semibold leading-tight text-[#8a8886]">Not tracked here</div><div className="mt-1 text-[13px] text-[#605e5c]">This is the online copy, so it cannot see {who}'s PC. Open Team Pulse on that PC (localhost:5180) for the PC share.</div></>
            : <><div className="text-[64px] font-semibold leading-none" style={{ color: BLUE }}>+{p1(pc)}</div><div className="mt-1 text-[13px] text-[#605e5c]">used on this PC ({who}), measured</div></>}
        </div>
      </div>
      <div>
        <div className="h-4 overflow-hidden rounded bg-[#e1dfdd]"><div className="h-full rounded" style={{ width: `${Math.min(100, pct ?? 0)}%`, background: tone(pct) }} /></div>
        <div className="mt-2 flex justify-between text-[13px] text-[#323130]"><span>{p1(pct == null ? null : Math.max(0, 100 - pct))} left</span><span>Resets {reset ? fmtAt(reset) : "–"}</span></div>
        <div className="mt-2 text-[12px] text-[#605e5c]">{note}</div>
      </div>
    </div>
  );
}

export function VscodeUsagePage() {
  const [data, setData] = useState<VscodeUsageReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sel, setSel] = useState<string | null>(null);

  useEffect(() => {
    let off = false;
    const load = () => api.vscodeUsage(60).then((d) => { if (!off) { setData(d); setError(null); } }).catch((e) => { if (!off) setError(e instanceof Error ? e.message : "Could not load"); });
    load();
    const t = setInterval(load, 30000);
    return () => { off = true; clearInterval(t); };
  }, []);

  const accounts = data?.accounts ?? [];
  const acc: VscodeAccount | undefined = accounts.find((a) => uid(a) === sel) ?? accounts[0];
  const who = data?.pcUser ?? "Madhavan";
  const weekPc = (data?.events ?? []).filter((e) => e.account === acc?.name && e.pcMessages > 0).reduce((n, e) => n + e.rise, 0);
  const since = data?.recordingSince ? fmtAt(data.recordingSince * 1000) : "now";

  return (
    <div className="flex h-full min-h-0 flex-col gap-4 bg-[#faf9f8] p-5">
      <div className="flex shrink-0 items-start justify-between gap-4">
        <div>
          <h1 className="text-[24px] font-semibold text-[#201f1e]">Claude on this PC</h1>
          <p className="text-[12px] text-[#605e5c]">5-hour session and weekly usage of each Claude account, and how much rose while {who} worked on this PC. Recording since {since}; nothing earlier is guessed.</p>
        </div>
        {data?.current && <span className="rounded-full bg-[#dff6dd] px-3 py-1 text-[12px] font-semibold text-[#0e700e]">● VS Code signed in as: {data.current}</span>}
      </div>

      {!data && !error && <div className="rounded border border-[#e1dfdd] bg-white p-6 text-[14px] text-[#605e5c]">Loading Claude usage…</div>}
      {error && <div className="rounded border border-[#d13438] bg-[#fde7e9] p-2 text-[12px] text-[#a4262c]">{error}</div>}

      {acc && (
        <div className="grid min-h-0 flex-1 grid-cols-[230px_1fr] gap-4">
          <aside className="flex min-h-0 flex-col gap-2 overflow-y-auto pr-1">
            {accounts.map((a) => (
              <button key={uid(a)} onClick={() => setSel(uid(a))}
                className={`shrink-0 rounded-lg border p-3 text-left ${uid(a) === uid(acc) ? "border-[#0078d4] bg-white shadow" : "border-[#e1dfdd] bg-white hover:border-[#c8c6c4]"}`}>
                <div className="flex items-center justify-between gap-2"><b className="truncate text-[13px] text-[#201f1e]">{a.name}</b>
                  {a.signedIn && <span className="rounded-full bg-[#dff6dd] px-2 text-[10px] font-semibold text-[#0e700e]">IN VS CODE</span>}</div>
                <div className="mt-1.5 flex justify-between text-[12px]"><span className="text-[#605e5c]">5 hr</span><b style={{ color: tone(a.nowFive) }}>{p1(a.nowFive)}</b></div>
                <div className="flex justify-between text-[12px]"><span className="text-[#605e5c]">Week</span><b style={{ color: tone(a.nowSeven) }}>{p1(a.nowSeven)}</b></div>
              </button>
            ))}
          </aside>

          <section className="grid min-h-0 min-w-0 gap-4">
           <div className="grid min-h-0 grid-cols-2 gap-4">
            <Card who={who} title={`5-hour session - ${acc.name}`} pct={acc.nowFive} pc={data?.pcTracked === false ? null : acc.five?.risePc ?? 0} reset={acc.fiveReset ? new Date(acc.fiveReset).getTime() : null}
              note={acc.five ? `Measured since ${fmtAt(acc.five.firstSeen * 1000)}. The first ${p1(acc.five.atFirstSeen)} was used before recording began and cannot be split.` : "Recording of this window starts now; what was used before cannot be split."} />
            <Card who={who} title={`This week (7 day) - ${acc.name}`} pct={acc.nowSeven} pc={data?.pcTracked === false ? null : weekPc} reset={acc.sevenReset ? new Date(acc.sevenReset).getTime() : null}
              note={`Measured since ${since}. Usage before that is part of the account total but is not attributed to anyone.`} />
           </div>
          </section>
        </div>
      )}
    </div>
  );
}
