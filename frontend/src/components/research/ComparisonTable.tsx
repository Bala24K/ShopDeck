import type { CategorySchema, ResearchResult } from "./types";
import { ago, enumLabel, money, valueLabel } from "./format";

/** Side-by-side comparison. Rows come from the category schema's
 * `comparison` list, so a T-shirt comparison never shows laptop fields.
 * Unverified values are marked; unknown values say so. */
export function ComparisonTable({ items, schema, onRemove }: {
  items: ResearchResult[];
  schema: CategorySchema | null;
  onRemove: (id: string) => void;
}) {
  if (items.length < 2) return null;
  const keys = schema?.comparison ?? [];
  const attr = (k: string) => schema?.attributes.find((a) => a.key === k) ?? null;
  return (
    <section aria-labelledby="compare-heading" className="mt-4 rounded-2xl border border-[var(--color-hairline)] bg-[var(--color-surface)] p-3 overflow-x-auto">
      <h2 id="compare-heading" className="text-xs font-semibold uppercase tracking-wide text-[var(--color-text-muted)]">Comparison</h2>
      <table className="mt-2 w-full text-xs border-collapse">
        <thead>
          <tr>
            <th scope="col" className="text-left p-1.5 w-36"><span className="sr-only">Attribute</span></th>
            {items.map((r) => (
              <th key={r.id} scope="col" className="text-left p-1.5 align-top font-medium min-w-40">
                <a href={r.url} target="_blank" rel="noopener noreferrer" className="underline">{r.title}</a>
                <button type="button" onClick={() => onRemove(r.id)} className="ml-1 text-[10px] text-[var(--color-text-muted)] cursor-pointer" aria-label={`Remove ${r.title} from comparison`}>remove</button>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          <Row label="Price" values={items.map((r) => money(r.price, r.currency))} />
          <Row label="Retailer" values={items.map((r) => r.retailer?.name ?? "—")} />
          <Row label="Availability" values={items.map((r) => (r.availability === "in_stock" ? "In stock" : r.availability === "out_of_stock" ? "Out of stock" : "Unknown"))} />
          <Row label="Last checked" values={items.map((r) => ago(r.last_checked_at))} />
          <Row label="Requirements" values={items.map((r) => (r.ranking.status === "match" ? "All met" : "Partly unconfirmed"))} />
          {keys.map((k) => (
            <Row key={k} label={attr(k)?.label ?? enumLabel(k)} testId={`compare-row-${k}`}
              values={items.map((r) => {
                const a = r.attributes[k];
                if (!a || a.v === null || a.v === undefined) return "Not stated";
                return `${valueLabel(a.v, attr(k))}${a.verified ? "" : " (unverified)"}`;
              })} />
          ))}
        </tbody>
      </table>
    </section>
  );
}

function Row({ label, values, testId }: { label: string; values: string[]; testId?: string }) {
  const differs = new Set(values).size > 1;
  return (
    <tr className="border-t border-[var(--color-hairline)]" data-testid={testId}>
      <th scope="row" className="text-left p-1.5 font-normal text-[var(--color-text-muted)]">{label}</th>
      {values.map((v, i) => (
        <td key={i} className={`p-1.5 ${v === "Not stated" ? "text-[var(--color-text-faint)]" : differs ? "font-medium" : ""}`}>{v}</td>
      ))}
    </tr>
  );
}
