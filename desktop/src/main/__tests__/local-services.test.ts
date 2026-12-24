import { afterEach, expect, it, vi } from "vitest";
import { EventEmitter } from "node:events";
import {
  mkdirSync,
  mkdtempSync,
  rmSync,
  readFileSync,
  writeFileSync,
  readdirSync,
} from "node:fs";
import { join, posix } from "node:path";
import { tmpdir } from "node:os";
import type { AppUpdater } from "electron-updater";
import { zipSync, unzipSync, strToU8, strFromU8 } from "fflate";
import { DesktopUpdater } from "../updater";
import { ConfigStore } from "../config-store";
import { diagnosticsBundle } from "../diagnostics";
import {
  validateDraftEntry,
  extractDraft,
  detectJianyingDraftDir,
  installJianyingDraft,
} from "../jianying";
const roots: string[] = [];
function temporary() {
  const dir = mkdtempSync(join(tmpdir(), "desktop-"));
  roots.push(dir);
  return dir;
}
afterEach(() => {
  vi.unstubAllGlobals();
  for (const dir of roots.splice(0))
    rmSync(dir, { recursive: true, force: true });
});
it("probes a directory before saving and preserves both settings", () => {
  const dir = temporary(),
    config = new ConfigStore(dir);
  expect(config.keepAwakeEnabled).toBe(true);
  config.setKeepAwakeEnabled(false);
  config.changeDataDir(dir);
  expect(() =>
    config.changeDataDir(join(dir, "desktop-config.json")),
  ).toThrow();
  expect(new ConfigStore(dir)).toMatchObject({
    dataDir: dir,
    keepAwakeEnabled: false,
  });
  expect(readdirSync(dir)).toEqual(["desktop-config.json"]);
  expect(() => config.resetDataDir(join(dir, "desktop-config.json"))).toThrow();
  expect(new ConfigStore(dir).dataDir).toBe(dir);
  config.resetDataDir(join(dir, "default"));
  expect(readdirSync(join(dir, "default"))).toEqual([]);
  expect(new ConfigStore(dir)).toMatchObject({
    dataDir: undefined,
    keepAwakeEnabled: false,
  });
});
it.each([
  "/abs",
  "..",
  "a/../b",
  "C:/escape",
  "a\\..\\b",
  "a/NUL",
  "foo:bar",
  "a/.. /x",
])("rejects %s", (name) => {
  expect(() => validateDraftEntry(name, 0)).toThrow();
});
it("rejects symlinks, traversal, external downloads and partial installs", async () => {
  const dir = temporary(),
    file = join(dir, "a.zip");
  const draft = { "a/draft_info.json": strToU8("{}") };
  const cases: import("fflate").Zippable[] = [
    {
      "a/link": [strToU8("target"), { attrs: 0o120777 << 16 }] as [
        Uint8Array,
        { attrs: number },
      ],
    },
    { "a/../x": strToU8("x") },
  ];
  for (const unsafe of cases) {
    writeFileSync(file, zipSync({ ...draft, ...unsafe }));
    await expect(extractDraft(file, dir)).rejects.toThrow();
    expect(readdirSync(dir)).toEqual(["a.zip"]);
  }
  await expect(
    installJianyingDraft(
      { draftRootDir: dir, downloadUrl: "https://example.org" },
      "http://127.0.0.1:12",
    ),
  ).rejects.toThrow();
  writeFileSync(file, zipSync(draft));
  const { installedPath } = await extractDraft(file, dir);
  expect(readFileSync(join(installedPath, "draft_info.json"), "utf8")).toBe(
    "{}",
  );
  await expect(extractDraft(file, dir)).rejects.toThrow("already exists");
});
it("detects CapCut as fallback", () => {
  const home = temporary(),
    path = posix.join(home, "Movies/CapCut/User Data/Projects/com.lveditor.draft");
  mkdirSync(path, { recursive: true });
  expect(detectJianyingDraftDir("darwin", home, {})).toEqual({
    path,
    detected: true,
  });
});
it.each([true, false])(
  "exports redacted diagnostics with backend available=%s",
  async (available) => {
    const home = temporary(),
      log = join(home, "desktop.log");
    writeFileSync(log, home + " Authorization: Bearer private");
    vi.stubGlobal("fetch", async () =>
      available
        ? new Response(
            Buffer.from(zipSync({ "logs/app.log": strToU8("token=private") })),
          )
        : Response.error(),
    );
    const files = unzipSync(
      await diagnosticsBundle({
        log,
        home,
        snapshot: { state: "ready", generation: 1, port: 12 },
        releaseVersion: "1",
        data: { path: home, freeBytes: 1, isOneDrive: false },
      }),
    );
    expect(files["desktop-diagnostics.txt"]).toBeDefined();
    expect(files["desktop.log"]).toBeDefined();
    expect(Boolean(files["logs/app.log"])).toBe(available);
    for (const bytes of Object.values(files)) {
      expect(strFromU8(bytes)).not.toContain(home);
      expect(strFromU8(bytes)).not.toContain("private");
    }
  },
);
it("downloads silently, publishes progress and gates restart", async () => {
  const driver = Object.assign(new EventEmitter(), {
    quitAndInstall: vi.fn(),
    checkForUpdates: vi.fn(),
  });
  const update = new DesktopUpdater(vi.fn(), driver as unknown as AppUpdater);
  await update.check();
  expect(driver.checkForUpdates).toHaveBeenCalled();
  driver.emit("update-available", { version: "2", releaseNotes: "Notes" });
  driver.emit("download-progress", { percent: 47.1 });
  expect(update.state).toMatchObject({
    status: "downloading",
    version: "2",
    progress: 47,
    releaseNotes: "Notes",
  });
  driver.emit("update-downloaded", { version: "2" });
  const stop = vi.fn(async () => {});
  expect(await update.restart(true, stop)).toEqual({
    blockedByActiveTasks: true,
  });
  expect(stop).not.toHaveBeenCalled();
  await update.restart(false, stop);
  expect(driver.quitAndInstall).toHaveBeenCalledWith(true, true);
  expect(new DesktopUpdater(vi.fn()).state.status).toBe("unavailable");
  expect(new DesktopUpdater(vi.fn(), undefined, "ready").state.status).toBe(
    "ready",
  );
});
