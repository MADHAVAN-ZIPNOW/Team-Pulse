import type { GitInfo } from "../lib/api";

/* Where a job's work lives, drawn as a flow: the branch it was cut from, then each feature branch with its commits and its pull request. */
export function GitFlow({ git }: { git?: GitInfo }) {
  const branches = git?.branches.filter((b) => b.name !== "development" || b.pr) ?? [];
  if (!git || !branches.length) return <p className="text-sm text-slate-400">No branch yet: Claude has not started coding.</p>;
  const root = branches[0].from;
  return (
    <div className="text-sm">
      <div className="mb-2 flex flex-wrap items-center gap-2 text-xs text-slate-400">
        {git.project && <span className="rounded-full bg-slate-950 px-2.5 py-0.5">📁 {git.project}</span>}
        {git.repo && <span className="rounded-full bg-slate-950 px-2.5 py-0.5">📦 {git.repo}</span>}
      </div>
      <ol className="flex flex-col gap-0">
        {root && (
          <li className="flex items-center gap-2">
            <span className="flex h-6 w-6 items-center justify-center rounded-full text-xs font-bold text-white" style={{ background: "#0ea5e9" }} aria-hidden>●</span>
            <span className="font-semibold">{root}</span>
            <span className="text-xs text-slate-400">code was taken from here (never changed by Claude)</span>
          </li>
        )}
        {branches.map((b, i) => (
          <li key={i} className="ml-3 border-l-2 pl-5" style={{ borderColor: b.pr?.release ? "#ec4899" : "#10b981" }}>
            <div className="relative py-2">
              <span className="absolute -left-[31px] top-3 flex h-5 w-5 items-center justify-center rounded-full text-[10px] text-white" style={{ background: b.pr?.release ? "#ec4899" : "#10b981" }} aria-hidden>🌿</span>
              <div className="font-semibold">{b.name} {b.from && <span className="font-normal text-slate-400">← cut from <b className="text-slate-300">{b.from}</b></span>}</div>
              {b.commits.length > 0 && (
                <ul className="mt-1 text-xs text-slate-300">
                  {b.commits.map((c) => <li key={c.sha}><code className="rounded bg-slate-950 px-1">{c.sha}</code> {c.title}</li>)}
                </ul>
              )}
              {b.pr && (
                <a href={b.pr.url} target="_blank" rel="noreferrer" className="mt-1 inline-block rounded-full px-3 py-0.5 text-xs font-semibold text-white" style={{ background: b.pr.release ? "#ec4899" : "#f59e0b" }}>
                  🔀 Pull request !{b.pr.id} → {b.pr.target}{b.pr.lines ? ` · ${b.pr.lines} lines` : ""}
                </a>
              )}
            </div>
          </li>
        ))}
      </ol>
    </div>
  );
}
