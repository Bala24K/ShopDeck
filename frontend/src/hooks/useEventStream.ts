import { useEffect, useRef, useState } from "react";
import { useQueryClient, type InfiniteData, type QueryClient } from "@tanstack/react-query";
import { eventStreamUrl } from "../api/client";
import type { Job, JobPage, QueueStatus, Store } from "../types";

/**
 * live         connected; caches are updated by server events
 * connecting   first connection attempt
 * reconnecting lost the stream; retrying with backoff
 * polling      SSE unavailable or failing repeatedly: queries fall back to
 *              interval polling (and SSE keeps retrying slowly)
 */
export type LiveState = "connecting" | "live" | "reconnecting" | "polling";

export const MAX_FAST_RETRIES = 3;
const SLOW_RETRY_MS = 30_000;
const backoffMs = (failures: number) => Math.min(1000 * 2 ** (failures - 1), 8000);

const TERMINAL_STORE = new Set(["ready", "degraded", "failed"]);
const TERMINAL_JOB = new Set(["completed", "failed", "dead"]);

export function applyStoreEvent(qc: QueryClient, event: Partial<Store> & { id: string }) {
  qc.setQueryData<Store[]>(["stores"], (prev) =>
    prev?.map((store) => (store.id === event.id ? { ...store, ...event } as Store : store)),
  );
  if (event.status && TERMINAL_STORE.has(event.status)) {
    qc.invalidateQueries({ queryKey: ["refreshes", event.id] });
    qc.invalidateQueries({ queryKey: ["catalogue"] });
  }
}

export function applyJobEvent(qc: QueryClient, job: Job) {
  qc.setQueryData(["job", job.id], job);
  // Update the job in every cached jobs list it appears in; new jobs trigger a refetch.
  let found = false;
  qc.setQueriesData<InfiniteData<JobPage>>({ queryKey: ["jobs"] }, (data) => {
    if (!data) return data;
    return {
      ...data,
      pages: data.pages.map((page) => ({
        ...page,
        items: page.items.map((item) => {
          if (item.id !== job.id) return item;
          found = true;
          return job;
        }),
      })),
    };
  });
  if (!found) qc.invalidateQueries({ queryKey: ["jobs"] });
  if (TERMINAL_JOB.has(job.status)) qc.invalidateQueries({ queryKey: ["queue"] });
}

export function useEventStream(enabled = true): LiveState {
  const qc = useQueryClient();
  const [state, setState] = useState<LiveState>("connecting");
  const lastEventId = useRef<string | null>(null);

  useEffect(() => {
    if (!enabled) return;
    if (typeof EventSource === "undefined") {
      setState("polling");
      return;
    }
    let source: EventSource | null = null;
    let failures = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let disposed = false;

    const track = (e: MessageEvent) => {
      if (e.lastEventId) lastEventId.current = e.lastEventId;
    };

    const connect = () => {
      if (disposed) return;
      source = new EventSource(eventStreamUrl(lastEventId.current));
      source.onopen = () => {
        failures = 0;
        setState("live");
      };
      source.addEventListener("store", (e) => {
        track(e as MessageEvent);
        applyStoreEvent(qc, JSON.parse((e as MessageEvent).data));
      });
      source.addEventListener("job", (e) => {
        track(e as MessageEvent);
        applyJobEvent(qc, JSON.parse((e as MessageEvent).data));
      });
      source.addEventListener("queue", (e) => {
        track(e as MessageEvent);
        const live = JSON.parse((e as MessageEvent).data) as Partial<QueueStatus>;
        qc.setQueryData<QueueStatus>(["queue"], (prev) => ({ ...(prev ?? {}), ...live }) as QueueStatus);
      });
      source.onerror = () => {
        // Take over reconnection ourselves so backoff and the polling
        // fallback are under our control (and Last-Event-ID survives).
        source?.close();
        if (disposed) return;
        failures += 1;
        if (failures > MAX_FAST_RETRIES) {
          setState("polling");
          timer = setTimeout(connect, SLOW_RETRY_MS);
        } else {
          setState("reconnecting");
          timer = setTimeout(connect, backoffMs(failures));
        }
      };
    };

    connect();
    return () => {
      disposed = true;
      source?.close();
      if (timer) clearTimeout(timer);
    };
  }, [enabled, qc]);

  return state;
}
