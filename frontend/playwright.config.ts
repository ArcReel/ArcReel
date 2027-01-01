import { existsSync } from "node:fs";
import { availableParallelism } from "node:os";
import { defineConfig } from "@playwright/test";

const OUTPUT_DIR = process.env.E2E_OUTPUT_DIR ?? "./test-results";

const isCI = Boolean(process.env.CI);
const prebuilt = process.env.E2E_PREBUILT === "1";
if (prebuilt && !existsSync(new URL("./dist/index.html", import.meta.url))) {
  throw new Error("Shared browser build is missing frontend/dist/index.html");
}

const defaultWorkers = !isCI && availableParallelism() >= 8 ? 5 : 3;
const workers = Number(process.env.E2E_WORKERS ?? (process.env.E2E_PORT ? 1 : defaultWorkers));
if (!Number.isInteger(workers) || workers < 1) {
  throw new Error("E2E_WORKERS must be a positive integer");
}

export default defineConfig({
  testDir: "./e2e",
  outputDir: OUTPUT_DIR,
  fullyParallel: true,
  forbidOnly: isCI,
  retries: 0,
  workers,
  globalSetup: prebuilt ? undefined : "./e2e/live/global-setup.ts",
  reporter: isCI ? [["list"], ["html", { open: "never" }]] : [["list"]],
  use: {
    browserName: "chromium",
    locale: "zh-CN",
    timezoneId: "Asia/Shanghai",
    colorScheme: "dark",
    reducedMotion: "reduce",
    trace: isCI ? "retain-on-failure" : { mode: "retain-on-failure", screenshots: false, sources: false },
    screenshot: "only-on-failure",
  },
  projects: [
    {
      name: "live",
      testMatch: "live/**/*.spec.ts",
      use: { viewport: { width: 1440, height: 900 } },
    },
  ],
});
