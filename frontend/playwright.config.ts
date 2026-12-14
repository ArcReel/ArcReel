import { existsSync } from "node:fs";
import { defineConfig } from "@playwright/test";

const PORT = Number(process.env.E2E_PORT ?? 4174);
const BASE_URL = `http://127.0.0.1:${PORT}`;
const OUTPUT_DIR = process.env.E2E_OUTPUT_DIR ?? "./test-results";

const isCI = Boolean(process.env.CI);
const prebuilt = process.env.E2E_PREBUILT === "1";
if (prebuilt && !existsSync(new URL("./dist/index.html", import.meta.url))) {
  throw new Error("Shared browser build is missing frontend/dist/index.html");
}

const startServer = `cd .. && uv run --frozen python -m frontend.e2e.live.backend --port ${PORT}`;

export default defineConfig({
  testDir: "./e2e",
  outputDir: OUTPUT_DIR,
  fullyParallel: true,
  forbidOnly: isCI,
  retries: 0,
  workers: 1,
  reporter: isCI ? [["list"], ["html", { open: "never" }]] : [["list"]],
  use: {
    baseURL: BASE_URL,
    browserName: "chromium",
    locale: "zh-CN",
    timezoneId: "Asia/Shanghai",
    colorScheme: "dark",
    reducedMotion: "reduce",
    trace: "retain-on-failure",
  },
  projects: [
    {
      name: "live",
      testMatch: "live/**/*.spec.ts",
      use: { viewport: { width: 1440, height: 900 } },
    },
  ],
  webServer: {
    command: prebuilt ? startServer : `pnpm exec vite build && ${startServer}`,
    stdout: isCI ? "pipe" : "ignore",
    url: `${BASE_URL}/health`,
    reuseExistingServer: false,
    gracefulShutdown: { signal: "SIGTERM", timeout: 10_000 },
    timeout: 180_000,
  },
});
