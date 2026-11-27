import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { searchEventsUrl } from "./api";
import type { RetailerProgress } from "./types";

export type ProgressMode = "idle" | "streaming" | "polling" | "done";

/**
 * Follows one search's progress over SSE (GET /discover/search/{id}/events).
 * `results` events refetch the ranked results (throttled), so listings show
 * up per retailer as they arrive. If the stream errors or this API process
 * doesn't hold the search (a `snapshot` event), the mode becomes "polling"
 * and the results query polls instead.
 */
export function useSearchProgress(sessionId: string | null, runKey: number) {
  const qc = useQueryClient();
  const [retailers, setRetailers] = useState<Record<string, RetailerProgress>>({});
  const [mode, setMode] = useState<ProgressMode>("idle");
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (!sessionId) return;
    setRetailers({});
    if (typeof EventSource === "undefined") {
      setMode("polling");
      return;
    }
    setMode("streaming");
    const refresh = () => {
      if (timer.current) return;
      timer.current = setTimeout(() => {
        timer.current = null;
        qc.invalidateQueries({ queryKey: ["research", sessionId] });
      }, 250);
    };
    const es = new EventSource(searchEventsUrl(sessionId));
    const onRetailer = (e: MessageEvent) => {
      const d = JSON.parse(e.data);
      setRetailers((prev) => ({ ...prev, [d.retailer]: { key: d.retailer, name: d.name, status: d.status, detail: d.detail, results: d.results, cache: d.cache } }));
      if (d.status !== "searching") refresh();
    };
    const onResults = () => refresh();
    const onDone = () => {
      es.close();
      setMode("done");
      qc.invalidateQueries({ queryKey: ["research", sessionId] });
      qc.invalidateQueries({ queryKey: ["research-sessions"] });
    };
    const onSnapshot = () => { es.close(); setMode("polling"); };
    es.addEventListener("retailer", onRetailer as EventListener);
    es.addEventListener("results", onResults);
    es.addEventListener("done", onDone);
    es.addEventListener("snapshot", onSnapshot);
    es.onerror = () => { es.close(); setMode((m) => (m === "done" ? m : "polling")); };
    return () => {
      es.close();
      if (timer.current) clearTimeout(timer.current);
      timer.current = null;
    };
  }, [sessionId, runKey, qc]);

  return { retailers, mode };
}
