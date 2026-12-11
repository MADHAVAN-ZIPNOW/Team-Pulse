import { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { api, type AskProgress, type AskScope } from "../lib/api";
import { useAsync } from "../hooks/useAsync";
import { ErrorState, MsLogo } from "./common";
import { ModelPicker } from "./ModelPicker";
import { VOICE_LANGS, useSpeechInput, useSpeechOutput, type VoiceLang } from "../hooks/useVoice";
import { ClaudeAccount } from "./ClaudeAccount";
import { AzAccount } from "./AzAccount";

interface Suggestion { title: string; text: string; icon: string }

const PR_SUGGESTIONS: Suggestion[] = [
  { icon: "🛡️", title: "Review this PR", text: "Review this pull request completely and tell me what is risky, with a verdict" },
  { icon: "🔍", title: "Security check", text: "Are there security issues in this PR?" },
  { icon: "🧪", title: "Missing tests", text: "What tests are missing in this PR?" },
  { icon: "💡", title: "Explain simply", text: "Explain the changes in this PR in simple terms" },
];
const REPO_SUGGESTIONS: Suggestion[] = [
  { icon: "🛡️", title: "Review latest PR", text: "Review the latest pull request completely and compare it with its branch. Tell me what is risky and give a verdict" },
  { icon: "🗂️", title: "Code structure", text: "Explain the structure of the latest code" },
  { icon: "🔀", title: "Active PRs", text: "What are the active pull requests about?" },
  { icon: "🖼️", title: "Screenshots", text: "Which work items have attachments or screenshots?" },
];
const PROJECT_SUGGESTIONS: Suggestion[] = [
  { icon: "✅", title: "Work in progress", text: "What tasks are in progress and who is working on them?" },
  { icon: "📋", title: "Open work items", text: "Summarize the open work items" },
  { icon: "📦", title: "Repositories", text: "Which repositories are in this project?" },
  { icon: "🖼️", title: "Screenshots", text: "Which work items have attachments or screenshots?" },
];
const MAX_LEN = 30000;

interface Msg { role: "user" | "assistant"; text: string; note?: string; asked?: string; source?: string | null }

export interface Session { id: string; title: string; pinned: boolean; renamed: boolean; updated: number; messages: Msg[]; source?: string | null; preview?: string }
const MAX_SESSIONS = 60;
export const SRC_ICON: Record<string, string> = { sheet: "📊", azure: "🔧", teampulse: "👥", checklist: "✅", tracker: "📝", general: "💬" };
/** A readable session name: the corrected question when Claude fixed it, else what was typed; first letter up, no trailing mark. */
function sessionTitle(m: Msg | undefined) {
  const raw = (m?.asked ?? m?.text ?? "New chat").split(String.fromCharCode(10)).filter((l) => !l.startsWith("📎")).join(" ").replace(/\s+/g, " ").trim().replace(/[?.!]+$/, "");
  const t = raw.charAt(0).toUpperCase() + raw.slice(1);
  return (t.length > 56 ? t.slice(0, 55) + "…" : t) || "New chat";
}
function sessionPreview(list: Msg[]) {
  const last = [...list].reverse().find((x) => x.role === "assistant");
  return last ? last.text.replace(/[#*_>`|-]+/g, " ").replace(/\s+/g, " ").trim().slice(0, 90) : "";
}
export function dayGroup(t: number) {
  const d = new Date(t), now = new Date(), start = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((start(now) - start(d)) / 86400000);
  return diff <= 0 ? "Today" : diff === 1 ? "Yesterday" : diff < 7 ? "Last 7 days" : "Earlier";
}
export const OPEN_SESSION_KEY = "pra_open_session";
const sessKey = (u: string) => `pra_sessions_v1:${u || "me"}`;
export function loadSessions(u: string): Session[] {
  try { const v = JSON.parse(localStorage.getItem(sessKey(u)) ?? "[]"); return Array.isArray(v) ? v : []; } catch { return []; }
}
export function saveSessions(u: string, list: Session[]) {
  const keep = [...list.filter((x) => x.pinned), ...list.filter((x) => !x.pinned)].slice(0, MAX_SESSIONS);
  try { localStorage.setItem(sessKey(u), JSON.stringify(keep.map((x) => ({ ...x, messages: x.messages.slice(-40).map((m) => ({ ...m, text: m.text.slice(0, 6000) })) })))); } catch { /* storage may be full or blocked */ }
}
/** Commands, links, ids and long, carefully written questions go straight through; everything else is understood first (typos, missing words, mixed languages). */
const COMMAND = /^(sheets?|go live|test mode|review|status|summary|manager|progress|short|guide|brief|connect|add|write|log|note|record|put|update|remove|disconnect|create|teampulse|team pulse)\b/i;
const SMALLTALK = /^(h+i+|he+y+|hel+o+|hai|yo|ok(ay)?|thanks?( you)?|thank u|thx|bye|good (morning|afternoon|evening|night)|vanakkam|nandri|yes|no|sure|cool|great|nice|test)[\s!.?]*$/i;

/** A statement that gives a value for a launch-checklist item ("Talkwise product name is Talkwise"): sent exactly as typed, never rewritten into a question. */
const CHECK_ITEM = /\b(product name|tagline|problem statement|target audience|product category|usp|unique selling|competitor|pricing|price|logo|brand colou?rs?|typography|fonts?|brand guidelines|app icon|mockups?|domain|product description|key features|benefits|screenshots?|demo video|explainer|pitch deck|faq|testimonials?|core features|cross-browser|bug testing|performance testing|security testing|accessibility|landing page|ssl|hosting|database|payment gateway|analytics|error monitoring|privacy policy|terms and conditions|refund policy|cookie policy|trademark|data protection|launch strategy|social media|launch announcement|email campaign|beta users|influencer|launch offer|production url)\b/i;
const CHECK_ASKING = /^\s*(what|which|who|how|why|when|where|is|are|do|does|can|could|show|list|tell|give|find|search|explain)\b/i;
const CHECK_STATES = /(\bis\b|\bare\b|\bwas\b|:|=|\bdone\b|\bready\b|\bfinali[sz]ed\b|\bcompleted?\b|\bset to\b|\bbought\b|\bcreated\b|\bnot needed\b)/i;
const looksLikeChecklist = (t: string) => !t.endsWith("?") && !CHECK_ASKING.test(t) && CHECK_ITEM.test(t) && CHECK_STATES.test(t);

function needsUnderstanding(q: string) {
  const t = q.trim();
  if (looksLikeChecklist(t)) return false;
  if (!t || t.startsWith("/") || COMMAND.test(t) || /https?:[/][/]/i.test(t) || /#?[0-9]{3,}/.test(t)) return false;
  if (SMALLTALK.test(t) || /checklist/i.test(t) || /^[A-Za-z][\w .-]{1,30}:\s/.test(t)) return false;
  return t.split(/\s+/).filter(Boolean).length <= 80;
}

function CopilotBadge({ size = 28 }: { size?: number }) {
  return (
    <span
      className="flex shrink-0 items-center justify-center rounded-full border border-slate-800 bg-white shadow-sm"
      style={{ width: size, height: size }}
      aria-hidden
    >
      <MsLogo size={Math.round(size * 0.5)} />
    </span>
  );
}

function ListenButton({ id, text, voice }: { id: string; text: string; voice: ReturnType<typeof useSpeechOutput> }) {
  if (!voice.supported) return null;
  const speaking = voice.speakingId === id;
  return (
    <button
      onClick={() => (speaking ? voice.stop() : voice.speak(id, text))}
      className="rounded-md px-2 py-1 text-xs text-slate-500 hover:bg-slate-950 hover:text-slate-200"
      aria-label={speaking ? "Stop reading" : "Read this answer aloud"}
    >
      {speaking ? "■ Stop" : "🔊 Listen"}
    </button>
  );
}

function MicIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      <rect x="9" y="2" width="6" height="12" rx="3" /><path d="M5 11a7 7 0 0 0 14 0M12 18v4" />
    </svg>
  );
}

function CopyButton({ text }: { text: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          setDone(true);
          setTimeout(() => setDone(false), 1500);
        } catch { /* clipboard may be blocked */ }
      }}
      className="rounded-md px-2 py-1 text-xs text-slate-500 hover:bg-slate-950 hover:text-slate-200"
    >
      {done ? "✓ Copied" : "Copy"}
    </button>
  );
}

/** Microsoft four-square logo whose squares light up one after another while Claude works. */
export function MsLoader({ size = 26 }: { size?: number }) {
  const colours = ["#f25022", "#7fba00", "#ffb900", "#00a4ef"]; // clockwise from top-left
  const place = ["top-0 left-0", "top-0 right-0", "bottom-0 right-0", "bottom-0 left-0"];
  return (
    <span className="relative inline-block" style={{ width: size, height: size }} aria-hidden>
      {colours.map((c, i) => (
        <span
          key={c}
          className={`ms-square absolute ${place[i]}`}
          style={{ background: c, width: size * 0.46, height: size * 0.46, animationDelay: `${i * 0.25}s` }}
        />
      ))}
    </span>
  );
}

function Thinking({ startedAt, question, progressId }: { startedAt: number; question: string; progressId: string }) {
  const [now, setNow] = useState(Date.now());
  const [prog, setProg] = useState<AskProgress | null>(null);
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  useEffect(() => {  // the REAL steps Claude is taking, read from the server every second
    let stop = false;
    const tick = async () => {
      try { const p = await api.askProgress(progressId); if (!stop) setProg(p); } catch { /* not started yet */ }
    };
    void tick();
    const t = setInterval(tick, 1000);
    return () => { stop = true; clearInterval(t); };
  }, [progressId]);
  const secs = Math.floor((now - startedAt) / 1000);
  const steps = prog?.steps ?? [];
  const shown = steps.slice(-7);
  const hidden = steps.length - shown.length;
  const allDone = steps.length > 0 && steps.every((x) => x.state !== "running");
  const topic = question.length > 70 ? `${question.slice(0, 69)}…` : question;
  return (
    <div className="flex gap-3" role="status">
      <span className="flex h-7 w-7 shrink-0 items-center justify-center"><MsLoader /></span>
      <div className="min-w-0 flex-1">
        <ul className="space-y-1 text-sm">
          <li className="text-slate-500"><span className="mr-2 inline-block w-3 text-center">{steps.length ? "✓" : "›"}</span>Working on: “{topic}”</li>
          {hidden > 0 && <li className="text-xs text-slate-600">… {hidden} earlier step{hidden > 1 ? "s" : ""} done</li>}
          {shown.map((st) => (
            <li key={st.id} className={st.state === "running" ? "font-medium text-slate-200" : st.state === "failed" ? "text-amber-600" : "text-slate-500"}>
              <span className="mr-2 inline-block w-3 text-center">{st.state === "running" ? "›" : st.state === "failed" ? "!" : "✓"}</span>
              {st.label}{st.state === "failed" ? " (could not do this, trying another way)" : ""}
              {st.state === "running" && <span className="ml-2 text-xs font-normal text-slate-600">{secs}s</span>}
            </li>
          ))}
          {(prog?.writing || (allDone && steps.length > 0)) && (
            <li className="font-medium text-slate-200"><span className="mr-2 inline-block w-3 text-center">›</span>{prog?.writing ? "Writing the answer…" : "Thinking about what it found…"}<span className="ml-2 text-xs font-normal text-slate-600">{secs}s</span></li>
          )}
          {steps.length === 0 && (
            <li className="font-medium text-slate-200"><span className="mr-2 inline-block w-3 text-center">›</span>Starting Claude…<span className="ml-2 text-xs font-normal text-slate-600">{secs}s</span></li>
          )}
        </ul>
        <div className="ms-bar mt-3 h-[3px] w-full max-w-xs overflow-hidden rounded-full bg-slate-800" aria-hidden />
        {secs > 20 && <p className="mt-2 text-xs text-slate-600">Big questions can take a few minutes. You can keep this page open.</p>}
      </div>
    </div>
  );
}

export function ChatPanel({ prId, scope, userName }: { prId: number | null; scope: AskScope | null; userName: string }) {
  const [messages, setMessages] = useState<Msg[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [startedAt, setStartedAt] = useState(0);
  const [progressId, setProgressId] = useState("");
  const [attached, setAttached] = useState<{ id: string; name: string }[]>([]);
  const [uploading, setUploading] = useState(false);
  const [upError, setUpError] = useState<string | null>(null);
  const fileBox = useRef<HTMLInputElement>(null);
  const [error, setError] = useState<string | null>(null);
  const [showAccounts, setShowAccounts] = useState(false);
  const [modelChoice, setModelChoice] = useState(() => { try { return localStorage.getItem("pra_model") ?? ""; } catch { return ""; } });
  const [voiceLang, setVoiceLang] = useState<VoiceLang>(() => {
    try { return localStorage.getItem("pra_voice_lang") === "ta-IN" ? "ta-IN" : "en-IN"; } catch { return "en-IN"; }
  });
  const [lastQuestion, setLastQuestion] = useState<string | null>(null);
  // a chat picked on the "All sessions" page opens straight away
  const picked = useRef<Session | null>((() => {
    try { const id = localStorage.getItem(OPEN_SESSION_KEY); localStorage.removeItem(OPEN_SESSION_KEY); return id ? loadSessions(userName).find((x) => x.id === id) ?? null : null; } catch { return null; }
  })());
  const [sessions, setSessions] = useState<Session[]>(() => loadSessions(userName));
  const [activeId, setActiveId] = useState<string | null>(picked.current?.id ?? null);
  const [showHistory, setShowHistory] = useState(false);
  const [histFilter, setHistFilter] = useState("");
  const [renaming, setRenaming] = useState<{ id: string; text: string } | null>(null);
  const [ask, setAsk] = useState<{ typed: string; options: string[] | null; own: string; source: string | null; history: { role: "user" | "assistant"; text: string }[] } | null>(null);
  const [checking, setChecking] = useState(false);
  const bottom = useRef<HTMLDivElement>(null);
  const box = useRef<HTMLTextAreaElement>(null);

  // A new PR starts a fresh conversation.
  useEffect(() => {
    if (picked.current) { const x = picked.current; picked.current = null; setMessages(x.messages); setActiveId(x.id); return; }
    setMessages([]);
    setActiveId(null);
    setError(null);
    setInput("");
    setAttached([]);
  }, [prId, scope?.organization, scope?.project, scope?.repository]);

  // every conversation is saved as a session (this browser only), so it can be reopened, pinned, renamed or deleted
  useEffect(() => {
    if (messages.length === 0 || busy) return;
    setSessions((list) => {
      const id = activeId ?? crypto.randomUUID();
      if (!activeId) setActiveId(id);
      const firstMsg = messages.find((m) => m.role === "user");
      const old = list.find((x) => x.id === id);
      const next: Session = { id, title: old?.renamed ? old.title : sessionTitle(firstMsg), pinned: old?.pinned ?? false, renamed: old?.renamed ?? false, updated: Date.now(), messages,
                              source: messages.find((m) => m.source)?.source ?? null, preview: sessionPreview(messages) };
      const out = [next, ...list.filter((x) => x.id !== id)];
      saveSessions(userName, out);
      return out;
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [messages, busy]);

  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, busy]);

  useEffect(() => {  // grow the box with the text, up to about 6 lines
    const el = box.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 150)}px`;
  }, [input]);

  const claude = useAsync(() => api.claudeStatus(), []);
  const modelList = useAsync(() => api.claudeModels(), []);
  const model = modelList.data?.models.some((m) => m.id === modelChoice) ? modelChoice : modelList.data?.default ?? "";
  const mic = useSpeechInput(voiceLang, setInput);
  const voice = useSpeechOutput(voiceLang);
  const pickModel = (id: string) => { setModelChoice(id); try { localStorage.setItem("pra_model", id); } catch { /* storage may be blocked */ } };
  const pickLang = (l: VoiceLang) => { setVoiceLang(l); try { localStorage.setItem("pra_voice_lang", l); } catch { /* storage may be blocked */ } };
  const az = useAsync(() => api.azStatus(), []);
  const needsToken = !!claude.data?.required && claude.data.source === "own" && !claude.data.hasToken;
  const disabled = scope === null || busy || needsToken;
  const suggestions = prId !== null ? PR_SUGGESTIONS : scope?.repository ? REPO_SUGGESTIONS : PROJECT_SUGGESTIONS;
  const target = prId !== null ? `PR #${prId}` : scope?.repository ? scope.repository : scope ? (scope.project ?? scope.organization) : null;
  const firstName = (userName || "there").split(/[ .@]/)[0];

  async function attach(list: FileList | null) {
    if (!list?.length) return;
    setUpError(null);
    setUploading(true);
    try {
      for (const f of Array.from(list).slice(0, 3 - attached.length)) {
        const r = await api.uploadFile(f);
        setAttached((a) => [...a, { id: r.id, name: r.name }].slice(0, 3));
      }
    } catch (e) {
      setUpError(e instanceof Error ? e.message : "Upload failed.");
    } finally {
      setUploading(false);
      if (fileBox.current) fileBox.current.value = "";
    }
  }

  function newChat() { setMessages([]); setActiveId(null); setError(null); setShowHistory(false); }
  function openSession(x: Session) { setMessages(x.messages); setActiveId(x.id); setError(null); setShowHistory(false); }
  function patchSession(id: string, f: (x: Session) => Session) {
    setSessions((l) => { const out = l.map((x) => (x.id === id ? f(x) : x)); saveSessions(userName, out); return out; });
  }
  function removeSession(x: Session) {
    if (!window.confirm(`Delete "${x.title}"? This cannot be undone.`)) return;
    setSessions((l) => { const out = l.filter((y) => y.id !== x.id); saveSessions(userName, out); return out; });
    if (x.id === activeId) newChat();
  }
  function commitRename() {
    if (!renaming) return;
    const title = renaming.text.trim().slice(0, 60);
    if (title) patchSession(renaming.id, (x) => ({ ...x, title, renamed: true }));
    setRenaming(null);
  }
  const tagLast = (patch: Partial<Msg>) => setMessages((m) => m.map((x, k) => (k === m.length - 1 && x.role === "user" ? { ...x, ...patch } : x)));
  /** Understand first: fix typos and names, pick where to look, and when Claude is in doubt let the person choose from three rewrites or write the real question.
   *  The message shows in the chat at once and the box is cleared, so it is clear the question was sent. */
  async function submit(question: string) {
    const q = question.trim();
    if (!q || !scope || busy || checking) return;
    // right after a checklist proposal or write, a statement is a change to it: send it exactly as typed (no rewrite)
    const lastA = [...messages].reverse().find((x) => x.role === "assistant");
    const inChecklist = !!lastA && /I wrote this|Launch Checklist/.test(lastA.text) && !q.endsWith("?");
    if (inChecklist || !needsUnderstanding(q)) { void send(q); return; }
    const history = messages.slice(-10).map((x) => ({ role: x.role, text: x.text.slice(0, 2500) }));
    const clip = attached.length ? `${attached.map((a) => `📎 ${a.name}`).join(String.fromCharCode(10))}${String.fromCharCode(10)}` : "";
    setMessages((m) => [...m, { role: "user", text: clip + q }]);
    setInput("");
    setError(null);
    setChecking(true);
    try {
      const r = await api.clarify(q, scope.project, scope.repository, history.slice(-6));
      if (r.status === "doubt" && r.options.length >= 2) { setAsk({ typed: q, options: r.options, own: q, source: r.source, history }); return; }
      const asked = r.question && r.question !== q ? r.question : undefined;
      tagLast({ asked, source: r.source });
      void send(q, false, { asked, source: r.source, history });
    } catch { void send(q, false, { history }); } finally { setChecking(false); }
  }
  function choose(text: string) {
    if (!ask) return;
    const { source, history } = ask;
    setAsk(null);
    tagLast({ asked: text, source });
    void send(text, false, { asked: text, source, history });
  }
  function cancelAsk() {  // closed the popup: the question is taken back into the box
    if (!ask) return;
    setMessages((m) => m.slice(0, -1));
    setInput(ask.typed);
    setAsk(null);
  }

  async function send(question: string, addUserMessage = true, opts?: { asked?: string; source?: string | null; history?: { role: "user" | "assistant"; text: string }[] }) {
    const q = question.trim();
    if (!q || !scope || busy) return;
    setError(null);
    setLastQuestion(q);
    const clip = attached.length ? `${attached.map((a) => `📎 ${a.name}`).join("\n")}\n` : "";
    if (addUserMessage) setMessages((m) => [...m, { role: "user", text: clip + q, asked: opts?.asked, source: opts?.source }]);
    setInput("");
    mic.stop();
    voice.stop();
    const pid = crypto.randomUUID();
    setProgressId(pid);
    setStartedAt(Date.now());
    setBusy(true);
    try {
      const prior = addUserMessage ? messages : messages.slice(0, -1);
      const history = opts?.history ?? prior.slice(-10).map((x) => ({ role: x.role, text: x.text.slice(0, 2500) }));   // what was said so far
      const res = await api.ask(scope, prId, opts?.asked ?? q, model, pid, history, attached.map((a) => a.id), opts?.source);
      const note = res.contextTruncated
        ? `Analyzed ${res.filesAnalyzed} of ${res.filesTotal} changed files (some content was truncated).`
        : undefined;
      setMessages((m) => [...m, { role: "assistant", text: res.answer, note }]);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  }

  const empty = messages.length === 0 && !busy;

  return (
    <div className="relative flex h-[78vh] min-h-[420px] flex-col overflow-hidden lg:h-full rounded-2xl border border-slate-800 bg-white shadow-sm">
      {/* thin toolbar: who Claude works as, and a new-chat button */}
      <div className="flex flex-wrap items-center gap-2 border-b border-slate-800 bg-slate-950/60 px-4 py-2">
        <CopilotBadge size={22} />
        <span className="text-sm font-semibold text-slate-200">{target ? `Ask Claude · ${target}` : "Ask Claude"}</span>
        <div className="ml-auto flex items-center gap-2">
          <button onClick={() => setShowHistory((v) => !v)} aria-pressed={showHistory}
            className={`rounded-full border px-3 py-1 text-xs font-medium hover:bg-white ${showHistory ? "border-sky-500 text-sky-700" : "border-slate-700 text-slate-300"}`}>
            🕘 History{sessions.length ? ` (${sessions.length})` : ""}
          </button>
          <button onClick={newChat} className="rounded-full border border-slate-700 px-3 py-1 text-xs font-medium text-slate-300 hover:bg-white">+ New chat</button>
        </div>
      </div>
      {(claude.data?.required || az.data?.enabled) && (
        <div className="border-b border-slate-800 px-4 py-1.5">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-slate-500">
            {claude.data?.required && (
              <span>
                Claude: <strong className="text-slate-300">{claude.data.source === "own" ? "your own account" : `shared (${claude.data.source})`}</strong>{" "}
                {claude.data.hasToken || claude.data.source !== "own" ? <span className="text-emerald-400">✓ connected</span> : <span className="text-amber-400">not connected</span>}
              </span>
            )}
            {az.data?.enabled && az.data.signedIn && <span>Azure DevOps: <strong className="text-slate-300">as you</strong> ({az.data.user})</span>}
            <button onClick={() => setShowAccounts((v) => !v)} className="ml-auto text-sky-600 hover:underline">
              {showAccounts || needsToken ? "Hide settings" : "Account settings"}
            </button>
          </div>
          {(showAccounts || needsToken) && (
            <div className="mt-2 flex max-h-[40vh] flex-wrap items-start gap-2 overflow-y-auto pb-1">
              {claude.data?.required && <div className="min-w-0 flex-1 basis-80"><ClaudeAccount status={claude.data} onChanged={claude.reload} /></div>}
              {az.data?.enabled && <div className="min-w-0 flex-1 basis-80"><AzAccount status={az.data} onChanged={az.reload} /></div>}
            </div>
          )}
        </div>
      )}

      {showHistory && (
        <div className="absolute inset-y-0 left-0 z-20 flex w-72 max-w-[85%] flex-col border-r border-slate-800 bg-white shadow-xl">
          <div className="flex items-center justify-between border-b border-slate-800 px-3 py-2">
            <b className="text-sm text-slate-100">Chat history</b>
            <button onClick={() => setShowHistory(false)} aria-label="Close history" className="rounded px-2 text-slate-500 hover:bg-slate-950">×</button>
          </div>
          <input value={histFilter} onChange={(e) => setHistFilter(e.target.value)} placeholder="Search chats…" className="m-2 rounded-lg border border-slate-700 px-2 py-1.5 text-xs outline-none" />
          <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-2">
            {sessions.length === 0 && <p className="p-3 text-xs text-slate-500">No saved chats yet. Every conversation is saved here (in this browser) so you can come back to it.</p>}
            {(() => {
              const shown = [...sessions].filter((x) => (x.title + " " + (x.preview ?? "")).toLowerCase().includes(histFilter.toLowerCase()))
                .sort((a, b) => Number(b.pinned) - Number(a.pinned) || b.updated - a.updated);
              let lastGroup = "";
              return shown.map((x) => {
                const g = x.pinned ? "Pinned" : dayGroup(x.updated);
                const head = g !== lastGroup ? <div className="px-1 pb-1 pt-3 text-[10px] font-semibold uppercase tracking-wide text-slate-500">{g}</div> : null;
                lastGroup = g;
                const n = x.messages.filter((m) => m.role === "user").length;
                return (
                  <div key={x.id}>
                    {head}
                    <div className={`group mb-1.5 rounded-xl border px-2.5 py-2 ${x.id === activeId ? "border-sky-500 bg-slate-950 ring-1 ring-sky-500" : "border-slate-800 hover:border-slate-600 hover:bg-slate-950"}`}>
                      {renaming?.id === x.id ? (
                        <input autoFocus value={renaming.text} onChange={(e) => setRenaming({ id: x.id, text: e.target.value })} onBlur={commitRename}
                          onKeyDown={(e) => { if (e.key === "Enter") commitRename(); if (e.key === "Escape") setRenaming(null); }}
                          className="w-full rounded border border-sky-500 px-1.5 py-1 text-xs outline-none" />
                      ) : (
                        <button onClick={() => openSession(x)} className="flex w-full items-start gap-2 text-left" title={x.title}>
                          <span className="mt-0.5 text-sm" aria-hidden>{x.pinned ? "📌" : SRC_ICON[x.source ?? "general"] ?? "💬"}</span>
                          <span className="min-w-0 flex-1">
                            <span className="line-clamp-2 block break-words text-[13px] font-semibold leading-snug text-slate-100">{x.title}</span>
                            {x.preview && <span className="mt-0.5 line-clamp-2 block text-[11px] leading-snug text-slate-500">{x.preview}</span>}
                          </span>
                        </button>
                      )}
                      <div className="mt-1.5 flex items-center gap-1 text-[10px] text-slate-500">
                        <span>{new Date(x.updated).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })} · {n} question{n === 1 ? "" : "s"}</span>
                        <span className="ml-auto flex gap-1 opacity-60 group-hover:opacity-100">
                          <button onClick={() => patchSession(x.id, (y) => ({ ...y, pinned: !y.pinned }))} title={x.pinned ? "Unpin" : "Pin to the top"} className="rounded px-1.5 py-0.5 hover:bg-slate-800">{x.pinned ? "Unpin" : "Pin"}</button>
                          <button onClick={() => setRenaming({ id: x.id, text: x.title })} title="Rename" className="rounded px-1.5 py-0.5 hover:bg-slate-800">Rename</button>
                          <button onClick={() => removeSession(x)} title="Delete" className="rounded px-1.5 py-0.5 text-red-500 hover:bg-red-950/30">Delete</button>
                        </span>
                      </div>
                    </div>
                  </div>
                );
              });
            })()}
          </div>
        </div>
      )}
      {ask && (
        <div className="absolute inset-0 z-30 flex items-center justify-center bg-black/30 p-4" role="dialog" aria-modal="true" aria-label="What do you mean?">
          <div className="w-full max-w-xl rounded-2xl border border-slate-700 bg-white p-5 shadow-2xl">
            <div className="flex items-start justify-between gap-3">
              <div>
                <h3 className="text-base font-semibold text-slate-100">What do you mean?</h3>
                <p className="mt-0.5 text-xs text-slate-500">You wrote “{ask.typed}”. Pick the question you meant, or write it yourself.</p>
              </div>
              <button onClick={cancelAsk} aria-label="Close" className="rounded px-2 text-lg text-slate-500 hover:bg-slate-950">×</button>
            </div>
            {ask.options === null ? (
              <div className="mt-4 flex items-center gap-3 text-sm text-slate-500"><MsLoader size={20} />Finding what you could mean…</div>
            ) : (
              <div className="mt-3 space-y-2">
                {ask.options.map((o, i) => (
                  <button key={i} onClick={() => choose(o)} className="flex w-full items-start gap-3 rounded-xl border border-slate-700 px-3 py-2.5 text-left text-sm text-slate-100 hover:border-sky-500 hover:bg-sky-950/20">
                    <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-sky-600 text-[11px] font-semibold text-white">{i + 1}</span>{o}
                  </button>
                ))}
                <div className="rounded-xl border border-slate-700 px-3 py-2.5">
                  <div className="mb-1.5 flex items-center gap-3 text-sm font-medium text-slate-100">
                    <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-slate-600 text-[11px] font-semibold text-white">{ask.options.length + 1}</span>None of these - I will write my question
                  </div>
                  <textarea value={ask.own} onChange={(e) => setAsk({ ...ask, own: e.target.value })} rows={2} maxLength={MAX_LEN} placeholder="Write your actual question here…"
                    className="w-full resize-none rounded-lg border border-slate-700 px-2 py-1.5 text-sm outline-none focus:border-sky-500" />
                  <div className="mt-2 text-right"><button disabled={!ask.own.trim()} onClick={() => choose(ask.own)} className="rounded-full bg-sky-600 px-4 py-1.5 text-xs font-semibold text-white hover:bg-sky-500 disabled:opacity-50">Send my question</button></div>
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      <div className="flex-1 overflow-y-auto" aria-live="polite">
        <div className="mx-auto w-full max-w-3xl px-4 py-6">
          {empty && (
            <div className="pt-6 text-center sm:pt-12">
              <div className="mx-auto mb-4 flex justify-center"><CopilotBadge size={56} /></div>
              <h2 className="text-3xl font-semibold text-slate-100">
                Hello, {firstName}
              </h2>
              <p className="mt-2 text-base text-slate-500">
                {scope === null
                  ? "Connecting…"
                  : "How can I help with your Azure DevOps today?"}
              </p>
              {scope !== null && (
                <div className="mt-8 grid gap-3 text-left sm:grid-cols-2">
                  {suggestions.map((s) => (
                    <button
                      key={s.title}
                      disabled={disabled}
                      onClick={() => send(s.text)}
                      className="group h-full rounded-xl border border-slate-800 bg-white p-4 text-left shadow-sm transition hover:border-slate-600 hover:shadow-md disabled:opacity-40"
                    >
                      <span className="text-xl" aria-hidden>{s.icon}</span>
                      <p className="mt-2 text-sm font-semibold text-slate-100">{s.title}</p>
                      <p className="mt-0.5 line-clamp-2 text-xs text-slate-500">{s.text}</p>
                    </button>
                  ))}
                </div>
              )}
              {needsToken && <p className="mt-6 text-sm text-amber-400">Connect your Claude account (top right) to start.</p>}
            </div>
          )}

          <div className="space-y-6">
            {messages.map((m, i) =>
              m.role === "user" ? (
                <div key={i} className="flex justify-end">
                  <div className="max-w-[85%] whitespace-pre-wrap rounded-2xl rounded-br-md bg-sky-900 px-4 py-2.5 text-sm text-slate-100">
                    {m.text}
                  </div>
                </div>
              ) : (
                <div key={i} className="flex gap-3">
                  <CopilotBadge />
                  <div className="min-w-0 flex-1">
                    <div className="prose prose-sm max-w-none text-slate-200 prose-headings:mb-2 prose-headings:mt-5 prose-headings:font-semibold prose-p:leading-relaxed prose-pre:rounded-lg prose-pre:bg-slate-950 prose-pre:text-slate-200 prose-code:before:content-none prose-code:after:content-none prose-table:text-xs">
                      <ReactMarkdown remarkPlugins={[remarkGfm]}>{m.text}</ReactMarkdown>
                    </div>
                    {m.note && <p className="mt-2 text-xs text-amber-400">{m.note}</p>}
                    <div className="mt-2 flex items-center gap-1 border-t border-slate-800 pt-1.5">
                      <CopyButton text={m.text} />
                      <ListenButton id={String(i)} text={m.text} voice={voice} />
                      <span className="ml-auto text-[11px] text-slate-600">AI-generated. Check important findings before acting.</span>
                    </div>
                  </div>
                </div>
              ),
            )}
            {checking && !ask && <div className="flex items-center gap-2 text-xs text-slate-500"><MsLoader size={16} />Understanding your question…</div>}
            {busy && <Thinking startedAt={startedAt} question={lastQuestion ?? ""} progressId={progressId} />}
            {error && (
              <div className="space-y-2">
                <ErrorState message={error} onRetry={lastQuestion ? () => send(lastQuestion, false) : undefined} />
                {/limit/i.test(error) && claude.data?.required && (
                  <p className="text-xs text-amber-400">Usage limit reached. Use the <strong>Claude account</strong> switch above to pick another account, then retry.</p>
                )}
              </div>
            )}
            <div ref={bottom} />
          </div>
        </div>
      </div>

      {/* composer */}
      <div className="border-t border-slate-800 bg-white px-4 pb-3 pt-3">
        <form
          className="mx-auto w-full max-w-3xl"
          onSubmit={(e) => {
            e.preventDefault();
            void submit(input);
          }}
        >
          {(attached.length > 0 || upError) && (
            <div className="mb-2 flex flex-wrap items-center gap-2">
              {attached.map((a) => (
                <span key={a.id} className="flex items-center gap-1 rounded-full border border-slate-700 bg-slate-950 py-0.5 pl-2.5 pr-1 text-xs text-slate-200">
                  📎 <span className="max-w-[220px] truncate" title={a.name}>{a.name}</span>
                  <button type="button" aria-label={`Remove ${a.name}`} onClick={() => setAttached((l) => l.filter((x) => x.id !== a.id))} className="flex h-5 w-5 items-center justify-center rounded-full text-slate-500 hover:bg-slate-800">×</button>
                </span>
              ))}
              {attached.length > 0 && <span className="text-[11px] text-slate-500">Say what to make, e.g. “create a Sprint 5 report like this”</span>}
              {upError && <span role="alert" className="text-xs text-red-400">{upError}</span>}
            </div>
          )}
          <div className="flex items-end gap-2 rounded-2xl border border-slate-700 bg-white px-3 py-2 shadow-sm transition focus-within:border-slate-500 focus-within:shadow-md">
            <input ref={fileBox} type="file" multiple hidden accept=".pptx,.docx,.xlsx,.pdf,.csv,.txt,.md,.json,.png,.jpg,.jpeg" onChange={(e) => void attach(e.target.files)} />
            <button
              type="button"
              disabled={disabled || uploading || attached.length >= 3}
              onClick={() => fileBox.current?.click()}
              aria-label="Attach a file"
              title={attached.length >= 3 ? "Up to 3 files" : "Attach a file (PowerPoint, Word, Excel, PDF, CSV, image) — then say what to create from it"}
              className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-slate-700 text-slate-400 transition hover:bg-slate-950 disabled:opacity-40"
            >
              {uploading ? <span className="text-[10px]">…</span> : (
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="M21.4 11.1l-9.2 9.2a6 6 0 0 1-8.5-8.5l9.2-9.2a4 4 0 0 1 5.7 5.7l-9.2 9.2a2 2 0 0 1-2.8-2.8l8.5-8.5" /></svg>
              )}
            </button>
            <textarea
              ref={box}
              value={input}
              maxLength={MAX_LEN}
              rows={1}
              disabled={disabled}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  void submit(input);
                }
              }}
              placeholder={needsToken ? "Connect your Claude account first" : `Message Claude about ${target}…`}
              className="no-ring max-h-[150px] min-h-[28px] flex-1 resize-none bg-transparent py-1 text-sm text-slate-100 outline-none placeholder:text-slate-500 disabled:opacity-50"
            />
            {mic.supported && (
              <button
                type="button"
                disabled={disabled}
                onClick={() => (mic.listening ? mic.stop() : mic.start(input))}
                aria-label={mic.listening ? "Stop voice input" : "Speak your question"}
                title={mic.listening ? "Stop" : `Speak your question (${voiceLang === "ta-IN" ? "Tamil" : "English"})`}
                className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-full border transition disabled:opacity-40 ${
                  mic.listening ? "mic-live border-red-400 bg-red-950 text-red-400" : "border-slate-700 text-slate-400 hover:bg-slate-950"
                }`}
              >
                <MicIcon />
              </button>
            )}
            <button
              type="submit"
              disabled={disabled || !input.trim()}
              aria-label="Send"
              className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-sky-600 text-white transition hover:bg-sky-500 disabled:bg-slate-700 disabled:opacity-60"
            >
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
                <path d="M12 19V5M5 12l7-7 7 7" />
              </svg>
            </button>
          </div>
          <div className="mt-2 flex flex-wrap items-center gap-2">
            {modelList.data && <ModelPicker models={modelList.data.models} value={model} onChange={pickModel} disabled={busy} />}
            {(mic.supported || voice.supported) && (
              <div className="flex h-8 items-center overflow-hidden rounded-full border border-slate-700 text-xs" role="group" aria-label="Voice language">
                {VOICE_LANGS.map((l) => (
                  <button
                    key={l.id}
                    type="button"
                    onClick={() => pickLang(l.id)}
                    aria-pressed={voiceLang === l.id}
                    title={`Voice language: ${l.label}`}
                    className={`px-2.5 py-1 ${voiceLang === l.id ? "bg-sky-900 font-medium text-slate-100" : "text-slate-500 hover:bg-slate-950"}`}
                  >
                    {l.label}
                  </button>
                ))}
              </div>
            )}
            <span className="ml-auto text-[11px] text-slate-600">
              {mic.listening ? "Listening… speak now" : `Enter to send · Shift+Enter for a new line${input.length > MAX_LEN * 0.8 ? ` · ${input.length}/${MAX_LEN}` : ""}`}
            </span>
          </div>
          {mic.error && <p className="mt-1 text-xs text-red-400" role="alert">{mic.error}</p>}
        </form>
      </div>
    </div>
  );
}
