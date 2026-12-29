import { useState, type ReactNode } from "react";

export type PageId = "assistant" | "trends" | "meetings" | "radar" | "automation" | "micro" | "claude" | "vscode" | "teamreview" | "gitshield" | "sessions" | "sales";

const ICON_PROPS = { width: 20, height: 20, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", strokeWidth: 1.8, strokeLinecap: "round", strokeLinejoin: "round", "aria-hidden": true } as const;

const ITEMS: { id: PageId; label: string; hint: string; icon: ReactNode }[] = [
  {
    id: "assistant", label: "PR Assistant", hint: "Ask Claude about Azure DevOps",
    icon: <svg {...ICON_PROPS}><path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12Z" /></svg>,
  },
  {
    id: "meetings", label: "Meetings", hint: "Claude listens and creates work items",
    icon: <svg {...ICON_PROPS}><path d="M17 20v-2a4 4 0 0 0-4-4H7a4 4 0 0 0-4 4v2" /><circle cx="10" cy="7" r="3.5" /><path d="M21 20v-2a4 4 0 0 0-3-3.9M15 3.6a3.5 3.5 0 0 1 0 6.8" /></svg>,
  },
  {
    id: "radar", label: "Problem Radar", hint: "Today's real tech problems and fixes",
    icon: <svg {...ICON_PROPS}><circle cx="12" cy="12" r="9" /><circle cx="12" cy="12" r="4.5" /><path d="M12 12l6-6" /></svg>,
  },
  {
    id: "sales", label: "Sales", hint: "Find people who need our products, and follow up",
    icon: <svg {...ICON_PROPS}><circle cx="9" cy="20" r="1.5" /><circle cx="18" cy="20" r="1.5" /><path d="M2 3h3l2.5 12h11.5l2-8H6" /></svg>,
  },
  {
    id: "automation", label: "Automation", hint: "Claude builds PBIs, repos and PRs for you",
    icon: <svg {...ICON_PROPS}><circle cx="12" cy="12" r="3" /><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M4.9 19.1L7 17M17 7l2.1-2.1" /></svg>,
  },
  {
    id: "micro", label: "Micro Management", hint: "What Claude did, when, and how long it took",
    icon: <svg {...ICON_PROPS}><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 2" /></svg>,
  },
  {
    id: "claude", label: "Claude Monitor", hint: "Spend, usage, limits and alerts for Claude accounts",
    icon: <svg {...ICON_PROPS}><rect x="3" y="3" width="7" height="9" rx="1" /><rect x="14" y="3" width="7" height="5" rx="1" /><rect x="14" y="12" width="7" height="9" rx="1" /><rect x="3" y="16" width="7" height="5" rx="1" /></svg>,
  },
  {
    id: "vscode", label: "Claude on this PC", hint: "Which account VS Code uses here, and how much of it you used",
    icon: <svg {...ICON_PROPS}><rect x="3" y="4" width="18" height="12" rx="1" /><path d="M8 20h8M12 16v4" /></svg>,
  },
  {
    id: "teamreview", label: "Team Reviews", hint: "Give a person a project: TeamPulse tracks, scores and mails feedback",
    icon: <svg {...ICON_PROPS}><circle cx="9" cy="8" r="3" /><path d="M3 20c0-3.3 2.7-6 6-6s6 2.7 6 6" /><path d="M17 11l2 2 3-3" /></svg>,
  },
  {
    id: "gitshield", label: "GIT SHIELD", hint: "Security of every GitHub repository, behind your approval",
    icon: <svg {...ICON_PROPS}><path d="M12 3l8 3v6c0 4.5-3.2 8.2-8 9-4.8-.8-8-4.5-8-9V6l8-3Z" /><path d="M9 12l2 2 4-4" /></svg>,
  },
  {
    id: "trends", label: "Google Trends", hint: "What the world is searching right now",
    icon: <svg {...ICON_PROPS}><path d="M3 17l6-6 4 4 8-8" /><path d="M15 7h6v6" /></svg>,
  },
];

/** Microsoft-style left navigation: icon rail that expands to show names. */
export function SideNav({ page, onSelect, isAdmin = false }: { page: PageId; onSelect: (p: PageId) => void; isAdmin?: boolean }) {
  const [open, setOpen] = useState(() => {
    try { return localStorage.getItem("pra_nav_open") !== "0"; } catch { return true; }
  });
  const toggle = () => setOpen((o) => {
    try { localStorage.setItem("pra_nav_open", o ? "0" : "1"); } catch { /* storage may be blocked */ }
    return !o;
  });
  return (
    <nav aria-label="Apps" className={`${open ? "w-56" : "w-12"} flex shrink-0 flex-col border-r border-slate-800 bg-white transition-[width] duration-150`}>
      <button
        onClick={toggle}
        aria-label={open ? "Collapse navigation" : "Expand navigation"}
        aria-expanded={open}
        className="flex h-12 w-12 items-center justify-center text-slate-300 hover:bg-slate-950"
      >
        <svg {...ICON_PROPS}><path d="M4 6h16M4 12h16M4 18h16" /></svg>
      </button>
      <ul className="flex flex-col">
        {ITEMS.filter((it) => (it.id !== "claude" && it.id !== "vscode" && it.id !== "teamreview") || isAdmin).map((it) => {
          const active = page === it.id;
          return (
            <li key={it.id}>
              <button
                onClick={() => onSelect(it.id)}
                title={open ? it.hint : it.label}
                aria-current={active ? "page" : undefined}
                className={`relative flex h-11 w-full items-center gap-3 pl-3.5 pr-3 text-left text-sm ${
                  active ? "bg-sky-950 font-semibold text-sky-600" : "text-slate-300 hover:bg-slate-950"
                }`}
              >
                {active && <span className="absolute inset-y-2 left-0 w-[3px] rounded-r bg-sky-600" aria-hidden />}
                <span className="shrink-0">{it.icon}</span>
                {open && <span className="truncate">{it.label}</span>}
              </button>
            </li>
          );
        })}
      </ul>
      <button
        onClick={() => onSelect("sessions")}
        title="Every saved chat: search, pin, rename, delete"
        aria-current={page === "sessions" ? "page" : undefined}
        className={`relative mt-auto flex h-11 w-full items-center gap-3 border-t border-slate-800 pl-3.5 pr-3 text-left text-sm ${page === "sessions" ? "bg-sky-950 font-semibold text-sky-600" : "text-slate-300 hover:bg-slate-950"}`}
      >
        <span className="shrink-0"><svg {...ICON_PROPS}><path d="M12 8v4l3 2" /><path d="M3.1 12a9 9 0 1 0 2.6-6.4L3 8.5" /><path d="M3 4v4.5h4.5" /></svg></span>
        {open && <span className="truncate">All sessions</span>}
      </button>
    </nav>
  );
}
