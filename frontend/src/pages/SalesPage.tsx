import { useEffect, useState, type ReactNode } from "react";
import { useMedia } from "../hooks/useMedia";
import {
  CalendarClock, ChevronLeft, ChevronRight, Columns3, Copy, ExternalLink, Lightbulb, Mail, MessageSquare, Package, Pencil, Plus, Radar, Search, Trash2, Users, X,
} from "lucide-react";
import { api, type SalesLead, type SalesOverview, type SalesProduct, type SalesWish } from "../lib/api";
import { useAsync } from "../hooks/useAsync";
import { formatWhen } from "../lib/time";
import { ErrorState, Spinner } from "../components/common";

type Tab = "find" | "products" | "leads" | "stage" | "next" | "ask" | "demand";
const TABS: { id: Tab; label: string; icon: typeof Users }[] = [
  { id: "find", label: "Find customers", icon: Radar },
  { id: "products", label: "Products", icon: Package },
  { id: "leads", label: "Leads", icon: Users },
  { id: "stage", label: "Stage", icon: Columns3 },
  { id: "next", label: "Next step", icon: CalendarClock },
  { id: "ask", label: "Ask in chat", icon: MessageSquare },
  { id: "demand", label: "Product demand", icon: Lightbulb },
];
const QUESTIONS = [
  "Which leads need a follow-up this week?",
  "Which sales leads are new and have nobody working on them?",
  "Show the high intent leads for Happy Pages",
  "How many leads are in each sales stage?",
];
const INPUT = "h-9 rounded-md border border-slate-700 bg-white px-3 text-sm text-slate-100 outline-none focus:border-sky-600 focus:ring-2 focus:ring-sky-900";
const AREA = "w-full rounded-md border border-slate-700 bg-white px-3 py-2 text-sm text-slate-100 outline-none focus:border-sky-600 focus:ring-2 focus:ring-sky-900";
const BTN = "inline-flex h-9 items-center justify-center gap-1.5 rounded-md bg-sky-600 px-4 text-sm font-semibold text-white hover:bg-sky-500 disabled:opacity-40";
const BTN2 = "inline-flex h-9 items-center justify-center gap-1.5 rounded-md border border-slate-700 bg-white px-3 text-sm font-medium text-slate-200 hover:bg-slate-950 disabled:opacity-40";
const PANEL = "rounded-lg border border-slate-800 bg-white shadow-sm";
const INTENT: Record<string, string> = { high: "bg-emerald-950 text-emerald-300", medium: "bg-amber-950 text-amber-300", low: "bg-slate-950 text-slate-400" };
const STAGE_DOT: Record<string, string> = { New: "bg-sky-600", Contacted: "bg-violet-500", Demo: "bg-amber-500", Proposal: "bg-orange-500", Won: "bg-emerald-600", Lost: "bg-slate-600" };

const day = (offset = 0) => new Date(Date.now() + offset * 86400_000).toLocaleDateString("en-CA"); // YYYY-MM-DD in local time
const shortDate = (s: string) => new Date(`${s}T00:00:00`).toLocaleDateString(undefined, { day: "numeric", month: "short" });
const isOpen = (x: SalesLead) => x.stage !== "Won" && x.stage !== "Lost";
const message = (e: unknown) => (e instanceof Error ? e.message : "Something went wrong");

type Run = (action: () => Promise<unknown>, done?: string) => Promise<boolean>;

const EMAIL_KEY = "sales-contact-email";
const CLOSINGS = [
  "If you'd like to try it, mail me at",
  "Happy to show you how it works. You can reach me at",
  "If that sounds useful, drop me a line at",
  "Glad to answer questions, my mail is",
];
/** The reply with the contact line. The closing differs from person to person, so replies do not look copied. */
function replyFor(x: { id: string; suggested_reply?: string }, email: string) {
  const closing = CLOSINGS[[...x.id].reduce((n, c) => n + c.charCodeAt(0), 0) % CLOSINGS.length];
  return email.trim() ? `${x.suggested_reply ?? ""}\n\n${closing} ${email.trim()}` : x.suggested_reply ?? "";
}

// ---- small pieces ---------------------------------------------------------------------------------
function Avatar({ name, size = "h-9 w-9 text-sm" }: { name: string; size?: string }) {
  const clean = name.replace(/^(u\/|@)/i, "").trim();
  const letters = clean.split(/[\s._-]+/).filter(Boolean).slice(0, 2).map((w) => w[0]).join("").toUpperCase() || "?";
  const tones = ["bg-sky-900 text-sky-100", "bg-emerald-950 text-emerald-300", "bg-amber-950 text-amber-300", "bg-red-950 text-red-300", "bg-violet-100 text-violet-800"];
  const tone = tones[[...clean].reduce((n, c) => n + c.charCodeAt(0), 0) % tones.length];
  return <span aria-hidden className={`inline-flex shrink-0 items-center justify-center rounded-full font-semibold ${size} ${tone}`}>{letters}</span>;
}

function Intent({ value }: { value: SalesLead["intent"] }) {
  return <span className={`inline-block rounded-full px-2 py-0.5 text-xs font-semibold capitalize ${INTENT[value]}`}>{value}</span>;
}

function Due({ x }: { x: SalesLead }) {
  if (!x.due) return <span className="text-slate-600">—</span>;
  const late = isOpen(x) && x.due < day();
  return <span className={`whitespace-nowrap ${late ? "font-semibold text-red-300" : "text-slate-300"}`}>{shortDate(x.due)}{late ? " · late" : ""}</span>;
}

function Ext({ href, children }: { href: string; children: ReactNode }) {
  return (
    <a href={href} target="_blank" rel="noreferrer noopener" onClick={(e) => e.stopPropagation()} className="inline-flex items-center gap-1 text-sky-600 hover:underline">
      {children} <ExternalLink size={12} aria-hidden />
    </a>
  );
}

function Blank({ icon: Icon, title, text, action }: { icon: typeof Users; title: string; text: string; action?: ReactNode }) {
  return (
    <div className={`${PANEL} flex flex-col items-center px-6 py-14 text-center`}>
      <span className="flex h-12 w-12 items-center justify-center rounded-full bg-sky-950 text-sky-600"><Icon size={22} aria-hidden /></span>
      <p className="mt-3 text-base font-semibold text-slate-100">{title}</p>
      <p className="mt-1 max-w-md text-sm text-slate-400">{text}</p>
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}

function Field({ label, children, wide }: { label: string; children: ReactNode; wide?: boolean }) {
  return (
    <label className={`flex flex-col gap-1 text-xs font-semibold text-slate-400 ${wide ? "col-span-2" : ""}`}>
      {label}
      {children}
    </label>
  );
}

/** How many rows of this height fit in the box, so a list never needs scrolling. */
function useFit(rowHeight: number): [(node: HTMLElement | null) => void, number] {
  const [node, setNode] = useState<HTMLElement | null>(null);
  const [rows, setRows] = useState(3);
  useEffect(() => {
    if (!node) return;
    const measure = () => setRows(Math.max(1, Math.floor(node.clientHeight / rowHeight)));
    measure();
    const watch = new ResizeObserver(measure);
    watch.observe(node);
    return () => watch.disconnect();
  }, [node, rowHeight]);
  return [setNode, rows];
}

function usePaged<T>(items: T[], size: number) {
  const [wanted, setPage] = useState(0);
  const pages = Math.max(1, Math.ceil(items.length / size));
  const page = Math.min(wanted, pages - 1);
  return { items: items.slice(page * size, (page + 1) * size), page, pages, setPage };
}

/** Previous and Next along the bottom; the arrow keys do the same. */
function Pager({ index, count, onGo, noun, extra }: { index: number; count: number; onGo: (i: number) => void; noun: string; extra?: ReactNode }) {
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement | null;
      if ((el && ["INPUT", "SELECT", "TEXTAREA"].includes(el.tagName)) || document.querySelector("[role=dialog]")) return;
      if (e.key === "ArrowRight" && index < count - 1) onGo(index + 1);
      if (e.key === "ArrowLeft" && index > 0) onGo(index - 1);
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [index, count, onGo]);
  return (
    <nav aria-label="Pages" className={`${PANEL} flex shrink-0 items-center justify-between gap-3 px-3 py-2`}>
      <button className={`${BTN2} w-32`} disabled={index <= 0} onClick={() => onGo(index - 1)}><ChevronLeft size={16} aria-hidden /> Previous</button>
      <span className="flex flex-wrap items-center justify-center gap-3 text-sm text-slate-400"><span>{noun} <strong className="text-slate-100">{count === 0 ? 0 : index + 1}</strong> of {count}</span>{extra}</span>
      <button className={`${BTN} w-32`} disabled={index >= count - 1} onClick={() => onGo(index + 1)}>Next <ChevronRight size={16} aria-hidden /></button>
    </nav>
  );
}

/** A panel that slides over the right side; Escape or the dimmed area closes it. */
function Drawer({ title, onClose, children, footer }: { title: ReactNode; onClose: () => void; children: ReactNode; footer: ReactNode }) {
  useEffect(() => {
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [onClose]);
  return (
    <div className="fixed inset-0 z-40 flex justify-end">
      <button aria-label="Close" tabIndex={-1} className="absolute inset-0 cursor-default bg-black/30" onClick={onClose} />
      <aside role="dialog" aria-modal="true" className="relative flex h-full w-full max-w-lg flex-col bg-white shadow-2xl">
        <header className="flex shrink-0 items-start justify-between gap-3 border-b border-slate-800 px-5 py-4">
          <div className="min-w-0">{title}</div>
          <button autoFocus aria-label="Close" onClick={onClose} className="rounded-md p-1 text-slate-400 hover:bg-slate-950"><X size={18} /></button>
        </header>
        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">{children}</div>
        <footer className="flex shrink-0 flex-wrap items-center gap-2 border-t border-slate-800 bg-slate-950/50 px-5 py-3">{footer}</footer>
      </aside>
    </div>
  );
}

/** Everything about one person, and what we do next. */
function LeadDrawer({ x, data, run, onClose }: { x: SalesLead; data: SalesOverview; run: Run; onClose: () => void }) {
  const [form, setForm] = useState({ stage: x.stage, owner: x.owner, next_step: x.next_step, due: x.due, notes: x.notes });
  const [copied, setCopied] = useState(false);
  const changed = (Object.keys(form) as (keyof typeof form)[]).some((k) => form[k] !== x[k]);
  const block = (label: string, text: string) => text && (
    <div>
      <p className="text-xs font-semibold text-slate-400">{label}</p>
      <p className="mt-0.5 text-sm text-slate-200">{text}</p>
    </div>
  );
  return (
    <Drawer
      onClose={onClose}
      title={
        <div className="flex items-center gap-3">
          <Avatar name={x.name} />
          <div className="min-w-0">
            <h2 className="truncate text-base font-semibold text-slate-100">{x.name}</h2>
            <p className="text-xs text-slate-500">{[x.platform, x.country, x.posted].filter(Boolean).join(" · ")}</p>
          </div>
        </div>
      }
      footer={
        <>
          <button className={BTN} disabled={!changed} onClick={async () => { if (await run(() => api.salesLeadSave(x.id, form), "Lead saved.")) onClose(); }}>Save changes</button>
          {data.isAdmin && (
            <button className={BTN2} disabled={!data.mailReady} title={x.emailed_at ? "Already e-mailed once" : "E-mail this person's details to the team"} onClick={() => run(() => api.salesEmail([x.id]), "E-mailed to the team.")}>
              <Mail size={15} aria-hidden /> {x.emailed_at ? "E-mail again" : "E-mail team"}
            </button>
          )}
          <button className="ml-auto inline-flex items-center gap-1 text-sm text-red-300 hover:underline" onClick={async () => { if (window.confirm(`Remove ${x.name} from the leads?`) && await run(() => api.salesLeadDelete(x.id))) onClose(); }}>
            <Trash2 size={14} aria-hidden /> Remove
          </button>
        </>
      }
    >
      <div className="space-y-4">
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <Intent value={x.intent} />
          {x.product && <span className="rounded-full bg-sky-950 px-2 py-0.5 text-xs font-semibold text-sky-300">{x.product}</span>}
          <span className="ml-auto flex gap-4">
            <Ext href={x.url}>Open post</Ext>
            {x.profile_url && <Ext href={x.profile_url}>Profile</Ext>}
          </span>
        </div>
        {block("Needs", x.need)}
        {block("Expects", x.expected_product)}
        {x.quote && <blockquote className="border-l-4 border-slate-700 pl-3 text-sm italic text-slate-400">“{x.quote}”</blockquote>}
        {block("Why it fits", x.why_fit)}
        {x.reply && block("They replied", x.reply)}
        {block("Follow-up you could post", x.follow_up ?? "")}
        {x.suggested_reply && (
          <div className="rounded-md border border-slate-800 bg-slate-950/60 p-3">
            <div className="flex items-center justify-between">
              <p className="text-xs font-semibold text-slate-400">Reply you could post</p>
              <button className="inline-flex items-center gap-1 text-xs text-sky-600 hover:underline" onClick={() => { navigator.clipboard?.writeText(replyFor(x, localStorage.getItem(EMAIL_KEY) ?? data.myEmail)).then(() => setCopied(true)).catch(() => {}); }}>
                <Copy size={12} aria-hidden /> {copied ? "Copied" : "Copy"}
              </button>
            </div>
            <p className="mt-1 text-sm text-slate-200">{x.suggested_reply}</p>
          </div>
        )}
        <div className="grid grid-cols-2 gap-3 border-t border-slate-800 pt-4">
          <Field label="Stage">
            <select value={form.stage} onChange={(e) => setForm({ ...form, stage: e.target.value })} className={INPUT}>
              {data.stages.map((s) => <option key={s}>{s}</option>)}
            </select>
          </Field>
          <Field label="Who is talking to them">
            <input maxLength={80} value={form.owner} onChange={(e) => setForm({ ...form, owner: e.target.value })} className={INPUT} />
          </Field>
          <Field label="Next step">
            <input maxLength={300} value={form.next_step} onChange={(e) => setForm({ ...form, next_step: e.target.value })} className={INPUT} />
          </Field>
          <Field label="Do it by">
            <input type="date" value={form.due} onChange={(e) => setForm({ ...form, due: e.target.value })} className={INPUT} />
          </Field>
          <Field label="Notes" wide>
            <textarea rows={4} maxLength={1500} value={form.notes} onChange={(e) => setForm({ ...form, notes: e.target.value })} className={AREA} />
          </Field>
        </div>
      </div>
    </Drawer>
  );
}

// ---- Find customers -------------------------------------------------------------------------------
function Find({ data, run, goLeads }: { data: SalesOverview; run: Run; goLeads: () => void }) {
  const [product, setProduct] = useState("");
  const [countries, setCountries] = useState<string[]>(data.countries);
  const [note, setNote] = useState("");
  const [email, setEmail] = useState(data.isAdmin && data.mailReady);
  const running = data.jobs.filter((j) => j.status === "running").length;
  const past = usePaged(data.jobs.filter((j) => j.kind !== "wishes"), 1);
  return (
    <div className="grid h-full min-h-0 content-start gap-3 overflow-y-auto lg:grid-cols-3 lg:content-stretch lg:overflow-hidden">
      <div className="contents">
        <section className={`${PANEL} p-4`}>
          <h2 className="text-sm font-semibold text-slate-100">Search now</h2>
          <p className="mt-0.5 text-[13px] text-slate-400">Public posts and comments from people asking for what we sell.</p>
          <div className="mt-3 space-y-3">
            <Field label="Product">
              <select value={product} onChange={(e) => setProduct(e.target.value)} className={INPUT}>
                <option value="">All products, and what else people ask for</option>
                {data.products.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
              </select>
            </Field>
            <div className="flex flex-wrap gap-2">
              {data.countries.map((c) => {
                const on = countries.includes(c);
                return (
                  <button key={c} aria-pressed={on} onClick={() => setCountries(on ? countries.filter((v) => v !== c) : [...countries, c])}
                    className={`rounded-full border px-3 py-1 text-xs font-semibold ${on ? "border-sky-600 bg-sky-950 text-sky-600" : "border-slate-700 text-slate-400 hover:bg-slate-950"}`}>
                    {c}
                  </button>
                );
              })}
            </div>
            <Field label="Anything else to look for (optional)">
              <input placeholder="e.g. schools that want Tamil learning games" maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} className={INPUT} />
            </Field>
            {data.isAdmin && (
              <label className="flex items-center gap-2 text-sm text-slate-300" title={data.mailTo.join(", ")}>
                <input type="checkbox" checked={email} disabled={!data.mailReady} onChange={(e) => setEmail(e.target.checked)} />
                E-mail new people to the team ({data.mailTo.length})
              </label>
            )}
            <button className={`${BTN} w-full`} disabled={countries.length === 0 || running >= 2} onClick={() => run(() => api.salesSearch({ product_id: product, countries, note, email }), "Search started. It takes several minutes.")}>
              <Search size={15} aria-hidden /> Find customers
            </button>
          </div>
        </section>

        <section className={`${PANEL} p-4`}>
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-slate-100">Automatic search</h2>
            <label className="flex items-center gap-2 text-xs font-semibold text-slate-300">
              <input type="checkbox" checked={data.auto.on} disabled={!data.isAdmin} onChange={(e) => run(() => api.salesAutoSave({ ...data.auto, on: e.target.checked }))} />
              {data.auto.on ? "On" : "Off"}
            </label>
          </div>
          <div className="mt-3 space-y-3">
            <Field label="How often">
              <select value={data.auto.minutes} disabled={!data.isAdmin} onChange={(e) => run(() => api.salesAutoSave({ ...data.auto, minutes: Number(e.target.value) }))} className={INPUT}>
                {[[30, "Every 30 minutes"], [60, "Every hour"], [180, "Every 3 hours"], [360, "Every 6 hours"], [720, "Every 12 hours"], [1440, "Once a day"]].map(([v, label]) => <option key={v} value={v}>{label}</option>)}
              </select>
            </Field>
            <label className="flex items-center gap-2 text-sm text-slate-300" title={data.mailTo.join(", ")}>
              <input type="checkbox" checked={data.auto.email} disabled={!data.isAdmin} onChange={(e) => run(() => api.salesAutoSave({ ...data.auto, email: e.target.checked }))} />
              E-mail new people to the team
            </label>
            {data.isAdmin && (
              <button className={`${BTN2} w-full`} title="Sends a test Sales e-mail to your own address only" onClick={() => run(() => api.salesTestMail(), "Test e-mail sent to your address. Check your inbox.")}>
                <Mail size={15} aria-hidden /> Send test e-mail
              </button>
            )}
            <p className="text-xs text-slate-500">
              Every other search is for product demand; the rest take one product at a time. Each uses the Claude limit.
              {data.auto.last ? ` Last started ${formatWhen(data.auto.last)}.` : ""}
            </p>
            {!data.mailReady && <p className="rounded-md bg-amber-950 px-2.5 py-1.5 text-xs text-amber-300">E-mail is not ready: it needs the radar mailbox and at least one recipient.</p>}
          </div>
        </section>
      </div>

      <div className="flex min-h-0 min-w-0 flex-col gap-3">
        <h2 className="text-sm font-semibold text-slate-200">Recent searches</h2>
        {data.jobs.every((j) => j.kind === "wishes") && <Blank icon={Radar} title="No searches yet" text="Start one on the left. The automatic search also shows here when it runs." />}
        <div className="min-h-0 flex-1 overflow-hidden">
        {past.items.map((j) => (
          <article key={j.id} className={`${PANEL} p-4`}>
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-sm font-semibold text-slate-100">{j.title}</h3>
              {j.auto && <span className="rounded-full bg-slate-950 px-2 py-0.5 text-[11px] font-semibold text-slate-400">Automatic</span>}
              <span className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${j.status === "done" ? "bg-emerald-950 text-emerald-300" : j.status === "error" ? "bg-red-950 text-red-300" : "bg-sky-950 text-sky-300"}`}>
                {j.status === "done" ? "Done" : j.status === "error" ? "Failed" : "Searching"}
              </span>
              <span className="ml-auto text-xs text-slate-500">{formatWhen(j.started)}</span>
            </div>
            <p className="text-xs text-slate-500">{j.countries.join(", ")}</p>

            <div className="mt-2 space-y-1.5 text-sm text-slate-300">
              {j.status === "running" && <Spinner label="Claude is searching. You can leave this page; the results are saved." />}
              {j.status === "error" && <p className="text-red-300">{j.error}</p>}
              {j.status === "done" && (
                <>
                  <p><strong className="text-slate-100">{j.found}</strong> {j.kind === "replies" ? (j.found === 1 ? "reply" : "replies") : `new ${j.found === 1 ? "person" : "people"} found`}. {j.found > 0 && <button className="text-sky-600 hover:underline" onClick={goLeads}>View leads</button>}</p>
                  {j.summary && <p className="line-clamp-4 text-slate-400" title={j.summary}>{j.summary}</p>}
                  {j.mail && <p className="text-slate-400">{j.mail}</p>}
                  {j.demand.length > 0 && (
                    <div className="border-t border-slate-800 pt-2">
                      <p className="text-xs font-semibold text-slate-400">People are also asking for</p>
                      <ul className="list-disc pl-5 text-[13px]">
                        {j.demand.slice(0, 3).map((d, i) => <li key={i}>{d.idea}{d.who ? ` (${d.who})` : ""} {d.example_url && <Ext href={d.example_url}>example</Ext>}</li>)}
                      </ul>
                    </div>
                  )}
                </>
              )}
            </div>
          </article>
        ))}
        </div>
        {past.pages > 1 && <Pager index={past.page} count={past.pages} onGo={past.setPage} noun="Search" />}
      </div>
    </div>
  );
}

// ---- Products -------------------------------------------------------------------------------------
const NEW_PRODUCT = { id: "", name: "", description: "", audience: "" };

function ProductDrawer({ product, run, onClose }: { product: SalesProduct; run: Run; onClose: () => void }) {
  const [form, setForm] = useState<SalesProduct>(product);
  return (
    <Drawer
      onClose={onClose}
      title={<h2 className="text-base font-semibold text-slate-100">{product.id ? "Edit product" : "Add product"}</h2>}
      footer={
        <>
          <button form="sales-product" type="submit" className={BTN}>Save product</button>
          <button type="button" className={BTN2} onClick={onClose}>Cancel</button>
        </>
      }
    >
      <form id="sales-product" className="grid grid-cols-2 gap-4" onSubmit={async (e) => { e.preventDefault(); if (await run(() => api.salesProductSave(form.id, form), "Product saved.")) onClose(); }}>
        <Field label="Name" wide><input required maxLength={80} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} className={INPUT} /></Field>
        <Field label="What it does" wide><textarea required rows={6} maxLength={1500} value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} className={AREA} /></Field>
        <Field label="Who may buy it" wide><textarea rows={3} maxLength={400} value={form.audience} onChange={(e) => setForm({ ...form, audience: e.target.value })} className={AREA} /></Field>
      </form>
    </Drawer>
  );
}

function Products({ data, run }: { data: SalesOverview; run: Run }) {
  const [edit, setEdit] = useState<SalesProduct | null>(null);
  const cols = useMedia("(min-width: 1280px)") ? 3 : 2;
  const [box, rows] = useFit(250);
  const paged = usePaged(data.products, rows * cols);
  return (
    <div className="flex h-full min-h-0 flex-col gap-3">
      <div className="flex items-center justify-between gap-3">
        <p className="text-sm text-slate-400">{data.products.length} {data.products.length === 1 ? "product" : "products"}. Searches look for buyers of these.</p>
        <button className={BTN} onClick={() => setEdit(NEW_PRODUCT)}><Plus size={15} aria-hidden /> Add product</button>
      </div>
      {data.products.length === 0 && <Blank icon={Package} title="No products yet" text="Add a product so Claude knows what buyers to look for." />}
      <div ref={box} className="min-h-0 flex-1 overflow-hidden">
      <div className="grid gap-3" style={{ gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))` }}>
        {paged.items.map((p) => {
          const mine = data.leads.filter((x) => x.product === p.name);
          const stats: [string, number][] = [["Leads", mine.length], ["In progress", mine.filter((x) => isOpen(x) && x.stage !== "New").length], ["Won", mine.filter((x) => x.stage === "Won").length]];
          return (
            <article key={p.id} className={`${PANEL} flex flex-col`}>
              <div className="flex items-center gap-3 px-4 pt-4">
                <Avatar name={p.name} size="h-10 w-10 text-sm" />
                <h3 className="min-w-0 flex-1 truncate text-base font-semibold text-slate-100">{p.name}</h3>
                <button aria-label={`Edit ${p.name}`} title="Edit" onClick={() => setEdit(p)} className="rounded-md p-1.5 text-slate-400 hover:bg-slate-950"><Pencil size={15} /></button>
                <button aria-label={`Delete ${p.name}`} title="Delete" onClick={() => window.confirm(`Delete the product ${p.name}?`) && run(() => api.salesProductDelete(p.id))} className="rounded-md p-1.5 text-slate-400 hover:bg-red-950 hover:text-red-300"><Trash2 size={15} /></button>
              </div>
              <div className="flex-1 px-4 py-3">
                <p className="line-clamp-3 text-sm text-slate-300" title={p.description}>{p.description}</p>
                {p.audience && (
                  <>
                    <p className="mt-3 text-xs font-semibold text-slate-400">Who may buy</p>
                    <p className="line-clamp-2 text-[13px] text-slate-300" title={p.audience}>{p.audience}</p>
                  </>
                )}
              </div>
              <dl className="grid grid-cols-3 divide-x divide-slate-800 border-t border-slate-800 text-center">
                {stats.map(([label, value]) => (
                  <div key={label} className="py-2.5">
                    <dd className="text-lg font-semibold text-slate-100">{value}</dd>
                    <dt className="text-xs text-slate-500">{label}</dt>
                  </div>
                ))}
              </dl>
            </article>
          );
        })}
      </div>
      </div>
      {paged.pages > 1 && <Pager index={paged.page} count={paged.pages} onGo={paged.setPage} noun="Page" />}
      {edit && <ProductDrawer product={edit} run={run} onClose={() => setEdit(null)} />}
    </div>
  );
}

// ---- Leads: one person per screen -----------------------------------------------------------------
function LeadCard({ x, data, run }: { x: SalesLead; data: SalesOverview; run: Run }) {
  const [owner, setOwner] = useState(x.owner);
  const [step, setStep] = useState(x.next_step);
  const [notes, setNotes] = useState(x.notes);
  const [email, setEmail] = useState(() => localStorage.getItem(EMAIL_KEY) ?? data.myEmail);
  useEffect(() => { setOwner(x.owner); setStep(x.next_step); setNotes(x.notes); }, [x.owner, x.next_step, x.notes]);
  const save = (body: Parameters<typeof api.salesLeadSave>[1]) => run(() => api.salesLeadSave(x.id, body));
  const text = x.reply ? x.follow_up ?? "" : x.suggested_reply ? replyFor(x, email) : "";
  const send = () => {
    navigator.clipboard?.writeText(text).catch(() => {});
    window.open(x.url, "_blank", "noopener,noreferrer");
    if (x.stage === "New") run(() => api.salesLeadSave(x.id, { stage: "Contacted", owner: x.owner || data.myEmail.split("@")[0] }), "Reply copied. Paste it in the post. Moved to Contacted.");
    else if (x.reply) run(() => api.salesLeadSave(x.id, { next_step: "Check for their reply" }), "Follow-up copied. Paste it in the post.");
  };
  return (
    <div className="grid h-full min-h-0 gap-3 overflow-y-auto lg:grid-cols-[1fr_24rem] lg:overflow-hidden">
      <article className={`${PANEL} flex min-h-0 flex-col overflow-hidden`}>
        <header className="flex shrink-0 flex-wrap items-center gap-3 border-b border-slate-800 px-5 py-3">
          <Avatar name={x.name} size="h-11 w-11 text-base" />
          <div className="min-w-0 flex-1">
            <h2 className="truncate text-lg font-semibold text-slate-100">{x.name}</h2>
            <p className="truncate text-xs text-slate-500">{[x.platform, x.country, x.posted].filter(Boolean).join(" · ")}</p>
          </div>
          <Intent value={x.intent} />
          {x.product && <span className="rounded-full bg-sky-950 px-2.5 py-0.5 text-xs font-semibold text-sky-300">{x.product}</span>}
          <span className="flex gap-3 text-sm">
            <Ext href={x.url}>Open post</Ext>
            {x.profile_url && <Ext href={x.profile_url}>Profile</Ext>}
          </span>
          {data.isAdmin && (
            <button aria-label="E-mail team" className={`${BTN2} !px-2`} disabled={!data.mailReady} title={x.emailed_at ? "E-mail to the team again" : "E-mail this person's details to the team"} onClick={() => run(() => api.salesEmail([x.id]), "E-mailed to the team.")}>
              <Mail size={15} aria-hidden />
            </button>
          )}
          <button aria-label="Remove" title="Remove this lead" className={`${BTN2} !px-2 !text-red-300`} onClick={() => window.confirm(`Remove ${x.name} from the leads?`) && run(() => api.salesLeadDelete(x.id))}>
            <Trash2 size={15} aria-hidden />
          </button>
        </header>
        <div className="min-h-0 flex-1 space-y-2 overflow-hidden px-5 py-2.5">
          <div>
            <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">What they need</p>
            <p className="line-clamp-3 text-lg leading-snug text-slate-100 [@media(max-height:760px)]:line-clamp-2 [@media(max-height:760px)]:text-base" title={x.need}>{x.need}</p>
          </div>
          {x.reply ? (
            <blockquote className="line-clamp-3 rounded-md bg-emerald-950 px-3 py-2 text-sm text-emerald-300" title={x.reply}><strong>They replied: </strong>{x.reply}</blockquote>
          ) : (
            <>
              {x.expected_product && <p className="line-clamp-2 text-sm text-slate-300 [@media(max-height:760px)]:line-clamp-1" title={x.expected_product}><strong>Expects: </strong>{x.expected_product}</p>}
              {x.quote && <blockquote className="line-clamp-2 border-l-4 border-sky-600 pl-3 text-sm italic text-slate-400 [@media(max-height:760px)]:line-clamp-1" title={x.quote}>“{x.quote}”</blockquote>}
              {x.why_fit && <p className="line-clamp-2 text-sm text-slate-400 [@media(max-height:760px)]:hidden" title={x.why_fit}><strong>Why it fits: </strong>{x.why_fit}</p>}
            </>
          )}
          {text && (
            <div className="rounded-md border border-slate-800 bg-slate-950/60 px-3 py-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-xs font-semibold text-slate-400">{x.reply ? "Follow-up you could post" : "Reply you could post"}</p>
                {!x.reply && (
                  <input type="email" aria-label="E-mail to put in the reply" title="Your e-mail, added at the end of the reply" placeholder="Your e-mail" value={email}
                    onChange={(e) => { setEmail(e.target.value); localStorage.setItem(EMAIL_KEY, e.target.value); }} className={`${INPUT} !h-7 min-w-0 flex-1 !text-xs`} />
                )}
                <button className={`${BTN} !h-7 !px-3 !text-xs`} onClick={send}><Copy size={12} aria-hidden /> Copy and open post</button>
              </div>
              <p className="mt-1 line-clamp-3 text-sm text-slate-200 [@media(max-height:760px)]:line-clamp-2 [@media(max-height:640px)]:line-clamp-1" title={text}>{text}</p>
            </div>
          )}
        </div>
      </article>

      <aside className={`${PANEL} flex min-h-0 flex-col gap-2 overflow-hidden p-3`}>
        <div className="grid shrink-0 grid-cols-2 gap-2">
          <Field label="Stage">
            <select value={x.stage} onChange={(e) => save({ stage: e.target.value })} className={`${INPUT} min-w-0 !border-sky-600 font-semibold`}>
              {data.stages.map((v) => <option key={v}>{v}</option>)}
            </select>
          </Field>
          <Field label="Who is talking"><input maxLength={80} value={owner} onChange={(e) => setOwner(e.target.value)} onBlur={() => owner !== x.owner && save({ owner })} className={`${INPUT} min-w-0`} /></Field>
          <Field label="Next step"><input maxLength={300} value={step} onChange={(e) => setStep(e.target.value)} onBlur={() => step !== x.next_step && save({ next_step: step })} className={`${INPUT} min-w-0`} /></Field>
          <Field label="Do it by"><input type="date" value={x.due} onChange={(e) => save({ due: e.target.value })} className={`${INPUT} min-w-0`} /></Field>
        </div>
        <textarea aria-label="Notes" placeholder="Notes" maxLength={1500} value={notes} onChange={(e) => setNotes(e.target.value)} onBlur={() => notes !== x.notes && save({ notes })} className={`${AREA} min-h-0 flex-1 resize-none`} />
        <p className="shrink-0 text-xs text-slate-500">Changes save by themselves.</p>
      </aside>
    </div>
  );
}

function Leads({ data, run }: { data: SalesOverview; run: Run }) {
  const [text, setText] = useState("");
  const [product, setProduct] = useState("");
  const [at, setAt] = useState({ id: "", index: 0 }); // by person, so a new arrival does not change who is on screen
  const q = text.trim().toLowerCase();
  const shown = data.leads.filter((x) => (!product || x.product === product) && (!q || [x.name, x.need, x.owner, x.country, x.platform].some((v) => v.toLowerCase().includes(q))));
  const found = shown.findIndex((x) => x.id === at.id);
  const index = found >= 0 ? found : Math.min(at.index, Math.max(0, shown.length - 1));
  const x = shown[index];
  const go = (i: number) => setAt({ id: shown[i]?.id ?? "", index: i });
  const fresh = shown.filter((v) => !v.emailed_at).slice(0, 50);
  if (data.leads.length === 0) return <Blank icon={Users} title="No leads yet" text="Run a search on “Find customers”. People who need your products will be listed here." />;
  return (
    <div className="flex h-full min-h-0 flex-col gap-3">
      <div className="flex shrink-0 flex-wrap items-center gap-2">
        <span className="relative min-w-[14rem] flex-1">
          <Search size={15} aria-hidden className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-500" />
          <input aria-label="Search leads" placeholder="Search name, need, owner or country" value={text} onChange={(e) => { setText(e.target.value); setAt({ id: "", index: 0 }); }} className={`${INPUT} w-full pl-9`} />
        </span>
        <select aria-label="Filter by product" value={product} onChange={(e) => { setProduct(e.target.value); setAt({ id: "", index: 0 }); }} className={INPUT}>
          <option value="">All products</option>
          {data.products.map((p) => <option key={p.id}>{p.name}</option>)}
        </select>
        {data.isAdmin && fresh.length > 0 && (
          <button className={BTN2} disabled={!data.mailReady} title={data.mailTo.join(", ")}
            onClick={() => window.confirm(`E-mail ${fresh.length} leads to ${data.mailTo.length} people?`) && run(() => api.salesEmail(fresh.map((v) => v.id)), "E-mailed to the team.")}>
            <Mail size={15} aria-hidden /> E-mail {fresh.length} unsent
          </button>
        )}
      </div>
      <div className="min-h-0 flex-1">
        {x ? <LeadCard key={x.id} x={x} data={data} run={run} /> : <p className="py-10 text-center text-sm text-slate-500">No lead matches this search.</p>}
      </div>
      <Pager index={index} count={shown.length} onGo={go} noun="Lead" />
    </div>
  );
}

// ---- Stage: pick a step of the funnel, see its people -----------------------------------------------
function Stages({ data, run, open }: { data: SalesOverview; run: Run; open: (id: string) => void }) {
  const [stage, setStage] = useState(data.stages[0]);
  const cols = useMedia("(min-width: 1280px)") ? 3 : 2;
  const [box, setBox] = useState<HTMLDivElement | null>(null);
  const [rows, setRows] = useState(2);
  useEffect(() => {
    if (!box) return;
    // at least two rows (six people); taller screens get more. 12 is the gap between cards.
    const measure = () => setRows(Math.max(2, Math.floor((box.clientHeight + 12) / (130 + 12))));
    measure();
    const watch = new ResizeObserver(measure);
    watch.observe(box);
    return () => watch.disconnect();
  }, [box]);
  const checking = data.jobs.some((j) => j.kind === "replies" && j.status === "running");
  const list = data.leads.filter((x) => x.stage === stage);
  const paged = usePaged(list, rows * cols);
  const at = data.stages.indexOf(stage);
  const back = at > 0 && stage !== "Lost" ? data.stages[at - 1] : "";
  const forward = stage !== "Won" && stage !== "Lost" ? data.stages[at + 1] : "";
  const move = (id: string, to: string) => run(() => api.salesLeadSave(id, { stage: to }), `Moved to ${to}.`);
  return (
    <div className="flex h-full min-h-0 flex-col gap-3">
      <div className="grid shrink-0 grid-cols-6 gap-1.5" role="group" aria-label="Stages">
        {data.stages.map((v) => {
          const count = data.leads.filter((x) => x.stage === v).length;
          return (
            <button key={v} aria-pressed={v === stage} onClick={() => { setStage(v); paged.setPage(0); }}
              className={`flex items-center justify-between gap-2 rounded-lg border px-3 py-1.5 text-left ${v === stage ? "border-sky-600 bg-sky-600 text-white shadow" : "border-slate-800 bg-white text-slate-200 hover:border-sky-600"}`}>
              <span className="flex items-center gap-2 text-xs font-semibold">
                <span aria-hidden className={`h-2 w-2 rounded-full ${v === stage ? "bg-white" : STAGE_DOT[v]}`} /> <span className="truncate">{v}</span>
              </span>
              <span className="text-lg font-semibold leading-tight">{count}</span>
            </button>
          );
        })}
      </div>
      <div ref={setBox} className="min-h-0 flex-1 overflow-hidden">
        {list.length === 0 ? <p className="py-10 text-center text-sm text-slate-500">Nobody is at “{stage}” yet.</p> : (
          <div className="grid h-full gap-3" style={{ gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))`, gridTemplateRows: `repeat(${rows}, minmax(0, 1fr))` }}>
            {paged.items.map((x) => (
              <article key={x.id} className={`${PANEL} flex min-h-0 min-w-0 flex-col overflow-hidden px-3 py-2`}>
                <button className="flex items-center gap-2 text-left" onClick={() => open(x.id)}>
                  <Avatar name={x.name} size="h-7 w-7 text-xs" />
                  <span className="min-w-0 flex-1 truncate text-sm font-semibold text-slate-100 hover:text-sky-600">{x.name}</span>
                  {x.product && <span className="shrink-0 rounded-full bg-sky-950 px-2 py-0.5 text-[11px] font-semibold text-sky-300">{x.product}</span>}
                </button>
                <p className={`mt-1 truncate text-[13px] ${x.reply ? "font-semibold text-emerald-300" : "text-slate-300"}`} title={x.reply || x.need}>{x.reply ? `Replied: ${x.reply}` : x.need}</p>
                <p className="mt-auto flex items-center justify-between gap-2 pb-1 text-xs text-slate-500">
                  <span className="truncate">{x.owner || "Unassigned"}</span>
                  {x.due && <Due x={x} />}
                </p>
                <div className="flex shrink-0 gap-2 border-t border-slate-800 pt-1.5">
                  {back && <button aria-label={`Move ${x.name} back to ${back}`} title={`Back to ${back}`} onClick={() => move(x.id, back)} className="h-7 rounded-md border border-slate-700 px-2 text-slate-400 hover:bg-slate-950"><ChevronLeft size={14} /></button>}
                  <button onClick={() => open(x.id)} className="h-7 rounded-md border border-slate-700 px-3 text-xs font-semibold text-slate-300 hover:bg-slate-950">Details</button>
                  {forward && <button onClick={() => move(x.id, forward)} className="ml-auto inline-flex h-7 items-center gap-1 rounded-md bg-sky-950 px-3 text-xs font-semibold text-sky-600 hover:bg-sky-900">Move to {forward} <ChevronRight size={14} aria-hidden /></button>}
                </div>
              </article>
            ))}
          </div>
        )}
      </div>
      <Pager index={paged.page} count={paged.pages} onGo={paged.setPage} noun="Page" extra={
        <button className={`${BTN2} !h-8`} disabled={checking} title="Claude opens the posts again and tells you who answered. It also runs by itself every 6 hours."
          onClick={() => run(() => api.salesReplyCheck(), "Checking replies. It takes a few minutes.")}>
          <MessageSquare size={14} aria-hidden /> {checking ? "Checking…" : "Check replies"}
        </button>
      } />
    </div>
  );
}

// ---- Next step ------------------------------------------------------------------------------------
function NextSteps({ data, open, goLeads }: { data: SalesOverview; open: (id: string) => void; goLeads: () => void }) {
  const now = day();
  const week = day(7);
  const todo = data.leads.filter((x) => isOpen(x) && (x.next_step || x.due)).sort((a, b) => (a.due || "9999").localeCompare(b.due || "9999"));
  const [box, rows] = useFit(62);
  const paged = usePaged(todo, rows);
  const when = (x: SalesLead) => (!x.due ? "No date" : x.due < now ? "Late" : x.due <= week ? "This week" : "Later");
  const tone: Record<string, string> = { Late: "bg-red-950 text-red-300", "This week": "bg-amber-950 text-amber-300", Later: "bg-slate-950 text-slate-400", "No date": "bg-slate-950 text-slate-400" };
  if (todo.length === 0) {
    return <Blank icon={CalendarClock} title="Nothing to follow up" text="Open a lead and write its next step and date. It will show here."
      action={data.leads.length > 0 && <button className={BTN} onClick={goLeads}>Go to leads</button>} />;
  }
  return (
    <div className="mx-auto flex h-full min-h-0 w-full max-w-4xl flex-col gap-3">
      <div ref={box} className="min-h-0 flex-1 overflow-hidden">
        <ul className={`${PANEL} divide-y divide-slate-800`}>
          {paged.items.map((x) => (
            <li key={x.id}>
              <button onClick={() => open(x.id)} className="flex h-[60px] w-full items-center gap-3 px-4 text-left hover:bg-slate-950/60">
                <span className={`w-20 shrink-0 rounded-full py-0.5 text-center text-xs font-semibold ${tone[when(x)]}`}>{when(x)}</span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm font-semibold text-slate-100">{x.next_step || "No next step written"}</span>
                  <span className="block truncate text-xs text-slate-500">{[x.name, x.product, x.stage, x.owner || "Unassigned"].filter(Boolean).join(" · ")}</span>
                </span>
                <span className="text-sm"><Due x={x} /></span>
              </button>
            </li>
          ))}
        </ul>
      </div>
      <Pager index={paged.page} count={paged.pages} onGo={paged.setPage} noun="Page" />
    </div>
  );
}

/** Answer one person on the demand list: write it, post it by hand, and they move to Contacted. */
function WishDrawer({ x, data, run, onClose }: { x: SalesWish; data: SalesOverview; run: Run; onClose: () => void }) {
  const email = localStorage.getItem(EMAIL_KEY) ?? data.myEmail;
  const [text, setText] = useState(x.suggested_reply ? replyFor(x, email) : "");
  const [writing, setWriting] = useState(false);
  const write = async () => {
    setWriting(true);
    await run(async () => { const { reply } = await api.salesWishReply(x.id); setText(replyFor({ id: x.id, suggested_reply: reply }, email)); });
    setWriting(false);
  };
  const send = () => {
    navigator.clipboard?.writeText(text).catch(() => {});
    window.open(x.url, "_blank", "noopener,noreferrer");
    run(() => api.salesWishContact(x.id), "Reply copied. Paste it in the post. Now in Contacted.").then((ok) => { if (ok) onClose(); });
  };
  return (
    <Drawer
      onClose={onClose}
      title={<div><h2 className="truncate text-base font-semibold text-slate-100">Reply to {x.name}</h2><p className="text-xs text-slate-500">{[x.platform, x.country, x.posted].filter(Boolean).join(" · ")}</p></div>}
      footer={
        <>
          <button className={BTN} disabled={!text.trim()} onClick={send}><Copy size={15} aria-hidden /> Copy and open post</button>
          <button className={BTN2} disabled={writing} onClick={write}>{writing ? "Writing…" : text ? "Write again" : "Write reply"}</button>
          <span className="ml-auto text-sm"><Ext href={x.url}>Open post</Ext></span>
        </>
      }
    >
      <div className="space-y-3">
        <p className="text-sm text-slate-200">{x.wanted}</p>
        {x.quote && <blockquote className="border-l-4 border-slate-700 pl-3 text-sm italic text-slate-400">“{x.quote}”</blockquote>}
        <textarea aria-label="Your reply" rows={10} value={text} onChange={(e) => setText(e.target.value)} placeholder="Press “Write reply”, or write your own." className={AREA} />
        {x.contacted_at && <p className="text-xs text-emerald-300">Already contacted.</p>}
      </div>
    </Drawer>
  );
}

// ---- Product demand: what people say they would pay for --------------------------------------------
function Demand({ data, run }: { data: SalesOverview; run: Run }) {
  const [text, setText] = useState("");
  const [country, setCountry] = useState("");
  const [platform, setPlatform] = useState("");
  const [replyId, setReplyId] = useState("");
  const all = data.wishes;
  const replying = all.find((x) => x.id === replyId);
  const job = data.jobs.find((j) => j.kind === "wishes");
  const running = job?.status === "running";
  const mail = data.wishMailState;
  const uniq = (pick: (x: SalesWish) => string) => [...new Set(all.map(pick).filter(Boolean))].sort();
  const q = text.trim().toLowerCase();
  const shown = all.filter((x) => (!country || x.country === country) && (!platform || x.platform === platform)
    && (!q || [x.wanted, x.category, x.name, x.price].some((v) => v.toLowerCase().includes(q))));
  const [box, rows] = useFit(68);
  const paged = usePaged(shown, Math.max(1, rows - 1)); // one row's room is the table heading
  const stats: [string, string][] = [
    ["People", String(all.length)],
    ["Said a price", String(all.filter((x) => x.price).length)],
    ["Sources", String(uniq((x) => x.platform).length)],
    ["Last e-mail", mail.last ? formatWhen(mail.last) : "Not yet"],
  ];
  return (
    <div className="flex h-full min-h-0 flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="max-w-2xl text-sm text-slate-400 [@media(max-height:700px)]:hidden">Business owners and others in the US, UK, Europe and India who ask or wish for an app, or say they would pay. Searching and e-mail are automatic: every hour the team gets only the new ones. Nothing new, no e-mail.</p>
        <span className="flex gap-2">
          {data.isAdmin && (
            <button className={BTN2} disabled={!data.mailReady || all.every((x) => !!x.emailed_at)} title={data.mailTo.join(", ")}
              onClick={() => window.confirm(`E-mail the new entries to ${data.mailTo.length} people now?`) && run(() => api.salesWishEmail(), "Demand e-mail sent.")}>
              <Mail size={15} aria-hidden /> E-mail now
            </button>
          )}
          <button className={BTN} disabled={running} onClick={() => run(() => api.salesWishSearch(), "Search started. It takes several minutes.")}>
            <Search size={15} aria-hidden /> {running ? "Searching…" : "Find demand now"}
          </button>
        </span>
      </div>
      <dl className="grid grid-cols-2 gap-3 md:grid-cols-4 [@media(max-height:700px)]:hidden">
        {stats.map(([label, value]) => (
          <div key={label} className={`${PANEL} flex items-baseline justify-between gap-2 px-3 py-1.5`}>
            <dt className="text-xs text-slate-500">{label}</dt>
            <dd className="text-sm font-semibold text-slate-100">{value}</dd>
          </div>
        ))}
      </dl>
      {job && (
        <div className={`${PANEL} truncate px-4 py-1.5 text-sm text-slate-300`}>
          {running ? <Spinner label="Claude is searching. You can leave this page; the results are saved." />
            : job.status === "error" ? <span className="text-red-300">Last search failed: {job.error}</span>
            : <span>Last search {formatWhen(job.started)}: <strong>{job.found}</strong> new. {job.summary} {job.mail}</span>}
        </div>
      )}
      {!data.auto.on || !data.auto.email ? <p className="rounded-md bg-amber-950 px-3 py-2 text-sm text-amber-300">The hourly e-mail is off: switch on the automatic search and its e-mail on “Find customers”.</p>
        : !data.mailReady ? <p className="rounded-md bg-amber-950 px-3 py-2 text-sm text-amber-300">E-mail is not ready: it needs the radar mailbox and at least one recipient.</p>
        : mail.note ? <p className="text-xs text-slate-500">{mail.note}</p> : null}
      {all.length === 0 ? (
        <Blank icon={Lightbulb} title="Nothing collected yet" text="Press “Find demand now”, or wait for the automatic search." />
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <span className="relative min-w-[14rem] flex-1">
              <Search size={15} aria-hidden className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-500" />
              <input aria-label="Search product demand" placeholder="Search product, person or price" value={text} onChange={(e) => setText(e.target.value)} className={`${INPUT} w-full pl-9`} />
            </span>
            <select aria-label="Filter by country" value={country} onChange={(e) => setCountry(e.target.value)} className={INPUT}>
              <option value="">All countries</option>
              {uniq((x) => x.country).map((c) => <option key={c}>{c}</option>)}
            </select>
            <select aria-label="Filter by source" value={platform} onChange={(e) => setPlatform(e.target.value)} className={INPUT}>
              <option value="">All sources</option>
              {uniq((x) => x.platform).map((c) => <option key={c}>{c}</option>)}
            </select>
          </div>
          <div ref={box} className="min-h-0 flex-1 overflow-hidden">
            <div className={`${PANEL} overflow-x-auto overflow-y-hidden`}>
            <table className="w-full min-w-[60rem] table-fixed text-left text-sm">
              <thead className="border-b border-slate-800 bg-slate-950/60 text-xs font-semibold text-slate-400">
                <tr>
                  <th className="px-4 py-2.5">Product they want</th>
                  <th className="w-52 px-3 py-2.5">Person</th>
                  <th className="w-32 px-3 py-2.5">Subscription</th>
                  <th className="w-32 px-3 py-2.5">Will pay</th>
                  <th className="w-32 px-3 py-2.5">Source</th>
                  <th className="w-36 px-2 py-2.5"><span className="sr-only">Reply or remove</span></th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800">
                {paged.items.map((x) => (
                  <tr key={x.id} className="h-[68px] align-middle hover:bg-slate-950/60">
                    <td className="px-4 py-1">
                      <p className="truncate font-medium text-slate-100" title={x.wanted}>{x.wanted}</p>
                      {x.quote && <p className="truncate text-[13px] italic text-slate-500" title={x.quote}>“{x.quote}”</p>}
                    </td>
                    <td className="px-3 py-1">
                      <span className="flex items-center gap-2">
                        <Avatar name={x.name} size="h-8 w-8 text-xs" />
                        <span className="min-w-0">
                          {x.profile_url ? <a href={x.profile_url} target="_blank" rel="noreferrer noopener" className="block truncate font-semibold text-slate-100 hover:text-sky-600">{x.name}</a>
                            : <span className="block truncate font-semibold text-slate-100">{x.name}</span>}
                          <span className="block truncate text-xs text-slate-500">{x.country || "Country not said"}</span>
                        </span>
                      </span>
                    </td>
                    <td className="px-3 py-1 text-slate-300">{x.subscription || <span className="text-slate-600">Not said</span>}</td>
                    <td className="px-3 py-1">{x.price ? <span className="font-semibold text-emerald-300">{x.price}</span> : <span className="text-slate-600">Not said</span>}</td>
                    <td className="px-3 py-1">
                      <Ext href={x.url}>{x.platform}</Ext>
                      <p className="text-xs text-slate-500">{[x.posted, x.emailed_at ? "e-mailed" : ""].filter(Boolean).join(" · ")}</p>
                    </td>
                    <td className="whitespace-nowrap px-2 py-1">
                      <button onClick={() => setReplyId(x.id)} className={`mr-1 h-8 rounded-md px-3 text-xs font-semibold ${x.contacted_at ? "bg-emerald-950 text-emerald-300" : "bg-sky-600 text-white hover:bg-sky-500"}`}>
                        {x.contacted_at ? "Contacted" : "Reply"}
                      </button>
                      <button aria-label={`Remove ${x.name}`} title="Remove" onClick={() => window.confirm("Remove this entry?") && run(() => api.salesWishDelete(x.id))} className="rounded-md p-1.5 text-slate-500 hover:bg-red-950 hover:text-red-300"><Trash2 size={15} /></button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {shown.length === 0 && <p className="px-4 py-8 text-center text-sm text-slate-500">Nothing matches these filters.</p>}
            </div>
          </div>
          <Pager index={paged.page} count={paged.pages} onGo={paged.setPage} noun="Page" />
        </>
      )}
      {replying && <WishDrawer key={replying.id} x={replying} data={data} run={run} onClose={() => setReplyId("")} />}
    </div>
  );
}

// ---- the page -------------------------------------------------------------------------------------
export function SalesPage({ onOpenChat }: { onOpenChat: () => void }) {
  const overview = useAsync(() => api.sales(), []);
  const [tab, setTab] = useState<Tab>("find");
  const [openId, setOpenId] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [data, setData] = useState<SalesOverview | null>(null);
  useEffect(() => { if (overview.data) setData(overview.data); }, [overview.data]);
  const running = data?.jobs.some((j) => j.status === "running") ?? false;

  useEffect(() => {
    // quickly while a search runs, else now and then so automatic results appear by themselves
    const t = setInterval(() => { api.sales().then(setData).catch(() => {}); }, running ? 5000 : 60000);
    return () => clearInterval(t);
  }, [running]);
  useEffect(() => {
    if (!notice) return;
    const t = setTimeout(() => setNotice(null), 5000);
    return () => clearTimeout(t);
  }, [notice]);

  const run: Run = async (action, done) => {
    setError(null);
    setNotice(null);
    let ok = true;
    try { await action(); if (done) setNotice(done); }
    catch (e) { setError(message(e)); ok = false; }
    try { setData(await api.sales()); } catch (e) { setError(message(e)); }
    return ok;
  };

  if (overview.error && !data) return <div className="p-4"><ErrorState message={overview.error} onRetry={overview.reload} /></div>;
  if (!data) return <div className="p-4"><Spinner label="Loading Sales…" /></div>;

  const stats: [string, number, string][] = [
    ["Total leads", data.leads.length, "text-slate-100"],
    ["New", data.leads.filter((x) => x.stage === "New").length, "text-sky-600"],
    ["In progress", data.leads.filter((x) => isOpen(x) && x.stage !== "New").length, "text-slate-100"],
    ["Won", data.leads.filter((x) => x.stage === "Won").length, "text-emerald-300"],
    ["Late follow-ups", data.leads.filter((x) => isOpen(x) && x.due && x.due < day()).length, "text-red-300"],
  ];
  const opened = data.leads.find((x) => x.id === openId);

  return (
    <div className="flex h-full min-h-0 flex-col bg-slate-950">
      <header className="shrink-0 border-b border-slate-800 bg-white px-4 pt-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h1 className="text-xl font-semibold text-slate-100">Sales</h1>
          </div>
          <dl className="flex flex-wrap gap-2">
            {stats.map(([label, value, tone]) => (
              <div key={label} className="flex items-baseline gap-1.5 rounded-md border border-slate-800 px-2.5 py-1">
                <dt className="text-xs text-slate-500">{label}</dt>
                <dd className={`text-sm font-semibold ${tone}`}>{value}</dd>
              </div>
            ))}
          </dl>
        </div>
        <nav className="mt-1 flex gap-1 overflow-x-auto" role="tablist">
          {TABS.map(({ id, label, icon: Icon }) => (
            <button key={id} role="tab" aria-selected={tab === id} onClick={() => setTab(id)}
              className={`inline-flex items-center gap-2 whitespace-nowrap border-b-2 px-3 py-2 text-sm font-semibold ${tab === id ? "border-sky-600 text-sky-600" : "border-transparent text-slate-400 hover:border-slate-700 hover:text-slate-200"}`}>
              <Icon size={15} aria-hidden /> {label}
              {id === "leads" && data.leads.length > 0 && <span className="rounded-full bg-slate-950 px-1.5 text-xs text-slate-400">{data.leads.length}</span>}
            </button>
          ))}
        </nav>
      </header>
      <div className="min-h-0 flex-1 overflow-hidden p-3">
        <div className="mx-auto flex h-full max-w-[96rem] flex-col gap-3">
          {error && <ErrorState message={error} />}
          <div className="min-h-0 flex-1">
            {tab === "find" && <Find data={data} run={run} goLeads={() => setTab("leads")} />}
            {tab === "products" && <Products data={data} run={run} />}
            {tab === "leads" && <Leads data={data} run={run} />}
            {tab === "stage" && <Stages data={data} run={run} open={setOpenId} />}
            {tab === "next" && <NextSteps data={data} open={setOpenId} goLeads={() => setTab("leads")} />}
            {tab === "demand" && <Demand data={data} run={run} />}
            {tab === "ask" && (
              <div className="mx-auto max-w-2xl">
                <section className={`${PANEL} p-5`}>
                  <h2 className="text-base font-semibold text-slate-100">Ask in chat</h2>
                  <p className="mt-1 text-sm text-slate-400">The main chat can read your leads. Click a question to copy it.</p>
                  <div className="mt-3 space-y-2">
                    {QUESTIONS.map((q) => (
                      <button key={q} onClick={() => { navigator.clipboard?.writeText(q).then(() => setNotice("Question copied. Paste it in the chat.")).catch(() => {}); }}
                        className="flex w-full items-center justify-between gap-3 rounded-md border border-slate-800 px-3 py-2.5 text-left text-sm text-slate-200 hover:border-sky-600 hover:bg-sky-950">
                        {q} <Copy size={14} aria-hidden className="shrink-0 text-slate-500" />
                      </button>
                    ))}
                  </div>
                  <button className={`${BTN} mt-4`} onClick={onOpenChat}><MessageSquare size={15} aria-hidden /> Open chat</button>
                </section>
              </div>
            )}
          </div>
        </div>
      </div>
      {opened && <LeadDrawer key={opened.id} x={opened} data={data} run={run} onClose={() => setOpenId("")} />}
      {notice && <p role="status" className="fixed bottom-5 right-5 z-50 rounded-md border border-emerald-400/40 bg-emerald-950 px-4 py-2.5 text-sm font-semibold text-emerald-300 shadow-lg">{notice}</p>}
    </div>
  );
}
