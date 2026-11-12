import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CatalogueTable } from "./CatalogueTable";
import { mockFetch, renderWithQuery } from "../../test/utils";
import type { CatalogueRow } from "../../types";

function rows(start: number, count: number): CatalogueRow[] {
  return Array.from({ length: count }, (_, i) => ({
    id: `p${start + i}`, store_id: "s1", store_name: "Shop", name: `Product ${String(start + i).padStart(4, "0")}`,
    brand: null, price: start + i, currency: "USD", availability: "in_stock", is_active: true, image: null,
    original_url: `https://shop.example/p/${start + i}`, last_updated: "2026-11-12T10:00:00",
  }));
}

function serveCatalogue(total = 450) {
  return mockFetch({
    "GET /products": (url) => {
      const cursor = url.searchParams.get("cursor");
      const offset = cursor ? Number(cursor) : 0;
      const limit = Number(url.searchParams.get("limit"));
      const next = offset + limit < total ? String(offset + limit) : null;
      return { items: rows(offset, Math.min(limit, total - offset)), next_cursor: next, total: cursor ? null : total };
    },
  });
}

// jsdom has no layout engine: give the scroll container a real size so the
// virtualizer computes a visible window, as it would in a browser.
let viewportHeight = 400;
beforeEach(() => {
  viewportHeight = 400;
  // @tanstack/virtual-core measures the scroll element via clientWidth/clientHeight.
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockImplementation(function (this: HTMLElement) {
    return this.dataset.testid === "catalogue-scroll" ? viewportHeight : 0;
  });
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(function (this: HTMLElement) {
    return this.dataset.testid === "catalogue-scroll" ? 1000 : 0;
  });
});
afterEach(() => vi.restoreAllMocks());

describe("CatalogueTable", () => {
  it("virtualizes: renders only a window of rows, with the server total exposed", async () => {
    serveCatalogue();
    renderWithQuery(<CatalogueTable stores={[]} />);
    const grid = await screen.findByRole("grid", { name: "Catalogue products" });
    await screen.findByText("Product 0000");
    const rendered = within(grid).getAllByRole("row").length - 1; // minus header
    expect(rendered).toBeGreaterThan(5);
    expect(rendered).toBeLessThan(60); // 200 loaded, ~10 visible + overscan
    expect(grid).toHaveAttribute("aria-rowcount", "451");
    expect(screen.getByText(/200 of 450 products/)).toBeInTheDocument();
  });

  it("sorts on the server when a column header is activated", async () => {
    const calls = serveCatalogue();
    renderWithQuery(<CatalogueTable stores={[]} />);
    await screen.findByText("Product 0000");
    await userEvent.click(screen.getByRole("button", { name: /Price/ }));
    await waitFor(() => expect(calls.some((c) => c.url.searchParams.get("sort") === "price" && c.url.searchParams.get("order") === "asc")).toBe(true));
    expect(screen.getByRole("columnheader", { name: /Price/ })).toHaveAttribute("aria-sort", "ascending");
    await userEvent.click(screen.getByRole("button", { name: /Price/ }));
    await waitFor(() => expect(calls.some((c) => c.url.searchParams.get("order") === "desc")).toBe(true));
  });

  it("sends filters as query parameters (debounced search)", async () => {
    const calls = serveCatalogue();
    renderWithQuery(<CatalogueTable stores={[]} />);
    await screen.findByText("Product 0000");
    await userEvent.type(screen.getByLabelText("Search"), "lamp");
    await userEvent.selectOptions(screen.getByLabelText("Availability"), "out_of_stock");
    await waitFor(() => expect(calls.some((c) => c.url.searchParams.get("q") === "lamp" && c.url.searchParams.get("availability") === "out_of_stock")).toBe(true), { timeout: 2000 });
  });

  it("moves the active row with the keyboard (roving tabindex)", async () => {
    serveCatalogue();
    renderWithQuery(<CatalogueTable stores={[]} />);
    const first = await screen.findByText("Product 0000");
    const firstRow = first.closest('[role="row"]') as HTMLElement;
    expect(firstRow).toHaveAttribute("tabindex", "0");
    firstRow.focus();
    fireEvent.keyDown(firstRow, { key: "ArrowDown" });
    await waitFor(() => expect(screen.getByText("Product 0001").closest('[role="row"]')).toHaveAttribute("aria-selected", "true"));
    expect(firstRow).toHaveAttribute("tabindex", "-1");
  });

  it("loads the next keyset page when the end of the loaded rows is reached", async () => {
    const calls = serveCatalogue(250);
    // A viewport taller than the first page puts the loader row in view immediately.
    viewportHeight = 200 * 40 + 200;
    renderWithQuery(<CatalogueTable stores={[]} />);
    await screen.findByText("Product 0000");
    await waitFor(() => expect(calls.some((c) => c.url.searchParams.get("cursor") === "200")).toBe(true));
    await screen.findByText(/250 of 250 products/);
  });

  it("shows an error with a retry action", async () => {
    mockFetch({ "GET /products": () => new Response(JSON.stringify({ detail: "database unavailable" }), { status: 503 }) });
    renderWithQuery(<CatalogueTable stores={[]} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("database unavailable");
    expect(screen.getByRole("button", { name: /Try again/ })).toBeInTheDocument();
  });
});
