import { useState, type ReactNode } from "react";

/* A row of panels with no scrolling: Previous / Next at the bottom slide between them, and the dots jump straight to one. */
export function Pager({ titles, children, index, onIndex }: { titles: string[]; children: ReactNode[]; index?: number; onIndex?: (i: number) => void }) {
  const [own, setOwn] = useState(0);
  const total = children.length;
  const at = Math.max(0, Math.min(index ?? own, total - 1));
  const go = (n: number) => { const v = Math.max(0, Math.min(total - 1, n)); setOwn(v); onIndex?.(v); };
  return (
    <div className="flex h-full min-h-0 flex-col gap-3">
      <div className="relative min-h-0 flex-1 overflow-hidden" aria-live="polite">
        <div className="flex h-full transition-transform duration-500 ease-in-out" style={{ width: `${total * 100}%`, transform: `translateX(-${(at * 100) / total}%)` }}>
          {children.map((c, i) => (
            <section key={i} className="h-full min-w-0 overflow-hidden px-1" style={{ width: `${100 / total}%` }} aria-hidden={at !== i} aria-label={titles[i]}>{c}</section>
          ))}
        </div>
      </div>
      <div className="flex shrink-0 items-center justify-between gap-3">
        <button onClick={() => go(at - 1)} disabled={at === 0} className="rounded-lg border border-slate-800 px-5 py-2 text-sm font-semibold text-slate-200 disabled:opacity-40">← Previous</button>
        <div className="flex flex-wrap items-center justify-center gap-2" role="tablist" aria-label="Panels">
          {total <= 7 ? titles.map((t, i) => (
            <button key={i} role="tab" aria-selected={at === i} title={t} aria-label={t} onClick={() => go(i)} className="h-2.5 rounded-full transition-all" style={{ width: at === i ? 26 : 10, background: at === i ? "#0078d4" : "#c8c6c4" }} />
          )) : <span className="text-xs font-bold text-slate-300">{at + 1} / {total}</span>}
          <span className="ml-2 hidden text-xs font-semibold text-slate-400 sm:inline">{titles[at]}</span>
        </div>
        <button onClick={() => go(at + 1)} disabled={at === total - 1} className="rounded-lg bg-sky-600 px-5 py-2 text-sm font-semibold text-white disabled:opacity-40">Next →</button>
      </div>
    </div>
  );
}
