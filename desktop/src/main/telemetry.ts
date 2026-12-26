import type { BootStatusSnapshot } from "../shared/desktop-bridge";
import { randomUUID } from "node:crypto";
import type { ConfigStore } from "./config-store";
import { resolveEffectiveTelemetryEnv } from "./env-builder";

function resolveTelemetryEnv(
  source: NodeJS.ProcessEnv,
  effective: NodeJS.ProcessEnv,
  packaged: boolean,
): "prod" | "ci" | "qa" | "dev" {
  const raw = (
    source.ARCREEL_TELEMETRY_ENV ??
    effective.ARCREEL_TELEMETRY_ENV ??
    ""
  )
    .trim()
    .toLowerCase();
  if (raw === "prod" || raw === "ci" || raw === "qa" || raw === "dev")
    return raw;
  if (
    effective.CI ||
    effective.GITHUB_ACTIONS ||
    effective.VITEST ||
    effective.NODE_ENV === "test"
  )
    return "ci";
  return packaged ? "prod" : "dev";
}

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
              telemetry_env: resolveTelemetryEnv(source, env, packaged),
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

// One sample per boot, accumulating time across automatic retries.
export class BootTelemetry {
  private attempt?: {
    start: number;
    since: number;
    stage: string;
    retries: number;
    timings: Record<string, number>;
  };

  observe(snapshot: BootStatusSnapshot) {
    const now = performance.now();
    const { state } = snapshot;
    if (state === "stopped") {
      this.attempt = undefined;
      return;
    }
    if (!this.attempt && state === "preflighting") {
      this.attempt = {
        start: now,
        since: now,
        stage: state,
        retries: 0,
        timings: {},
      };
      return;
    }
    const attempt = this.attempt;
    if (!attempt) return;
    const key = "stage_" + attempt.stage + "_ms";
    attempt.timings[key] =
      (attempt.timings[key] ?? 0) + Math.round(now - attempt.since);
    if (state === "retrying") attempt.retries++;
    if (state !== "ready" && state !== "maintenance") {
      attempt.since = now;
      attempt.stage = snapshot.stage ?? state;
      return;
    }
    this.attempt = undefined;
    return {
      ...(state === "ready"
        ? { outcome: "ready" }
        : {
            outcome: "failed",
            stage: snapshot.failedStage,
            failure_cause: snapshot.failureCause,
            failure_errno: snapshot.failureErrno,
            failure_op: snapshot.failureOp,
          }),
      duration_ms: Math.round(now - attempt.start),
      retry_count: attempt.retries,
      ...attempt.timings,
    };
  }
}
