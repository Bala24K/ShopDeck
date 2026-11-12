import { defineConfig, devices } from "@playwright/test";

/** Frontend rendering benchmark (bench/README.md). API responses are mocked
 * in the browser, so only the Vite dev server is needed. */
export default defineConfig({
  testDir: "./e2e/bench",
  testMatch: /.*\.bench\.ts/,
  timeout: 180_000,
  workers: 1,
  reporter: [["list"]],
  use: { baseURL: "http://127.0.0.1:5180" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], viewport: { width: 1280, height: 900 } } }],
  webServer: {
    command: "npx vite --port 5180 --strictPort --host 127.0.0.1",
    url: "http://127.0.0.1:5180",
    timeout: 60_000,
    reuseExistingServer: false,
    env: { VITE_API_BASE_URL: "http://127.0.0.1:5999" },
  },
});
