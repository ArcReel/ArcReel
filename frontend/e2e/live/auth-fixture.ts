import { spawn } from "node:child_process";
import { createHmac } from "node:crypto";
import { createServer } from "node:net";
import { resolve } from "node:path";
import { test as base, expect } from "@playwright/test";

const REPO_ROOT = resolve(import.meta.dirname, "..", "..", "..");

export interface LiveAuthServer {
  baseURL: string;
  port: number;
  username: string;
  password: string;
  tokenSecret: string;
  signExpiredToken: (sub?: string) => string;
}

function allocateFreePort(): Promise<number> {
  return new Promise((resolvePort, reject) => {
    const srv = createServer();
    srv.once("error", reject);
    srv.listen(0, "127.0.0.1", () => {
      const address = srv.address();
      srv.close(() => {
        if (address && typeof address === "object") resolvePort(address.port);
        else reject(new Error("Unable to allocate free port for auth live server"));
      });
    });
  });
}

async function waitForHealth(baseURL: string, hasExited: () => boolean): Promise<void> {
  const deadline = Date.now() + 90_000;
  while (Date.now() < deadline) {
    if (hasExited()) {
      throw new Error("Independent AUTH_ENABLED=true backend exited before becoming healthy");
    }
    try {
      const resp = await fetch(`${baseURL}/health`);
      if (resp.ok) return;
    } catch {
      // Server not listening yet.
    }
    await new Promise((done) => setTimeout(done, 250));
  }
  throw new Error(`Timed out waiting for ${baseURL}/health`);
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

export const authTest = base.extend<object, { authServer: LiveAuthServer }>({
  authServer: [
    // eslint-disable-next-line no-empty-pattern -- Playwright worker fixtures require destructured first parameter
    async ({}, provide) => {
      const port = await allocateFreePort();
      const baseURL = `http://127.0.0.1:${port}`;
      const username = "e2e-admin";
      const password = "e2e-live-secret-password";
      const tokenSecret = "e2e-live-auth-token-secret-not-for-prod";

      const child = spawn(
        "uv",
        [
          "run",
          "--frozen",
          "python",
          "-m",
          "frontend.e2e.live.backend",
          "--port",
          String(port),
          "--auth-enabled",
          "--auth-username",
          username,
          "--auth-password",
          password,
          "--auth-token-secret",
          tokenSecret,
        ],
        {
          cwd: REPO_ROOT,
          env: { ...process.env },
          stdio: process.env.CI ? ["ignore", "inherit", "inherit"] : "ignore",
        },
      );

      let exited = false;
      const exitPromise = new Promise<void>((done) => {
        child.once("exit", () => {
          exited = true;
          done();
        });
      });

      try {
        await waitForHealth(baseURL, () => exited);
        const statusResp = await fetch(`${baseURL}/api/v1/auth/status`);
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
      } finally {
        if (!exited) child.kill("SIGTERM");
        await exitPromise;
      }
    },
    { scope: "worker" },
  ],
});

export { expect };
