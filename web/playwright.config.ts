import { fileURLToPath } from "node:url";
import { defineConfig } from "@playwright/test";

const port = 47821;
const workbenchPort = 47822;
const authorization = `Basic ${Buffer.from("operator:synthetic-pass").toString("base64")}`;
const python = process.env.PYTHON ?? (process.env.CI ? "python" : ".venv/bin/python");

export default defineConfig({
  testDir: "./tests",
  // Smooth scrolling can stop short while the page settles, so in-page jumps land at random spots.
  use: { browserName: "chromium", reducedMotion: "reduce" },
  projects: [
    {
      name: "application",
      testMatch: "**/operator-*.spec.ts",
      use: {
        baseURL: `http://127.0.0.1:${port}`,
        // Playwright intercepts requests for httpCredentials, which disables Chromium's cache.
        extraHTTPHeaders: { Authorization: authorization },
      },
    },
    {
      name: "workbench",
      testMatch: "**/workbench-*.spec.ts",
      use: { baseURL: `http://127.0.0.1:${workbenchPort}` },
    },
  ],
  webServer: [
    {
      command: `"$OPERATOR_E2E_PYTHON" -m tests.operator_e2e_server --port ${port}`,
      cwd: fileURLToPath(new URL("..", import.meta.url)),
      env: { OPERATOR_E2E_PYTHON: python },
      // The dashboard challenges unauthenticated HTTP probes.
      port,
      reuseExistingServer: false,
    },
    {
      // Screens are reviewed and browser-tested on fixtures, without the Python application.
      command: `npx vite --host 127.0.0.1 --port ${workbenchPort} --strictPort`,
      url: `http://127.0.0.1:${workbenchPort}/workbench.html`,
      reuseExistingServer: false,
    },
  ],
});
