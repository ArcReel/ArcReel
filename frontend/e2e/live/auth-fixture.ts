import { spawn, type ChildProcess } from "node:child_process";
import { createHmac } from "node:crypto";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { test as base, expect } from "@playwright/test";

const REPO_ROOT = resolve(import.meta.dirname, "..", "..", "..");
const WORKER_FIXTURE_TIMEOUT_MS = 60_000;
const READINESS_TIMEOUT_MS = 45_000;
const HEALTH_FETCH_TIMEOUT_MS = 2_000;
const SHUTDOWN_GRACE_MS = 5_000;
const KILL_GRACE_MS = 2_000;

const ENV_ALLOWLIST_EXACT = new Set([
  "PATH",
  "LANG",
  "TZ",
  "CI",
  "TMPDIR",
  "TMP",
  "TEMP",
  "SYSTEMROOT",
  "COMSPEC",
  "PATHEXT",
  "WINDIR",
  "VIRTUAL_ENV",
  "SSL_CERT_FILE",
  "REQUESTS_CA_BUNDLE",
  "PYTHONUTF8",
]);

function buildIsolatedChildEnv(isolatedHome: string): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {};
  for (const [key, value] of Object.entries(process.env)) {
    if (value === undefined) continue;
    if (ENV_ALLOWLIST_EXACT.has(key) || key.startsWith("LC_") || key.startsWith("UV_")) {
      env[key] = value;
    }
  }
  env.HOME = isolatedHome;
  env.USERPROFILE = isolatedHome;
  env.CLAUDE_CONFIG_DIR = join(isolatedHome, ".claude");
  env.XDG_CONFIG_HOME = join(isolatedHome, ".config");
  env.XDG_CACHE_HOME = join(isolatedHome, ".cache");
  return env;
}

export interface LiveAuthServer {
  baseURL: string;
  port: number;
  username: string;
  password: string;
  tokenSecret: string;
  signExpiredToken: (sub?: string) => string;
}

async function waitForPortAndHealth(
  portFile: string,
  hasExited: () => boolean,
): Promise<{ port: number; baseURL: string }> {
  const deadline = Date.now() + READINESS_TIMEOUT_MS;
  let boundPort: number | null = null;

  while (Date.now() < deadline) {
    if (hasExited()) {
      throw new Error("Independent AUTH_ENABLED=true backend exited before becoming healthy");
    }
    if (boundPort === null && existsSync(portFile)) {
      const raw = readFileSync(portFile, "utf8").trim();
      const parsed = Number.parseInt(raw, 10);
      if (Number.isInteger(parsed) && parsed > 0) {
        boundPort = parsed;
      }
    }
    if (boundPort !== null) {
      const baseURL = `http://127.0.0.1:${boundPort}`;
      try {
        const resp = await fetch(`${baseURL}/health`, {
          signal: AbortSignal.timeout(HEALTH_FETCH_TIMEOUT_MS),
        });
        if (resp.ok) return { port: boundPort, baseURL };
      } catch {
        // Server not accepting health requests yet.
      }
    }
    await new Promise((done) => setTimeout(done, 200));
  }
  throw new Error(`Timed out waiting for independent AUTH_ENABLED=true server readiness (${READINESS_TIMEOUT_MS}ms)`);
}

async function stopChildBounded(child: ChildProcess, exitPromise: Promise<void>, isExited: () => boolean): Promise<void> {
  if (isExited()) return;
  child.kill("SIGTERM");
  const graceful = await Promise.race([
    exitPromise.then(() => true),
    new Promise<boolean>((done) => setTimeout(() => done(false), SHUTDOWN_GRACE_MS)),
  ]);
  if (graceful || isExited()) return;
  child.kill("SIGKILL");
  await Promise.race([
    exitPromise,
    new Promise<void>((done) => setTimeout(done, KILL_GRACE_MS)),
  ]);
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
      const runtimeDir = mkdtempSync(join(tmpdir(), "arcreel-auth-e2e-"));
      const portFile = join(runtimeDir, "bound.port");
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
          "0",
          "--port-file",
          portFile,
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
          env: buildIsolatedChildEnv(runtimeDir),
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
        const { port, baseURL } = await waitForPortAndHealth(portFile, () => exited);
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
      } finally {
        await stopChildBounded(child, exitPromise, () => exited);
        rmSync(runtimeDir, { recursive: true, force: true });
      }
    },
    { scope: "worker", timeout: WORKER_FIXTURE_TIMEOUT_MS },
  ],
});

export { expect };
