import { test as base, expect } from "@playwright/test";
import { type LiveServer, withLiveServer, WORKER_FIXTURE_TIMEOUT_MS } from "./server-launcher.ts";

export const test = base.extend<object, { liveServer: LiveServer }>({
  liveServer: [
    // eslint-disable-next-line no-empty-pattern -- Playwright worker fixtures require destructured first parameter
    async ({}, provide, workerInfo) => {
      const port = workerInfo.config.workers === 1 ? process.env.E2E_PORT ?? "0" : "0";
      await withLiveServer(port, [], provide);
    },
    { scope: "worker", timeout: WORKER_FIXTURE_TIMEOUT_MS },
  ],
  baseURL: async ({ liveServer }, provide) => {
    await provide(liveServer.baseURL);
  },
});

export { expect };
