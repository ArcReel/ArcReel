import { normalizeRemoteUrl } from "./target-store";
import { probeErrors, type RemoteProbeResult } from "../shared/desktop-bridge";

export async function probeRemote(rawUrl: string): Promise<RemoteProbeResult> {
  let base: string;
  try {
    base = normalizeRemoteUrl(rawUrl);
  } catch {
    return { ok: false, error: probeErrors.invalid };
  }
  const signal = AbortSignal.timeout(5000);
  const get = (path: string) =>
    fetch(base + path, { signal, redirect: "manual" });
  const invalid = { ok: false, error: probeErrors.server } as const;
  try {
    const health = await get("/health");
    if (health.status !== 200) {
      void health.body?.cancel();
      return invalid;
    }
    if ((await health.json())?.status !== "ok") return invalid;
    const auth = await get("/api/v1/auth/status");
    if (auth.status !== 200) {
      void auth.body?.cancel();
      return { ok: true, authEnabled: false };
    }
    const enabled = (await auth.json())?.enabled;
    return typeof enabled === "boolean"
      ? { ok: true, authEnabled: enabled }
      : invalid;
  } catch (error) {
    if (signal.aborted) return { ok: false, error: probeErrors.timeout };
    if (error instanceof SyntaxError) return invalid;
    return { ok: false, error: probeErrors.unreachable };
  }
}
