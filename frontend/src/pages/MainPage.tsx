import { useEffect, useState } from "react";
import { api, DEFAULT_ORG, type AskScope, type User } from "../lib/api";
import { Header } from "../components/Header";
import { ChatPanel } from "../components/ChatPanel";
import { SideNav, type PageId } from "../components/SideNav";
import { TrendsPage } from "./TrendsPage";
import { RadarPage } from "./RadarPage";
import { useAsync } from "../hooks/useAsync";
import { MeetingsPage } from "./MeetingsPage";
import { AutomationPage } from "./AutomationPage";
import { MicroPage } from "./MicroPage";
import { ClaudeDashboardPage } from "./ClaudeDashboardPage";
import { VscodeUsagePage } from "./VscodeUsagePage";
import { TeamReviewPage } from "./TeamReviewPage";
import { GitShieldPage } from "./GitShieldPage";
import { SessionsPage } from "./SessionsPage";
import { SalesPage } from "./SalesPage";
import { OPEN_SESSION_KEY } from "../components/ChatPanel";

export function MainPage({ user, onLogout }: { user: User; onLogout: () => void }) {
  const [page, setPage] = useState<PageId>(() => (window.location.hash === "#/trends" ? "trends" : window.location.hash === "#/meetings" ? "meetings" : window.location.hash === "#/radar" ? "radar" : window.location.hash === "#/automation" ? "automation" : window.location.hash === "#/micro" ? "micro" : window.location.hash === "#/claude" ? "claude" : window.location.hash === "#/vscode" ? "vscode" : window.location.hash === "#/teamreview" ? "teamreview" : window.location.hash === "#/gitshield" ? "gitshield" : window.location.hash === "#/sessions" ? "sessions" : window.location.hash === "#/sales" ? "sales" : "assistant"));
  const selectPage = (p: PageId) => {
    setPage(p);
    window.history.replaceState(null, "", p === "trends" ? "#/trends" : p === "meetings" ? "#/meetings" : p === "radar" ? "#/radar" : p === "automation" ? "#/automation" : p === "micro" ? "#/micro" : p === "claude" ? "#/claude" : p === "vscode" ? "#/vscode" : p === "teamreview" ? "#/teamreview" : p === "gitshield" ? "#/gitshield" : p === "sessions" ? "#/sessions" : p === "sales" ? "#/sales" : "#/");
  };
  // The Claude Monitor dashboard is for admins only (ADMIN_EMAILS on the server).
  const claudeStatus = useAsync(() => api.claudeStatus(), []);
  const isAdmin = claudeStatus.data?.isAdmin === true;
  useEffect(() => {
    if ((page === "claude" || page === "vscode" || page === "teamreview") && claudeStatus.data && !isAdmin) selectPage("assistant");
  }, [page, claudeStatus.data, isAdmin]);
  const [view, setView] = useState<"chat">("chat");
  const [welcome, setWelcome] = useState(() => {
    try {
      const fresh = sessionStorage.getItem("justSignedIn") === "1";
      sessionStorage.removeItem("justSignedIn");
      return fresh;
    } catch {
      return false;
    }
  });

  useEffect(() => {
    if (!welcome) return;
    const t = setTimeout(() => setWelcome(false), 8000);
    return () => clearTimeout(t);
  }, [welcome]);

  const scope: AskScope = { organization: DEFAULT_ORG };

  return (
    <div className="flex h-dvh flex-col overflow-hidden">
      <Header user={user} onLogout={onLogout} />
      {welcome && (
        <div role="status" className="mx-4 mt-2 flex shrink-0 items-center justify-between gap-3 rounded border border-emerald-400/40 bg-emerald-950 px-4 py-2 text-sm text-emerald-300">
          <span>✓ Signed in as <strong>{user.email ?? user.name}</strong>. Claude can now work in your Azure DevOps with your own access.</span>
          <button onClick={() => setWelcome(false)} className="text-xs underline">Dismiss</button>
        </div>
      )}
      <div className="flex min-h-0 flex-1">
        <SideNav page={page} onSelect={selectPage} isAdmin={isAdmin} />
        {page === "teamreview" ? (!isAdmin ? <main className="flex-1" /> :
          <main className="min-h-0 min-w-0 flex-1 overflow-hidden"><TeamReviewPage /></main>
        ) : page === "vscode" ? (!isAdmin ? <main className="flex-1" /> :
          <main className="min-h-0 min-w-0 flex-1 overflow-hidden"><VscodeUsagePage /></main>
        ) : page === "claude" ? (!isAdmin ? <main className="flex-1" /> :
          <main className="min-h-0 min-w-0 flex-1 overflow-hidden"><ClaudeDashboardPage /></main>
        ) : page === "sessions" ? (
          <main className="min-h-0 min-w-0 flex-1 overflow-hidden"><SessionsPage userName={user.name} onOpen={(id) => { try { localStorage.setItem(OPEN_SESSION_KEY, id); } catch { /* storage may be blocked */ } selectPage("assistant"); }} /></main>
        ) : page === "automation" ? (
          <main className="min-h-0 min-w-0 flex-1 overflow-hidden"><AutomationPage /></main>
        ) : page === "micro" ? (
          <main className="min-h-0 min-w-0 flex-1 overflow-hidden"><MicroPage /></main>
        ) : page === "gitshield" ? (
          <main className="min-h-0 min-w-0 flex-1 overflow-hidden"><GitShieldPage /></main>
        ) : page === "sales" ? (
          <main className="min-h-0 min-w-0 flex-1 overflow-hidden"><SalesPage onOpenChat={() => selectPage("assistant")} /></main>
        ) : page === "radar" ? (
          <main className="min-h-0 min-w-0 flex-1 overflow-hidden"><RadarPage /></main>
        ) : page === "trends" ? (
          <main className="min-h-0 min-w-0 flex-1 overflow-hidden"><TrendsPage /></main>
        ) : page === "meetings" ? (
          <main className="min-h-0 min-w-0 flex-1 overflow-hidden"><MeetingsPage /></main>
        ) : (
      <main className="mx-auto grid min-h-0 min-w-0 w-full max-w-[1800px] flex-1 gap-4 p-4">
        <section className="flex min-h-0 min-w-0 flex-col gap-3">
          <nav className="flex shrink-0 gap-1 overflow-x-auto border-b border-slate-800" role="tablist">
            {[{ id: "chat" as const, label: "Chat" }].map((t) => (
              <button
                key={t.id}
                role="tab"
                aria-selected={view === t.id}
                onClick={() => setView(t.id)}
                className={`whitespace-nowrap px-4 py-2 text-sm font-semibold ${
                  view === t.id ? "border-b-2 border-sky-600 text-sky-600" : "text-slate-400 hover:text-slate-200"
                }`}
              >
                {t.label}
              </button>
            ))}
          </nav>
          {/* Chat stays mounted so the conversation survives switching tabs. */}
          <div className="min-h-0 flex-1" >
            <ChatPanel
              userName={user.name}
              prId={null}
              scope={scope}
            />
          </div>
        </section>
      </main>
        )}
      </div>
    </div>
  );
}
