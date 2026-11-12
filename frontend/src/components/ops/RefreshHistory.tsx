import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { RefreshRun, Store } from "../../types";
import { formatDuration, formatRate, formatRelative, secondsBetween } from "../../lib/format";
import { StatusBadge } from "./StatusBadge";

function num(d: Record<string, unknown> | null, key: string): number | null {
  const v = d?.[key];
  return typeof v === "number" ? v : null;
}

export function RefreshHistory({ stores }: { stores: Store[] }) {
  const [storeId, setStoreId] = useState<string>("");
  const selected = storeId || stores[0]?.id || "";

  const runs = useQuery({
    queryKey: ["refreshes", selected],
    queryFn: () => api.listRefreshes(selected),
    enabled: Boolean(selected),
  });

  return (
    <section aria-labelledby="refresh-heading" className="mt-8">
      <div className="flex flex-wrap items-end justify-between gap-3 mb-2">
        <h2 id="refresh-heading" className="font-[family-name:var(--font-display)] font-semibold text-base">Refresh history</h2>
        <label className="flex flex-col gap-0.5 text-xs">
          <span className="text-[var(--color-text-muted)]">Store</span>
          <select value={selected} onChange={(e) => setStoreId(e.target.value)} className="rounded-lg border border-[var(--color-hairline)] bg-[var(--color-surface)] px-2 py-1">
            {stores.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </select>
        </label>
      </div>
      {stores.length === 0 ? (
        <p className="text-xs text-[var(--color-text-faint)]">Add a store to see its refresh runs.</p>
      ) : (
        <div className="overflow-x-auto rounded-2xl border border-[var(--color-hairline)] bg-[var(--color-surface)]">
          <table className="w-full text-xs">
            <caption className="sr-only">Refresh runs for the selected store, newest first</caption>
            <thead className="bg-[var(--color-surface-sunken)] text-[var(--color-text-muted)]">
              <tr>
                {["Started", "Result", "Complete", "Found", "Changed", "Unchanged", "Deactivated", "Duration", "Throughput", "Reason"].map((h) => (
                  <th key={h} scope="col" className="text-left font-medium px-3 py-2 whitespace-nowrap">{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {runs.isPending && <tr><td colSpan={10} className="px-3 py-6 text-center text-[var(--color-text-faint)]">Loading…</td></tr>}
              {runs.isError && (
                <tr><td colSpan={10} className="px-3 py-6 text-center text-[var(--color-signal-coral)]">
                  Couldn't load refresh history. <button className="underline cursor-pointer" onClick={() => runs.refetch()}>Try again</button>
                </td></tr>
              )}
              {runs.data?.length === 0 && <tr><td colSpan={10} className="px-3 py-6 text-center text-[var(--color-text-faint)]">No refreshes yet.</td></tr>}
              {runs.data?.map((run: RefreshRun) => {
                const seconds = secondsBetween(run.started_at, run.finished_at);
                return (
                  <tr key={run.id} className="border-t border-[var(--color-hairline)]">
                    <td className="px-3 py-2 whitespace-nowrap" title={run.started_at}>{formatRelative(run.started_at)}</td>
                    <td className="px-3 py-2"><StatusBadge status={run.result} /></td>
                    <td className="px-3 py-2">{run.fetch_complete == null ? "—" : run.fetch_complete ? "yes" : "no"}</td>
                    <td className="px-3 py-2 tabular-nums">{run.products_found ?? "—"}</td>
                    <td className="px-3 py-2 tabular-nums">{num(run.diagnostics, "products_changed") ?? "—"}</td>
                    <td className="px-3 py-2 tabular-nums">{num(run.diagnostics, "products_unchanged") ?? "—"}</td>
                    <td className="px-3 py-2 tabular-nums">{run.products_deactivated ?? "—"}</td>
                    <td className="px-3 py-2 tabular-nums whitespace-nowrap">{formatDuration(seconds)}</td>
                    <td className="px-3 py-2 tabular-nums">{formatRate(run.products_found, seconds)}</td>
                    <td className="px-3 py-2 max-w-72 truncate" title={run.error_message ?? ""}>{run.error_message ?? ""}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
