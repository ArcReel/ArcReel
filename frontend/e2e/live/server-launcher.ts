import { spawn, type ChildProcess } from "node:child_process";
import { once } from "node:events";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { setTimeout as delay } from "node:timers/promises";

const REPO_ROOT = resolve(import.meta.dirname, "..", "..", "..");
export const WORKER_FIXTURE_TIMEOUT_MS = 60_000;
const READINESS_TIMEOUT_MS = 45_000;
export const HEALTH_FETCH_TIMEOUT_MS = 2_000;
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

export interface LiveServer {
  baseURL: string;
  port: number;
}

async function waitForPortAndHealth(
  portFile: string,
  child: ChildProcess,
): Promise<LiveServer> {
  const deadline = Date.now() + READINESS_TIMEOUT_MS;
  let boundPort: number | null = null;

  while (Date.now() < deadline) {
    if (child.exitCode !== null || child.signalCode !== null) {
      throw new Error(`Live backend exited before becoming healthy (${child.exitCode ?? child.signalCode})`);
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
  throw new Error(`Timed out waiting for live backend readiness (${READINESS_TIMEOUT_MS}ms)`);
}

async function stopChildBounded(child: ChildProcess): Promise<void> {
  if (!child.pid || child.exitCode !== null || child.signalCode !== null) return;
  const exited = once(child, "exit");
  child.kill("SIGTERM");
  // Once the backend exits, the deadline must not keep the Playwright worker alive.
  const graceful = await Promise.race([
    exited,
    delay(SHUTDOWN_GRACE_MS, false, { ref: false }),
  ]);
  if (graceful) return;
  child.kill("SIGKILL");
  await Promise.race([exited, delay(KILL_GRACE_MS, undefined, { ref: false })]);
}

export async function withLiveServer(
  port: string,
  extraArgs: string[],
  provide: (server: LiveServer) => Promise<void>,
): Promise<void> {
  const runtimeDir = mkdtempSync(join(tmpdir(), "arcreel-live-e2e-"));
  const portFile = join(runtimeDir, "bound.port");
  const child = spawn(
    "uv",
    ["run", "--frozen", "python", "-m", "frontend.e2e.live.backend", "--port", port, "--port-file", portFile, ...extraArgs],
    {
      cwd: REPO_ROOT,
      env: buildIsolatedChildEnv(runtimeDir),
      stdio: process.env.CI ? ["ignore", "inherit", "inherit"] : "ignore",
    },
  );

  try {
    await once(child, "spawn");
    await provide(await waitForPortAndHealth(portFile, child));
  } finally {
    await stopChildBounded(child);
    rmSync(runtimeDir, { recursive: true, force: true });
  }
}
