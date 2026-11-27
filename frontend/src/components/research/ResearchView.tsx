import { useMemo, useState } from "react";
import { Search, History, Bookmark } from "lucide-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { discoverApi } from "./api";
import { useSearchProgress } from "./useSearchProgress";
import { RequirementEditor } from "./RequirementEditor";
import { RetailerStrip } from "./RetailerStrip";
import { ResultCard } from "./ResultCard";
import { ComparisonTable } from "./ComparisonTable";
import { AskPanel } from "../knowledge/AskPanel";
import { ago } from "./format";
import type { CategorySchema, RetailerProgress, SortKey, StructuredQuery } from "./types";

const SORTS: { key: SortKey; label: string }[] = [
  { key: "best", label: "Best match" },
  { key: "price_asc", label: "Lowest price" },
  { key: "spec_match", label: "Best specification match" },
  { key: "availability", label: "In stock first" },
  { key: "newest", label: "Newest listing" },
];
const EXAMPLES = [
  "Find a durable oversized cotton T-shirt under ₹1,500",
  "Find a reliable laptop under ₹70,000 with good battery life",
  "Find comfortable daily running shoes under ₹5,000",
];
const MAX_COMPARE = 4;

export function ResearchView() {
  const qc = useQueryClient();
  const [text, setText] = useState("");
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [query, setQuery] = useState<StructuredQuery | null>(null);
  const [schema, setSchema] = useState<CategorySchema | null>(null);
  const [sort, setSort] = useState<SortKey>("best");
  const [matchesOnly, setMatchesOnly] = useState(false);
  const [compare, setCompare] = useState<string[]>([]);
  const [runKey, setRunKey] = useState(0);
  const [error, setError] = useState<string | null>(null);

  const progress = useSearchProgress(sessionId, runKey);
  const results = useQuery({
    queryKey: ["research", sessionId, sort, matchesOnly],
    queryFn: () => discoverApi.results(sessionId!, sort, matchesOnly),
    enabled: !!sessionId,
    placeholderData: (prev) => prev,
    refetchInterval: (q) => (progress.mode === "polling" && q.state.data?.session.status === "running" ? 1500 : false),
  });
  const sessions = useQuery({ queryKey: ["research-sessions"], queryFn: discoverApi.sessions });
  const shortlist = useQuery({ queryKey: ["shortlist"], queryFn: discoverApi.shortlist });
  const retailersQuery = useQuery({ queryKey: ["discover-retailers"], queryFn: discoverApi.retailers });
  const shortlisted = useMemo(() => new Set(shortlist.data?.items.map((i) => i.listing.id)), [shortlist.data]);

  const start = useMutation({
    mutationFn: (body: Parameters<typeof discoverApi.search>[0]) => discoverApi.search(body),
    onSuccess: (data) => {
      setError(null);
      setSessionId(data.session_id);
      setQuery(data.query);
      setSchema(data.category);
      setCompare([]);
      setRunKey((k) => k + 1);
      qc.invalidateQueries({ queryKey: ["research", data.session_id] });
      qc.invalidateQueries({ queryKey: ["research-sessions"] });
    },
    onError: (e: Error) => setError(e.message),
  });

  const submit = (q: string) => {
    if (!q.trim()) return;
    start.mutate({ query: q.trim() });
  };
  const rerun = (next: StructuredQuery) => {
    setQuery(next);
    start.mutate({ structured: next, session_id: sessionId });
  };
  const openSession = async (id: string) => {
    setSessionId(id);
    setCompare([]);
    const page = await discoverApi.results(id, sort, matchesOnly);
    setQuery(page.query);
    setText(page.query.original);
    setSchema(page.query.category ? await discoverApi.category(page.query.category).catch(() => null) : null);
  };
  const toggleShortlist = useMutation({
    mutationFn: async (id: string) => (shortlisted.has(id) ? discoverApi.removeFromShortlist(id) : discoverApi.addToShortlist(id, sessionId)),
    onSettled: () => qc.invalidateQueries({ queryKey: ["shortlist"] }),
  });

  const data = results.data;
  const running = data?.session.status === "running" || start.isPending;
  const retailerList: RetailerProgress[] = useMemo(() => {
    const merged: Record<string, RetailerProgress> = {};
    for (const r of data?.session.summary.retailers ?? []) merged[r.key] = r;
    for (const [k, r] of Object.entries(progress.retailers)) merged[k] = { ...merged[k], ...r };
    return Object.values(merged);
  }, [data, progress.retailers]);
  const compareItems = (data?.results ?? []).filter((r) => compare.includes(r.id));
  const liveRetailers = retailersQuery.data?.retailers.filter((r) => r.status === "live") ?? [];

  return (
    <div className="pb-20 grid grid-cols-1 lg:grid-cols-[1fr_16rem] gap-4">
      <div className="min-w-0">
        <h1 className="font-[family-name:var(--font-display)] font-semibold text-base mt-2">Shopping research</h1>
        <form role="search" className="mt-2 flex gap-2" onSubmit={(e) => { e.preventDefault(); submit(text); }}>
          <label htmlFor="research-query" className="sr-only">Describe the product you want</label>
          <input id="research-query" value={text} onChange={(e) => setText(e.target.value)} maxLength={500}
            placeholder="Describe what you want, e.g. comfortable daily running shoes under ₹5,000"
            className="flex-1 rounded-2xl border border-[var(--color-hairline-strong)] bg-[var(--color-surface)] px-4 py-2.5 text-sm" />
          <button type="submit" disabled={start.isPending || !text.trim()}
            className="inline-flex items-center gap-1.5 rounded-2xl bg-[var(--color-primary)] px-4 text-sm text-white cursor-pointer disabled:opacity-50">
            <Search size={15} aria-hidden="true" /> Search
          </button>
        </form>
        {!sessionId && (
          <div className="mt-2 flex flex-wrap gap-1.5 text-xs">
            {EXAMPLES.map((ex) => (
              <button key={ex} type="button" className="rounded-full border border-[var(--color-hairline)] px-2.5 py-1 cursor-pointer hover:bg-[var(--color-surface)]"
                onClick={() => { setText(ex); submit(ex); }}>{ex}</button>
            ))}
          </div>
        )}
        {retailersQuery.data && liveRetailers.length === 0 && (
          <p role="note" className="mt-3 text-xs text-[var(--color-signal-amber)]">
            No live retailers are configured, so searches can't return products yet. Add one with{" "}
            <code className="font-[family-name:var(--font-mono)]">python -m app.discovery.admin add-shopify &lt;url&gt;</code>.
            {retailersQuery.data.retailers.filter((r) => r.status !== "live").map((r) => ` ${r.name}: ${r.status.replace(/_/g, " ")}.`).join("")}
          </p>
        )}
        {error && <p role="alert" className="mt-2 text-xs text-[var(--color-signal-coral)]">{error}</p>}

        {query && <RequirementEditor query={query} schema={schema} onChange={rerun} disabled={start.isPending} />}
        <RetailerStrip retailers={retailerList} />

        {data && (
          <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs">
            <p role="status" aria-live="polite">
              {running ? "Searching retailers… " : ""}
              <strong>{data.counts.match}</strong> meet all requirements · <strong>{data.counts.partial}</strong> partly unconfirmed
              {data.counts.excluded > 0 && <> · {data.counts.excluded} hidden ({Object.entries(data.excluded_reasons).map(([k, v]) => `${v} ${k.replace(/_/g, " ")}`).join(", ")})</>}
            </p>
            <div className="flex items-center gap-3">
              <label className="inline-flex items-center gap-1"><input type="checkbox" checked={matchesOnly} onChange={(e) => setMatchesOnly(e.target.checked)} /> Only full matches</label>
              <label className="inline-flex items-center gap-1">Sort
                <select value={sort} onChange={(e) => setSort(e.target.value as SortKey)} className="rounded-lg border border-[var(--color-hairline-strong)] px-2 py-1">
                  {SORTS.map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
                </select>
              </label>
            </div>
          </div>
        )}

        <ComparisonTable items={compareItems} schema={schema} onRemove={(id) => setCompare((c) => c.filter((x) => x !== id))} />

        {sessionId && data && data.results.length > 0 && (
          <AskPanel
            title={compare.length ? `Ask about the ${compare.length} compared products` : "Ask about these results"}
            hint="Answers come only from what ShopDeck collected for these listings (specs, variants, descriptions, reviews), with links to each source."
            placeholder="e.g. Which of these is best for hot weather, and what do reviewers say about fit?"
            suggestions={["Which one has the best reviews?", "What are the main differences in material?", "Which is the cheapest in stock?"]}
            resetKey={`${sessionId}:${compare.join(",")}`}
            ask={(q) => discoverApi.ask(sessionId, q, compare.length ? compare : undefined)}
          />
        )}

        <section aria-label="Results" className="mt-3 space-y-2">
          {data?.results.map((r) => (
            <ResultCard key={r.id} result={r} schema={schema}
              selected={compare.includes(r.id)}
              onToggleCompare={() => setCompare((c) => (c.includes(r.id) ? c.filter((x) => x !== r.id) : c.length >= MAX_COMPARE ? c : [...c, r.id]))}
              shortlisted={shortlisted.has(r.id)} onToggleShortlist={() => toggleShortlist.mutate(r.id)} />
          ))}
          {data && !running && data.results.length === 0 && (
            <p className="text-sm text-[var(--color-text-muted)]">No products found. Check the retailer status above, or relax a requirement.</p>
          )}
        </section>
      </div>

      <aside className="space-y-4 lg:pt-10" aria-label="Research history and shortlist">
        <section aria-labelledby="history-heading">
          <h2 id="history-heading" className="flex items-center gap-1 text-xs font-semibold uppercase tracking-wide text-[var(--color-text-muted)]"><History size={12} aria-hidden="true" /> Previous research</h2>
          <ul className="mt-1.5 space-y-1">
            {(sessions.data?.sessions ?? []).slice(0, 10).map((s) => (
              <li key={s.id}>
                <button type="button" onClick={() => openSession(s.id)} aria-current={s.id === sessionId ? "true" : undefined}
                  className={`w-full text-left rounded-xl px-2 py-1.5 text-xs cursor-pointer ${s.id === sessionId ? "bg-[var(--color-surface)]" : "hover:bg-[var(--color-surface)]"}`}>
                  <span className="block truncate">{s.original_query}</span>
                  <span className="text-[10px] text-[var(--color-text-muted)]">{ago(s.updated_at)}{s.versions ? ` · edited ${s.versions}×` : ""}</span>
                </button>
              </li>
            ))}
            {sessions.data?.sessions.length === 0 && <li className="text-[11px] text-[var(--color-text-faint)]">None yet</li>}
          </ul>
        </section>
        <section aria-labelledby="shortlist-heading">
          <h2 id="shortlist-heading" className="flex items-center gap-1 text-xs font-semibold uppercase tracking-wide text-[var(--color-text-muted)]"><Bookmark size={12} aria-hidden="true" /> Shortlist</h2>
          <ul className="mt-1.5 space-y-1">
            {(shortlist.data?.items ?? []).map((i) => (
              <li key={i.id} className="text-xs">
                <a href={i.listing.url} target="_blank" rel="noopener noreferrer" className="underline">{i.listing.title}</a>
                <span className="text-[10px] text-[var(--color-text-muted)]"> · {i.listing.retailer?.name}</span>
              </li>
            ))}
            {shortlist.data?.items.length === 0 && <li className="text-[11px] text-[var(--color-text-faint)]">Nothing shortlisted</li>}
          </ul>
        </section>
      </aside>
    </div>
  );
}
