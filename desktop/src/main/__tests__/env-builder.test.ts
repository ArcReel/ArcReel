import { it, expect } from "vitest";
import { buildSidecarEnv } from "../env-builder";
it.each(["darwin", "win32"])(
  "only forwards %s environment keys",
  (platform) => {
    const poison = Object.fromEntries(
      "OPENAI_API_KEY PYTHONPATH PYTHONHOME HTTP_PROXY HTTPS_PROXY ALL_PROXY ELECTRON_RUN_AS_NODE UNKNOWN"
        .split(" ")
        .map((key) => [key, "poison"]),
    );
    expect(
      buildSidecarEnv(
        platform,
        { ...poison, HOME: "home", SystemRoot: "root", PATH: "paths" },
        "中文 目录",
        "bin/pi",
      ),
    ).toEqual({
      ...(platform === "darwin" ? { HOME: "home" } : { SYSTEMROOT: "root" }),
      PATH: "paths",
      PYTHON_DOTENV_DISABLED: "1",
      ARCREEL_DESKTOP_RUNTIME: "1",
      AUTH_ENABLED: "false",
      CORS_ORIGINS: "arcreel-app://local",
      ARCREEL_DATA_DIR: "中文 目录",
      ARCREEL_SKIP_LEGACY_LOG_MIGRATION: "1",
      NO_PROXY: "127.0.0.1,localhost,::1",
      ARCREEL_PI_BUNDLED_PATH: "bin/pi",
    });
    expect(buildSidecarEnv(platform, {}, "data")).not.toHaveProperty(
      "ARCREEL_PI_BUNDLED_PATH",
    );
  },
);

it("preserves a manual Pi override alongside the bundled fallback", () => {
  expect(
    buildSidecarEnv("darwin", { ARCREEL_PI_CLI_PATH: "/custom/pi" }, "data", "bin/pi"),
  ).toMatchObject({
    ARCREEL_PI_CLI_PATH: "/custom/pi",
    ARCREEL_PI_BUNDLED_PATH: "bin/pi",
  });
});

it("forwards explicit ARCREEL_CLI_PROXY without inheriting ambient HTTP_PROXY", () => {
  expect(
    buildSidecarEnv(
      "win32",
      { arcreel_cli_proxy: "socks5://127.0.0.1:7890", HTTP_PROXY: "http://127.0.0.1:1" },
      "data",
    ),
  ).toMatchObject({
    ARCREEL_CLI_PROXY: "socks5://127.0.0.1:7890",
    NO_PROXY: "127.0.0.1,localhost,::1",
  });
  expect(
    buildSidecarEnv("win32", { HTTP_PROXY: "http://127.0.0.1:1" }, "data"),
  ).not.toHaveProperty("HTTP_PROXY");
});
