import { availableParallelism } from "node:os";
import { defineConfig } from "@playwright/test";

// Each spec has its own profile, data directory and capture directory.
// Native screenshots need foreground focus. Keep recording runs serial too.
const parallel =
  process.platform === "darwin" &&
  availableParallelism() >= 8 &&
  process.env.ARCREEL_DESKTOP_NATIVE_SCREENSHOTS !== "1" &&
  process.env.ARCREEL_DESKTOP_RECORD !== "1";

export default defineConfig({
  testDir: "./e2e",
  outputDir: "out/test-results",
  workers: parallel ? 3 : 1,
});
