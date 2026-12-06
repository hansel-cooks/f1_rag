// Browser tests for the chat page. The API and the in-browser embedding model are mocked
// (see e2e/fixtures.ts), so the tests need no backend, no network and no model download.
// They drive the installed Google Chrome (channel "chrome"); Playwright's own browsers are
// not downloaded. Locally they reuse `npm run dev` on :3000 if it is running; CI serves the
// production build (`npm run build` first) so the production CSP is exercised too.
import { defineConfig, devices } from "@playwright/test";

const port = Number(process.env.E2E_PORT ?? 3000);
const ci = !!process.env.CI;

export default defineConfig({
  testDir: "e2e",
  fullyParallel: true,
  forbidOnly: ci,
  retries: ci ? 1 : 0,
  reporter: ci ? [["list"], ["github"]] : "list",
  use: {
    baseURL: `http://localhost:${port}`,
    trace: "retain-on-failure",
  },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"], channel: "chrome" } },
    { name: "mobile", use: { ...devices["Pixel 7"], channel: "chrome" } },
  ],
  webServer: {
    command: ci ? `npx next start -p ${port}` : `npx next dev -p ${port}`,
    url: `http://localhost:${port}`,
    reuseExistingServer: !ci,
    timeout: 120_000,
  },
});
