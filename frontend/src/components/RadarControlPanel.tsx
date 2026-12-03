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

  const setHour = (i: number, v: number) => { setHours(hours.map((h, j) => (j === i ? v : h))); setDirty(true); };
  const ordered = hours[0] < hours[1] && hours[1] < hours[2];
  const running = (c?.jobs ?? []).filter((j) => j.status === "running");
  const failed = (c?.jobs ?? []).filter((j) => j.status === "error");

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/60 p-3 sm:p-8" role="dialog" aria-modal="true" aria-label="Radar control" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="w-full max-w-3xl rounded-lg border border-slate-800 bg-white shadow-xl">
        <div className="flex items-center gap-3 border-b border-slate-800 px-4 py-3">
          <h2 className="text-lg font-semibold text-slate-100">Radar control</h2>
          <span className="text-[12px] text-slate-500">Set once. It stays until you change it.</span>
          <button onClick={onClose} className="ml-auto rounded px-2 py-1 text-slate-400 hover:bg-slate-950" aria-label="Close">✕</button>
        </div>

        <div className="space-y-5 px-4 py-4 text-slate-200">
          {!c && !err && <p className="text-sm text-slate-500">Loading…</p>}
          {err && <p role="alert" className="rounded bg-red-950 px-3 py-2 text-sm text-red-200">{err}</p>}
          {note && <p role="status" className="rounded bg-emerald-950 px-3 py-2 text-sm text-emerald-300">{note}</p>}
          {c && c.storage === "files" && (
            <p className="rounded bg-amber-950 px-3 py-2 text-[13px] text-amber-300">
              These settings are kept on this server&apos;s disk, which is wiped when the server restarts. Ask the owner to connect the database (DATABASE_URL) so they stay for good.
            </p>
          )}
          {c && !admin && <p className="rounded bg-slate-900 px-3 py-2 text-[13px] text-slate-400">You can look at the settings. Only an admin can change them.</p>}
          {c && c.missed.length > 0 && (
            <p className="rounded bg-amber-950 px-3 py-2 text-[13px] text-amber-300">
              No report was made for: {c.missed.map((k) => `${k.slice(0, 10)} ${k.slice(11)}`).join(", ")}. The server was asleep or the run failed, and the time had passed, so it was skipped instead of sending old news.
            </p>
          )}

          {c && (
            <>
              <section>
                <h3 className="text-[13px] font-bold uppercase tracking-wide text-slate-400">Email</h3>
                <label className="mt-2 flex items-center gap-2 text-sm">
                  <input type="checkbox" checked={mailOn} disabled={!admin} onChange={(e) => { setMailOn(e.target.checked); setDirty(true); }} />
                  Send the radar report by e-mail
                </label>
                {!c.mailReady && <p className="mt-1 text-[12px] text-amber-300">No sending mailbox is set on the server (RADAR_MAIL_FROM), so nothing can be e-mailed yet.</p>}
                <div className="mt-3 grid gap-3 sm:grid-cols-3">
                  {SLOT.map((name, i) => (
                    <label key={name} className="text-[13px] text-slate-400">
                      {name} e-mail at
                      <select value={hours[i]} disabled={!admin} onChange={(e) => setHour(i, Number(e.target.value))} className={`mt-1 block w-full ${input}`}>
                        {Array.from({ length: 24 }, (_, h) => <option key={h} value={h}>{hourLabel(h)}</option>)}
                      </select>
                    </label>
                  ))}
                </div>
                <p className={`mt-1 text-[12px] ${ordered ? "text-slate-500" : "text-red-300"}`}>
                  {ordered ? `Times are in ${c.timezone}. Claude starts researching about 20 minutes earlier, so the e-mail arrives at the set time.` : "The morning time must be before the afternoon, and the afternoon before the night."}
                </p>
                <label className="mt-3 block text-[13px] text-slate-400">
                  Who gets the e-mail (one address per line)
                  <textarea value={mails} disabled={!admin} onChange={(e) => { setMails(e.target.value); setDirty(true); }} rows={3} className={`mt-1 block w-full ${input}`} placeholder="name@company.com" />
                </label>
                <label className="mt-3 block text-[13px] text-slate-400">
                  Language of the report
                  <select value={language} disabled={!admin} onChange={(e) => { setLanguage(e.target.value); setDirty(true); }} className={`mt-1 block w-full max-w-xs ${input}`}>
                    <option>English</option>
                    <option>Tamil and English</option>
                  </select>
                </label>
                <div className="mt-3 flex flex-wrap items-center gap-2">
                  <button onClick={save} disabled={!admin || !dirty || !ordered || busy} className={btn}>{busy ? "Saving…" : "Save"}</button>
                  <button onClick={runNow} disabled={!admin || c.running} className={btnGhost}>{c.running ? "Running now…" : "Run now and e-mail"}</button>
                  <button onClick={testMail} disabled={!admin} className={btnGhost}>Send test e-mail now</button>
                  <span className="text-[12px] text-slate-500">Next automatic run: {c.nextRun}</span>
                </div>
              </section>

              <section>
                <h3 className="text-[13px] font-bold uppercase tracking-wide text-slate-400">What should Claude look for?</h3>
                <p className="mt-1 text-[13px] text-slate-400">
                  Besides technical problems, tell Claude what kinds of real-world problems to find: describe one in words, or upload a picture of an example (a news post, a screenshot).
                  Claude reads it once, works out the kind of problem, and keeps finding similar ones in every report, with where they happen and how an app could help.
                  The picture itself is not saved.
                </p>
                {admin && (
                  <div className="mt-3 space-y-2 rounded border border-slate-800 p-3">
                    <input value={kindName} onChange={(e) => setKindName(e.target.value)} maxLength={80} placeholder="Name (optional), e.g. Farm accidents in Tamil Nadu" className={`w-full ${input}`} />
                    <textarea value={kindText} onChange={(e) => setKindText(e.target.value)} maxLength={1500} rows={3} placeholder="Describe the kind of problem, or paste a news line. Tamil or English." className={`w-full ${input}`} />
                    <div className="flex flex-wrap items-center gap-2">
                      <label className={`${btnGhost} cursor-pointer`}>
                        {file ? `Picture: ${file.name}` : "Upload a picture"}
                        <input type="file" accept="image/png,image/jpeg,image/webp,image/gif" className="hidden" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
                      </label>
                      {file && <button onClick={() => setFile(null)} className="text-[12px] text-slate-400 underline">remove</button>}
                      <button onClick={addKind} disabled={adding || (kindText.trim().length < 3 && !file)} className={`${btn} ml-auto`}>{adding ? "Sending…" : "Add to the radar"}</button>
                    </div>
                  </div>
                )}
                {running.map((j) => (
                  <p key={j.id} className="mt-2 flex items-center gap-2 text-[13px] text-sky-300">
                    <span className="h-3 w-3 animate-spin rounded-full border-2 border-sky-300/40 border-t-sky-600" /> Claude is reading “{j.name}”…
                  </p>
                ))}
                {failed.map((j) => <p key={j.id} className="mt-2 text-[13px] text-red-300">“{j.name}” could not be added: {j.error}</p>)}
                <ul className="mt-3 space-y-2">
                  {c.kinds.length === 0 && <li className="text-[13px] italic text-slate-500">Nothing added yet. The radar looks only at the technology list.</li>}
                  {c.kinds.map((k) => (
                    <li key={k.id} className="rounded border border-slate-800 p-3">
                      <div className="flex items-start gap-2">
                        <div className="min-w-0 flex-1">
                          <p className="font-semibold text-slate-100">{k.name}{k.image ? <span className="ml-2 text-[11px] font-normal text-slate-500">from a picture</span> : null}</p>
                          <p className="mt-1 text-[13px] leading-snug text-slate-300">{k.pattern}</p>
                          {k.where && <p className="mt-1 text-[12px] text-slate-400"><b>Found in:</b> {k.where}</p>}
                          {k.incident && <p className="mt-1 text-[12px] text-slate-300"><b>What the example shows:</b> {k.incident}</p>}
                          {k.affected && <p className="mt-0.5 text-[12px] text-slate-300"><b>People affected:</b> {k.affected}</p>}
                          {k.app && <p className="mt-0.5 text-[12px] text-slate-400"><b>App angle:</b> {k.app}</p>}
                          {k.app_plan && <p className="mt-1 rounded bg-slate-950 p-2 text-[12px] text-emerald-300"><b>💡 App you can build:</b> {k.app_plan}</p>}
                        </div>
                        {admin && <button onClick={() => remove(k.id)} className="shrink-0 rounded border border-slate-700 px-2 py-1 text-[12px] text-slate-300 hover:bg-slate-950">Delete</button>}
                      </div>
                    </li>
                  ))}
                </ul>
              </section>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
