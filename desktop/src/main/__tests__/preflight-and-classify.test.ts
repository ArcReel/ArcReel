import { it, expect } from "vitest";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { mkdtempSync, rmSync, readdirSync, writeFileSync } from "node:fs";
import { classifyFailure } from "../classify-failure";
import { preflight } from "../preflight";
import { parseBootLine } from "../sidecar-manager";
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
