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
    undefined,
  ],
  [
    "Data directory: Error: EACCES: permission denied, open '/secret'",
    "data_dir",
    "EACCES",
    "probe",
    undefined,
  ],
  [
    "Error: spawn /private/python ENOENT",
    "blocked_spawn",
    "ENOENT",
    "spawn",
    undefined,
  ],
  ["spawn EAGAIN", "stall_timeout", "EAGAIN", "spawn", undefined],
  [
    "ModuleNotFoundError: No module named 'uvicorn'",
    "missing_module",
    undefined,
    undefined,
    "module_missing",
  ],
  [
    "ModuleNotFoundError: No module named 'encodings'",
    "missing_module",
    undefined,
    undefined,
    "stdlib_missing",
  ],
  [
    "ModuleNotFoundError: No module named 'asyncio'",
    "missing_module",
    undefined,
    undefined,
    "stdlib_missing",
  ],
  [
    "ModuleNotFoundError: No module named 'server.desktop_entry'",
    "missing_module",
    undefined,
    undefined,
    "app_module_missing",
  ],
  [
    "ImportError: cannot import name 'secret_symbol' from 'foo'",
    "missing_module",
    undefined,
    undefined,
    "import_symbol_error",
  ],
  [
    "ImportError: DLL load failed while importing _ssl: Access is denied.",
    "dll_load_failed",
    undefined,
    undefined,
    "dll_access_denied",
  ],
  [
    "ImportError: DLL load failed while importing _ssl: Operation did not complete successfully because the file contains a virus or potentially unwanted software.",
    "dll_load_failed",
    undefined,
    undefined,
    "dll_blocked_av",
  ],
  [
    "ImportError: DLL load failed while importing _ctypes: 找不到指定的模块。",
    "dll_load_failed",
    undefined,
    undefined,
    "dll_not_found",
  ],
  [
    "Missing runtime python: Error: ENOENT: no such file, stat '/private/python.exe'",
    "missing_runtime",
    "ENOENT",
    "stat",
    "python_missing",
  ],
  [
    "Missing runtime python: Error: EACCES: permission denied, stat '/private/python.exe'",
    "missing_runtime",
    "EACCES",
    "stat",
    undefined,
  ],
  [
    "Missing runtime entry: Error: ENOENT: no such file, stat '/private/desktop_entry.py'",
    "missing_runtime",
    "ENOENT",
    "stat",
    "entry_missing",
  ],
  [
    "Error: ENOENT: no such file, open '/private/runtime-manifest.json'",
    "missing_runtime",
    "ENOENT",
    "open",
    "manifest_missing",
  ],
  [
    "Error: Invalid runtime-manifest.json: SyntaxError: Unexpected end of JSON input",
    "missing_runtime",
    undefined,
    undefined,
    "manifest_invalid",
  ],
  [
    "sqlite3.DatabaseError: database disk image is malformed",
    "db_corrupt",
    undefined,
    undefined,
    undefined,
  ],
  [
    "sqlite3.OperationalError: attempt to write a readonly database",
    "data_dir",
    undefined,
    undefined,
    undefined,
  ],
  [
    "sqlalchemy.exc.OperationalError: no such column: projects.legacy",
    "migration_failed",
    undefined,
    undefined,
    undefined,
  ],
  [
    "Error: ESECRET: /private/token",
    "unknown",
    undefined,
    undefined,
    undefined,
  ],
])(
  "only returns known diagnostic codes for %s",
  (error, cause, errno, op, detail) => {
    const result = classifyFailure(error);
    expect(result).toMatchObject({ cause, errno, op, detail });
    expect(JSON.stringify(result)).not.toMatch(/private|secret_symbol|_ssl/);
  },
);

it.each([
  [
    "Sidecar exited (1)\nTraceback:\nFile 'C:\\Users\\alice\\API_KEY\\x.py'\nImportError: DLL load failed while importing _ssl: Access is denied.",
    "dll_load_failed",
    "dll_access_denied",
  ],
  [
    "Sidecar exited (1)\nFatal Python error: init_fs_encoding\nModuleNotFoundError: No module named 'encodings'",
    "missing_module",
    "stdlib_missing",
  ],
  [
    "Sidecar exited (1)\nFatal Python error: init_sys_streams: can't initialize sys standard streams",
    "early_exit",
    "python_init_error",
  ],
  ["Sidecar exited (3221225781)", "early_exit", "ntstatus_dll_not_found"],
  ["Sidecar exited (3221225506)", "early_exit", "ntstatus_access_denied"],
  [
    "Sidecar exited (1)\nImportError: DLL load failed while importing _ssl: Access is denied.\nDuring handling of the above exception, another exception occurred:\nModuleNotFoundError: No module named 'uvicorn'",
    "missing_module",
    "module_missing",
  ],
  [
    "Sidecar exited (1)\nModuleNotFoundError: No module named 'uvicorn'\nDuring handling of the above exception, another exception occurred:\nImportError: DLL load failed while importing _ssl: Access is denied.",
    "dll_load_failed",
    "dll_access_denied",
  ],
  ["Sidecar exited (1)\nC:\\Users\\alice\\API_KEY\\runtime", "early_exit", undefined],
] as const)(
  "classifies pre-boot exit without leaking paths or matching traceback text: %s",
  (error, cause, detail) => {
    const result = classifyFailure(error, true);
    expect(result).toMatchObject({ cause, detail });
    expect(JSON.stringify(result)).not.toMatch(/alice|API_KEY|_ssl|encodings/);
  },
);

it("uses the final chained import exception consistently for both cause and detail", () => {
  const dllThenModule =
    "Sidecar exited (1)\nImportError: DLL load failed while importing _ssl: Access is denied.\nDuring handling of the above exception, another exception occurred:\nModuleNotFoundError: No module named 'uvicorn'";
  expect(classifyFailure(dllThenModule, false, "boot")).toMatchObject({
    cause: "missing_module",
    detail: "module_missing",
  });
  const moduleThenDll =
    "Sidecar exited (1)\nModuleNotFoundError: No module named 'uvicorn'\nDuring handling of the above exception, another exception occurred:\nImportError: DLL load failed while importing _ssl: Access is denied.";
  expect(classifyFailure(moduleThenDll, false, "boot")).toMatchObject({
    cause: "dll_load_failed",
    detail: "dll_access_denied",
  });
});
