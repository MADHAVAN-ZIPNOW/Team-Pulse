import { useCallback, useEffect, useRef, useState } from "react";
import { api, type RadarControlState } from "../lib/api";

const hourLabel = (h: number) => `${h % 12 === 0 ? 12 : h % 12}:00 ${h < 12 ? "AM" : "PM"}`;
const SLOT = ["Morning", "Afternoon", "Night"];
const MAX_BYTES = 4 * 1024 * 1024;

function readAsBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result).split(",")[1] ?? "");
    r.onerror = () => reject(new Error("That picture could not be read."));
    r.readAsDataURL(file);
  });
}

const input = "rounded border border-slate-700 bg-slate-900 px-2 py-1.5 text-sm text-slate-100 outline-none focus:border-sky-500 disabled:opacity-60";
const btn = "rounded bg-sky-600 px-4 py-1.5 text-sm font-semibold text-white hover:bg-sky-500 disabled:opacity-50";
const btnGhost = "rounded border border-slate-700 px-3 py-1.5 text-sm text-slate-200 hover:bg-slate-950 disabled:opacity-50";

/** The radar's control panel: when the e-mail goes, to whom, in which language, and what kinds of problem to look for. Saved on the server until somebody changes it. */
export function RadarControlPanel({ onClose }: { onClose: () => void }) {
  const [c, setC] = useState<RadarControlState | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [hours, setHours] = useState<number[]>([8, 14, 20]);
  const [mails, setMails] = useState("");
  const [mailOn, setMailOn] = useState(true);
  const [language, setLanguage] = useState("English");
  const [dirty, setDirty] = useState(false);
  const dirtyRef = useRef(false);
  dirtyRef.current = dirty;
  const [busy, setBusy] = useState(false);

  const [kindName, setKindName] = useState("");
  const [kindText, setKindText] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [adding, setAdding] = useState(false);

  const load = useCallback(async () => {
    try {
      const s = await api.radarControl();
      setC(s);
      if (!dirtyRef.current) {
        setHours(s.hours);
        setMails(s.mailTo.join("\n"));
        setMailOn(s.mailOn);
        setLanguage(s.language);
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not load the settings.");
    }
  }, []);

  useEffect(() => {
    void load();
    const t = setInterval(() => void load(), 5000);
    return () => clearInterval(t);
  }, [load]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const admin = c?.isAdmin ?? false;

  const save = async () => {
    setBusy(true); setErr(null); setNote(null);
    try {
      const mail_to = mails.split(/[\s,;]+/).map((x) => x.trim()).filter(Boolean);
      const s = await api.radarControlSave({ hours, mail_to, mail_on: mailOn, language });
      setC(s); setDirty(false); setNote("Saved. The radar keeps these settings until you change them.");
    } catch (e) { setErr(e instanceof Error ? e.message : "Could not save."); }
    setBusy(false);
  };

  const addKind = async () => {
    if (adding || (kindText.trim().length < 3 && !file)) return;
    setAdding(true); setErr(null); setNote(null);
    try {
      if (file && file.size > MAX_BYTES) throw new Error("That picture is too big. Use one under 4 MB.");
      const image_b64 = file ? await readAsBase64(file) : "";
      await api.radarKindAdd({ name: kindName.trim(), text: kindText.trim(), image_b64, mime: file?.type ?? "" });
      setKindName(""); setKindText(""); setFile(null);
      setNote("Claude is reading your example. The new kind appears below in a minute.");
      void load();
    } catch (e) { setErr(e instanceof Error ? e.message : "Could not add that."); }
    setAdding(false);
  };

  const remove = async (id: string) => {
    setErr(null);
    try { await api.radarKindDelete(id); void load(); } catch (e) { setErr(e instanceof Error ? e.message : "Could not delete."); }
  };

  const runNow = async () => {
    if (!window.confirm("Run the radar now for the current slot and e-mail the report now? It takes a few minutes.")) return;
    setErr(null); setNote(null);
    try { await api.radarRun(); setNote("Started. The report appears on the page and is e-mailed in a few minutes."); } catch (e) { setErr(e instanceof Error ? e.message : "Could not start."); }
  };

  const testMail = async () => {
    setErr(null); setNote("Sending the test e-mail…");
    try { const r = await api.radarTestMail(); setNote(`Test e-mail sent to ${r.sentTo} ${r.sentTo === 1 ? "person" : "people"}. Check the inbox (and Junk) in a minute.`); } catch (e) { setNote(null); setErr(e instanceof Error ? e.message : "Could not send."); }
  };

  const [tab, setTab] = useState<"email" | "add" | "list">("email");
  const [idx, setIdx] = useState(0);
  const [part, setPart] = useState<"happened" | "affected" | "app" | "search">("happened");
  const setHour = (i: number, v: number) => { setHours(hours.map((h, j) => (j === i ? v : h))); setDirty(true); };
  const ordered = hours[0] < hours[1] && hours[1] < hours[2];
  const running = (c?.jobs ?? []).filter((j) => j.status === "running");
  const failed = (c?.jobs ?? []).filter((j) => j.status === "error");
  const kinds = c?.kinds ?? [];
  const at = Math.min(idx, Math.max(0, kinds.length - 1));
  const k = kinds[at];
  const tabBtn = (id: "email" | "add" | "list", label: string) => (
    <button key={id} onClick={() => setTab(id)} role="tab" aria-selected={tab === id}
      className={`border-b-2 px-4 py-2 text-sm font-semibold ${tab === id ? "border-sky-500 text-slate-100" : "border-transparent text-slate-500 hover:text-slate-300"}`}>{label}</button>
  );
  const partBtn = (id: typeof part, label: string) => (
    <button key={id} onClick={() => setPart(id)}
      className={`rounded-full px-3 py-1 text-[13px] ${part === id ? "bg-sky-600 font-semibold text-white" : "border border-slate-700 text-slate-300 hover:bg-slate-950"}`}>{label}</button>
  );
  const partText = !k ? "" : part === "happened" ? (k.incident || k.pattern) : part === "affected" ? (k.affected || "Not recorded. Upload the example again to fill this.") : part === "app" ? (k.app_plan || k.app || "Not recorded. Upload the example again to fill this.") : `${k.pattern}${k.where ? `\n\nFound in: ${k.where}` : ""}`;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-3" role="dialog" aria-modal="true" aria-label="Radar control" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="flex h-[min(92vh,700px)] w-full max-w-4xl flex-col overflow-hidden rounded-lg border border-slate-800 bg-white shadow-xl">
        <div className="flex items-center gap-3 border-b border-slate-800 px-4 py-2.5">
          <h2 className="text-lg font-semibold text-slate-100">Radar control</h2>
          <span className="hidden text-[12px] text-slate-500 sm:inline">Set once. It stays until you change it.</span>
          <button onClick={onClose} className="ml-auto rounded px-2 py-1 text-slate-400 hover:bg-slate-950" aria-label="Close">✕</button>
        </div>

        <div className="flex border-b border-slate-800 px-2" role="tablist">
          {tabBtn("email", "E-mail and times")}
          {tabBtn("add", running.length ? "Add an example ⏳" : "Add an example")}
          {tabBtn("list", `Watch list (${kinds.length})`)}
        </div>

        {(err || note || (c && (c.storage === "files" || !admin || c.missed.length > 0))) && (
          <div className="space-y-1 px-4 pt-2 text-[13px]">
            {err && <p role="alert" className="rounded bg-red-950 px-3 py-1.5 text-red-200">{err}</p>}
            {note && <p role="status" className="rounded bg-emerald-950 px-3 py-1.5 text-emerald-300">{note}</p>}
            {c && c.storage === "files" && <p className="rounded bg-amber-950 px-3 py-1.5 text-amber-300">Settings are kept on this server&apos;s disk, which is wiped when it restarts. Ask the owner to connect the database (DATABASE_URL).</p>}
            {c && !admin && <p className="rounded bg-slate-900 px-3 py-1.5 text-slate-400">You can look at the settings. Only an admin can change them.</p>}
            {c && c.missed.length > 0 && <p className="rounded bg-amber-950 px-3 py-1.5 text-amber-300">No report was made for: {c.missed.map((m) => `${m.slice(0, 10)} ${m.slice(11)}`).join(", ")} (server asleep or run failed; skipped instead of sending old news).</p>}
          </div>
        )}

        <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3 text-slate-200">
          {!c && !err && <p className="text-sm text-slate-500">Loading…</p>}

          {c && tab === "email" && (
            <div className="space-y-3">
              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={mailOn} disabled={!admin} onChange={(e) => { setMailOn(e.target.checked); setDirty(true); }} />
                Send the radar report by e-mail
              </label>
              {!c.mailReady && <p className="text-[12px] text-amber-300">No sending mailbox is set on the server (RADAR_MAIL_FROM), so nothing can be e-mailed yet.</p>}
              <div className="grid gap-3 sm:grid-cols-3">
                {SLOT.map((name, i) => (
                  <label key={name} className="text-[13px] text-slate-400">
                    {name} e-mail at
                    <select value={hours[i]} disabled={!admin} onChange={(e) => setHour(i, Number(e.target.value))} className={`mt-1 block w-full ${input}`}>
                      {Array.from({ length: 24 }, (_, h) => <option key={h} value={h}>{hourLabel(h)}</option>)}
                    </select>
                  </label>
                ))}
              </div>
              <p className={`text-[12px] ${ordered ? "text-slate-500" : "text-red-300"}`}>
                {ordered ? `Times are in ${c.timezone}. Claude starts about 20 minutes earlier, so the e-mail arrives at the set time.` : "The morning time must be before the afternoon, and the afternoon before the night."}
              </p>
              <div className="grid gap-3 sm:grid-cols-[2fr_1fr]">
                <label className="block text-[13px] text-slate-400">
                  Who gets the e-mail (one address per line)
                  <textarea value={mails} disabled={!admin} onChange={(e) => { setMails(e.target.value); setDirty(true); }} rows={4} className={`mt-1 block w-full ${input}`} placeholder="name@company.com" />
                </label>
                <label className="block text-[13px] text-slate-400">
                  Language of the report
                  <select value={language} disabled={!admin} onChange={(e) => { setLanguage(e.target.value); setDirty(true); }} className={`mt-1 block w-full ${input}`}>
                    <option>English</option>
                    <option>Tamil and English</option>
                  </select>
                </label>
              </div>
              <div className="flex flex-wrap items-center gap-2 border-t border-slate-800 pt-3">
                <button onClick={save} disabled={!admin || !dirty || !ordered || busy} className={btn}>{busy ? "Saving…" : "Save"}</button>
                <button onClick={testMail} disabled={!admin} className={btnGhost}>Send test e-mail now</button>
                <button onClick={runNow} disabled={!admin || c.running} className={btnGhost}>{c.running ? "Running now…" : "Run now and e-mail"}</button>
                <span className="text-[12px] text-slate-500">Next automatic run: {c.nextRun}</span>
              </div>
            </div>
          )}

          {c && tab === "add" && (
            <div className="space-y-3">
              <p className="text-[13px] text-slate-400">
                Describe a real-world problem, or upload a picture of an example (a news post, a screenshot, Tamil or English). Claude reads it once and then every report is about
                that kind of problem, found around the world, with who is hurt and an app you can build. The picture itself is not saved.
              </p>
              {admin ? (
                <div className="space-y-2">
                  <input value={kindName} onChange={(e) => setKindName(e.target.value)} maxLength={80} placeholder="Name (optional), e.g. Farm accidents" className={`w-full ${input}`} />
                  <textarea value={kindText} onChange={(e) => setKindText(e.target.value)} maxLength={1500} rows={5} placeholder="Describe the kind of problem, or paste a news line. Tamil or English." className={`w-full ${input}`} />
                  <div className="flex flex-wrap items-center gap-2">
                    <label className={`${btnGhost} cursor-pointer`}>
                      {file ? `Picture: ${file.name}` : "Upload a picture"}
                      <input type="file" accept="image/png,image/jpeg,image/webp,image/gif" className="hidden" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
                    </label>
                    {file && <button onClick={() => setFile(null)} className="text-[12px] text-slate-400 underline">remove</button>}
                    <button onClick={addKind} disabled={adding || (kindText.trim().length < 3 && !file)} className={`${btn} ml-auto`}>{adding ? "Sending…" : "Add to the radar"}</button>
                  </div>
                </div>
              ) : <p className="text-[13px] text-slate-500">Only an admin can add examples.</p>}
              {running.map((j) => (
                <p key={j.id} className="flex items-center gap-2 text-[13px] text-sky-300">
                  <span className="h-3 w-3 animate-spin rounded-full border-2 border-sky-300/40 border-t-sky-600" /> Claude is reading “{j.name}”… it appears in the Watch list tab in a minute.
                </p>
              ))}
              {failed.map((j) => <p key={j.id} className="text-[13px] text-red-300">“{j.name}” could not be added: {j.error}</p>)}
            </div>
          )}

          {c && tab === "list" && (
            kinds.length === 0 || !k ? (
              <p className="text-[13px] italic text-slate-500">Nothing added yet. Use “Add an example”. Until then the radar looks only at technology.</p>
            ) : (
              <div className="flex h-full flex-col gap-3">
                <div className="flex items-center gap-2">
                  <button onClick={() => { setIdx(Math.max(0, at - 1)); setPart("happened"); }} disabled={at === 0} className={btnGhost} aria-label="Previous">‹</button>
                  <span className="text-[13px] text-slate-400">{at + 1} / {kinds.length}</span>
                  <button onClick={() => { setIdx(Math.min(kinds.length - 1, at + 1)); setPart("happened"); }} disabled={at >= kinds.length - 1} className={btnGhost} aria-label="Next">›</button>
                  <h3 className="min-w-0 flex-1 truncate text-base font-semibold text-slate-100">{k.name}{k.image ? <span className="ml-2 text-[11px] font-normal text-slate-500">from a picture</span> : null}</h3>
                  {admin && <button onClick={() => remove(k.id)} className="shrink-0 rounded border border-slate-700 px-2 py-1 text-[12px] text-slate-300 hover:bg-slate-950">Delete</button>}
                </div>
                <div className="flex flex-wrap gap-2">
                  {partBtn("happened", "What the example shows")}
                  {partBtn("affected", "People affected")}
                  {partBtn("app", "💡 App you can build")}
                  {partBtn("search", "How the radar searches")}
                </div>
                <p className={`min-h-0 flex-1 overflow-y-auto whitespace-pre-line rounded border p-3 text-[14px] leading-relaxed ${part === "app" ? "border-emerald-900 bg-slate-950 text-emerald-300" : "border-slate-800 text-slate-200"}`}>{partText}</p>
              </div>
            )
          )}
        </div>
      </div>
    </div>
  );
}
