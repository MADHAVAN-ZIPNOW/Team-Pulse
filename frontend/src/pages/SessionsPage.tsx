import { useMemo, useState } from "react";
import { dayGroup, loadSessions, saveSessions, SRC_ICON, type Session } from "../components/ChatPanel";

/** Every saved chat on one page: search, open, pin, rename, delete. */
export function SessionsPage({ userName, onOpen }: { userName: string; onOpen: (id: string) => void }) {
  const [sessions, setSessions] = useState<Session[]>(() => loadSessions(userName));
  const [filter, setFilter] = useState("");
  const [renaming, setRenaming] = useState<{ id: string; text: string } | null>(null);

  const update = (f: (l: Session[]) => Session[]) => setSessions((l) => { const out = f(l); saveSessions(userName, out); return out; });
  const rename = () => {
    if (!renaming) return;
    const title = renaming.text.trim().slice(0, 80);
    if (title) update((l) => l.map((x) => (x.id === renaming.id ? { ...x, title, renamed: true } : x)));
    setRenaming(null);
  };
  const remove = (x: Session) => { if (window.confirm(`Delete "${x.title}"? This cannot be undone.`)) update((l) => l.filter((y) => y.id !== x.id)); };

  const shown = useMemo(() => {
    const q = filter.trim().toLowerCase();
    return [...sessions]
      .filter((x) => !q || (x.title + " " + (x.preview ?? "") + " " + x.messages.map((m) => m.text).join(" ")).toLowerCase().includes(q))
      .sort((a, b) => Number(b.pinned) - Number(a.pinned) || b.updated - a.updated);
  }, [sessions, filter]);

  let last = "";
  return (
    <div className="flex h-full min-h-0 flex-col bg-white">
      <div className="flex shrink-0 flex-wrap items-center gap-3 border-b border-slate-800 px-6 py-4">
        <div>
          <h1 className="text-lg font-semibold text-slate-100">All sessions</h1>
          <p className="text-xs text-slate-500">{sessions.length} saved chat{sessions.length === 1 ? "" : "s"} in this browser</p>
        </div>
        <input value={filter} onChange={(e) => setFilter(e.target.value)} placeholder="Search every chat…" aria-label="Search chats"
          className="ml-auto w-full max-w-md rounded-lg border border-slate-700 px-3 py-2 text-sm outline-none focus:border-sky-500" />
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-6 pb-8">
        <div className="mx-auto max-w-4xl">
          {sessions.length === 0 && <p className="py-10 text-center text-sm text-slate-500">No saved chats yet. Every conversation you have is saved here.</p>}
          {sessions.length > 0 && shown.length === 0 && <p className="py-10 text-center text-sm text-slate-500">No chat matches "{filter}".</p>}
          {shown.map((x) => {
            const g = x.pinned ? "Pinned" : dayGroup(x.updated);
            const head = g !== last ? <div className="px-1 pb-1.5 pt-5 text-[11px] font-semibold uppercase tracking-wide text-slate-500">{g}</div> : null;
            last = g;
            const n = x.messages.filter((m) => m.role === "user").length;
            return (
              <div key={x.id}>
                {head}
                <div className="group mb-2 flex items-start gap-3 rounded-xl border border-slate-800 px-4 py-3 hover:border-slate-600 hover:bg-slate-950">
                  <span className="mt-0.5 text-base" aria-hidden>{x.pinned ? "📌" : SRC_ICON[x.source ?? "general"] ?? "💬"}</span>
                  <div className="min-w-0 flex-1">
                    {renaming?.id === x.id ? (
                      <input autoFocus value={renaming.text} onChange={(e) => setRenaming({ id: x.id, text: e.target.value })} onBlur={rename}
                        onKeyDown={(e) => { if (e.key === "Enter") rename(); if (e.key === "Escape") setRenaming(null); }}
                        className="w-full rounded border border-sky-500 px-2 py-1 text-sm outline-none" />
                    ) : (
                      <button onClick={() => onOpen(x.id)} className="block w-full text-left">
                        <span className="block break-words text-sm font-semibold text-slate-100">{x.title}</span>
                        {x.preview && <span className="mt-0.5 line-clamp-2 block text-xs text-slate-500">{x.preview}</span>}
                      </button>
                    )}
                    <div className="mt-1 text-[11px] text-slate-500">{new Date(x.updated).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })} · {n} question{n === 1 ? "" : "s"}</div>
                  </div>
                  <div className="flex shrink-0 gap-1 text-xs">
                    <button onClick={() => onOpen(x.id)} className="rounded border border-slate-700 px-2 py-1 hover:bg-slate-900">Open</button>
                    <button onClick={() => update((l) => l.map((y) => (y.id === x.id ? { ...y, pinned: !y.pinned } : y)))} className="rounded border border-slate-700 px-2 py-1 hover:bg-slate-900">{x.pinned ? "Unpin" : "Pin"}</button>
                    <button onClick={() => setRenaming({ id: x.id, text: x.title })} className="rounded border border-slate-700 px-2 py-1 hover:bg-slate-900">Rename</button>
                    <button onClick={() => remove(x)} className="rounded border border-slate-700 px-2 py-1 text-red-500 hover:bg-slate-900">Delete</button>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
