import { defineConfig, devices } from "@playwright/test";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));

/**
 * End-to-end tests for the core ingestion workflow, against a real API, a
 * real worker and a mock storefront (backend/scripts/e2e_stack.py), using the
 * ISOLATED test database. Requires TEST_DATABASE_URL (see README: Tests).
 *
 *   npm run test:e2e
 */
// Absolute, quoted paths: on Windows webServer commands run through cmd.exe,
// which can't execute a relative "../x/y.exe" path written with forward slashes.
const python = process.env.E2E_PYTHON ?? resolve(here, process.platform === "win32" ? "../backend/venv/Scripts/python.exe" : "../backend/venv/bin/python");
const stackScript = resolve(here, "../backend/scripts/e2e_stack.py");
const API = "http://127.0.0.1:8765";
const WEB = "http://127.0.0.1:5179";

export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1, // one shared backend + database
  reporter: [["list"]],
  use: { baseURL: WEB, trace: "retain-on-failure" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    {
      command: `"${python}" "${stackScript}"`,
      url: `${API}/readyz`,
      timeout: 120_000,
      reuseExistingServer: false,
      stdout: "pipe",
      stderr: "pipe",
    },
    {
      command: "npx vite --port 5179 --strictPort --host 127.0.0.1",
      url: WEB,
      timeout: 60_000,
      reuseExistingServer: false,
      env: { VITE_API_BASE_URL: API },
    },
  ],
});
