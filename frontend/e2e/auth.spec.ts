import { expect, test } from "@playwright/test";

/**
 * Accounts through the real stack. The e2e stack runs in development mode
 * (no AUTH_REQUIRED), so the app opens on the shared local account; signing
 * in switches to a private one. Each test gets a fresh browser context.
 */
test("registering creates a private account; signing out returns to the local account", async ({ page }) => {
  const email = `e2e-${Date.now()}@shopdeck.local`;
  await page.goto("/");
  await page.getByRole("button", { name: "Sign in" }).click();
  const dialog = page.getByRole("dialog", { name: "Sign in" });
  await dialog.getByRole("button", { name: "Create an account" }).click();
  await dialog.getByLabel("Email").fill(email);
  await dialog.getByLabel("Password").fill("e2e-password-123");
  await dialog.getByRole("button", { name: "Create account" }).click();

  const signOut = page.getByRole("button", { name: `Sign out (${email})` });
  await expect(signOut).toBeVisible();
  // A brand-new account has its own, empty deck: the shared local stores aren't visible.
  await expect(page.getByText("0/8")).toBeVisible();
  expect(await page.evaluate(() => window.localStorage.getItem("shopdeck.access_token"))).toBeTruthy();

  await signOut.click();
  await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
  expect(await page.evaluate(() => window.localStorage.getItem("shopdeck.access_token"))).toBeNull();
});

test("a wrong password is refused with the server's message", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Sign in" }).click();
  const dialog = page.getByRole("dialog", { name: "Sign in" });
  await dialog.getByLabel("Email").fill("nobody@shopdeck.local");
  await dialog.getByLabel("Password").fill("wrong-password");
  await dialog.getByRole("button", { name: "Sign in" }).click();
  await expect(dialog.getByRole("alert")).toHaveText("Invalid email or password");
});
