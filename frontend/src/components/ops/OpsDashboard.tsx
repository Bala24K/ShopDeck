import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { Store } from "../../types";
import { useFallbackInterval, useLiveState } from "../../context/LiveContext";
import { formatDuration } from "../../lib/format";
import { JobsTable } from "./JobsTable";
import { RefreshHistory } from "./RefreshHistory";

const LIVE_LABEL: Record<string, string> = {
  live: "Live",
  connecting: "Connecting…",
  reconnecting: "Reconnecting…",
  polling: "Polling (live updates unavailable)",
};

function Stat({ label, value, tone }: { label: string; value: string | number; tone?: string }) {
  return (
    <div className="rounded-2xl border border-[var(--color-hairline)] bg-[var(--color-surface)] px-3 py-2.5">
      <dt className="text-[11px] text-[var(--color-text-muted)]">{label}</dt>
      <dd className={`text-lg font-semibold tabular-nums ${tone ?? ""}`}>{value}</dd>
    </div>
  );
}

export function OpsDashboard({ stores }: { stores: Store[] }) {
  const live = useLiveState();
  const queue = useQuery({ queryKey: ["queue"], queryFn: api.queueStatus, refetchInterval: useFallbackInterval(5000) });
  const counts = queue.data?.counts;

  return (
    <div className="pb-20">
      <div className="flex items-center justify-between mt-2">
        <h1 className="font-[family-name:var(--font-display)] font-semibold text-base">Ingestion operations</h1>
        <span role="status" className="inline-flex items-center gap-1.5 text-xs text-[var(--color-text-muted)]">
          <span className={`w-2 h-2 rounded-full ${live === "live" ? "bg-[var(--color-signal-mint)]" : live === "polling" ? "bg-[var(--color-signal-amber)]" : "bg-[var(--color-hairline-strong)]"}`} aria-hidden="true" />
          {LIVE_LABEL[live]}
        </span>
      </div>

      {queue.isError && (
        <p role="alert" className="mt-3 text-xs text-[var(--color-signal-coral)]">
          Queue status unavailable. <button className="underline cursor-pointer" onClick={() => queue.refetch()}>Retry</button>
        </p>
      )}

      <dl className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-7 gap-2 mt-3" aria-label="Queue summary">
        <Stat label="Pending" value={counts?.pending ?? "—"} />
        <Stat label="Processing" value={counts?.processing ?? "—"} />
        <Stat label="Completed" value={counts?.completed ?? "—"} />
        <Stat label="Failed" value={counts?.failed ?? "—"} tone={counts?.failed ? "text-[var(--color-signal-coral)]" : ""} />
        <Stat label="Dead-lettered" value={counts?.dead ?? "—"} tone={counts?.dead ? "text-[var(--color-signal-coral)]" : ""} />
        <Stat label="Oldest due job" value={queue.data ? formatDuration(queue.data.oldest_due_pending_age_seconds) : "—"} />
        <Stat label="Workers alive" value={queue.data?.workers_alive ?? "—"} tone={queue.data && queue.data.workers_alive === 0 ? "text-[var(--color-signal-amber)]" : ""} />
      </dl>
      {queue.data && queue.data.workers_alive === 0 && (counts?.pending ?? 0) > 0 && (
        <p className="mt-2 text-xs text-[var(--color-signal-amber)]">
          Jobs are queued but no worker is running. Start one with <code className="font-[family-name:var(--font-mono)]">python -m app.worker</code>.
        </p>
      )}

      <JobsTable />
      <RefreshHistory stores={stores} />
    </div>
  );
}
