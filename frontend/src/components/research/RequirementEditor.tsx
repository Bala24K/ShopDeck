import { useState } from "react";
import { X, Plus, Lock, Feather } from "lucide-react";
import type { AttributeSchema, CategorySchema, Constraint, StructuredQuery } from "./types";
import { constraintLabel, enumLabel } from "./format";

/**
 * Editable view of the interpreted request. Every change produces a new
 * StructuredQuery; the parent re-runs the search with it (the backend
 * re-validates every value against the category schema).
 *
 * Hard requirements filter results; preferences only rank them. Suggestions
 * from the optional assistant stay unconfirmed until accepted.
 */
export function RequirementEditor({ query, schema, onChange, disabled }: {
  query: StructuredQuery;
  schema: CategorySchema | null;
  onChange: (next: StructuredQuery) => void;
  disabled?: boolean;
}) {
  const attr = (key: string) => schema?.attributes.find((a) => a.key === key) ?? null;
  const update = (constraints: Constraint[]) => onChange({ ...query, constraints });
  const [adding, setAdding] = useState(false);

  return (
    <section aria-labelledby="req-heading" className="mt-3 rounded-2xl border border-[var(--color-hairline)] bg-[var(--color-surface)] p-3">
      <div className="flex items-center justify-between gap-2">
        <h2 id="req-heading" className="text-xs font-semibold text-[var(--color-text-muted)] uppercase tracking-wide">
          {schema ? `Requirements for ${schema.label.toLowerCase()}` : "Requirements"}
        </h2>
        {query.category_alternatives.length > 0 && (
          <span className="text-[11px] text-[var(--color-text-muted)]">Also possible: {query.category_alternatives.map((c) => c.split(".").pop()!.replace(/_/g, " ")).join(", ")}</span>
        )}
      </div>

      <ul className="flex flex-wrap gap-1.5 mt-2" aria-label="Requirements">
        {query.budget && (
          <li>
            <BudgetChip query={query} onChange={onChange} disabled={disabled} />
          </li>
        )}
        {query.constraints.map((c, i) => (
          <li key={`${c.attribute}-${i}`}>
            <span
              className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-xs ${
                c.needs_confirmation ? "border-dashed border-[var(--color-signal-amber)] bg-[var(--color-surface)]"
                  : c.hard ? "border-[var(--color-primary)] bg-[var(--color-primary-tint)]" : "border-[var(--color-hairline-strong)] bg-[var(--color-surface-sunken)]"}`}
              data-testid="requirement"
              data-hard={c.hard && !c.needs_confirmation ? "true" : "false"}
            >
              <span>{constraintLabel(c, attr(c.attribute))}</span>
              {c.source === "use_case" && <span className="text-[10px] text-[var(--color-text-muted)]">(from “{c.text}”)</span>}
              {c.needs_confirmation ? (
                <button type="button" disabled={disabled} className="text-[10px] underline cursor-pointer"
                  onClick={() => update(query.constraints.map((x, j) => (j === i ? { ...x, needs_confirmation: false, source: "user" } : x)))}>
                  Accept suggestion
                </button>
              ) : attr(c.attribute)?.hard_filterable ? (
                <button type="button" disabled={disabled} className="cursor-pointer text-[var(--color-text-muted)] hover:text-[var(--color-text-primary)]"
                  aria-label={c.hard ? `Make ${attr(c.attribute)?.label ?? c.attribute} a preference` : `Make ${attr(c.attribute)?.label ?? c.attribute} a requirement`}
                  title={c.hard ? "Required (click to make it a preference)" : "Preference (click to require it)"}
                  onClick={() => update(query.constraints.map((x, j) => (j === i ? { ...x, hard: !x.hard, source: "user" } : x)))}>
                  {c.hard ? <Lock size={11} aria-hidden="true" /> : <Feather size={11} aria-hidden="true" />}
                </button>
              ) : null}
              <button type="button" disabled={disabled} aria-label={`Remove ${constraintLabel(c, attr(c.attribute))}`}
                className="cursor-pointer text-[var(--color-text-muted)] hover:text-[var(--color-signal-coral)]"
                onClick={() => update(query.constraints.filter((_, j) => j !== i))}>
                <X size={12} aria-hidden="true" />
              </button>
            </span>
          </li>
        ))}
        {query.qualities.map((q) => (
          <li key={q.key}>
            <span className="inline-flex items-center gap-1 rounded-full border border-[var(--color-blue-dim)] bg-[var(--color-blue-tint)] px-2.5 py-1 text-xs"
              title="Scored only from evidence such as reviews; never assumed">
              {q.text} <span className="text-[10px] text-[var(--color-text-muted)]">(evidence)</span>
              <button type="button" disabled={disabled} aria-label={`Remove ${q.text}`} className="cursor-pointer text-[var(--color-text-muted)]"
                onClick={() => onChange({ ...query, qualities: query.qualities.filter((x) => x.key !== q.key) })}>
                <X size={12} aria-hidden="true" />
              </button>
            </span>
          </li>
        ))}
        {schema && (
          <li>
            <button type="button" disabled={disabled} onClick={() => setAdding((a) => !a)} aria-expanded={adding}
              className="inline-flex items-center gap-1 rounded-full border border-dashed border-[var(--color-hairline-strong)] px-2.5 py-1 text-xs text-[var(--color-text-muted)] cursor-pointer hover:text-[var(--color-text-primary)]">
              <Plus size={12} aria-hidden="true" /> Add requirement
            </button>
          </li>
        )}
      </ul>

      {adding && schema && (
        <AddConstraint schema={schema} onAdd={(c) => { update([...query.constraints, c]); setAdding(false); }} />
      )}

      {query.ambiguities.length > 0 && (
        <ul className="mt-2 space-y-0.5" aria-label="Needs your input">
          {query.ambiguities.map((a, i) => (
            <li key={i} className="text-[11px] text-[var(--color-signal-amber)]">
              “{a.text}”: {a.reason}{a.candidates.length ? ` (${a.candidates.map((c) => attr(c)?.label ?? enumLabel(c.split(".").pop()!)).join(" or ")})` : ""}
            </li>
          ))}
        </ul>
      )}
      {query.unparsed.length > 0 && (
        <p className="mt-1 text-[11px] text-[var(--color-text-faint)]">Kept as search words: {query.unparsed.join(", ")}</p>
      )}
    </section>
  );
}

function BudgetChip({ query, onChange, disabled }: { query: StructuredQuery; onChange: (q: StructuredQuery) => void; disabled?: boolean }) {
  const b = query.budget!;
  const [editing, setEditing] = useState(false);
  const [max, setMax] = useState(b.max ?? "");
  const label = b.min && b.max ? `₹${Number(b.min).toLocaleString("en-IN")}–₹${Number(b.max).toLocaleString("en-IN")}`
    : b.max ? `Under ₹${Number(b.max).toLocaleString("en-IN")}` : `Over ₹${Number(b.min).toLocaleString("en-IN")}`;
  if (editing) {
    return (
      <form className="inline-flex items-center gap-1" onSubmit={(e) => { e.preventDefault(); onChange({ ...query, budget: { ...b, max: max || null } }); setEditing(false); }}>
        <label className="text-xs" htmlFor="budget-max">Max ₹</label>
        <input id="budget-max" type="number" min={0} value={max} onChange={(e) => setMax(e.target.value)}
          className="w-24 rounded-lg border border-[var(--color-hairline-strong)] px-2 py-0.5 text-xs" />
        <button type="submit" className="text-xs underline cursor-pointer">Apply</button>
      </form>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded-full border border-[var(--color-primary)] bg-[var(--color-primary-tint)] px-2.5 py-1 text-xs" data-testid="requirement" data-hard="true">
      {label}{b.currency_assumed && <span className="text-[10px] text-[var(--color-signal-amber)]" title="No currency was given; read as rupees">(₹ assumed)</span>}
      <button type="button" disabled={disabled} className="text-[10px] underline cursor-pointer" onClick={() => setEditing(true)} aria-label="Edit budget">edit</button>
      <button type="button" disabled={disabled} aria-label="Remove budget" className="cursor-pointer text-[var(--color-text-muted)]" onClick={() => onChange({ ...query, budget: null })}>
        <X size={12} aria-hidden="true" />
      </button>
    </span>
  );
}

function AddConstraint({ schema, onAdd }: { schema: CategorySchema; onAdd: (c: Constraint) => void }) {
  const choices = schema.attributes.filter((a) => a.hard_filterable && a.type !== "composition");
  const [key, setKey] = useState(choices[0]?.key ?? "");
  const a: AttributeSchema | undefined = choices.find((x) => x.key === key);
  const [value, setValue] = useState("");
  const [hard, setHard] = useState(true);
  if (!a) return null;
  const submit = () => {
    let c: Constraint = { attribute: a.key, op: "eq", value, unit: null, hard, weight: 1, source: "user", text: null, needs_confirmation: false };
    if (a.type === "boolean") c = { ...c, op: value === "no" ? "is_false" : "is_true", value: null };
    else if (a.type === "number") c = { ...c, op: a.higher_is_better === false ? "lte" : "gte", value: Number(value) };
    else if (a.type === "multi_enum") c = { ...c, op: "contains" };
    onAdd(c);
  };
  return (
    <form className="mt-2 flex flex-wrap items-end gap-2 text-xs" onSubmit={(e) => { e.preventDefault(); if (value || a.type === "boolean") submit(); }}>
      <label className="flex flex-col gap-0.5">Attribute
        <select value={key} onChange={(e) => { setKey(e.target.value); setValue(""); }} className="rounded-lg border border-[var(--color-hairline-strong)] px-2 py-1">
          {choices.map((c) => <option key={c.key} value={c.key}>{c.label}</option>)}
        </select>
      </label>
      <label className="flex flex-col gap-0.5">Value
        {a.type === "enum" || a.type === "multi_enum" ? (
          <select value={value} onChange={(e) => setValue(e.target.value)} className="rounded-lg border border-[var(--color-hairline-strong)] px-2 py-1">
            <option value="">Choose…</option>
            {a.values.map((v) => <option key={v} value={v}>{enumLabel(v)}</option>)}
          </select>
        ) : a.type === "boolean" ? (
          <select value={value || "yes"} onChange={(e) => setValue(e.target.value)} className="rounded-lg border border-[var(--color-hairline-strong)] px-2 py-1">
            <option value="yes">Yes</option><option value="no">No</option>
          </select>
        ) : (
          <input type="number" step="any" value={value} onChange={(e) => setValue(e.target.value)} placeholder={a.min != null ? `${a.min}–${a.max}` : ""}
            className="w-28 rounded-lg border border-[var(--color-hairline-strong)] px-2 py-1" />
        )}
      </label>
      <label className="inline-flex items-center gap-1"><input type="checkbox" checked={hard} onChange={(e) => setHard(e.target.checked)} /> Required</label>
      <button type="submit" className="rounded-lg bg-[var(--color-primary)] text-white px-3 py-1 cursor-pointer">Add</button>
    </form>
  );
}
