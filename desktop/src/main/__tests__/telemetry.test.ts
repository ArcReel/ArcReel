import { randomUUID } from "node:crypto";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, it, vi } from "vitest";
import { ConfigStore } from "../config-store";
import { classifyFailure } from "../classify-failure";
import { buildSidecarEnv, readDesktopEnvFile } from "../env-builder";
import { parseBootLine } from "../sidecar-manager";
import { sendTelemetry } from "../telemetry";

it("limits desktop.env to telemetry settings and shares the database identity across boots", ({
  onTestFinished,
}) => {
  const dir = mkdtempSync(join(tmpdir(), "desktop-"));
  onTestFinished(() => rmSync(dir, { recursive: true, force: true }));
  writeFileSync(
    join(dir, "desktop.env"),
    "# local\nDO_NOT_TRACK='yes' # comment\nARCREEL_OFFICIAL_SERVICE_URL=\"\"\nPATH=x",
  );
  expect(readDesktopEnvFile(dir)).toEqual({
    DO_NOT_TRACK: "yes",
    ARCREEL_OFFICIAL_SERVICE_URL: "",
  });
  const config = new ConfigStore(dir);
  const seed = config.ensureInstanceId();
  expect(
    buildSidecarEnv("darwin", { DO_NOT_TRACK: "1" }, dir, undefined, seed),
  ).toMatchObject({
    DO_NOT_TRACK: "1",
    ARCREEL_OFFICIAL_SERVICE_URL: "",
    ARCREEL_INSTANCE_ID_SEED: seed,
    ARCREEL_DESKTOP_RUNTIME: "1",
  });
  expect(
    buildSidecarEnv("win32", { do_not_track: "1" }, dir, undefined, seed),
  ).toMatchObject({
    DO_NOT_TRACK: "1",
  });
  expect(
    buildSidecarEnv("darwin", {}, dir, undefined, seed, false),
  ).toMatchObject({
    ARCREEL_TELEMETRY_ENABLED: "false",
  });
  expect(
    buildSidecarEnv(
      "darwin",
      { ARCREEL_TELEMETRY_FORCE: "1" },
      dir,
      undefined,
      seed,
      false,
    ),
  ).not.toHaveProperty("ARCREEL_TELEMETRY_ENABLED");
  const instanceId = randomUUID();
  const event = parseBootLine(
    "__ARCREEL_BOOT__:" +
      JSON.stringify({
        stage: "ready",
        host: "127.0.0.1",
        port: 123,
        engineVersion: "1",
        instanceId,
      }),
  );
  if (event?.stage === "ready" && event.instanceId)
    config.setInstanceId(event.instanceId);
  config.setInstanceId("invalid");
  expect(new ConfigStore(dir).ensureInstanceId()).toBe(instanceId);
  expect(classifyFailure("database is locked").cause).toBe("db_locked");
});

it("honors opt-outs before sending a local boot", async ({
  onTestFinished,
}) => {
  const dir = mkdtempSync(join(tmpdir(), "desktop-"));
  const config = new ConfigStore(dir);
  const post = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response());
  onTestFinished(() => {
    post.mockRestore();
    rmSync(dir, { recursive: true, force: true });
  });
  const send = (env: NodeJS.ProcessEnv, packaged = true) =>
    sendTelemetry(config, env, dir, packaged, "1", "desktop_boot", {
      outcome: "ready",
    });
  await send({}, false);
  for (const env of [
    { DO_NOT_TRACK: "yes" },
    { ARCREEL_TELEMETRY_ENABLED: "off" },
    { ARCREEL_OFFICIAL_SERVICE_URL: "" },
    { CI: "1" },
    { VITEST: "true" },
  ])
    await send({ ...env, ARCREEL_TELEMETRY_FORCE: "1" });
  expect(post).not.toHaveBeenCalled();
  await send({});
  expect(post).toHaveBeenCalledWith(
    "https://arc-reel.com/api/v1/telemetry/batch",
    expect.objectContaining({
      headers: expect.objectContaining({
        "X-ArcReel-Instance": config.ensureInstanceId(),
      }),
      body: expect.stringContaining('"event":"desktop_boot"'),
    }),
  );
});
