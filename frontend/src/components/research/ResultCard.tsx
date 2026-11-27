import { useState } from "react";
import { ExternalLink, BookmarkPlus, BookmarkCheck, ChevronDown } from "lucide-react";
import type { CategorySchema, ResearchResult } from "./types";
import { ago, enumLabel, money, valueLabel } from "./format";

export function ResultCard({ result, schema, selected, onToggleCompare, shortlisted, onToggleShortlist, staleAfterHours = 24 }: {
  result: ResearchResult;
  schema: CategorySchema | null;
  selected: boolean;
  onToggleCompare: () => void;
  shortlisted: boolean;
  onToggleShortlist: () => void;
  staleAfterHours?: number;
}) {
  const [open, setOpen] = useState(false);
  const r = result.ranking;
  const attrs = (schema?.comparison ?? Object.keys(result.attributes))
    .filter((k) => result.attributes[k]?.v !== undefined && result.attributes[k]?.v !== null)
    .slice(0, 6);
  const attrSchema = (k: string) => schema?.attributes.find((a) => a.key === k) ?? null;
  const checkedHoursAgo = result.last_checked_at ? (Date.now() - Date.parse(result.last_checked_at)) / 3.6e6 : Infinity;
  const stale = checkedHoursAgo > staleAfterHours;
  const titleId = `result-${result.id}`;

  return (
    <article aria-labelledby={titleId} data-testid="research-result" data-status={r.status}
      className="rounded-2xl border border-[var(--color-hairline)] bg-[var(--color-surface)] p-3 flex gap-3">
      {result.images[0] ? (
        <img src={result.images[0]} alt="" loading="lazy" className="w-20 h-20 rounded-xl object-cover bg-[var(--color-surface-sunken)] shrink-0" />
      ) : <div className="w-20 h-20 rounded-xl bg-[var(--color-surface-sunken)] shrink-0" aria-hidden="true" />}
      <div className="min-w-0 flex-1">
        <div className="flex items-start justify-between gap-2">
          <h3 id={titleId} className="text-sm font-medium leading-snug">{result.title}</h3>
          <span className="text-sm font-semibold tabular-nums whitespace-nowrap">{money(result.price, result.currency)}</span>
        </div>
        <p className="text-[11px] text-[var(--color-text-muted)] mt-0.5 flex flex-wrap gap-x-2">
          <span>{result.retailer?.name ?? "Unknown retailer"}{result.seller ? ` · ${result.seller}` : ""}</span>
          <span className={result.availability === "in_stock" ? "text-[#2f8f62]" : result.availability === "out_of_stock" ? "text-[var(--color-signal-coral)]" : ""}>
            {result.availability === "in_stock" ? "In stock" : result.availability === "out_of_stock" ? "Out of stock" : "Availability unknown"}
          </span>
          <span title={result.last_checked_at ?? undefined}>Checked {ago(result.last_checked_at)}{stale && <span className="text-[var(--color-signal-amber)]"> · may be out of date</span>}</span>
          {result.gone && <span className="text-[var(--color-signal-coral)]">Removed by the retailer</span>}
        </p>

        <div className="flex flex-wrap gap-1 mt-1.5">
          <span className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${r.status === "match" ? "bg-[#e3f6ec] text-[#2f8f62]" : "bg-[#fdf3dc] text-[#9a6a10]"}`}>
            {r.status === "match" ? "Meets all requirements" : `Partial: ${r.missing.length ? r.missing.map((m) => attrSchema(m)?.label ?? m).join(", ") + " unconfirmed" : "budget unconfirmed"}`}
          </span>
          {attrs.map((k) => {
            const a = result.attributes[k];
            return (
              <span key={k} className="rounded-full bg-[var(--color-surface-sunken)] px-2 py-0.5 text-[10px]" title={`${a.verified ? "Verified" : "Unverified"} · from ${a.src ?? a.m}`}>
                {attrSchema(k)?.label ?? enumLabel(k)}: {valueLabel(a.v, attrSchema(k))}{!a.verified && " (unverified)"}
              </span>
            );
          })}
        </div>

        {r.drawbacks.length > 0 && (
          <ul className="mt-1.5 text-[11px] text-[var(--color-text-muted)] list-disc pl-4" aria-label="Drawbacks">
            {r.drawbacks.slice(0, 3).map((d) => <li key={d}>{d}</li>)}
          </ul>
        )}

        <div className="flex flex-wrap items-center gap-3 mt-2 text-xs">
          <a href={result.url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 underline">
            View at {result.retailer?.name ?? "retailer"} <ExternalLink size={11} aria-hidden="true" />
          </a>
          <label className="inline-flex items-center gap-1 cursor-pointer">
            <input type="checkbox" checked={selected} onChange={onToggleCompare} /> Compare
          </label>
          <button type="button" onClick={onToggleShortlist} className="inline-flex items-center gap-1 cursor-pointer" aria-pressed={shortlisted}>
            {shortlisted ? <BookmarkCheck size={13} aria-hidden="true" /> : <BookmarkPlus size={13} aria-hidden="true" />} {shortlisted ? "Shortlisted" : "Shortlist"}
          </button>
          <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open} className="inline-flex items-center gap-1 cursor-pointer text-[var(--color-text-muted)]">
            Why this rank <ChevronDown size={12} className={open ? "rotate-180" : ""} aria-hidden="true" />
          </button>
        </div>

        {open && (
          <div className="mt-2 rounded-xl bg-[var(--color-surface-sunken)] p-2 text-[11px] space-y-1.5">
            <table className="w-full">
              <caption className="sr-only">Ranking factors</caption>
              <tbody>
                {r.explanation.filter((e) => e.factor !== "quality").map((e) => (
                  <tr key={e.factor}><th scope="row" className="text-left font-normal capitalize">{e.factor.replace("_", " ")}</th>
                    <td className="text-right tabular-nums">{e.value === null ? "no data" : e.value.toFixed(2)}</td>
                    <td className="text-right tabular-nums text-[var(--color-text-muted)]">{e.contribution == null ? "" : (e.contribution >= 0 ? "+" : "") + e.contribution.toFixed(3)}</td></tr>
                ))}
              </tbody>
            </table>
            {Object.entries(r.evidence).map(([q, ev]) => (
              <div key={q}>
                <p className="font-medium">{enumLabel(q)}: {ev.score === null ? "no evidence" : `${Math.round(ev.score * 100)}% positive`} <span className="text-[var(--color-text-muted)]">({ev.positive} positive, {ev.negative} negative mentions in {ev.sample} reviews)</span></p>
                <ul className="pl-3">
                  {Object.entries(ev.themes).flatMap(([t, s]) => s.quotes.slice(0, 2).map((qt, i) => (
                    <li key={`${t}-${i}`}><blockquote className={`border-l-2 pl-2 ${qt.polarity === "negative" ? "border-[var(--color-signal-coral)]" : "border-[var(--color-signal-mint)]"}`}>
                      “{qt.text}” {qt.url && <a href={qt.url} target="_blank" rel="noopener noreferrer" className="underline">source</a>}</blockquote></li>
                  )))}
                </ul>
              </div>
            ))}
          </div>
        )}
      </div>
    </article>
  );
}
