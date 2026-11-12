import { useState } from "react";
import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { RotateCcw, AlertCircle } from "lucide-react";
import { api, ApiRequestError } from "../../api/client";
import type { Job } from "../../types";
import { useFallbackInterval } from "../../context/LiveContext";
import { formatDuration, formatRate, formatRelative } from "../../lib/format";
import { StatusBadge } from "./StatusBadge";

const STATUSES = ["", "pending", "processing", "completed", "failed", "dead"];
const TYPES = ["", "store_refresh", "document_ingestion", "text_ingestion", "alert_email"];

function throughput(job: Job): string {
  const found = typeof job.result?.products_found === "number" ? (job.result.products_found as number) : null;
  return job.job_type === "store_refresh" ? formatRate(found, job.duration_seconds) : "—";
}

export function JobsTable() {
  const [status, setStatus] = useState("");
  const [jobType, setJobType] = useState("");
  const queryClient = useQueryClient();
  const fallback = useFallbackInterval(4000);

  const jobs = useInfiniteQuery({
    queryKey: ["jobs", { status, jobType }],
    queryFn: ({ pageParam }) => api.listJobs({ status: status || undefined, jobType: jobType || undefined }, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    refetchInterval: fallback,
  });

  const retry = useMutation({
    mutationFn: (id: string) => api.retryJob(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["jobs"] });
      queryClient.invalidateQueries({ queryKey: ["queue"] });
    },
  });

  const rows = jobs.data?.pages.flatMap((p) => p.items) ?? [];

  return (
    <section aria-labelledby="jobs-heading" className="mt-6">
      <div className="flex flex-wrap items-end justify-between gap-3 mb-2">
        <h2 id="jobs-heading" className="font-[family-name:var(--font-display)] font-semibold text-base">Jobs</h2>
        <div className="flex gap-2 text-xs">
          <label className="flex flex-col gap-0.5">
            <span className="text-[var(--color-text-muted)]">Status</span>
            <select value={status} onChange={(e) => setStatus(e.target.value)} className="rounded-lg border border-[var(--color-hairline)] bg-[var(--color-surface)] px-2 py-1">
              {STATUSES.map((s) => <option key={s} value={s}>{s || "all"}</option>)}
            </select>
          </label>
          <label className="flex flex-col gap-0.5">
            <span className="text-[var(--color-text-muted)]">Type</span>
            <select value={jobType} onChange={(e) => setJobType(e.target.value)} className="rounded-lg border border-[var(--color-hairline)] bg-[var(--color-surface)] px-2 py-1">
              {TYPES.map((t) => <option key={t} value={t}>{t || "all"}</option>)}
            </select>
          </label>
        </div>
      </div>

      {retry.isError && (
        <p role="alert" className="text-xs text-[var(--color-signal-coral)] mb-2">
          Retry failed: {retry.error instanceof ApiRequestError ? retry.error.message : "unknown error"}
        </p>
      )}

      <div className="overflow-x-auto rounded-2xl border border-[var(--color-hairline)] bg-[var(--color-surface)]">
        <table className="w-full text-xs">
          <caption className="sr-only">Background jobs, newest first</caption>
          <thead className="bg-[var(--color-surface-sunken)] text-[var(--color-text-muted)]">
            <tr>
              {["Type", "Status", "Progress", "Attempts", "Duration", "Throughput", "Created", "Error", ""].map((h, i) => (
                <th key={i} scope="col" className="text-left font-medium px-3 py-2 whitespace-nowrap">{h || <span className="sr-only">Actions</span>}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {jobs.isPending && (
              <tr><td colSpan={9} className="px-3 py-6 text-center text-[var(--color-text-faint)]">Loading jobs…</td></tr>
            )}
            {jobs.isError && (
              <tr>
                <td colSpan={9} className="px-3 py-6 text-center">
                  <span className="text-[var(--color-signal-coral)]">Couldn't load jobs. </span>
                  <button className="underline cursor-pointer" onClick={() => jobs.refetch()}>Try again</button>
                </td>
              </tr>
            )}
            {!jobs.isPending && !jobs.isError && rows.length === 0 && (
              <tr><td colSpan={9} className="px-3 py-6 text-center text-[var(--color-text-faint)]">No jobs match these filters.</td></tr>
            )}
            {rows.map((job) => (
              <tr key={job.id} className="border-t border-[var(--color-hairline)]" data-testid="job-row">
                <td className="px-3 py-2 font-[family-name:var(--font-mono)] whitespace-nowrap">{job.job_type}</td>
                <td className="px-3 py-2"><StatusBadge status={job.status} /></td>
                <td className="px-3 py-2 min-w-24">
                  <div className="h-1.5 rounded-full bg-[var(--color-surface-sunken)]" role="progressbar" aria-valuenow={job.progress} aria-valuemin={0} aria-valuemax={100} aria-label={`${job.job_type} progress`}>
                    <div className="h-1.5 rounded-full bg-[var(--color-primary)] transition-[width]" style={{ width: `${job.progress}%` }} />
                  </div>
                </td>
                <td className="px-3 py-2 tabular-nums">{job.attempts}/{job.max_attempts}</td>
                <td className="px-3 py-2 tabular-nums whitespace-nowrap">{formatDuration(job.duration_seconds)}</td>
                <td className="px-3 py-2 tabular-nums">{throughput(job)}</td>
                <td className="px-3 py-2 whitespace-nowrap" title={job.created_at}>{formatRelative(job.created_at)}</td>
                <td className="px-3 py-2 max-w-64">
                  {(job.error || job.last_error) && (
                    <span className="flex items-start gap-1 text-[var(--color-signal-coral)]" title={job.error ?? job.last_error ?? ""}>
                      <AlertCircle size={12} className="shrink-0 mt-0.5" aria-hidden="true" />
                      <span className="truncate">{job.error ?? job.last_error}</span>
                    </span>
                  )}
                </td>
                <td className="px-3 py-2 text-right">
                  {(job.status === "failed" || job.status === "dead") && (
                    <button
                      onClick={() => retry.mutate(job.id)}
                      disabled={retry.isPending && retry.variables === job.id}
                      className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-[var(--color-primary)] text-white hover:opacity-90 disabled:opacity-50 cursor-pointer"
                      aria-label={`Retry ${job.job_type} job`}
                    >
                      <RotateCcw size={12} aria-hidden="true" /> Retry
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {jobs.hasNextPage && (
        <button
          onClick={() => jobs.fetchNextPage()}
          disabled={jobs.isFetchingNextPage}
          className="mt-2 text-xs underline text-[var(--color-text-muted)] cursor-pointer disabled:opacity-50"
        >
          {jobs.isFetchingNextPage ? "Loading…" : "Load older jobs"}
        </button>
      )}
    </section>
  );
}
