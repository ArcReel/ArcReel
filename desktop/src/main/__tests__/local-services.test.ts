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
  const download = vi.fn();
  vi.stubGlobal("fetch", download);
  await expect(
    installJianyingDraft(
      {
        draftRootDir: dir,
        downloadUrl:
          "https://example.org/api/v1/projects/demo/edit-timelines/1/jianying-draft/download",
      },
      "http://127.0.0.1:12",
    ),
  ).rejects.toThrow("Invalid draft request");
  expect(download).not.toHaveBeenCalled();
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
    const key = "arc-" + "a1".repeat(16);
    writeFileSync(
      log,
      "Boot completed " + home + " Authorization: Bearer private\n" + key,
    );
    vi.stubGlobal("fetch", async () =>
      available
        ? new Response(
            Buffer.from(
              zipSync({
                "logs/app.log": strToU8("Server started token=private\n" + key),
              }),
            ),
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
    expect(strFromU8(files["desktop.log"])).toContain("Boot completed");
    if (available)
      expect(strFromU8(files["logs/app.log"])).toContain("Server started");
    else expect(files["logs/app.log"]).toBeUndefined();
    for (const bytes of Object.values(files)) {
      expect(strFromU8(bytes)).not.toContain(home);
      expect(strFromU8(bytes)).not.toContain("private");
      expect(strFromU8(bytes)).not.toContain(key);
    }
  },
);
it("downloads silently, publishes progress, shows installer UI on restart and guards re-entry", async () => {
  const driver = Object.assign(new EventEmitter(), {
    autoDownload: false,
    autoInstallOnAppQuit: true,
    autoRunAppAfterInstall: false,
    quitAndInstall: vi.fn(),
    checkForUpdates: vi.fn(),
  });
  const publish = vi.fn();
  const update = new DesktopUpdater(publish, driver as unknown as AppUpdater);
  expect(driver.autoDownload).toBe(true);
  expect(driver.autoInstallOnAppQuit).toBe(false);
  expect(driver.autoRunAppAfterInstall).toBe(true);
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
  expect(publish).toHaveBeenLastCalledWith(update.state);
  driver.emit("update-downloaded", { version: "2" });
  const shutdown = Promise.withResolvers<void>();
  const stop = vi.fn(() => shutdown.promise);
  expect(await update.restart(true, stop)).toEqual({
    blockedByActiveTasks: true,
  });
  expect(stop).not.toHaveBeenCalled();
  expect(driver.quitAndInstall).not.toHaveBeenCalled();
  const restart = update.restart(false, stop);
  const duplicate = update.restart(false, stop);
  expect(stop).toHaveBeenCalledOnce();
  expect(driver.quitAndInstall).not.toHaveBeenCalled();
  shutdown.resolve();
  expect(await Promise.all([restart, duplicate])).toEqual([
    { blockedByActiveTasks: false },
    { blockedByActiveTasks: false },
  ]);
  expect(driver.quitAndInstall).toHaveBeenCalledOnce();
  expect(driver.quitAndInstall).toHaveBeenCalledWith(false, true);
  expect(new DesktopUpdater(vi.fn()).state.status).toBe("unavailable");
  expect(new DesktopUpdater(vi.fn(), undefined, "ready").state.status).toBe(
    "ready",
  );
});
