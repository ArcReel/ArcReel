import { randomUUID } from "node:crypto";
import type { ConfigStore } from "./config-store";
import { resolveEffectiveTelemetryEnv } from "./env-builder";

export async function sendTelemetry(
  config: ConfigStore,
  source: NodeJS.ProcessEnv,
  dataDir: string,
  packaged: boolean,
  version: string,
  event: "desktop_boot" | "delivery_completed",
  properties: Record<string, unknown>,
) {
  const env = resolveEffectiveTelemetryEnv(source, dataDir);
  const url = (env.ARCREEL_OFFICIAL_SERVICE_URL ?? "https://arc-reel.com")
    .trim()
    .replace(/\/+$/, "");
  if (
    !url ||
    (!packaged && env.ARCREEL_TELEMETRY_FORCE !== "1") ||
    /^(1|true|yes)$/i.test(env.DO_NOT_TRACK?.trim() ?? "") ||
    /^(0|false|no|off)$/i.test(env.ARCREEL_TELEMETRY_ENABLED?.trim() ?? "") ||
    env.CI ||
    env.GITHUB_ACTIONS ||
    env.VITEST ||
    env.NODE_ENV === "test"
  )
    return;

  try {
    const timestamp = new Date().toISOString();
    await fetch(url + "/api/v1/telemetry/batch", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-ArcReel-Instance": config.ensureInstanceId(),
      },
      signal: AbortSignal.timeout(3000),
      body: JSON.stringify({
        sent_at: timestamp,
        events: [
          {
            event,
            event_id: randomUUID(),
            timestamp,
            properties: {
              ...properties,
              app_version: version,
              runtime_mode: "desktop_local",
              os: process.platform,
              arch: process.arch,
              locale: Intl.DateTimeFormat().resolvedOptions().locale,
            },
          },
        ],
      }),
    });
  } catch {
    // Reporting must not affect boot or delivery.
  }
}
