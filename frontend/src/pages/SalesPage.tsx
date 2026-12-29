import { useEffect, useState, type ReactNode } from "react";
import { api, type SalesLead, type SalesOverview, type SalesProduct } from "../lib/api";
import { useAsync } from "../hooks/useAsync";
import { formatWhen } from "../lib/time";
import { Card, Empty, ErrorState, Spinner } from "../components/common";

type Tab = "find" | "products" | "leads" | "stage" | "next" | "ask";
const TABS: { id: Tab; label: string }[] = [
  { id: "find", label: "Find customers" },
  { id: "products", label: "Products" },
  { id: "leads", label: "Leads" },
  { id: "stage", label: "Stage" },
  { id: "next", label: "Next step" },
  { id: "ask", label: "Ask in chat" },
];
const QUESTIONS = [
  "Which leads need a follow-up this week?",
  "Which sales leads are new and have nobody working on them?",
  "Show the high intent leads for Happy Pages",
  "How many leads are in each sales stage?",
];
const INPUT = "rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-sm text-slate-100 outline-none focus:border-sky-500";
const BTN = "rounded bg-sky-600 px-3 py-1.5 text-sm font-semibold text-white hover:bg-sky-500 disabled:opacity-40";
const BTN2 = "rounded border border-slate-700 px-3 py-1.5 text-sm text-slate-200 hover:bg-slate-950 disabled:opacity-40";
const INTENT: Record<string, string> = { high: "bg-emerald-950 text-emerald-300", medium: "bg-amber-950 text-amber-300", low: "bg-slate-950 text-slate-400" };

const today = () => new Date().toLocaleDateString("en-CA"); // YYYY-MM-DD in local time
const isOpen = (x: SalesLead) => x.stage !== "Won" && x.stage !== "Lost";
const message = (e: unknown) => (e instanceof Error ? e.message : "Something went wrong");

function Ext({ href, children }: { href: string; children: ReactNode }) {
  return <a href={href} target="_blank" rel="noreferrer noopener" className="text-sky-600 hover:underline">{children} ↗</a>;
}

type Run = (action: () => Promise<unknown>, done?: string) => Promise<boolean>;

/** One person: what they asked for, where, and what we do next. */
function Lead({ x, data, run }: { x: SalesLead; data: SalesOverview; run: Run }) {
  const [step, setStep] = useState(x.next_step);
  const [owner, setOwner] = useState(x.owner);
  const [copied, setCopied] = useState(false);
  useEffect(() => { setStep(x.next_step); setOwner(x.owner); }, [x.next_step, x.owner]);
  const save = (body: Parameters<typeof api.salesLeadSave>[1]) => run(() => api.salesLeadSave(x.id, body));
  return (
    <article className="rounded-lg border border-slate-800 bg-white p-3.5">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-semibold text-slate-100">{x.name}</h3>
        <span className={`rounded px-1.5 py-0.5 text-[11px] font-semibold uppercase ${INTENT[x.intent]}`}>{x.intent} intent</span>
        {x.product && <span className="rounded bg-sky-950 px-1.5 py-0.5 text-[11px] font-semibold text-sky-300">{x.product}</span>}
        <span className="text-xs text-slate-500">{[x.platform, x.country, x.posted].filter(Boolean).join(" · ")}</span>
        <span className="ml-auto flex gap-3 text-xs">
          <Ext href={x.url}>Open post</Ext>
          {x.profile_url && <Ext href={x.profile_url}>Profile</Ext>}
        </span>
      </div>
      {x.need && <p className="mt-1.5 text-sm text-slate-200"><strong>Needs: </strong>{x.need}</p>}
      {x.expected_product && <p className="text-[13px] text-slate-300"><strong>Expects: </strong>{x.expected_product}</p>}
      {x.quote && <p className="mt-1 text-[13px] italic text-slate-400">“{x.quote}”</p>}
      {x.why_fit && <p className="text-[13px] text-slate-400">{x.why_fit}</p>}
      {x.suggested_reply && (
        <details className="mt-1 text-[13px] text-slate-300">
          <summary className="cursor-pointer text-sky-600">Reply you could post</summary>
          <p className="mt-1 rounded border border-slate-800 bg-slate-950 p-2">{x.suggested_reply}</p>
          <button className="mt-1 text-xs text-sky-600 hover:underline" onClick={() => { navigator.clipboard?.writeText(x.suggested_reply).then(() => setCopied(true)).catch(() => {}); }}>{copied ? "Copied" : "Copy"}</button>
        </details>
      )}
      <div className="mt-2.5 flex flex-wrap items-center gap-2 border-t border-slate-800 pt-2.5">
        <select aria-label="Stage" value={x.stage} onChange={(e) => save({ stage: e.target.value })} className={INPUT}>
          {data.stages.map((s) => <option key={s}>{s}</option>)}
        </select>
        <input aria-label="Who is talking to them" placeholder="Who is talking to them" maxLength={80} value={owner} onChange={(e) => setOwner(e.target.value)} onBlur={() => owner !== x.owner && save({ owner })} className={`${INPUT} w-44`} />
        <input aria-label="Next step" placeholder="Next step" maxLength={300} value={step} onChange={(e) => setStep(e.target.value)} onBlur={() => step !== x.next_step && save({ next_step: step })} className={`${INPUT} min-w-[12rem] flex-1`} />
        <input aria-label="Do it by" type="date" value={x.due} onChange={(e) => save({ due: e.target.value })} className={INPUT} />
        {data.isAdmin && (
          <button className={BTN2} disabled={!data.mailReady} title={x.emailed_at ? "Already e-mailed once" : "E-mail this person's details to the team"} onClick={() => run(() => api.salesEmail([x.id]), "E-mailed to the team.")}>
            {x.emailed_at ? "✓ E-mail again" : "E-mail team"}
          </button>
        )}
        <button className="text-xs text-red-300 hover:underline" onClick={() => window.confirm(`Remove ${x.name} from the leads?`) && run(() => api.salesLeadDelete(x.id))}>Remove</button>
      </div>
    </article>
  );
}

function Find({ data, run, goLeads }: { data: SalesOverview; run: Run; goLeads: () => void }) {
  const [product, setProduct] = useState("");
  const [countries, setCountries] = useState<string[]>(data.countries);
  const [note, setNote] = useState("");
  const [email, setEmail] = useState(data.isAdmin && data.mailReady);
  const running = data.jobs.filter((j) => j.status === "running").length;
  return (
    <div className="space-y-4">
      <Card title="Automatic search">
        <div className="flex flex-wrap items-center gap-3 text-sm text-slate-300">
          <label className="flex items-center gap-1.5 font-semibold">
            <input type="checkbox" checked={data.auto.on} disabled={!data.isAdmin} onChange={(e) => run(() => api.salesAutoSave({ ...data.auto, on: e.target.checked }))} />
            Search by itself
          </label>
          <label className="flex items-center gap-1.5">
            every
            <select value={data.auto.minutes} disabled={!data.isAdmin} onChange={(e) => run(() => api.salesAutoSave({ ...data.auto, minutes: Number(e.target.value) }))} className={INPUT}>
              {[[30, "30 minutes"], [60, "1 hour"], [180, "3 hours"], [360, "6 hours"], [720, "12 hours"], [1440, "day"]].map(([v, label]) => <option key={v} value={v}>{label}</option>)}
            </select>
          </label>
          <label className="flex items-center gap-1.5" title={data.mailTo.join(", ")}>
            <input type="checkbox" checked={data.auto.email} disabled={!data.isAdmin} onChange={(e) => run(() => api.salesAutoSave({ ...data.auto, email: e.target.checked }))} />
            E-mail new people to the team
          </label>
          {data.isAdmin && (
            <button className={BTN2} title="Sends a test Sales e-mail to your own address only" onClick={() => run(() => api.salesTestMail(), "Test e-mail sent to your address. Check your inbox.")}>
              Send test e-mail
            </button>
          )}
        </div>
        <p className="mt-2 text-[13px] text-slate-400">
          {data.auto.on ? "Each time it takes the next product, then one search over all of them. It uses the Claude limit every time." : "Off: searches start only when you press the button below."}
          {data.auto.last ? ` Last started ${formatWhen(data.auto.last)}.` : ""}
          {data.auto.email && !data.mailReady ? " E-mail is not ready, so new people are only saved here." : ""}
        </p>
      </Card>
      <Card title="Search now">
        <p className="text-[13px] text-slate-400">Claude searches public posts and comments (Reddit, X, LinkedIn, Quora, forums and more) for people asking for what we sell.</p>
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <select aria-label="Product" value={product} onChange={(e) => setProduct(e.target.value)} className={INPUT}>
            <option value="">All products, and what else people ask for</option>
            {data.products.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
          {data.countries.map((c) => (
            <label key={c} className="flex items-center gap-1.5 text-sm text-slate-300">
              <input type="checkbox" checked={countries.includes(c)} onChange={(e) => setCountries(e.target.checked ? [...countries, c] : countries.filter((v) => v !== c))} />
              {c}
            </label>
          ))}
        </div>
        <input aria-label="Anything else to look for" placeholder="Anything else to look for (optional), e.g. schools that want Tamil learning games" maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} className={`${INPUT} mt-3 w-full`} />
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <button className={BTN} disabled={countries.length === 0 || running >= 2} onClick={() => run(() => api.salesSearch({ product_id: product, countries, note, email }), "Search started. It takes several minutes.")}>Find customers</button>
          {data.isAdmin && (
            <label className="flex items-center gap-1.5 text-sm text-slate-300" title={data.mailTo.join(", ")}>
              <input type="checkbox" checked={email} disabled={!data.mailReady} onChange={(e) => setEmail(e.target.checked)} />
              E-mail new people to the {data.mailTo.length} Problem Radar recipients
            </label>
          )}
          {data.isAdmin && !data.mailReady && <span className="text-xs text-amber-300">E-mail is not ready: it needs the radar mailbox and at least one recipient.</span>}
        </div>
      </Card>
      {data.jobs.map((j) => (
        <Card key={j.id} title={`${j.auto ? "Automatic · " : ""}${j.title} · ${j.countries.join(", ")}`}>
          {j.status === "running" && <Spinner label="Claude is searching. You can leave this page; the results are saved." />}
          {j.status === "error" && <ErrorState message={j.error} />}
          {j.status === "done" && (
            <div className="space-y-1.5 text-sm text-slate-200">
              <p><strong>{j.found}</strong> new {j.found === 1 ? "person" : "people"} found. {j.found > 0 && <button className="text-sky-600 hover:underline" onClick={goLeads}>See them in Leads</button>}</p>
              {j.summary && <p className="text-slate-400">{j.summary}</p>}
              {j.mail && <p className="text-slate-400">{j.mail}</p>}
              {j.demand.length > 0 && (
                <div>
                  <p className="font-semibold">People are also asking for:</p>
                  <ul className="list-disc pl-5 text-[13px] text-slate-300">
                    {j.demand.map((d, i) => <li key={i}>{d.idea}{d.who ? ` (${d.who})` : ""} {d.example_url && <Ext href={d.example_url}>example</Ext>}</li>)}
                  </ul>
                </div>
              )}
            </div>
          )}
        </Card>
      ))}
    </div>
  );
}

const BLANK = { id: "", name: "", description: "", audience: "" };

function Products({ data, run }: { data: SalesOverview; run: Run }) {
  const [form, setForm] = useState<SalesProduct>(BLANK);
  return (
    <div className="grid gap-4 lg:grid-cols-[1fr_24rem]">
      <div className="space-y-3">
        {data.products.length === 0 && <Empty>No products yet. Add one.</Empty>}
        {data.products.map((p) => {
          const mine = data.leads.filter((x) => x.product === p.name);
          return (
            <Card key={p.id} title={p.name} actions={
              <span className="flex gap-3 text-xs">
                <button className="text-sky-600 hover:underline" onClick={() => setForm(p)}>Edit</button>
                <button className="text-red-300 hover:underline" onClick={() => window.confirm(`Delete the product ${p.name}?`) && run(() => api.salesProductDelete(p.id))}>Delete</button>
              </span>
            }>
              <p className="text-sm text-slate-200">{p.description}</p>
              {p.audience && <p className="mt-1 text-[13px] text-slate-400"><strong>Who may buy: </strong>{p.audience}</p>}
              <p className="mt-1 text-xs text-slate-500">{mine.length} leads · {mine.filter((x) => x.stage === "Won").length} won</p>
            </Card>
          );
        })}
      </div>
      <Card title={form.id ? `Edit ${form.name}` : "Add a product"}>
        <form className="space-y-2" onSubmit={async (e) => { e.preventDefault(); if (await run(() => api.salesProductSave(form.id, form), "Product saved.")) setForm(BLANK); }}>
          <input required aria-label="Product name" placeholder="Product name" maxLength={80} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} className={`${INPUT} w-full`} />
          <textarea required aria-label="What it does" placeholder="What it does" rows={5} maxLength={1500} value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} className={`${INPUT} w-full`} />
          <input aria-label="Who may buy it" placeholder="Who may buy it" maxLength={400} value={form.audience} onChange={(e) => setForm({ ...form, audience: e.target.value })} className={`${INPUT} w-full`} />
          <div className="flex gap-2">
            <button type="submit" className={BTN}>Save</button>
            {form.id && <button type="button" className={BTN2} onClick={() => setForm(BLANK)}>Cancel</button>}
          </div>
        </form>
      </Card>
    </div>
  );
}

function Leads({ data, run }: { data: SalesOverview; run: Run }) {
  const [product, setProduct] = useState("");
  const [stage, setStage] = useState("");
  const shown = data.leads.filter((x) => (!product || x.product === product) && (!stage || x.stage === stage));
  const fresh = shown.filter((x) => !x.emailed_at).slice(0, 50);
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <select aria-label="Filter by product" value={product} onChange={(e) => setProduct(e.target.value)} className={INPUT}>
          <option value="">All products</option>
          {data.products.map((p) => <option key={p.id}>{p.name}</option>)}
        </select>
        <select aria-label="Filter by stage" value={stage} onChange={(e) => setStage(e.target.value)} className={INPUT}>
          <option value="">All stages</option>
          {data.stages.map((s) => <option key={s}>{s}</option>)}
        </select>
        <span className="text-xs text-slate-500">{shown.length} of {data.leads.length}</span>
        {data.isAdmin && fresh.length > 0 && (
          <button className={`${BTN2} ml-auto`} disabled={!data.mailReady} title={data.mailTo.join(", ")}
            onClick={() => window.confirm(`E-mail ${fresh.length} leads to ${data.mailTo.length} people?`) && run(() => api.salesEmail(fresh.map((x) => x.id)), "E-mailed to the team.")}>
            E-mail {fresh.length} not yet sent
          </button>
        )}
      </div>
      <p className="text-xs text-slate-500">Found by Claude in public posts: open the post and check it before contacting anyone.</p>
      {shown.length === 0 && <Empty>No leads here yet. Use “Find customers”.</Empty>}
      {shown.map((x) => <Lead key={x.id} x={x} data={data} run={run} />)}
    </div>
  );
}

function Stages({ data, run }: { data: SalesOverview; run: Run }) {
  return (
    <div className="grid auto-cols-[minmax(13rem,1fr)] grid-flow-col gap-3 overflow-x-auto pb-2">
      {data.stages.map((s) => {
        const list = data.leads.filter((x) => x.stage === s);
        return (
          <section key={s} aria-label={s} className="min-w-0 rounded-lg border border-slate-800 bg-slate-950 p-2">
            <h3 className="mb-2 text-sm font-semibold text-slate-200">{s} <span className="text-slate-500">({list.length})</span></h3>
            <div className="space-y-2">
              {list.map((x) => (
                <div key={x.id} className="rounded border border-slate-800 bg-white p-2 text-[13px]">
                  <p className="font-semibold text-slate-100">{x.name}</p>
                  <p className="text-xs text-slate-500">{[x.product, x.owner].filter(Boolean).join(" · ")}</p>
                  <p className="line-clamp-3 text-slate-300">{x.need}</p>
                  <p className="mt-1 flex items-center justify-between gap-2 text-xs">
                    <Ext href={x.url}>Post</Ext>
                    <select aria-label={`Stage of ${x.name}`} value={x.stage} onChange={(e) => run(() => api.salesLeadSave(x.id, { stage: e.target.value }))} className="rounded border border-slate-700 bg-white px-1 py-0.5">
                      {data.stages.map((v) => <option key={v}>{v}</option>)}
                    </select>
                  </p>
                </div>
              ))}
            </div>
          </section>
        );
      })}
    </div>
  );
}

function NextSteps({ data, run }: { data: SalesOverview; run: Run }) {
  const now = today();
  const week = new Date(Date.now() + 7 * 86400_000).toLocaleDateString("en-CA");
  const open = data.leads.filter((x) => isOpen(x) && (x.next_step || x.due)).sort((a, b) => (a.due || "9999").localeCompare(b.due || "9999"));
  const groups: [string, SalesLead[]][] = [
    ["Late", open.filter((x) => x.due && x.due < now)],
    ["Next 7 days", open.filter((x) => x.due >= now && x.due <= week)],
    ["Later", open.filter((x) => x.due > week)],
    ["No date", open.filter((x) => !x.due)],
  ];
  if (open.length === 0) return <Empty>No next steps yet. Write one on a lead in the “Leads” tab.</Empty>;
  return (
    <div className="space-y-4">
      {groups.filter(([, list]) => list.length > 0).map(([title, list]) => (
        <section key={title} className="space-y-2">
          <h3 className={`text-sm font-semibold ${title === "Late" ? "text-red-300" : "text-slate-200"}`}>{title} ({list.length})</h3>
          {list.map((x) => <Lead key={x.id} x={x} data={data} run={run} />)}
        </section>
      ))}
    </div>
  );
}

export function SalesPage({ onOpenChat }: { onOpenChat: () => void }) {
  const overview = useAsync(() => api.sales(), []);
  const [tab, setTab] = useState<Tab>("find");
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

  return (
    <div className="flex h-full min-h-0 flex-col bg-slate-950/30">
      <header className="shrink-0 border-b border-slate-800 bg-white px-4 pt-2.5">
        <h1 className="text-lg font-semibold text-slate-100">Sales</h1>
        <nav className="flex gap-1 overflow-x-auto" role="tablist">
          {TABS.map((t) => (
            <button key={t.id} role="tab" aria-selected={tab === t.id} onClick={() => setTab(t.id)}
              className={`whitespace-nowrap px-3.5 py-2 text-sm font-semibold ${tab === t.id ? "border-b-2 border-sky-600 text-sky-600" : "text-slate-400 hover:text-slate-200"}`}>
              {t.label}{t.id === "leads" && data.leads.length > 0 ? ` (${data.leads.length})` : ""}
            </button>
          ))}
        </nav>
      </header>
      <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-4">
        {error && <ErrorState message={error} />}
        {notice && <p role="status" className="rounded border border-emerald-400/40 bg-emerald-950 px-3 py-2 text-sm text-emerald-300">{notice}</p>}
        {tab === "find" && <Find data={data} run={run} goLeads={() => setTab("leads")} />}
        {tab === "products" && <Products data={data} run={run} />}
        {tab === "leads" && <Leads data={data} run={run} />}
        {tab === "stage" && <Stages data={data} run={run} />}
        {tab === "next" && <NextSteps data={data} run={run} />}
        {tab === "ask" && (
          <Card title="Ask in chat">
            <p className="text-sm text-slate-300">The main chat can read your leads. Ask it, for example:</p>
            <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-slate-200">{QUESTIONS.map((q) => <li key={q}>{q}</li>)}</ul>
            <button className={`${BTN} mt-3`} onClick={onOpenChat}>Open chat</button>
          </Card>
        )}
      </div>
    </div>
  );
}
