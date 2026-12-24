import { normalizeRemoteUrl } from "./target-store";
import { probeErrors, type RemoteProbeResult } from "../shared/desktop-bridge";

function versionOf(health: { version?: unknown; app_version?: unknown }) {
  const value = health.version ?? health.app_version;
  if (typeof value !== "string" || value.length > 64) return;
  const match = /^v?(\d+)\.(\d+)(?:\.(\d+))?(-[\w.-]+)?(?:\+[\w.-]+)?$/.exec(
    value,
  );
  if (!match) return;
  const [, major, minor, patch = "0", prerelease] = match;
  const legacy =
    Number(major) === 0 ||
    (Number(major) === 1 &&
      Number(minor) === 0 &&
      Number(patch) === 0 &&
      !!prerelease);
  return legacy ? { legacyVersion: value } : {};
}

export async function probeRemote(rawUrl: string): Promise<RemoteProbeResult> {
  let base: string;
  try {
    base = normalizeRemoteUrl(rawUrl);
  } catch {
    return { ok: false, error: probeErrors.invalid };
  }
  const signal = AbortSignal.timeout(5000);
  const get = (path: string, timeout = signal) =>
    fetch(base + path, { signal: timeout, redirect: "manual" });
  const invalid = { ok: false, error: probeErrors.server } as const;
  const readHealth = async (response: Response) => {
    if (response.status !== 200) {
      void response.body?.cancel();
      return;
    }
    const json = await response.json();
    return json?.status === "ok" ? json : undefined;
  };
  try {
    const primary = await get("/health");
    const fallback = primary.status === 404;
    const health =
      (await readHealth(primary)) ??
      (fallback ? await readHealth(await get("/api/v1/health")) : undefined);
    if (!health) return invalid;
    // A missing or slow optional version endpoint cannot invalidate a healthy server.
    const version = versionOf(health);
    const auth = await get("/api/v1/auth/status");
    let authEnabled: boolean | null = null;
    if (auth.status === 200) {
      const enabled = (await auth.json())?.enabled;
      if (typeof enabled !== "boolean") return invalid;
      authEnabled = enabled;
    } else void auth.body?.cancel();
    if (version || fallback) return { ok: true, authEnabled, ...version };
    const extra = await get(
      "/api/v1/health",
      AbortSignal.any([signal, AbortSignal.timeout(800)]),
    )
      .then(readHealth)
      .catch(() => undefined);
    return { ok: true, authEnabled, ...(extra && versionOf(extra)) };
  } catch (error) {
    if (signal.aborted) return { ok: false, error: probeErrors.timeout };
    if (error instanceof SyntaxError) return invalid;
    return { ok: false, error: probeErrors.unreachable };
  }
}
