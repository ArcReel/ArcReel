import { createHmac } from "node:crypto";
import { test as base, expect } from "./live-fixture.ts";
import { HEALTH_FETCH_TIMEOUT_MS, type LiveServer, withLiveServer, WORKER_FIXTURE_TIMEOUT_MS } from "./server-launcher.ts";

interface LiveAuthServer extends LiveServer {
  username: string;
  password: string;
  tokenSecret: string;
  signExpiredToken: (sub?: string) => string;
}

function base64Url(input: Buffer | string): string {
  return Buffer.from(input).toString("base64url");
}

function createSignedJwt(payload: Record<string, unknown>, secret: string): string {
  const header = base64Url(JSON.stringify({ alg: "HS256", typ: "JWT" }));
  const body = base64Url(JSON.stringify(payload));
  const sig = createHmac("sha256", secret).update(`${header}.${body}`).digest("base64url");
  return `${header}.${body}.${sig}`;
}

export const authTest = base.extend<{ authServer: LiveAuthServer }>({
  // Keep the authenticated backend isolated, but let this one test use an existing browser worker.
  baseURL: async ({ authServer }, provide) => {
    await provide(authServer.baseURL);
  },
  authServer: [
    // eslint-disable-next-line no-empty-pattern -- Playwright fixtures require destructured first parameter
    async ({}, provide) => {
      const username = "e2e-admin";
      const password = "e2e-live-secret-password";
      const tokenSecret = "e2e-live-auth-token-secret-not-for-prod";

      const args = [
        "--auth-enabled",
        "--auth-username",
        username,
        "--auth-password",
        password,
        "--auth-token-secret",
        tokenSecret,
      ];
      await withLiveServer("0", args, async ({ port, baseURL }) => {
        const statusResp = await fetch(`${baseURL}/api/v1/auth/status`, {
          signal: AbortSignal.timeout(HEALTH_FETCH_TIMEOUT_MS),
        });
        if (!statusResp.ok) {
          throw new Error(`GET ${baseURL}/api/v1/auth/status failed with ${statusResp.status}`);
        }
        const statusBody = (await statusResp.json()) as { enabled: boolean };
        if (statusBody.enabled !== true) {
          throw new Error(`Expected AUTH_ENABLED=true on independent auth server, got ${JSON.stringify(statusBody)}`);
        }

        await provide({
          baseURL,
          port,
          username,
          password,
          tokenSecret,
          signExpiredToken: (sub = username) => {
            const now = Math.floor(Date.now() / 1000);
            return createSignedJwt({ sub, iat: now - 3600, exp: now - 60 }, tokenSecret);
          },
        });
      });
    },
    { scope: "test", timeout: WORKER_FIXTURE_TIMEOUT_MS },
  ],
});

export { expect };
