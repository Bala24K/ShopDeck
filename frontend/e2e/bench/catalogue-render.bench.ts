import { test, expect, type Page } from "@playwright/test";
import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

/**
 * Catalogue table rendering under large datasets. The API is mocked inside
 * the browser (page.route) with deterministic rows served in keyset pages of
 * 200, so the numbers isolate rendering/virtualization cost from the backend.
 *
 * Measured per dataset size:
 *  - time from navigation to the first row being visible
 *  - number of row elements in the DOM (virtualization => roughly constant)
 *  - frame times (rAF deltas) while scrolling 400 px per frame for 240 frames
 *  - rows loaded and /products requests made during that scroll
 *  - JS heap after the scroll (Chromium performance.memory)
 */
const API = "http://127.0.0.1:5999";
const OUT = resolve(dirname(fileURLToPath(import.meta.url)), "../../../bench/results/frontend.json");
const results: Record<string, unknown>[] = [];

async function mockApi(page: Page, total: number) {
  let productRequests = 0;
  await page.route(`${API}/**`, async (route) => {
    const url = new URL(route.request().url());
    const json = (body: unknown) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
    if (url.pathname === "/products") {
      productRequests += 1;
      const offset = Number(url.searchParams.get("cursor") ?? 0);
      const limit = Number(url.searchParams.get("limit") ?? 200);
      const count = Math.max(0, Math.min(limit, total - offset));
      const items = Array.from({ length: count }, (_, i) => {
        const n = offset + i;
        return {
          id: `p${n}`, store_id: "s1", store_name: `Store ${n % 8}`, name: `Synthetic product ${n} — merino wool sweater`,
          brand: `Brand${n % 40}`, price: (n % 400) + 0.99, currency: "USD", availability: n % 12 === 0 ? "out_of_stock" : "in_stock",
          is_active: true, image: null, original_url: `https://shop.example/p/${n}`, last_updated: "2026-11-12T10:00:00",
        };
      });
      return json({ items, next_cursor: offset + count < total ? String(offset + count) : null, total: offset === 0 ? total : null });
    }
    if (url.pathname === "/stores") return json([]);
    if (url.pathname === "/saved-products") return json([]);
    if (url.pathname === "/jobs/queue/status") return json({ counts: {}, workers_alive: 1, oldest_due_pending_age_seconds: 0 });
    return route.fulfill({ status: 404, body: "{}" }); // includes /events/stream -> polling fallback
  });
  return () => productRequests;
}

for (const total of [1_000, 10_000, 100_000]) {
  test(`catalogue table with ${total.toLocaleString()} rows`, async ({ page }) => {
    const requests = await mockApi(page, total);
    const started = Date.now();
    await page.goto("/#/catalogue");
    await expect(page.getByText("Synthetic product 0 — merino wool sweater")).toBeVisible();
    const firstRowMs = Date.now() - started;
    const domRowsInitial = await page.locator('[data-testid="catalogue-scroll"] [role="row"]').count();

    const scroll = await page.evaluate(async () => {
      const el = document.querySelector<HTMLElement>('[data-testid="catalogue-scroll"]')!;
      const deltas: number[] = [];
      let maxRows = 0;
      await new Promise<void>((done) => {
        let last = performance.now();
        let frames = 0;
        const step = (now: number) => {
          deltas.push(now - last);
          last = now;
          el.scrollTop += 400;
          maxRows = Math.max(maxRows, el.querySelectorAll('[role="row"]').length);
          if (++frames < 240) requestAnimationFrame(step);
          else done();
        };
        requestAnimationFrame(step);
      });
      deltas.shift();
      const sorted = [...deltas].sort((a, b) => a - b);
      const pct = (p: number) => sorted[Math.min(sorted.length - 1, Math.floor((sorted.length - 1) * p))];
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      const memory = (performance as any).memory;
      return {
        frames: deltas.length,
        frame_p50_ms: +pct(0.5).toFixed(2),
        frame_p95_ms: +pct(0.95).toFixed(2),
        frame_max_ms: +sorted[sorted.length - 1].toFixed(2),
        long_frames_over_50ms: deltas.filter((d) => d > 50).length,
        max_dom_rows_during_scroll: maxRows,
        scroll_top_px: el.scrollTop,
        js_heap_used_mb: memory ? +(memory.usedJSHeapSize / 2 ** 20).toFixed(1) : null,
      };
    });
    const loaded = await page.locator("text=/\\d[\\d,]* of [\\d,]+ products/").textContent();

    const row = { total_rows: total, first_row_ms: firstRowMs, dom_rows_initial: domRowsInitial, ...scroll,
                  rows_loaded_label: loaded?.trim(), products_requests: requests() };
    console.log(JSON.stringify(row));
    results.push(row);
    expect(scroll.max_dom_rows_during_scroll).toBeLessThan(80); // virtualization holds at every size
  });
}

test.afterAll(() => {
  mkdirSync(dirname(OUT), { recursive: true });
  writeFileSync(OUT, JSON.stringify({
    benchmark: "frontend_catalogue_render",
    environment: { browser: "Chromium (Playwright)", viewport: "1280x900", vite: "dev server (unminified)", timestamp_utc: new Date().toISOString() },
    method: "API mocked in-browser; 240 rAF frames scrolling 400px/frame; DOM row count sampled each frame",
    results,
  }, null, 2));
});
