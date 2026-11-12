import { act, renderHook } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MAX_FAST_RETRIES, useEventStream } from "./useEventStream";
import type { Job, JobPage, Store } from "../types";

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  url: string;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  closed = false;
  private listeners: Record<string, ((e: MessageEvent) => void)[]> = {};
  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }
  addEventListener(type: string, fn: (e: MessageEvent) => void) {
    (this.listeners[type] ??= []).push(fn);
  }
  close() {
    this.closed = true;
  }
  emit(type: string, data: unknown, lastEventId = "2026-11-12T10:00:00") {
    for (const fn of this.listeners[type] ?? []) fn(new MessageEvent(type, { data: JSON.stringify(data), lastEventId }));
  }
}

const store = (status: Store["status"]): Store => ({
  id: "s1", name: "Shop", url: "https://shop.example", domain: "shop.example", logo_url: null, banner_url: null,
  accent_color: null, status, kind: "shopping", status_detail: null, product_count: 0, created_at: "", last_refresh_succeeded_at: null,
});

const job = (status: Job["status"], progress: number): Job => ({
  id: "j1", job_type: "store_refresh", status, progress, resource_id: "s1", result: null, error: null, last_error: null,
  attempts: 1, max_attempts: 5, run_after: null, locked_by: null, lease_expires_at: null, created_at: "", updated_at: "",
  started_at: null, finished_at: null, duration_seconds: null,
});

function setup() {
  const client = new QueryClient();
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  const hook = renderHook(() => useEventStream(true), { wrapper });
  return { client, hook, source: () => FakeEventSource.instances[FakeEventSource.instances.length - 1] };
}

describe("useEventStream", () => {
  beforeEach(() => {
    FakeEventSource.instances = [];
    vi.stubGlobal("EventSource", FakeEventSource);
    vi.useFakeTimers();
  });
  afterEach(() => vi.useRealTimers());

  it("goes live on open and writes store and job events into the query cache", () => {
    const { client, hook, source } = setup();
    client.setQueryData<Store[]>(["stores"], [store("pending")]);
    client.setQueryData(["jobs", {}], { pages: [{ items: [job("pending", 0)], next_cursor: null }], pageParams: [null] });

    act(() => source().onopen?.());
    expect(hook.result.current).toBe("live");

    act(() => source().emit("store", { id: "s1", status: "parsing", product_count: 0 }));
    expect(client.getQueryData<Store[]>(["stores"])?.[0].status).toBe("parsing");

    act(() => source().emit("job", job("processing", 40)));
    const pages = client.getQueryData<{ pages: JobPage[] }>(["jobs", {}]);
    expect(pages?.pages[0].items[0]).toMatchObject({ status: "processing", progress: 40 });
  });

  it("reconnects with backoff, resumes from the last event id, then falls back to polling", () => {
    const { hook, source } = setup();
    act(() => source().onopen?.());
    act(() => source().emit("queue", { counts: {} }, "2026-11-12T10:00:05"));

    for (let attempt = 1; attempt <= MAX_FAST_RETRIES; attempt++) {
      const before = FakeEventSource.instances.length;
      act(() => source().onerror?.());
      expect(hook.result.current).toBe("reconnecting");
      act(() => vi.advanceTimersByTime(10_000));
      expect(FakeEventSource.instances.length).toBe(before + 1);
    }
    expect(source().url).toContain("lastEventId=2026-11-12T10%3A00%3A05");

    act(() => source().onerror?.());
    expect(hook.result.current).toBe("polling");

    // Keeps trying slowly, and a successful reconnect goes live again.
    act(() => vi.advanceTimersByTime(30_000));
    act(() => source().onopen?.());
    expect(hook.result.current).toBe("live");
  });

  it("closes the stream on unmount", () => {
    const { hook, source } = setup();
    const s = source();
    hook.unmount();
    expect(s.closed).toBe(true);
  });

  it("reports polling when EventSource is unavailable", () => {
    vi.stubGlobal("EventSource", undefined);
    const { hook } = setup();
    expect(hook.result.current).toBe("polling");
  });
});
