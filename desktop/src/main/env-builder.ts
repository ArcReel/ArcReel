import { readFileSync } from "node:fs";
import { join } from "node:path";
import { LOCAL_APP_ORIGIN } from "../shared/desktop-bridge";

const macKeys =
  "HOME USER LOGNAME SHELL TMPDIR LANG LC_ALL LC_CTYPE PATH".split(" ");
const windowsKeys =
  "SYSTEMROOT WINDIR COMSPEC SYSTEMDRIVE USERPROFILE LOCALAPPDATA APPDATA TEMP TMP NUMBER_OF_PROCESSORS PROCESSOR_ARCHITECTURE PATHEXT PATH".split(
    " ",
  );

const telemetryKeys = [
  "DO_NOT_TRACK",
  "ARCREEL_TELEMETRY_ENABLED",
  "ARCREEL_TELEMETRY_FORCE",
  "ARCREEL_TELEMETRY_ENV",
  "ARCREEL_OFFICIAL_SERVICE_URL",
  "ARCREEL_CLI_PROXY",
];

export function readDesktopEnvFile(dataDir: string): Record<string, string> {
  const result: Record<string, string> = {};
  let contents: string;
  try {
    contents = readFileSync(join(dataDir, "desktop.env"), "utf8");
  } catch {
    return result;
  }
  for (const line of contents.split(/\r?\n/)) {
    const match = line.match(
      /^\s*(\w+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^#]*?))\s*(?:#.*)?$/,
    );
    if (match && telemetryKeys.includes(match[1]))
      result[match[1]] = match[2] ?? match[3] ?? match[4];
  }
  return result;
}

export function resolveEffectiveTelemetryEnv(
  source: NodeJS.ProcessEnv,
  dataDir: string,
  platform: string = process.platform,
) {
  const effective: NodeJS.ProcessEnv = {
    ...readDesktopEnvFile(dataDir),
    ...source,
  };
  if (platform === "win32") {
    const keys = new Set([...telemetryKeys, "CI", "GITHUB_ACTIONS"]);
    for (const [key, value] of Object.entries(source)) {
      const upper = key.toUpperCase();
      if (upper !== key && keys.has(upper) && value !== undefined)
        effective[upper] = value;
    }
  }
  return effective;
}

export function buildSidecarEnv(
  platform: string,
  source: NodeJS.ProcessEnv,
  dataDir: string,
  piExe?: string,
  instanceIdSeed?: string,
  packaged = true,
) {
  const env: NodeJS.ProcessEnv = {};
  const windows = platform === "win32";
  for (const key of [...(windows ? windowsKeys : macKeys), "ARCREEL_PI_CLI_PATH"]) {
    const actual = windows
      ? Object.keys(source).find((k) => k.toUpperCase() === key)
      : key;
    if (actual && source[actual] !== undefined) env[key] = source[actual];
  }
  const effective = resolveEffectiveTelemetryEnv(source, dataDir, platform);
  for (const key of [...telemetryKeys, "CI", "GITHUB_ACTIONS"]) {
    if (effective[key] !== undefined) env[key] = effective[key];
  }
  if (
    !packaged &&
    effective.ARCREEL_TELEMETRY_FORCE !== "1" &&
    env.ARCREEL_TELEMETRY_ENABLED === undefined
  ) {
    env.ARCREEL_TELEMETRY_ENABLED = "false";
  }
  return {
    ...env,
    ARCREEL_DESKTOP_RUNTIME: "1",
    ...(instanceIdSeed ? { ARCREEL_INSTANCE_ID_SEED: instanceIdSeed } : {}),
    PYTHON_DOTENV_DISABLED: "1",
    AUTH_ENABLED: "false",
    CORS_ORIGINS: LOCAL_APP_ORIGIN,
    ARCREEL_DATA_DIR: dataDir,
    ARCREEL_SKIP_LEGACY_LOG_MIGRATION: "1",
    NO_PROXY: "127.0.0.1,localhost,::1",
    ...(piExe ? { ARCREEL_PI_BUNDLED_PATH: piExe } : {}),
  };
}
