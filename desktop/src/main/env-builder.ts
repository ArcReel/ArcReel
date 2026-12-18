import { LOCAL_APP_ORIGIN } from "../shared/desktop-bridge";

const macKeys =
  "HOME USER LOGNAME SHELL TMPDIR LANG LC_ALL LC_CTYPE PATH".split(" ");
const windowsKeys =
  "SYSTEMROOT WINDIR COMSPEC SYSTEMDRIVE USERPROFILE LOCALAPPDATA APPDATA TEMP TMP NUMBER_OF_PROCESSORS PROCESSOR_ARCHITECTURE PATHEXT PATH".split(
    " ",
  );

export function buildSidecarEnv(
  platform: string,
  source: NodeJS.ProcessEnv,
  dataDir: string,
  piExe?: string,
) {
  const env: NodeJS.ProcessEnv = {};
  const windows = platform === "win32";
  for (const key of windows ? windowsKeys : macKeys) {
    const actual = windows
      ? Object.keys(source).find((k) => k.toUpperCase() === key)
      : key;
    if (actual && source[actual] !== undefined) env[key] = source[actual];
  }
  return {
    ...env,
    PYTHON_DOTENV_DISABLED: "1",
    AUTH_ENABLED: "false",
    CORS_ORIGINS: LOCAL_APP_ORIGIN,
    ARCREEL_DATA_DIR: dataDir,
    ARCREEL_SKIP_LEGACY_LOG_MIGRATION: "1",
    NO_PROXY: "127.0.0.1,localhost,::1",
    ...(piExe ? { ARCREEL_PI_CLI_PATH: piExe } : {}),
  };
}
