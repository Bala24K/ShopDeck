import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { JobsTable } from "./JobsTable";
import { mockFetch, renderWithQuery } from "../../test/utils";
import type { Job } from "../../types";

const base: Job = {
  id: "j1", job_type: "store_refresh", status: "completed", progress: 100, resource_id: "s1",
  result: { products_found: 500 }, error: null, last_error: null, attempts: 1, max_attempts: 5, run_after: null,
  locked_by: null, lease_expires_at: null, created_at: "2026-11-12T10:00:00", updated_at: "2026-11-12T10:00:02",
  started_at: "2026-11-12T10:00:00", finished_at: "2026-11-12T10:00:02", duration_seconds: 2,
};

describe("JobsTable", () => {
  it("shows status, attempts, duration, throughput and errors; retries dead jobs", async () => {
    let retried = false;
    const calls = mockFetch({
      "GET /jobs": () => ({
        items: retried
          ? [{ ...base, id: "j2", job_type: "text_ingestion", status: "pending", attempts: 0, error: null }, base]
          : [{ ...base, id: "j2", job_type: "text_ingestion", status: "dead", attempts: 3, max_attempts: 3,
               error: "Retries exhausted after 3 attempts: embedding service unavailable", result: null, duration_seconds: null }, base],
        next_cursor: null,
      }),
      "POST /jobs/j2/retry": () => {
        retried = true;
        return { ...base, id: "j2", status: "pending" };
      },
    });
    renderWithQuery(<JobsTable />);

    const rows = await screen.findAllByTestId("job-row");
    expect(within(rows[1]).getByText("completed")).toBeInTheDocument();
    expect(within(rows[1]).getByText("2.0 s")).toBeInTheDocument();
    expect(within(rows[1]).getByText("250/s")).toBeInTheDocument(); // 500 products / 2 s
    expect(within(rows[0]).getByText("3/3")).toBeInTheDocument();
    expect(within(rows[0]).getByText(/embedding service unavailable/)).toBeInTheDocument();
    expect(within(rows[1]).queryByRole("button", { name: /Retry/ })).toBeNull(); // completed jobs can't be retried

    await userEvent.click(within(rows[0]).getByRole("button", { name: "Retry text_ingestion job" }));
    await waitFor(() => expect(calls.some((c) => c.init?.method === "POST" && c.url.pathname === "/jobs/j2/retry")).toBe(true));
    await waitFor(() => expect(screen.getAllByTestId("job-row")[0]).toHaveTextContent("pending"));
  });

  it("filters by status on the server", async () => {
    const calls = mockFetch({ "GET /jobs": () => ({ items: [], next_cursor: null }) });
    renderWithQuery(<JobsTable />);
    await screen.findByText("No jobs match these filters.");
    await userEvent.selectOptions(screen.getByLabelText("Status"), "dead");
    await waitFor(() => expect(calls.some((c) => c.url.searchParams.get("status") === "dead")).toBe(true));
  });
});
