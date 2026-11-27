import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AskPanel } from "./AskPanel";
import { GroundedAnswer } from "./GroundedAnswer";
import { api } from "../../api/client";
import { mockFetch, renderWithQuery } from "../../test/utils";
import type { RAGResponse } from "./types";

afterEach(() => vi.unstubAllGlobals());

function response(over: Partial<RAGResponse> = {}): RAGResponse {
  return {
    question: "Which is linen?",
    answer: "Linen Summer Shirt: Material: linen. Price: ₹1,499. [Source 1]",
    grounded: true, confidence_score: 0.7, model_used: "mock-grounded-v1", latency_ms: 12.4, warning: null,
    evidence: [
      { source_index: 1, chunk_id: "c1", document_id: "d1", document_title: "Linen Summer Shirt", page_number: null, chunk_index: 0,
        content: "Linen Summer Shirt · Nobero · Details\nMaterial: linen.", relevance_score: 1.2, source_kind: "catalogue_product",
        source_uri: "https://nobero.example/products/t2", section: "attributes", product_id: "p2", listing_id: null },
      { source_index: 2, chunk_id: "c2", document_id: "d2", document_title: "Care guide", page_number: null, chunk_index: 0,
        content: "Wash linen cold.", relevance_score: 0.4, source_kind: "upload", source_uri: null, section: null, product_id: null, listing_id: null },
    ],
    citations: [{ source_index: 1, document_title: "Linen Summer Shirt", page_number: null, claim: null, source_kind: "catalogue_product",
                  source_uri: "https://nobero.example/products/t2", product_id: "p2", listing_id: null }],
    ...over,
  };
}

describe("GroundedAnswer", () => {
  it("links product citations to the product page and keeps evidence separate", async () => {
    render(<GroundedAnswer response={response()} />);
    expect(screen.getByText(/Grounded in 1 source/)).toBeInTheDocument();
    const link = screen.getByRole("link", { name: /Linen Summer Shirt/ });
    expect(link).toHaveAttribute("href", "https://nobero.example/products/t2");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");

    await userEvent.click(screen.getByRole("button", { name: /Show 2 retrieved passages/ }));
    expect(screen.getByText("Deck product · Details · cited")).toBeInTheDocument();
    expect(screen.getByText("Material: linen.")).toBeInTheDocument();          // chunk header stripped
    expect(screen.getByText("Document")).toBeInTheDocument();                  // upload: no section, not cited
  });

  it("says so when nothing supports the answer", () => {
    render(<GroundedAnswer response={response({ grounded: false, citations: [], evidence: [], answer: "I could not find this." })} />);
    expect(screen.getByText(/No supporting source found/)).toBeInTheDocument();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });
});

describe("AskPanel", () => {
  it("asks about exactly the products shown and renders the grounded answer", async () => {
    const calls = mockFetch({ "POST /products/ask": () => response() });
    renderWithQuery(
      <AskPanel title="Ask about these results" hint="hint" placeholder="ask" resetKey="tee"
        ask={(q) => api.askProducts(q, ["p1", "p2"])} />,
    );
    await userEvent.type(screen.getByRole("textbox"), "Which is linen?");
    await userEvent.click(screen.getByRole("button", { name: /Ask/ }));
    await waitFor(() => expect(screen.getByTestId("grounded-answer")).toBeInTheDocument());
    expect(JSON.parse(String(calls[0].init?.body))).toEqual({ question: "Which is linen?", product_ids: ["p1", "p2"] });
    expect(screen.getByText(/Price: ₹1,499/)).toBeInTheDocument();
  });

  it("clears a previous answer when the product set changes", async () => {
    mockFetch({ "POST /products/ask": () => response() });
    const ask = (q: string) => api.askProducts(q, ["p1"]);
    const { rerender, queryClient } = renderWithQuery(
      <AskPanel title="Ask" hint="h" placeholder="p" resetKey="first" suggestions={["Which is cheapest?"]} ask={ask} />,
    );
    await userEvent.click(screen.getByRole("button", { name: "Which is cheapest?" }));
    await waitFor(() => expect(screen.getByTestId("grounded-answer")).toBeInTheDocument());
    const { QueryClientProvider } = await import("@tanstack/react-query");
    rerender(<QueryClientProvider client={queryClient}><AskPanel title="Ask" hint="h" placeholder="p" resetKey="second" ask={ask} /></QueryClientProvider>);
    expect(screen.queryByTestId("grounded-answer")).not.toBeInTheDocument();
  });

  it("shows the server's reason when a question can't be answered", async () => {
    mockFetch({ "POST /discover/search": () => new Response(JSON.stringify({ detail: "this search has no results to ask about yet" }), { status: 409 }) });
    const { discoverApi } = await import("../research/api");
    renderWithQuery(<AskPanel title="Ask" hint="h" placeholder="p" ask={(q) => discoverApi.ask("s1", q)} />);
    await userEvent.type(screen.getByRole("textbox"), "price?");
    await userEvent.click(screen.getByRole("button", { name: /Ask/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("this search has no results to ask about yet");
  });
});
