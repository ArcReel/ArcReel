import { randomUUID } from "node:crypto";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, it, vi } from "vitest";
import { ConfigStore } from "../config-store";
import { classifyFailure } from "../classify-failure";
import { buildSidecarEnv, readDesktopEnvFile } from "../env-builder";
import { parseBootLine } from "../sidecar-manager";
import { BootStateMachine, type BootEvent } from "../boot-state-machine";
import { BootTelemetry, sendTelemetry } from "../telemetry";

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

it("disables unpackaged sidecar telemetry unless forced", ({
  onTestFinished,
}) => {
  const dir = mkdtempSync(join(tmpdir(), "desktop-"));
  onTestFinished(() => rmSync(dir, { recursive: true, force: true }));
  const sidecar = (env: NodeJS.ProcessEnv) =>
    buildSidecarEnv("darwin", env, dir, undefined, undefined, false);
  expect(sidecar({})).toHaveProperty("DO_NOT_TRACK", "1");
  expect(sidecar({ DO_NOT_TRACK: "0" })).toHaveProperty("DO_NOT_TRACK", "1");
  const forced = { ARCREEL_TELEMETRY_FORCE: "1" };
  expect(sidecar(forced)).not.toHaveProperty("DO_NOT_TRACK");
  expect(sidecar({ ...forced, DO_NOT_TRACK: "yes" })).toMatchObject({
    ARCREEL_TELEMETRY_FORCE: "1",
    DO_NOT_TRACK: "yes",
  });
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
    { DO_NOT_TRACK: "1" },
    { DO_NOT_TRACK: "true" },
    { DO_NOT_TRACK: "yes" },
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

it("measures one boot across retries, resetting after completion or cancellation", ({
  onTestFinished,
}) => {
  const now = vi.spyOn(performance, "now");
  onTestFinished(() => now.mockRestore());
  const boot = new BootTelemetry();
  const step = (
    ms: number,
    state: import("../../shared/desktop-bridge").BootStatusSnapshot["state"],
  ) => {
    now.mockReturnValue(ms);
    return boot.observe({
      state,
      generation: 1,
      stage: state === "stage" ? "importing" : undefined,
    });
  };
  step(0, "preflighting");
  step(2, "spawning");
  step(5, "stage");
  step(15, "retrying");
  step(16, "preflighting");
  step(18, "spawning");
  step(20, "stage");
  expect(step(30, "ready")).toEqual({
    outcome: "ready",
    duration_ms: 30,
    retry_count: 1,
    stage_preflighting_ms: 4,
    stage_spawning_ms: 5,
    stage_importing_ms: 20,
    stage_retrying_ms: 1,
  });
  step(40, "preflighting");
  step(50, "stopped");
  step(100, "preflighting");
  expect(step(102, "ready")).toEqual({
    outcome: "ready",
    duration_ms: 2,
    stage_preflighting_ms: 2,
    retry_count: 0,
  });
});

it("keeps OS error codes but excludes paths and raw messages from failed boot samples", async () => {
  const boot = new BootTelemetry();
  const samples: unknown[] = [];
  const machine = new BootStateMachine({
    preflight: () => ({
      warnings: [],
      hardFailure:
        "Data directory: Error: EPERM: operation not permitted, mkdir '/private/customer'",
    }),
    spawn: () => {
      throw Error("unexpected spawn");
    },
    publish(snapshot) {
      const sample = boot.observe(snapshot);
      if (sample) samples.push(sample);
    },
  });
  await machine.start();
  await new Promise<void>((resolve) => setImmediate(resolve));
  expect(samples).toEqual([
    {
      outcome: "failed",
      failure_cause: "data_dir",
      stage: "preflighting",
      failure_errno: "EPERM",
      failure_op: "mkdir",
      retry_count: 0,
      duration_ms: expect.any(Number),
      stage_preflighting_ms: expect.any(Number),
    },
  ]);
});

it.each([
  ["OperationalError: database or disk is full", "disk_full"],
  ["OSError: [Errno 28] No space left on device", "disk_full"],
  ["OSError: [WinError 112]", "disk_full"],
  ["PermissionError: [Errno 13] Permission denied", "permission_denied"],
  ["OSError: [WinError 5]", "permission_denied"],
  ["OperationalError: unable to open database file", "db_open_failed"],
  ["DatabaseError: SQLITE_NOTADB", "db_corrupt"],
  ["OperationalError: database is locked", "db_locked"],
  ["OperationalError: database schema is locked: main", "db_locked"],
  ["OperationalError: SQLITE_LOCKED", "db_locked"],
  [
    "UnsupportedDatabaseUpgradeError: Unsupported database Alembic revision",
    "unsupported_db_upgrade",
  ],
  ["FileExistsError: 数据根布局迁移：目标已存在", "data_layout_conflict"],
  ["IntegrityError: UNIQUE constraint failed", "migration_failed"],
  ["RuntimeError: unexpected startup failure", "migration_failed"],
  ["Stage stall timeout: migrating", "stall_timeout"],
] as const)(
  "reports a bounded migration cause for %s",
  async (message, cause) => {
    const boot = new BootTelemetry();
    const samples: unknown[] = [];
    const reports: Array<(event: BootEvent) => void> = [];
    const machine = new BootStateMachine({
      preflight: () => ({ warnings: [], hardFailure: null }),
      spawn(report) {
        reports.push(report);
        return { tail: [], async stop() {} };
      },
      publish(snapshot) {
        const sample = boot.observe(snapshot);
        if (sample) samples.push(sample);
      },
    });
    await machine.start();
    for (let i = 0; i < 2 && i < reports.length; i++) {
      const report = reports[i];
      report({ stage: "migrating" });
      const diagnostic =
        message + " /private/project [SQL: SELECT private_column]";
      if (message.startsWith("OSError")) {
        report({ stage: "exit", message: "Sidecar exited (1)\n" + diagnostic });
      } else {
        report({ stage: "error", message: diagnostic });
      }
      await new Promise<void>((resolve) => setImmediate(resolve));
    }
    expect(samples).toMatchObject([
      {
        outcome: "failed",
        stage: "migrating",
        failure_cause: cause,
        retry_count: cause === "db_locked" || cause === "stall_timeout" ? 1 : 0,
      },
    ]);
    if (cause === "db_locked")
      expect(machine.snapshot.conclusion?.en).toContain("in use");
    if (cause === "db_corrupt")
      expect(machine.snapshot.conclusion?.en).toContain("Back up");
    expect(JSON.stringify(samples)).not.toMatch(/private|SQL|Error:/);
  },
);

it("reports bounded failure_detail for pre-boot DLL and runtime failures without leaking paths", async () => {
  const boot = new BootTelemetry();
  const samples: unknown[] = [];
  const reports: Array<(event: BootEvent) => void> = [];
  const machine = new BootStateMachine({
    preflight: () => ({ warnings: [], hardFailure: null }),
    spawn(report) {
      reports.push(report);
      return { tail: [], async stop() {} };
    },
    publish(snapshot) {
      const sample = boot.observe(snapshot);
      if (sample) samples.push(sample);
    },
  });
  await machine.start();
  reports[0]({
    stage: "exit",
    message:
      "Sidecar exited (1)\nFile 'D:\\Users\\secret\\ArcReel\\python\\Lib\\_ssl.py'\nImportError: DLL load failed while importing _ssl: [WinError 225] virus",
  });
  await new Promise<void>((resolve) => setImmediate(resolve));
  expect(samples).toMatchObject([
    {
      outcome: "failed",
      stage: "spawning",
      failure_cause: "dll_load_failed",
      failure_detail: "dll_blocked_av",
      retry_count: 0,
    },
  ]);
  expect(JSON.stringify(samples)).not.toMatch(/secret|_ssl|WinError|ArcReel/);
});
