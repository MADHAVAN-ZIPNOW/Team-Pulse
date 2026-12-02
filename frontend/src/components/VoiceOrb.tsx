import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { api, ApiError, type AutoEvent } from "../lib/api";
import { SandOrb } from "./SandOrb";
import { PulseLogo } from "./PulseLogo";

/* A round, living orb you talk to. Speak Tamil or English (it works out which by itself), and as soon as you stop it answers: a real reply, spoken and
   shown as text, in the language you spoke. Real work is sent to the worker; chat is only answered. No button, no countdown. It uses the browser's own
   speech recognition and voices. The recording is never stored: only the words are sent. */

interface Rec {
  lang: string; continuous: boolean; interimResults: boolean; maxAlternatives: number;
  onresult: ((e: any) => void) | null; onerror: ((e: any) => void) | null; onend: (() => void) | null;
  start(): void; stop(): void; abort(): void;
}
const Ctor: (new () => Rec) | undefined = typeof window !== "undefined" ? (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition : undefined;

const PAUSE_MS = 3200;           // this long without a word after you spoke = you are done (long enough to think mid-sentence; it must never cut you off)
const TAMIL = /[஀-௿]/;
const YES = /^\W*(yes|yeah|yep|yup|ok|okay|sure|go ahead|do it|approve|approved|confirm|start|proceed|ஆம்|சரி|செய்|தொடங்கு)/i;
const NO = /^\W*(no|nope|cancel|stop|don'?t|do not|reject|never mind|வேண்டாம்|இல்லை|நிறுத்து)/i;
type Phase = "idle" | "listening" | "sending" | "sent" | "error";
type Said = { who: "you" | "claude"; main: string };

/** What Claude says out loud for a step the worker reported ("" = not worth saying), in the language you spoke. */
function sentenceFor(e: AutoEvent, ta = false): string {
  const t = e.text;
  if (e.kind === "approval") {
    if (/^I finished the code/.test(t)) return ta ? "குறியீடு தயார். localhost-இல் பாருங்கள். புல் ரிக்வெஸ்ட் உருவாக்கலாமா? ஆம் என்று சொல்லுங்கள், அல்லது என்ன மாற்ற வேண்டும் என்று சொல்லுங்கள்." : "The code is ready and running on localhost. Have a look. Shall I raise the pull request? Say yes, or tell me what to change.";
    return ta ? `${t} தொடங்கலாமா? ஆம் அல்லது வேண்டாம் என்று சொல்லுங்கள்.` : `${t} Shall I go ahead? Say yes or no.`;
  }
  if (ta) {
    if (e.kind === "step") {
      const p = /^Plan: (.+) \((\d+) sub-tasks\)$/.exec(t);
      if (p) return `திட்டம் தயார்: ${p[1]}, ${p[2]} துணைப் பணிகளுடன்.`;
      return /^Understood as:/.test(t) ? "சரி. இதைச் செய்யத் தொடங்குகிறேன்." : "";
    }
    if (e.kind === "commit" && !/^[0-9a-f]+ (merged|Address)/.test(t)) return `முடிந்தது: ${t.replace(/^[0-9a-f]+ /, "").replace(/ \(took.*$/, "")}.`;
    if (e.kind === "pr") return t.startsWith("Release") ? "main-க்கான ரிலீஸ் புல் ரிக்வெஸ்ட் உருவாக்கப்பட்டது." : "மதிப்பாய்வுக்காக புல் ரிக்வெஸ்ட் உருவாக்கப்பட்டது.";
    if (e.kind === "preview") return "இது localhost-இல் இயங்குகிறது. இணைப்பு Micro Management பக்கத்தில் உள்ளது.";
    if (e.kind === "review") return /merged/.test(t) ? "மதிப்பாய்வாளர்கள் ஒப்புக்கொண்டு இணைத்துவிட்டனர்." : "";
    if (e.kind === "error") return "ஒரு சிக்கல் ஏற்பட்டது.";
    if (e.kind === "done") return "எல்லாம் முடிந்தது.";
    return "";
  }
  if (e.kind === "step") {
    const u = /^Understood as: (\w+) in project (.+?)( \(.*\))?$/.exec(t);
    if (u) return `Okay. I will do this as a ${u[1]} in ${u[2]}.`;
    const p = /^Plan: (.+) \((\d+) sub-tasks\)$/.exec(t);
    if (p) return `The plan is ready: ${p[1]}, with ${p[2]} sub-tasks.`;
    const a = /^PBI #(\d+) already exists: (.+?)\./.exec(t);
    if (a) return `That already exists as PBI ${a[1]}. I will use it.`;
    return "";
  }
  if (e.kind === "commit" && !/^[0-9a-f]+ (merged|Address)/.test(t)) return `Finished: ${t.replace(/^[0-9a-f]+ /, "").replace(/ \(took.*$/, "")}.`;
  if (e.kind === "pr") return t.startsWith("Release") ? "The release pull request to main is raised." : "The pull request is raised for review.";
  if (e.kind === "preview") return "It is running on localhost. The link is on the Micro Management page.";
  if (e.kind === "review") return /merged/.test(t) ? "The reviewers approved it and it is merged." : "";
  if (e.kind === "error") return `There was a problem. ${t.slice(0, 140)}`;
  if (e.kind === "done") return "All done.";
  return "";
}

/** A round icon button: the same work as before (listen by itself, voice on or off, test the voice), drawn as a control. */
function Dock({ label, on, onClick, children, ring }: { label: string; on?: boolean; onClick: () => void; children: ReactNode; ring?: boolean }) {
  return (
    <button onClick={onClick} aria-label={label} aria-pressed={on} title={label} className="group flex flex-col items-center gap-1 text-[10px] font-semibold text-slate-400">
      <span className="relative flex h-11 w-11 items-center justify-center rounded-full transition-all group-hover:scale-105 group-active:scale-95"
        style={{ background: on ? "linear-gradient(135deg,#1FB8CD,#20808D)" : "#ffffff", color: on ? "#fff" : "#605e5c", border: on ? "0" : "1.5px solid #d8d6d3", boxShadow: on ? "0 6px 16px rgba(32,128,141,.45)" : "0 1px 3px rgba(0,0,0,.08)" }}>
        {ring && on && <span className="absolute inset-0 animate-ping rounded-full" style={{ background: "rgba(31,184,205,.35)" }} />}
        <span className="relative">{children}</span>
      </span>
      {label.split(" ")[0]}
    </button>
  );
}
const ICON = { fill: "none", stroke: "currentColor", strokeWidth: 2, strokeLinecap: "round", strokeLinejoin: "round", width: 20, height: 20, viewBox: "0 0 24 24", "aria-hidden": true } as const;

export function VoiceOrb({ onSent, onStarted, running, pending = null, active = true }: { onSent: () => void; onStarted?: () => void; running: boolean; pending?: { id: string; review?: boolean } | null; active?: boolean }) {
  const [phase, setPhaseState] = useState<Phase>("idle");
  const phaseRef = useRef<Phase>("idle");
  const setPhase = useCallback((p: Phase | ((q: Phase) => Phase)) => {   // the phase is also kept in a ref, so the speech callbacks always see the real one
    const next = typeof p === "function" ? p(phaseRef.current) : p;
    phaseRef.current = next;
    setPhaseState(next);
  }, []);
  const runningRef = useRef(running);
  runningRef.current = running;
  const pendingRef = useRef(pending);
  pendingRef.current = pending;
  const [muted, setMuted] = useState(() => { try { return localStorage.getItem("pra_voice_muted") === "1"; } catch { return false; } });
  const [heard, setHeard] = useState("");
  const [interim, setInterim] = useState("");
  const talk = useRef<{ role: "user" | "claude"; text: string }[]>([]);   // this conversation, so Claude answers in context
  const proposal = useRef("");                                          // what Claude proposed to do; nothing is created until you say yes
  const serverStt = useRef(false);        // the server reads speech properly (Tamil and English): then the browser's rough live guess is not shown
  const [msg, setMsg] = useState("");
  const [says, setSays] = useState<Said[]>([]);            // what Claude has said, newest last
  const [speaking, setSpeaking] = useState(false);
  const [handsFree, setHandsFree] = useState(() => { try { return localStorage.getItem("pra_voice_hf") !== "0"; } catch { return true; } });   // listens by itself while this panel is open
  const [visible, setVisible] = useState(() => !document.hidden);
  const [needsTap, setNeedsTap] = useState(() => !(navigator as any).userActivation?.hasBeenActive);                                        // browsers only let a page speak after one click or key
  const freq = useRef<Uint8Array | null>(null);
  const rec = useRef<Rec | null>(null);
  const finalText = useRef("");
  const timer = useRef<number>(0);
  const audio = useRef<{ ctx: AudioContext; stream: MediaStream; raf: number } | null>(null);
  const watch = useRef<number>(0);
  const speakingRef = useRef(false);
  const mutedRef = useRef(muted);
  mutedRef.current = muted;
  const handsFreeRef = useRef(handsFree);
  handsFreeRef.current = handsFree;
  const voiceRef = useRef<SpeechSynthesisVoice | null>(null);
  const taVoiceRef = useRef<SpeechSynthesisVoice | null>(null);
  const blocked = useRef(false);        // the microphone was refused: do not keep retrying
  const beginRef = useRef<() => void>(() => undefined);
  const stopMeterRef = useRef<() => void>(() => undefined);
  const recorder = useRef<MediaRecorder | null>(null);
  // the language is found by Whisper from the audio itself: the browser's recognition is only a live preview and a fallback, always in English
  const detected = useRef<"ta" | "en">((() => { try { return localStorage.getItem("pra_voice_last") === "ta" ? "ta" : "en"; } catch { return "en"; } })());
  const lastConf = useRef(1);
  const voiceFrames = useRef(0);
  const clip = useRef<Promise<Blob | null>>(Promise.resolve(null));   // the recording of what was just said, ready when the microphone stops
  const [stage, setStage] = useState<"understanding" | "thinking">("thinking");

  // Claude's voice: an English voice for English, a Tamil voice for Tamil when this PC has one (otherwise it reads the English version)
  useEffect(() => {
    if (!("speechSynthesis" in window)) return;
    const pick = () => {
      const vs = speechSynthesis.getVoices();
      voiceRef.current = vs.find((v) => /^en[-_]IN/i.test(v.lang)) ?? vs.find((v) => /^en[-_]/i.test(v.lang) && /natural|online|google/i.test(v.name)) ?? vs.find((v) => /^en/i.test(v.lang)) ?? vs[0] ?? null;
      taVoiceRef.current = vs.find((v) => /^ta/i.test(v.lang)) ?? null;
    };
    pick();
    speechSynthesis.onvoiceschanged = pick;
    return () => { speechSynthesis.onvoiceschanged = null; };
  }, []);

  const abortListening = useCallback(() => {   // stop the microphone (for example while Claude talks, so it does not hear itself)
    window.clearTimeout(timer.current);
    if (phaseRef.current === "listening") setPhase("idle");
    finalText.current = "";
    try { rec.current?.abort(); } catch { /* not running */ }
    stopMeterRef.current();
    setInterim("");
  }, [setPhase]);

  const player = useRef<HTMLAudioElement | null>(null);
  const sayToken = useRef(0);
  const browserSpeak = useCallback((text: string) => {   // fallback: this PC's own English voice
    if (!("speechSynthesis" in window)) { speakingRef.current = false; setSpeaking(false); return; }
    const u = new SpeechSynthesisUtterance(text);
    const v = voiceRef.current;
    if (v) { u.voice = v; u.lang = v.lang; } else u.lang = "en-US";
    u.volume = 1;
    u.rate = 1.05;
    const done = () => { speakingRef.current = false; setSpeaking(false); };
    u.onend = done;
    u.onerror = (e) => { done(); if ((e as SpeechSynthesisErrorEvent).error === "not-allowed") setNeedsTap(true); };
    try { speechSynthesis.cancel(); speechSynthesis.resume(); speechSynthesis.speak(u); } catch { done(); }
    window.setTimeout(() => { if (!speechSynthesis.speaking) done(); }, 1500);
  }, []);

  /** Claude says a reply: in Tamil when you spoke Tamil (the Tamil text is shown too), otherwise in English. */
  const say = useCallback((en: string, ta?: string) => {
    const useTa = !!ta;
    const text = (useTa ? ta : en) || en || ta || "";
    if (!text) return;
    setSays((s) => [...s.slice(-5), { who: "claude", main: text }]);
    if (mutedRef.current) return;
    abortListening();
    speakingRef.current = true;                 // do not listen again until the sound has finished
    setSpeaking(true);
    const my = ++sayToken.current;              // a newer sentence (or you starting to talk) cancels this one
    // one short piece at a time: the first piece is ready and playing while the rest is still being made, so Claude starts talking almost at once
    const pieces: string[] = [];
    for (const part of (text.match(/[^.!?।]+[.!?।]*/g) ?? [text]).map((x) => x.trim()).filter(Boolean)) {
      if (pieces.length && pieces[pieces.length - 1].length < 28) pieces[pieces.length - 1] += " " + part; else pieces.push(part);
    }
    const lang = useTa ? "ta" : "en";
    const made = pieces.map((x) => api.autoSpeak(x, lang));
    made.forEach((m) => m.catch(() => undefined));
    void (async () => {
      try {
        for (let i = 0; i < made.length; i++) {
          const blob = await made[i];
          if (sayToken.current !== my) return;
          player.current?.pause();
          const url = URL.createObjectURL(blob);
          const a = new Audio(url);
          player.current = a;
          await new Promise<void>((resolve, reject) => {
            a.onended = () => resolve();
            a.onpause = () => resolve();
            a.onerror = () => reject(new Error("audio"));
            a.play().catch(reject);
          });
          URL.revokeObjectURL(url);
        }
        if (sayToken.current === my) { player.current = null; speakingRef.current = false; setSpeaking(false); }
      } catch (e) {
        if (sayToken.current !== my) return;
        if ((e as Error)?.name === "NotAllowedError") setNeedsTap(true);
        browserSpeak(en || text);               // the server voice is not available: this PC's own voice (English)
      }
    })();
  }, [abortListening, browserSpeak]);

  const stopMeter = useCallback(() => {
    const a = audio.current;
    if (!a) return;
    cancelAnimationFrame(a.raf);
    try { if (recorder.current && recorder.current.state !== "inactive") recorder.current.stop(); } catch { /* already stopped */ }   // the clip is finished before the microphone is let go
    a.stream.getTracks().forEach((t) => t.stop());
    void a.ctx.close().catch(() => undefined);
    audio.current = null;
    freq.current = null;
  }, []);
  stopMeterRef.current = stopMeter;

  const startMeter = useCallback(async () => {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const ctx = new AudioContext();
      const an = ctx.createAnalyser();
      an.fftSize = 256;
      ctx.createMediaStreamSource(stream).connect(an);
      const data = new Uint8Array(an.frequencyBinCount);
      const state = { ctx, stream, raf: 0 };
      freq.current = data;
      try {                                                  // record this utterance, so Whisper can read it properly (Tamil, English or both)
        const chunks: Blob[] = [];
        const mr = new MediaRecorder(stream, MediaRecorder.isTypeSupported("audio/webm;codecs=opus") ? { mimeType: "audio/webm;codecs=opus" } : undefined);
        clip.current = new Promise((resolve) => {
          mr.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data); };
          mr.onstop = () => resolve(chunks.length ? new Blob(chunks, { type: mr.mimeType || "audio/webm" }) : null);
          mr.onerror = () => resolve(null);
        });
        mr.start(250);
        recorder.current = mr;
      } catch { clip.current = Promise.resolve(null); }
      const tick = () => {
        an.getByteFrequencyData(data);  // the orb reads this array on every frame
        let sum = 0;
        for (let b = 2; b < 40; b++) sum += data[b];
        if (sum / 38 / 255 > 0.1) voiceFrames.current += 1;   // a person is speaking (heard, whether or not it was understood)
        state.raf = requestAnimationFrame(tick);
      };
      state.raf = requestAnimationFrame(tick);
      audio.current = state;
    } catch { /* no level meter: the orb still moves */ }
  }, []);

  const finish = useCallback(() => {
    window.clearTimeout(timer.current);
    rec.current?.stop();
    stopMeter();
  }, [stopMeter]);

  // after sending: follow the job and say its main steps out loud, until it ends
  const follow = useCallback((id: string) => {
    window.clearInterval(watch.current);
    let seen = 0;
    const started = Date.now();
    watch.current = window.setInterval(async () => {
      if (phaseRef.current === "listening" || phaseRef.current === "sending") return;   // never talk over you: say it after you finish
      try {
        const job = await api.autoJob(id);
        const evs = job.events ?? [];
        for (const e of evs.slice(seen)) { const line = sentenceFor(e, detected.current === "ta"); if (line) say(detected.current === "ta" ? "" : line, detected.current === "ta" ? line : undefined); }
        seen = evs.length;
        if (["done", "failed", "cancelled"].includes(job.state) || Date.now() - started > 45 * 60000) window.clearInterval(watch.current);
      } catch { /* try again next time */ }
    }, 2500);
  }, [say]);

  const send = useCallback(async (text: string) => {
    setPhase("sending");
    const tamil = TAMIL.test(text) || detected.current === "ta";
    // a question from Claude is waiting ("shall I go ahead?"): yes or no answers it, and nothing else is done with the sentence
    const waiting = pendingRef.current;
    if (waiting?.review && !YES.test(text) && !NO.test(text)) {      // Claude asked "shall I raise the pull request?": anything else you say is the change you want
      try {
        await api.autoApprove(waiting.id, false, text);
        onSent();
        setPhase("sent");
        window.setTimeout(() => setPhase((p) => (p === "sent" ? "idle" : p)), 2000);
        say("Okay. I will change that and show it to you again.", tamil ? "சரி. அதை மாற்றி மீண்டும் காட்டுகிறேன்." : undefined);
        follow(waiting.id);
      } catch {
        setPhase("idle");
        say("I could not send that change. Please type it on the request.");
      }
      return;
    }
    if (waiting && (YES.test(text) || NO.test(text))) {
      const yes = YES.test(text);
      try {
        await api.autoApprove(waiting.id, yes);
        onSent();
        setPhase("sent");
        window.setTimeout(() => setPhase((p) => (p === "sent" ? "idle" : p)), 2000);
        say(yes ? "Okay. Starting now." : "Okay. I cancelled it. Nothing was changed.", tamil ? (yes ? "சரி. இப்போது தொடங்குகிறேன்." : "சரி. ரத்து செய்தேன். எதுவும் மாற்றப்படவில்லை.") : undefined);
        if (yes) follow(waiting.id);
      } catch {
        setPhase("idle");
        say("I could not send your answer. Please press the button on the request.");
      }
      return;
    }
    // Claude proposed something and waits: yes starts the work, no keeps the conversation going, anything else changes the proposal
    if (proposal.current && (YES.test(text) || NO.test(text))) {
      const what = proposal.current;
      if (NO.test(text)) {
        proposal.current = "";
        talk.current.push({ role: "user", text }, { role: "claude", text: "Okay, I will not do it. Tell me what you want instead." });
        setPhase("sent");
        window.setTimeout(() => setPhase((p) => (p === "sent" ? "idle" : p)), 2000);
        say("Okay, I will not do it yet. Tell me what to change, or what you want instead.", tamil ? "சரி, இப்போது செய்யவில்லை. என்ன மாற்ற வேண்டும் அல்லது என்ன வேண்டும் என்று சொல்லுங்கள்." : undefined);
        return;
      }
      try {
        const job = await api.autoCreate("auto", what, "", { voice: "1", lang: detected.current });
        proposal.current = ""; talk.current = [];
        onSent();
        let on = runningRef.current;
        if (!on) {
          try { await api.autoSwitch(true); on = true; runningRef.current = true; onStarted?.(); } catch { /* it stays stopped: the task waits */ }
        }
        setPhase("sent");
        window.setTimeout(() => setPhase((p) => (p === "sent" ? "idle" : p)), 2500);
        say(on ? "Okay. Starting now. I will show you the plan before I change anything." : "Okay. I could not start myself, so press Start Claude.", tamil ? "சரி. இப்போது தொடங்குகிறேன்." : undefined);
        if (on) follow(job.id);
      } catch (e) {
        setPhase("error");
        setMsg(e instanceof Error ? e.message : "Could not send that.");
      }
      return;
    }
    // 1) a real, fast answer in the language you spoke: Claude chats, asks a question, or proposes the work and waits for your yes
    let en = "", ta = "", task = true, summary = "";
    let failure: unknown = null;
    for (let attempt = 0; attempt < 2; attempt++) {       // the server may be waking up: one more try before giving up
      try { const t = await api.autoTalk(text, talk.current.slice(-8)); en = t.reply; ta = t.reply_ta ?? ""; task = t.task; summary = t.summary ?? ""; failure = null; break; }
      catch (e) {
        failure = e;
        if (e instanceof ApiError && e.status >= 400 && e.status < 500) break;     // a refusal (sign-in, limit) will not change by waiting
        await new Promise((r) => window.setTimeout(r, 2500));
      }
    }
    if (failure) {                                      // say the real reason, never a made-up "I will work on that"
      task = false;
      const status = failure instanceof ApiError ? failure.status : 0;
      if (status === 401) { en = "Your sign-in expired. Refresh the page and sign in again."; ta = "உங்கள் உள்நுழைவு காலாவதியானது. பக்கத்தை மீண்டும் ஏற்றி உள்நுழையவும்."; }
      else if (status === 429) { en = "Too many requests. Wait a moment and say it again."; ta = "அதிக கோரிக்கைகள். சற்று காத்திருந்து மீண்டும் சொல்லுங்கள்."; }
      else { en = `Sorry, the server did not answer (${status || "no connection"}). Please say it again.`; ta = `மன்னிக்கவும், சர்வர் பதிலளிக்கவில்லை (${status || "இணைப்பு இல்லை"}). மீண்டும் சொல்லுங்கள்.`; }
    }
    setPhase("sent");
    window.setTimeout(() => setPhase((p) => (p === "sent" ? "idle" : p)), 2500);
    talk.current = [...talk.current, { role: "user" as const, text }, { role: "claude" as const, text: en }].slice(-12);
    if (!task) { proposal.current = ""; say(en, tamil ? ta : undefined); return; }          // only talking: nothing is created, nothing is started
    proposal.current = summary || text;                                                     // work: Claude says what it would do and waits for your yes
    say(en, tamil ? ta : undefined);
  }, [onSent, onStarted, say, follow, setPhase]);

  useEffect(() => () => { window.clearTimeout(timer.current); window.clearInterval(watch.current); rec.current?.abort(); stopMeter(); if ("speechSynthesis" in window) speechSynthesis.cancel(); }, [stopMeter]);

  const begin = () => {
    if (!Ctor) { setPhase("error"); setMsg("This browser cannot listen. Open Team Pulse in Chrome or Edge."); return; }
    if (phaseRef.current === "listening" || phaseRef.current === "sending") return;
    if ("speechSynthesis" in window) speechSynthesis.cancel();   // Claude stops talking when you start
    sayToken.current++;
    player.current?.pause();
    speakingRef.current = false;
    setSpeaking(false);
    finalText.current = "";
    lastConf.current = 1;
    voiceFrames.current = 0;
    setHeard(""); setInterim(""); setMsg("");
    const r = new Ctor();
    r.lang = "en-IN"; r.continuous = true; r.interimResults = true; r.maxAlternatives = 1;
    r.onresult = (e: any) => {
      let fin = "", tmp = "";
      for (let i = 0; i < e.results.length; i++) {
        if (e.results[i].isFinal) { fin += e.results[i][0].transcript; lastConf.current = Math.min(lastConf.current, e.results[i][0].confidence || 1); }
        else tmp += e.results[i][0].transcript;
      }
      finalText.current = fin.trim();
      setHeard(fin.trim());
      setInterim(tmp);
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(finish, PAUSE_MS);
    };
    r.onerror = (e: any) => {
      if (e.error === "no-speech" || e.error === "aborted") return;
      stopMeter();
      if (e.error === "not-allowed" || e.error === "service-not-allowed") blocked.current = true;
      setPhase("error");
      setMsg(e.error === "not-allowed" ? "Allow the microphone for this page, then tap the orb again." : `Could not listen (${e.error}).`);
    };
    r.onend = () => {
      stopMeter();
      setInterim("");
      if (phaseRef.current !== "listening") return;
      const browserText = (finalText.current || "").trim();
      const spoke = voiceFrames.current > 8 || browserText.length >= 3;          // somebody spoke
      if (!spoke) {                                                              // silence: listen again by itself
        if (!handsFreeRef.current) setMsg("I did not hear anything. Tap the orb and try again.");
        setPhase("idle");
        return;
      }
      setStage("understanding");
      setPhase("sending");
      void (async () => {
        let text = "";
        let answered = false;
        try {
          const blob = await clip.current;
          if (blob && blob.size > 2000) { const r2 = await api.autoTranscribe(blob); answered = true; serverStt.current = true; text = (r2.text || "").trim(); detected.current = r2.language === "ta" ? "ta" : "en"; try { localStorage.setItem("pra_voice_last", detected.current); } catch { /* storage may be blocked */ } }
        } catch { /* the speech reader is not available: use what the browser heard */ }
        if (!text && !answered) text = browserText;      // only when the speech reader was not available; if it answered "nothing", nothing was said
        text = text.slice(0, 500);
        setStage("thinking");
        if (text.length >= 3) {
          setHeard(text);
          setSays((s) => [...s.slice(-5), { who: "you", main: text }]);
          void send(text);
        } else {
          setMsg("I could not make out what you said. Please say it again.");
          setPhase("idle");
        }
      })();
    };
    rec.current = r;
    setPhase("listening");
    try { r.start(); } catch { /* already started */ }
    void startMeter();
    timer.current = window.setTimeout(finish, 12000);    // nobody spoke: stop by itself (it starts again by itself)
  };
  beginRef.current = begin;

  const tap = () => {
    blocked.current = false;
    setNeedsTap(false);
    if (phase === "listening") finish();          // tap while you speak = you are done, send it now
    else if (phase !== "sending") begin();
  };

  // hands-free: open the page and talk. It listens by itself while this panel is open, and listens again after Claude has finished speaking.
  useEffect(() => {
    const f = () => setVisible(!document.hidden);
    document.addEventListener("visibilitychange", f);
    const click = () => setNeedsTap(false);
    window.addEventListener("pointerdown", click, { once: true });
    window.addEventListener("keydown", click, { once: true });
    return () => { document.removeEventListener("visibilitychange", f); window.removeEventListener("pointerdown", click); window.removeEventListener("keydown", click); };
  }, []);
  useEffect(() => {
    if (!active || !visible) { abortListening(); return; }       // another panel or another tab: the microphone is off
    if (!handsFree || speaking || phase !== "idle" || blocked.current) return;
    const t = window.setTimeout(() => beginRef.current(), 600);
    return () => window.clearTimeout(t);
  }, [active, visible, handsFree, speaking, phase, abortListening]);
  // the orb is as big as the space allows: the room left after the header, the words and the answer
  const box = useRef<HTMLDivElement>(null);
  const [orbSize, setOrbSize] = useState(320);
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const fit = () => setOrbSize(Math.max(220, Math.min(760, Math.floor(Math.min(el.clientHeight - 300, el.clientWidth * 0.92)))));
    fit();
    const ro = new ResizeObserver(fit);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const label = phase === "listening" ? "Listening…" : phase === "sending" ? (stage === "understanding" ? "Understanding what you said…" : "Thinking…") : speaking ? "Claude is speaking…" : phase === "error" ? "Tap to try again" : "Tap and tell Claude what you need";
  const sub = phase === "listening" ? "Speak Tamil or English · just stop talking and it is sent" : phase === "idle" && !speaking ? (handsFree ? "Starting to listen…" : "Tap the orb to talk") : "";

  return (
    <div ref={box} className="flex h-full min-h-0 flex-col items-center justify-center gap-2 py-2">
      <div className="flex w-full max-w-3xl items-center justify-between gap-3 px-4">
        <div className="flex items-center gap-3">
          <PulseLogo size={48} />
          <div className="leading-tight">
            <div className="text-lg font-bold" style={{ color: "#16626d" }}>Claude</div>
            <div className="text-xs text-slate-400">Team Pulse · speak Tamil or English</div>
          </div>
        </div>
        <div className="flex items-start gap-3" role="group" aria-label="Voice controls">
          <Dock label="Listen by itself" on={handsFree} ring onClick={() => { const v = !handsFree; setHandsFree(v); blocked.current = false; try { localStorage.setItem("pra_voice_hf", v ? "1" : "0"); } catch { /* storage may be blocked */ } }}>
            <svg {...ICON}><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5 11a7 7 0 0 0 14 0M12 18v3" />{!handsFree && <path d="M4 4l16 16" />}</svg>
          </Dock>
          <Dock label="Voice answers" on={!muted} onClick={() => { const m = !muted; setMuted(m); try { localStorage.setItem("pra_voice_muted", m ? "1" : "0"); } catch { /* storage may be blocked */ } if (m) { sayToken.current++; player.current?.pause(); if ("speechSynthesis" in window) speechSynthesis.cancel(); } }}>
            <svg {...ICON}><path d="M4 9v6h4l5 4V5L8 9H4z" />{muted ? <path d="M17 9l5 6M22 9l-5 6" /> : <path d="M16.5 8.5a5 5 0 0 1 0 7M19 6a8.5 8.5 0 0 1 0 12" />}</svg>
          </Dock>
          <Dock label="Test the voice" onClick={() => { setNeedsTap(false); say("Hello. I am Claude. Can you hear me? I will answer you like this.", detected.current === "ta" ? "வணக்கம். நான் Claude. என் குரல் கேட்கிறதா? இப்படித்தான் உங்களுக்குப் பதில் சொல்வேன்." : undefined); }}>
            <svg {...ICON}><path d="M8 5l11 7-11 7V5z" /></svg>
          </Dock>
        </div>
      </div>
      <div onClick={tap} role="button" tabIndex={0} aria-label={label} onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && (e.preventDefault(), tap())} className="cursor-pointer rounded-full outline-offset-4">
        <SandOrb phase={speaking ? "sent" : phase} freq={freq} size={orbSize} />
      </div>
      <div className="text-center" aria-live="polite">
        <div className="text-xl font-light text-slate-200">{label}</div>
        {sub && <div className="text-sm" style={{ color: "#20808D" }}>{sub}</div>}
      </div>
      <div className="min-h-[1.75rem] max-w-2xl text-center text-base leading-snug text-slate-200">
        {phase === "listening" && serverStt.current && <span className="text-slate-500">Listening… your words appear when you stop.</span>}
        {!serverStt.current && (phase === "listening" || phase === "sending") && <>{heard}<span className="text-slate-500"> {interim}</span></>}
      </div>
      {says.length > 0 && (() => {          // ONE box: what you just said, and Claude's answer to it
        const lastClaude = [...says].reverse().find((t) => t.who === "claude");
        const lastYou = [...says].reverse().find((t) => t.who === "you");
        const youIsNewer = lastYou && says.lastIndexOf(lastYou) > (lastClaude ? says.lastIndexOf(lastClaude) : -1);
        return (
          <div className="flex w-full max-w-2xl items-start gap-3 rounded-2xl px-4 py-3" style={{ background: "#e1f3f5" }} aria-live="polite">
            <span className="mt-0.5 shrink-0"><PulseLogo size={30} /></span>
            <div className="min-w-0 flex-1 text-left">
              {lastYou && <div className="text-sm text-slate-500"><span aria-hidden>🎙 </span><span className="sr-only">You: </span>{lastYou.main}</div>}
              {lastClaude && !youIsNewer && <div className="mt-0.5 text-base font-semibold" style={{ color: "#16626d" }}><span className="sr-only">Claude: </span>{lastClaude.main}</div>}
              {youIsNewer && <div className="mt-0.5 text-sm text-slate-400">…</div>}
            </div>
          </div>
        );
      })()}
      {needsTap && !muted && (
        <div className="max-w-2xl text-center text-xs" style={{ color: "#b45309" }}>
          {needsTap ? "Click anywhere on the page once, so your browser lets Claude speak. " : ""}
        </div>
      )}
      {msg && <div role={phase === "error" ? "alert" : "status"} className={`text-sm ${phase === "error" ? "text-red-500" : "text-slate-400"}`}>{msg}</div>}
    </div>
  );
}
