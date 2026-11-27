import { expect, test } from "@playwright/test";

/**
 * Shopping research through the real stack: natural-language query ->
 * structured requirements -> Shopify connector (mock storefront, clearly
 * labelled "E2E mock storefront") -> extraction -> persistence -> ranking ->
 * progressive UI, editing, comparison, shortlist and history.
 */
test.describe.serial("shopping research", () => {
  test("a laptop query hides contradicting specs and explains partial matches", async ({ page }) => {
    await page.goto("/#/research");
    await expect(page.getByRole("heading", { name: "Shopping research" })).toBeVisible();
    await page.getByLabel("Describe the product you want").fill("RTX 4060 laptop with 16GB RAM under 90000 rupees");
    await page.getByRole("button", { name: "Search" }).click();

    const requirements = page.getByRole("list", { name: "Requirements" });
    await expect(requirements).toContainText("Under ₹90,000");
    await expect(requirements).toContainText("GPU model: RTX 4060");
    await expect(requirements).toContainText("RAM ≥ 16 GB");

    await expect(page.getByTestId("retailer-status").filter({ hasText: "E2E mock storefront" })).toHaveAttribute("data-status", "ok", { timeout: 20_000 });
    const results = page.getByTestId("research-result");
    await expect(results).toHaveCount(2);
    await expect(page.getByText("E2E Acer Nitro")).toHaveCount(0);           // RTX 4050 contradicts the hard requirement
    await expect(page.getByRole("status")).toContainText("1 hidden (1 gpu model)");
    await expect(results.first()).toContainText("E2E ASUS TUF");
    await expect(results.first()).toHaveAttribute("data-status", "match");
    await expect(results.nth(1)).toHaveAttribute("data-status", "partial");
    await expect(results.nth(1)).toContainText("RAM not stated");
    await expect(results.first().getByRole("link", { name: /View at E2E mock storefront/ })).toHaveAttribute("href", /127\.0\.0\.1:8897\/products\/e2e-asus-tuf/);
  });

  test("editing a requirement re-runs the same research session", async ({ page }) => {
    await page.goto("/#/research");
    await page.getByRole("button", { name: /RTX 4060 laptop with 16GB RAM/ }).first().click();
    await expect(page.getByTestId("research-result")).toHaveCount(2, { timeout: 15_000 });
    await page.getByRole("button", { name: "Remove RAM ≥ 16 GB" }).click();
    await expect(page.getByRole("list", { name: "Requirements" })).not.toContainText("RAM");
    await expect(page.getByTestId("research-result").nth(1)).toHaveAttribute("data-status", "match", { timeout: 15_000 });
    await expect(page.getByRole("button", { name: /RTX 4060 laptop with 16GB RAM/ }).first()).toContainText("edited 1×");
  });

  test("comparison adapts to the category and the shortlist persists", async ({ page }) => {
    await page.goto("/#/research");
    // "oversized" is a hard requirement: the relaxed-fit tee is hidden, not ranked lower.
    await page.getByLabel("Describe the product you want").fill("oversized cotton t-shirt under ₹1500");
    await page.getByRole("button", { name: "Search" }).click();
    await expect(page.getByRole("status")).toContainText("1 hidden (1 fit)", { timeout: 20_000 });
    await expect(page.getByTestId("research-result")).toHaveCount(1);

    await page.getByLabel("Describe the product you want").fill("cotton t-shirt under ₹1500");
    await page.getByRole("button", { name: "Search" }).click();
    const results = page.getByTestId("research-result");
    await expect(results).toHaveCount(2, { timeout: 20_000 });
    for (const card of await results.all()) await card.getByLabel("Compare").check();
    const table = page.locator("section[aria-labelledby=compare-heading]");
    await expect(table).toBeVisible();
    await expect(page.getByTestId("compare-row-fit")).toContainText("Oversized");
    await expect(page.getByTestId("compare-row-fit")).toContainText("Relaxed");
    await expect(page.getByTestId("compare-row-composition")).toContainText("100% cotton");
    await expect(table).not.toContainText("RAM");                               // no laptop fields for T-shirts

    // Questions about the compared results are answered from the listings' generated documents.
    const ask = page.getByTestId("ask-panel");
    await expect(ask.getByRole("heading")).toContainText("Ask about the 2 compared products");
    await ask.getByRole("textbox").fill("How heavy is the fabric of the oversized tee?");
    await ask.getByRole("button", { name: "Ask" }).click();
    const answer = ask.getByTestId("grounded-answer");
    await expect(answer).toContainText("240 GSM", { timeout: 15_000 });
    await expect(answer.getByRole("link", { name: /E2E Oversized T-Shirt/ }).first()).toHaveAttribute("href", /e2e-oversized-tee/);

    await results.first().getByRole("button", { name: "Shortlist" }).click();
    const shortlist = page.locator("section[aria-labelledby=shortlist-heading]");
    await expect(shortlist).toContainText("E2E");
    await page.reload();
    await expect(page.locator("section[aria-labelledby=shortlist-heading]")).toContainText("E2E");
  });
});
