import { it, expect, vi } from "vitest";
import { ConfigStore } from "../config-store";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { mkdirSync, mkdtempSync, rmSync, readdirSync, writeFileSync } from "node:fs";
import { classifyFailure } from "../classify-failure";
import { preflight } from "../preflight";
import { parseBootLine } from "../sidecar-manager";

vi.mock(import("node:fs"), async (original) => {
  const fs = await original();
  return { ...fs, mkdirSync: vi.fn(fs.mkdirSync) };
});

it("checks both files and write access, removes the probe, warns for OneDrive", ({
  onTestFinished,
}) => {
  const cwd = mkdtempSync(join(tmpdir(), "desktop-"));
  onTestFinished(() => rmSync(cwd, { recursive: true, force: true }));
  const runtime = { python: process.execPath, entry: process.execPath, cwd };
  const data = join(cwd, "OneDrive");
  expect(preflight(runtime, data)).toEqual({
    hardFailure: null,
    warnings: [expect.stringContaining("OneDrive")],
  });
  expect(readdirSync(data)).toEqual([]);
  writeFileSync(join(data, ".arcreel-write-probe"), "stale");
  expect(preflight(runtime, data).hardFailure).toBeNull();
  expect(readdirSync(data)).toEqual([".arcreel-write-probe"]);
  for (const field of ["python", "entry"])
    expect(preflight({ ...runtime, [field]: cwd }, data).hardFailure).toContain(
      "Missing",
    );
  expect(preflight(runtime, process.execPath).hardFailure).toContain(
    "Data directory",
  );
});
it.each([
  ["No module named foo", "persistent"],
  ["provider 密钥", "persistent"],
  ["spawn EPERM", "persistent"],
  ["spawn ENOENT", "persistent"],
  ["address already in use", "transient"],
  ["database is locked", "transient"],
  ["stage stall timeout", "transient"],
  ["crash", "unknown"],
])("classifies %s", (error, kind) => {
  expect(classifyFailure(error)).toMatchObject({
    kind,
    retry: kind === "transient",
    conclusion: { zh: expect.any(String), en: expect.any(String) },
  });
});
it("only accepts loopback ready handshakes", () => {
  const line = (host: string) =>
    "__ARCREEL_BOOT__:" +
    JSON.stringify({ stage: "ready", host, port: 123, engineVersion: "1" });
  expect(parseBootLine(line("127.0.0.1"))?.stage).toBe("ready");
  expect(parseBootLine(line("elsewhere"))).toBeUndefined();
  expect(parseBootLine("__ARCREEL_BOOT__:{")).toBeUndefined();
});

it("never tries recursive mkdir on an existing directory, including a Windows volume root", ({
  onTestFinished,
}) => {
  const cwd = mkdtempSync(join(tmpdir(), "desktop-"));
  const mkdir = vi
    .mocked(mkdirSync)
    .mockClear()
    .mockImplementation(() => {
      throw Error("EPERM: operation not permitted, mkdir");
    });
  onTestFinished(() => {
    mkdir.mockReset();
    rmSync(cwd, { recursive: true, force: true });
  });
  const runtime = { python: process.execPath, entry: process.execPath, cwd };
  expect(preflight(runtime, cwd).hardFailure).toBeNull();
  const config = new ConfigStore(cwd);
  config.changeDataDir(cwd);
  expect(mkdir).not.toHaveBeenCalled();
  const missing = join(cwd, "absent");
  expect(() => config.changeDataDir(missing)).toThrow("ENOENT");
  expect(mkdir).not.toHaveBeenCalled();
  expect(preflight(runtime, missing).hardFailure).toContain("EPERM");
  expect(new ConfigStore(cwd).dataDir).toBe(cwd);
});

it.each([
  [
    "Data directory: Error: EPERM: operation not permitted, mkdir 'D:\\'",
    "data_dir",
    "EPERM",
    "mkdir",
  ],
  [
    "Data directory: Error: EACCES: permission denied, open '/secret'",
    "data_dir",
    "EACCES",
    "probe",
  ],
  ["Error: spawn /private/python ENOENT", "blocked_spawn", "ENOENT", "spawn"],
  ["spawn EAGAIN", "stall_timeout", "EAGAIN", "spawn"],
  [
    "ModuleNotFoundError: No module named 'uvicorn'",
    "missing_module",
    undefined,
    undefined,
  ],
  [
    "Missing runtime file: Error: ENOENT: no such file, stat '/private'",
    "missing_runtime",
    "ENOENT",
    "stat",
  ],
  [
    "Error: ENOENT: no such file, open '/private/runtime-manifest.json'",
    "missing_runtime",
    "ENOENT",
    "open",
  ],
  [
    "sqlite3.DatabaseError: database disk image is malformed",
    "db_corrupt",
    undefined,
    undefined,
  ],
  [
    "sqlite3.OperationalError: attempt to write a readonly database",
    "data_dir",
    undefined,
    undefined,
  ],
  [
    "sqlalchemy.exc.OperationalError: no such column: projects.legacy",
    "migration_failed",
    undefined,
    undefined,
  ],
  ["Error: ESECRET: /private/token", "unknown", undefined, undefined],
])("only returns known diagnostic codes for %s", (error, cause, errno, op) => {
  expect(classifyFailure(error)).toMatchObject({ cause, errno, op });
});
