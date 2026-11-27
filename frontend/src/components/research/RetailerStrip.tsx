import { Loader2 } from "lucide-react";
import type { RetailerProgress } from "./types";
import { CACHE_LABEL, RETAILER_STATUS } from "./format";

const TONE: Record<string, string> = {
  ok: "border-[var(--color-signal-mint)] bg-[#effaf5]",
  warn: "border-[var(--color-signal-amber)] bg-[#fdf6e8]",
  bad: "border-[var(--color-signal-coral)] bg-[#fdf0ef]",
  muted: "border-[var(--color-hairline)] bg-[var(--color-surface-sunken)] text-[var(--color-text-muted)]",
  busy: "border-[var(--color-primary)] bg-[var(--color-primary-tint)]",
};

/** One chip per retailer: what it's doing, where results came from (live,
 * cached, stale) and why it produced nothing (failed, timed out, awaiting
 * credentials, not permitted). Failures never hide other retailers' results. */
export function RetailerStrip({ retailers }: { retailers: RetailerProgress[] }) {
  if (!retailers.length) return null;
  return (
    <ul className="flex flex-wrap gap-1.5 mt-3" aria-label="Retailer status">
      {retailers.map((r) => {
        const s = RETAILER_STATUS[r.status] ?? { label: r.status, tone: "muted" as const };
        return (
          <li key={r.key} data-testid="retailer-status" data-status={r.status}
            className={`inline-flex items-center gap-1.5 rounded-xl border px-2.5 py-1 text-xs ${TONE[s.tone]}`}
            title={r.detail ?? undefined}>
            {s.tone === "busy" && <Loader2 size={12} className="animate-spin" aria-hidden="true" />}
            <span className="font-medium">{r.name || r.key}</span>
            <span>{s.label}</span>
            {r.status === "ok" && r.results != null && <span className="tabular-nums">· {r.results}</span>}
            {r.cache && r.status === "ok" && <span className="text-[10px] text-[var(--color-text-muted)]">· {CACHE_LABEL[r.cache] ?? r.cache}</span>}
            {r.detail && s.tone !== "ok" && s.tone !== "busy" && <span className="sr-only">: {r.detail}</span>}
          </li>
        );
      })}
    </ul>
  );
}
