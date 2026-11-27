import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ComparisonTable } from "./ComparisonTable";
import { RequirementEditor } from "./RequirementEditor";
import { RetailerStrip } from "./RetailerStrip";
import { ResearchView } from "./ResearchView";
import { constraintLabel, valueLabel } from "./format";
import { mockFetch, renderWithQuery } from "../../test/utils";
import type { CategorySchema, ResearchResult, ResultsPage, StructuredQuery } from "./types";

afterEach(() => vi.unstubAllGlobals());

const LAPTOP: CategorySchema = {
  key: "electronics.computers.laptop", label: "Laptops", version: 1, parent: "electronics",
  comparison: ["gpu_model", "ram_gb", "storage_gb"],
  attributes: [
    { key: "gpu_model", label: "GPU model", type: "enum", dimension: null, values: ["rtx_4050", "rtx_4060"], hard_filterable: true, ranking: true, role: "identity", higher_is_better: null, min: null, max: null },
    { key: "ram_gb", label: "RAM", type: "number", dimension: "data_size", values: [], hard_filterable: true, ranking: true, role: "identity", higher_is_better: true, min: 2, max: 256 },
    { key: "storage_gb", label: "Storage", type: "number", dimension: "data_size", values: [], hard_filterable: true, ranking: true, role: "identity", higher_is_better: true, min: 16, max: 16384 },
  ],
  qualities: [], use_cases: [],
};
const TSHIRT: CategorySchema = {
  ...LAPTOP, key: "apparel.tops.tshirt", label: "T-shirts", comparison: ["composition", "fit"],
  attributes: [
    { key: "composition", label: "Fabric composition", type: "composition", dimension: null, values: ["cotton"], hard_filterable: true, ranking: true, role: "descriptive", higher_is_better: null, min: null, max: null },
    { key: "fit", label: "Fit", type: "enum", dimension: null, values: ["oversized", "regular"], hard_filterable: true, ranking: true, role: "descriptive", higher_is_better: null, min: null, max: null },
  ],
};

function query(over: Partial<StructuredQuery> = {}): StructuredQuery {
  return {
    original: "RTX 4060 laptop with 16GB RAM under 90000 rupees", category: LAPTOP.key, category_confidence: 0.9, category_alternatives: [],
    schema_version: 1, budget: { min: null, max: "90000", currency: "INR", hard: true, text: "90000 rupees", currency_assumed: false },
    constraints: [
      { attribute: "gpu_model", op: "eq", value: "rtx_4060", unit: null, hard: true, weight: 1, source: "query", text: "rtx 4060", needs_confirmation: false },
      { attribute: "ram_gb", op: "gte", value: 16, unit: "GB", hard: true, weight: 1, source: "query", text: "16gb", needs_confirmation: false },
    ],
    qualities: [], use_cases: [], region: "IN", merchants: [], keywords: "rtx 4060 laptop 16gb ram", ambiguities: [], unparsed: [], interpreter: "deterministic-v1",
    ...over,
  };
}

function result(id: string, over: Partial<ResearchResult> = {}): ResearchResult {
  return {
    id, title: `Laptop ${id}`, brand: null, url: `https://shop.example/${id}`, images: [], retailer: { key: "shop", name: "Shop" }, seller: null,
    price: 85000, price_max: 85000, currency: "INR", availability: "in_stock", category: LAPTOP.key, canonical_product_id: null,
    attributes: { gpu_model: { v: "rtx_4060", verified: true, m: "text" }, ram_gb: { v: 16, verified: true, m: "text" } },
    last_checked_at: new Date().toISOString(), first_seen_at: new Date().toISOString(), gone: false, extraction: "basic",
    ranking: { status: "match", score: 0.8, components: {}, constraints: [], budget: "pass", missing: [], explanation: [], drawbacks: [], evidence: {} },
    ...over,
  };
}

describe("format", () => {
  it("renders canonical values in human units", () => {
    expect(valueLabel(1024, LAPTOP.attributes[2])).toBe("1 TB");
    expect(valueLabel("rtx_4060")).toBe("RTX 4060");
    expect(valueLabel({ cotton: 100 })).toBe("100% cotton");
    expect(constraintLabel(query().constraints[1], LAPTOP.attributes[1])).toBe("RAM ≥ 16 GB");
  });
});

describe("RequirementEditor", () => {
  it("removes, toggles hard/preference and edits the budget, producing a new structured query", async () => {
    const onChange = vi.fn();
    render(<RequirementEditor query={query()} schema={LAPTOP} onChange={onChange} />);
    const chips = screen.getAllByTestId("requirement");
    expect(chips.map((c) => c.dataset.hard)).toEqual(["true", "true", "true"]);

    await userEvent.click(screen.getByRole("button", { name: "Remove RAM ≥ 16 GB" }));
    expect(onChange.mock.calls[0][0].constraints.map((c: { attribute: string }) => c.attribute)).toEqual(["gpu_model"]);

    await userEvent.click(screen.getByRole("button", { name: "Make GPU model a preference" }));
    const toggled = onChange.mock.calls[1][0].constraints[0];
    expect(toggled.hard).toBe(false);
    expect(toggled.source).toBe("user");

    await userEvent.click(screen.getByRole("button", { name: "Edit budget" }));
    const input = screen.getByLabelText("Max ₹");
    await userEvent.clear(input);
    await userEvent.type(input, "80000");
    await userEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(onChange.mock.calls[2][0].budget.max).toBe("80000");
  });

  it("adds a requirement from the category schema", async () => {
    const onChange = vi.fn();
    render(<RequirementEditor query={query({ constraints: [] })} schema={LAPTOP} onChange={onChange} />);
    await userEvent.click(screen.getByRole("button", { name: /add requirement/i }));
    await userEvent.selectOptions(screen.getByLabelText("Attribute"), "storage_gb");
    await userEvent.type(screen.getByLabelText("Value"), "1024");
    await userEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(onChange.mock.calls[0][0].constraints[0]).toMatchObject({ attribute: "storage_gb", op: "gte", value: 1024, hard: true, source: "user" });
  });

  it("keeps assistant suggestions unconfirmed until accepted and shows ambiguities", async () => {
    const onChange = vi.fn();
    const q = query({
      constraints: [{ attribute: "storage_gb", op: "gte", value: 512, unit: "GB", hard: false, weight: 1, source: "llm", text: null, needs_confirmation: true }],
      ambiguities: [{ text: "16gb", reason: "which data size attribute?", candidates: ["ram_gb", "storage_gb"] }],
    });
    render(<RequirementEditor query={q} schema={LAPTOP} onChange={onChange} />);
    expect(screen.getByText(/which data size attribute\? \(RAM or Storage\)/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Accept suggestion" }));
    expect(onChange.mock.calls[0][0].constraints[0]).toMatchObject({ needs_confirmation: false, source: "user" });
  });
});

describe("RetailerStrip", () => {
  it("labels every retailer state, including ones that can't run", () => {
    render(<RetailerStrip retailers={[
      { key: "a", name: "Store A", status: "ok", results: 10, cache: "stale" },
      { key: "b", name: "Store B", status: "timeout", detail: "deadline" },
      { key: "f", name: "Flipkart", status: "awaiting_credentials" },
      { key: "s", name: "Store S", status: "searching" },
    ]} />);
    const items = screen.getAllByTestId("retailer-status");
    expect(items.map((i) => i.textContent)).toEqual([
      "Store ADone· 10· Stale (refreshing)", "Store BTimed out: deadline", "FlipkartAwaiting credentials", "Store SSearching…",
    ]);
  });
});

describe("ComparisonTable", () => {
  it("uses the category's comparison attributes only", () => {
    const tees = [
      result("t1", { category: TSHIRT.key, attributes: { composition: { v: { cotton: 100 }, verified: true }, fit: { v: "oversized", verified: false } } }),
      result("t2", { category: TSHIRT.key, attributes: {} }),
    ];
    render(<ComparisonTable items={tees} schema={TSHIRT} onRemove={() => {}} />);
    expect(screen.getByTestId("compare-row-composition")).toHaveTextContent("100% cotton");
    expect(screen.getByTestId("compare-row-fit")).toHaveTextContent("Oversized (unverified)");
    expect(screen.getByTestId("compare-row-fit")).toHaveTextContent("Not stated");
    expect(screen.queryByText("RAM")).not.toBeInTheDocument();
    expect(screen.queryByText("GPU model")).not.toBeInTheDocument();
  });
});

describe("ResearchView", () => {
  it("runs a search, shows progressive results and partial matches, and compares", async () => {
    vi.stubGlobal("EventSource", undefined); // force the polling fallback in jsdom
    let polls = 0;
    const page = (status: "running" | "done", results: ResearchResult[]): ResultsPage => ({
      session: { id: "s1", original_query: query().original, category: LAPTOP.key, status, versions: 0, created_at: "", updated_at: "",
                 summary: { retailers: [{ key: "shop", name: "Shop", status: status === "done" ? "ok" : "searching", results: results.length }] } },
      query: query(), comparison_attributes: LAPTOP.comparison, total: results.length,
      counts: { match: results.filter((r) => r.ranking.status === "match").length, partial: results.filter((r) => r.ranking.status === "partial").length, excluded: 1 },
      excluded_reasons: { gpu_model: 1 }, results, same_product_groups: {}, sort: "best",
    });
    const partial = result("b", { attributes: { gpu_model: { v: "rtx_4060", verified: true } }, ranking: { ...result("b").ranking, status: "partial", missing: ["ram_gb"], drawbacks: ["RAM not stated"] } });
    const calls = mockFetch({
      "POST /discover/search": () => ({ session_id: "s1", query: query(), category: LAPTOP }),
      "GET /discover/search/s1": () => (++polls < 2 ? page("running", [result("a")]) : page("done", [result("a"), partial])),
      "GET /discover/sessions": () => ({ sessions: [] }),
      "GET /discover/shortlist": () => ({ items: [] }),
      "GET /discover/retailers": () => ({ retailers: [{ key: "shop", name: "Shop", connector: "shopify", status: "live", status_detail: null, categories: [], capabilities: null }] }),
    });
    renderWithQuery(<ResearchView />);
    await userEvent.type(screen.getByLabelText("Describe the product you want"), "RTX 4060 laptop with 16GB RAM under 90000 rupees");
    await userEvent.click(screen.getByRole("button", { name: "Search" }));

    await waitFor(() => expect(screen.getAllByTestId("research-result")).toHaveLength(1));
    await waitFor(() => expect(screen.getAllByTestId("research-result")).toHaveLength(2), { timeout: 4000 });
    expect(calls.find((c) => c.url.pathname === "/discover/search")!.init!.body).toContain("RTX 4060");
    expect(screen.getByRole("status")).toHaveTextContent("1 meet all requirements · 1 partly unconfirmed · 1 hidden (1 gpu model)");
    const second = screen.getAllByTestId("research-result")[1];
    expect(second.dataset.status).toBe("partial");
    expect(within(second).getByText("RAM not stated")).toBeInTheDocument();

    for (const card of screen.getAllByTestId("research-result")) await userEvent.click(within(card).getByLabelText("Compare"));
    expect(screen.getByRole("heading", { name: "Comparison" })).toBeInTheDocument();
    expect(screen.getByTestId("compare-row-ram_gb")).toHaveTextContent("16 GB");
    expect(screen.getByTestId("compare-row-ram_gb")).toHaveTextContent("Not stated");
  });

  it("explains when no live retailers are configured", async () => {
    mockFetch({
      "GET /discover/sessions": () => ({ sessions: [] }),
      "GET /discover/shortlist": () => ({ items: [] }),
      "GET /discover/retailers": () => ({ retailers: [{ key: "flipkart", name: "Flipkart", connector: "flipkart_affiliate", status: "awaiting_credentials", status_detail: null, categories: [], capabilities: null }] }),
    });
    renderWithQuery(<ResearchView />);
    expect(await screen.findByRole("note")).toHaveTextContent("No live retailers are configured");
    expect(screen.getByRole("note")).toHaveTextContent("Flipkart: awaiting credentials");
  });
});
