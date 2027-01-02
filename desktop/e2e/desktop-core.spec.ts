import { recordVideo, transcodeRecording } from "./recording";
import { expectSingleHeader } from "./window-chrome";
import {
  test,
  expect,
  _electron,
  type Page,
  type ElectronApplication,
} from "@playwright/test";
import {
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  writeFileSync,
  unlinkSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { DesktopHost } from "../src/shared/desktop-bridge";

declare global {
  interface Window {
    arcreelDesktop: DesktopHost;
  }
}
const output =
  process.platform === "win32"
    ? join(tmpdir(), "arcreel-phase2-e2e")
    : "/tmp/arcreel-phase2-e2e";
mkdirSync(output, { recursive: true });
test.setTimeout(240_000);
let app: ElectronApplication | undefined;
let root: string;
test.beforeEach(() => {
  root = mkdtempSync(join(tmpdir(), "ArcReel-"));
});
test.afterEach(async () => {
  await app?.close();
  app = undefined;
  rmSync(root, { recursive: true, force: true, maxRetries: 5 });
});
const profile = () => join(root, "profile");
const data = () => join(root, "中文 数据");
async function launch(
  port: number,
  record = recordVideo,
  useConfig = false,
  runtime?: string,
) {
  const env: Record<string, string> = {
    ...(process.env as Record<string, string>),
    ARCREEL_DESKTOP_USER_DATA_DIR: profile(),
    ARCREEL_DATA_DIR: data(),
    ARCREEL_DESKTOP_ALLOW_MULTI_INSTANCE: "1",
    ARCREEL_DESKTOP_PREFERRED_PORT: String(port),
    PYTHONPATH: "poison",
    OPENAI_API_KEY: "poison",
    HTTP_PROXY: "http://127.0.0.1:1",
  };
  if (runtime) env.ARCREEL_DESKTOP_RUNTIME_DIR = runtime;
  if (useConfig) {
    delete env.ARCREEL_DATA_DIR;
    mkdirSync(profile(), { recursive: true });
    writeFileSync(
      join(profile(), "desktop-config.json"),
      JSON.stringify({ dataDir: data() }),
    );
  }
  delete env.ELECTRON_RUN_AS_NODE;
  app = await _electron.launch({
    args: ["."],
    env,
    recordVideo: record
      ? { dir: root, size: { width: 1400, height: 900 } }
      : undefined,
  });

  const page = await app.firstWindow();
  page.on("pageerror", (error) => console.error(error.message));
  return page;
}
async function finish(page: Page, name: string) {
  // Leave enough frames to inspect the destination in the recording.
  if (recordVideo) await page.waitForTimeout(1200);
  const video = page.video();
  await app!.close();
  app = undefined;
  if (video) transcodeRecording([await video.path()], join(output, name + ".mp4"));
}
async function ready(page: Page) {
  await page.waitForURL(/^arcreel-app:\/\/local\//, {
    timeout: 120_000,
    waitUntil: "domcontentloaded",
  });
  await expect(page.locator("#app-root button").first()).toBeVisible({
    timeout: 15_000,
  });
  return page.evaluate(async () => {
    const host = window.arcreelDesktop;
    return {
      version: host.bridgeVersion,
      mode: host.mode,
      url: host.target.loopbackUrl,
      insets: host.window.getChromeInsets(),
      internal: typeof window.__arcreelDesktopInternal,
      versions: await host.app.getVersions(),
      dataDir: (await host.fs.getDataDirInfo()).path,
    };
  });
}
test("cold boot, live bridge, range and SSE, persistent origin and forced shutdown", async () => {
  const page = await launch(12410);
  await expect(page.locator("#stage")).toHaveText(
    /准备运行环境|Preparing the environment|加载工作空间|Loading your workspace|即将进入工作台|Almost ready/,
    { timeout: 30000 },
  );
  await page.screenshot({ path: join(output, "boot-progress.png") });
  const info = await ready(page);
  expect(info).toMatchObject({
    mode: "local",
    version: 1,
    url: expect.stringMatching(/^http:\/\/127\.0\.0\.1:\d+$/),
    internal: "undefined",
    insets:
      process.platform === "darwin"
        ? { left: 92, right: 0, height: 50 }
        : { left: 0, right: 138, height: 50 },
    dataDir: data(),
    versions: { engineVersion: expect.any(String) },
  });
  await expectSingleHeader(page);
  const dismiss = page.locator(".sg-onboarding-dismiss");
  await dismiss.click();
  await expect(dismiss).toBeHidden();
  await page
    .locator('[data-slot="empty-content"]')
    .getByRole("button", { name: /^(新建项目|New project)$/i })
    .click();
  const createProject = page.getByRole("dialog", { name: /新建项目|New project/i });
  await expect(createProject).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(createProject).toBeHidden();
  await page.screenshot({
    path: join(output, "arcreel-ready.png"),
    animations: "disabled",
  });
  await page.evaluate(() => {
    localStorage.setItem("restart-test", "saved");
    localStorage.setItem("arcreel_theme", "dark");
    window.arcreelDesktop.window.setTheme("dark", true);
  });
  const range = await page.evaluate(async () => {
    const response = await fetch("/logo.svg", {
      headers: { Range: "bytes=0-7" },
    });
    return [
      response.status,
      response.headers.get("content-range"),
      (await response.arrayBuffer()).byteLength,
    ];
  });
  expect(range).toEqual([206, expect.stringMatching(/^bytes 0-7\//), 8]);
  const events = await page.evaluate(async () => {
    const path = "/api/v1/projects";
    const write = async (url: string, method: string, payload: object) => {
      const response = await fetch(url, {
        method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!response.ok) throw Error(await response.text());
    };
    await write(path, "POST", {
      name: "stream-test",
      title: "Before",
      generation_mode: "storyboard",
    });
    const project = path + "/stream-test";
    const stream = new EventSource(project + "/events/stream");
    const next = (name: string) =>
      new Promise<string>((resolve, reject) => {
        const timeout = setTimeout(
          () => reject(Error("Missing SSE " + name)),
          25000,
        );
        stream.onerror = () => {
          clearTimeout(timeout);
          reject(Error("SSE connection failed"));
        };
        stream.addEventListener(
          name,
          (event: MessageEvent) => {
            clearTimeout(timeout);
            resolve(event.data);
          },
          { once: true },
        );
      });
    try {
      const snapshot = await next("snapshot");
      const [changes] = await Promise.all([
        next("changes"),
        write(project, "PATCH", { title: "After" }),
      ]);
      return { snapshot: JSON.parse(snapshot), batch: JSON.parse(changes) };
    } finally {
      stream.close();
    }
  });
  expect(events.snapshot.project_name).toBe("stream-test");
  expect(events.batch.project_name).toBe("stream-test");
  expect(events.batch.changes).toContainEqual(
    expect.objectContaining({
      entity_type: "project",
      action: "updated",
      fields: expect.arrayContaining(["title"]),
    }),
  );
  await finish(page, "boot-to-ready");
  const second = await launch(0, false);
  expect(
    await app!.evaluate(({ nativeTheme }) => nativeTheme.themeSource),
  ).toBe("dark");
  const restarted = await ready(second);
  expect(restarted.url).not.toBe(info.url);
  expect(
    await second.evaluate(() => localStorage.getItem("restart-test")),
  ).toBe("saved");
  const prefix = "__ARCREEL_BOOT__:";
  const readBootPids = () =>
    readFileSync(join(profile(), "logs", "desktop.log"), "utf8")
      .split("\n")
      .filter((line) => line.startsWith(prefix))
      .map((line) => JSON.parse(line.slice(prefix.length)))
      .filter((event) => event.stage === "boot")
      .map((event): number => event.pid);
  await expect.poll(() => readBootPids().length, { timeout: 5000 }).toBe(2);
  const pids = readBootPids();
  // On Windows Playwright spawns Electron via cmd.exe; kill the real Electron main PID.
  const mainPid = await app!.evaluate(() => process.pid);
  expect(process.kill(mainPid, "SIGKILL")).toBe(true);
  if (app!.process().pid && app!.process().pid !== mainPid) {
    try {
      app!.process().kill("SIGKILL");
    } catch {
      /* Wrapper may already have exited. */
    }
  }
  app = undefined;
  await expect
    .poll(
      () =>
        pids.filter((pid) => {
          try {
            process.kill(pid, 0);
            return true;
          } catch {
            return false;
          }
        }),
      { timeout: 5000, intervals: [100] },
    )
    .toEqual([]);
});
test("opens the official installer page outside the app when runtime files are missing", async () => {
  const page = await launch(0, false, false, join(root, "missing"));
  await app!.evaluate(({ shell }) => {
    Object.assign(shell, {
      openExternal: async (url: string) =>
        Reflect.set(shell, "lastExternal", url),
    });
  });
  const link = page.getByRole("link", {
    name: /下载安装包|Download Installer/,
  });
  await expect(link).toBeVisible();
  await link.click();
  await expect
    .poll(() =>
      app!.evaluate(({ shell }) => Reflect.get(shell, "lastExternal")),
    )
    .toBe("https://github.com/ArcReel/ArcReel/releases/latest");
  await expect(page.locator("#retry")).toBeEnabled();
  expect(
    await page.evaluate(() => window.__arcreelDesktopInternal.getBootState()),
  ).toMatchObject({
    state: "maintenance",
    failureCause: "missing_runtime",
    failureDetail: "manifest_missing",
  });
  await page.locator("#retry").click();
  await expect(page.locator("#retry")).toBeDisabled();
  await expect(page.locator("#retry")).toHaveText(/\(\d+s\)/);
  await expect(page.locator("#retry")).toBeEnabled({ timeout: 5000 });
  await expect(page.locator("#retry")).toHaveText(/^(重新启动|Restart)$/);
});
test("diagnose invalid data folder and recover on retry", async () => {
  writeFileSync(data(), "unwritable");
  const page = await launch(0);
  await expect(page.locator("#maintenance p")).toHaveText(
    /数据目录|data folder/,
  );
  await expect(page.locator("#maintenance p")).toContainText(
    "ARCREEL_DATA_DIR",
  );
  await expect(page.locator("#folder-path")).toHaveText(data());
  await expect(page.locator("#recovery button:visible")).toHaveCount(1);
  await expect(page.locator("#retry")).toHaveClass("primary");
  await expect(page.locator("#installer")).toBeHidden();
  await expect(
    page.evaluate(() =>
      window.__arcreelDesktopInternal.recoverDataDir("reset"),
    ),
  ).rejects.toThrow("unavailable");
  await page.screenshot({ path: join(output, "env-override.png") });
  if (recordVideo) await page.waitForTimeout(1200);
  await page.locator("#details").click();
  await expect(page.locator("pre")).toContainText("Data directory");
  if (recordVideo) await page.waitForTimeout(800);
  unlinkSync(data());
  await page.locator("#retry").click();
  await ready(page);
  await finish(page, "env-retry");
});

test("saves and reveals a normal download and restarts in a new data folder", async () => {
  const page = await launch(0, false, true);
  const initial = await ready(page);
  const destination = join(root, "storyboard.svg");
  await app!.evaluate(({ session }, path) => {
    session
      .fromPartition("persist:local")
      .once("will-download", (_, item) => item.setSavePath(path));
  }, destination);
  const saved = await page.evaluate(
    () =>
      new Promise<string>((resolve) => {
        setTimeout(() => resolve("timeout"), 12000);
        const unsubscribe = window.arcreelDesktop.fs.onDownloadComplete(
          (path) => {
            unsubscribe();
            resolve(path);
          },
        );
        const link = document.createElement("a");
        link.download = "storyboard.svg";
        link.href = "/logo.svg";
        document.body.appendChild(link);
        link.click();
        link.remove();
      }),
  );
  expect(saved).toBe(destination);
  expect(readFileSync(saved, "utf8")).toContain("<svg");
  await app!.evaluate(({ shell }) => {
    const revealed: string[] = [];
    Object.assign(shell, {
      revealed,
      showItemInFolder: (file: string) => revealed.push(file),
    });
  });
  expect(
    await page.evaluate(
      (file) => window.arcreelDesktop.fs.revealInFileManager(file),
      saved,
    ),
  ).toBe(true);
  expect(
    await app!.evaluate(({ shell }) => Reflect.get(shell, "revealed")),
  ).toEqual([destination]);
  const next = join(root, "新目录");
  mkdirSync(next);
  writeFileSync(join(data(), "old.txt"), "existing");
  const stopping = page.waitForURL(/^file:/, { timeout: 15000 });
  await page.evaluate((path) => {
    void window.arcreelDesktop.fs.changeDataDir(path);
  }, next);
  await stopping;
  const changed = await ready(page);
  expect(changed.dataDir).toBe(next);
  expect(changed.url).not.toBe(initial.url);
  expect(readFileSync(join(data(), "old.txt"), "utf8")).toBe("existing");
  expect(
    JSON.parse(readFileSync(join(profile(), "desktop-config.json"), "utf8"))
      .dataDir,
  ).toBe(next);
});

test("recovers from a bad saved folder without a running sidecar", async () => {
  writeFileSync(data(), "untouched");
  const page = await launch(0, false, true);
  await expect(page.locator("#folder-path")).toHaveText(data());
  await expect(page.locator("#reason")).toHaveText(/指向文件|points to a file/);
  await expect(page.locator("#choose-folder")).toHaveClass("primary");
  await expect(page.locator("#reset-folder")).toBeVisible();
  await expect(page.locator("#retry")).toBeHidden();
  await expect(page.locator("#technical")).toBeHidden();
  await page.locator("#details").click();
  await expect(page.locator("#technical")).toContainText("ENOTDIR");
  await page.locator("#details").click();
  await expect(page.locator("#technical")).toBeHidden();
  const next = join(root, "replacement");
  mkdirSync(next); // The native directory picker returns an existing folder.
  await app!.evaluate(
    ({ dialog }, paths) => {
      Object.assign(dialog, {
        showOpenDialog: async () => ({
          canceled: false,
          filePaths: [paths.shift()],
        }),
      });
    },
    [data(), next],
  );
  await page.locator("#choose-folder").click();
  await expect(page.locator("#folder-error")).not.toBeEmpty();
  await page.locator("#choose-folder").click();
  expect((await ready(page)).dataDir).toBe(next);
  expect(readFileSync(data(), "utf8")).toBe("untouched");
});
