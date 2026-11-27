import { expect, test } from "@playwright/test";

/**
 * Core ingestion workflow through the real stack:
 * add a store -> durable refresh job runs on the worker -> live progress in
 * the UI -> search -> operations dashboard -> catalogue table.
 * The mock storefront (tests/mock_store_server.py) serves 3 Shopify products.
 */
const STORE_URL = "http://127.0.0.1:8899";

test.describe.serial("ingestion workflow", () => {
  test("adding a store runs a worker job and shows live progress until ready", async ({ page }) => {
    await page.goto("/");
    await page.getByRole("button", { name: /add/i }).first().click();

    const dialog = page.getByRole("dialog", { name: "Add a store to your deck" });
    await expect(dialog).toBeVisible();
    await dialog.getByLabel("Store URL").fill(STORE_URL);
    await dialog.getByRole("button", { name: "Add Store" }).click();

    await expect(dialog.getByText(/^Ready$/)).toBeVisible({ timeout: 30_000 });
    await expect(page.getByText(/is ready -- 3 products indexed/)).toBeVisible();
    await dialog.getByRole("button", { name: "Done" }).click();
    await expect(dialog).toBeHidden();

    // Live-update indicator reports a connected event stream.
    await expect(page.getByRole("img", { name: "Live updates connected" })).toBeVisible();
  });

  test("search finds the ingested products", async ({ page }) => {
    await page.goto("/");
    await page.getByPlaceholder("What are you looking for?").fill("tee");
    await expect(page.getByRole("button", { name: /^Eclipse Oversized Tee from / })).toBeVisible();
  });

  test("questions about the search results are answered from the products' generated documents", async ({ page }) => {
    await page.goto("/");
    await page.getByPlaceholder("What are you looking for?").fill("tee");
    await expect(page.getByRole("button", { name: /^Eclipse Oversized Tee from / })).toBeVisible();
    const panel = page.getByTestId("ask-panel");
    await panel.getByRole("textbox").fill("Which tee is heavyweight cotton with a graphic print?");
    await panel.getByRole("button", { name: "Ask" }).click();
    const answer = panel.getByTestId("grounded-answer");
    await expect(answer).toContainText("Grounded in", { timeout: 15_000 });
    await expect(answer).toContainText("Eclipse Oversized Tee");
    await expect(answer).toContainText("heavyweight cotton");
    await expect(answer.getByRole("link", { name: /Eclipse Oversized Tee/ }).first()).toHaveAttribute("href", /\/products\/eclipse-oversized-tee$/);
  });

  test("operations dashboard shows the completed job and the refresh run", async ({ page }) => {
    await page.goto("/#/operations");
    await expect(page.getByRole("heading", { name: "Ingestion operations" })).toBeVisible();
    const jobRow = page.getByTestId("job-row").filter({ hasText: "store_refresh" }).first();
    await expect(jobRow).toContainText("completed");
    await expect(jobRow).toContainText("1/5");
    await expect(page.getByRole("status").filter({ hasText: "Live" })).toBeVisible();

    const history = page.getByRole("region", { name: "Refresh history" }).or(page.locator("section[aria-labelledby=refresh-heading]"));
    await expect(history.getByText("success").first()).toBeVisible();
  });

  test("a manual refresh is queued, processed and appears in history", async ({ page }) => {
    await page.goto("/");
    await page.getByRole("button", { name: /Actions for/ }).first().click({ force: true });
    await page.getByRole("button", { name: /refresh/i }).first().click();
    await expect(page.getByText(/Refresh queued|already queued/)).toBeVisible();

    await page.goto("/#/operations");
    const rows = page.getByTestId("job-row").filter({ hasText: "store_refresh" });
    await expect(rows).toHaveCount(2, { timeout: 30_000 });
    await expect(rows.first()).toContainText("completed", { timeout: 30_000 });
  });

  test("catalogue table lists products and sorts on the server", async ({ page }) => {
    await page.goto("/#/catalogue");
    const grid = page.getByRole("grid", { name: "Catalogue products" });
    await expect(grid.getByText("Eclipse Oversized Tee")).toBeVisible();
    await expect(page.getByText(/3 of 3 products/)).toBeVisible();

    const requests: string[] = [];
    page.on("request", (r) => { if (r.url().includes("/products?")) requests.push(r.url()); });
    await page.getByRole("button", { name: /Price/ }).click();
    await expect(page.getByRole("columnheader", { name: /Price/ })).toHaveAttribute("aria-sort", "ascending");
    expect(requests.some((u) => u.includes("sort=price"))).toBe(true);

    // Keyboard navigation between rows.
    const firstRow = grid.locator('[role="row"][data-row-index="0"]');
    await firstRow.focus();
    await page.keyboard.press("ArrowDown");
    await expect(grid.locator('[role="row"][data-row-index="1"]')).toHaveAttribute("aria-selected", "true");
  });
});
