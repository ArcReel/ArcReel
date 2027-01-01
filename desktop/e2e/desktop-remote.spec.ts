import { recordVideo, transcodeRecording } from "./recording";
import { createServer } from "node:http";
import { TargetStore } from "../src/main/target-store";
import {
  _electron,
  test,
  expect,
  type Page,
  type ElectronApplication,
} from "@playwright/test";
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expectSingleHeader } from "./window-chrome";
import { seed, exportDraft, python } from "./draft";

const output = join(
  process.platform === "win32" ? tmpdir() : "/tmp",
  "arcreel-phase4-e2e",
);
const password = "phase4-secret";
test.setTimeout(240000);

async function capture(app: ElectronApplication, page: Page, name: string) {
  mkdirSync(output, { recursive: true });
  await page.bringToFront();
  if (recordVideo) await page.waitForTimeout(800);
  const path = join(output, "phase4-" + name + ".png");
  if (process.platform === "darwin") {
    const win = await app.browserWindow(page);
    expect(await win.evaluate((w) => w.getWindowButtonPosition())).toEqual({
      x: 18,
      y: 19,
    });
  }
  await page.screenshot({ path, animations: "disabled", scale: "css" });
}

const isSwitcher = (page: Page) =>
  page.url().includes("/renderer/workspace.html");

function launchSavedWorkspace(root: string) {
  const env = {
    ...(process.env as Record<string, string>),
    ARCREEL_DESKTOP_USER_DATA_DIR: root,
    ARCREEL_DATA_DIR: join(root, "local"),
    ARCREEL_DESKTOP_ALLOW_MULTI_INSTANCE: "1",
    ARCREEL_DESKTOP_PREFERRED_PORT: "0",
  };
  Reflect.deleteProperty(env, "ELECTRON_RUN_AS_NODE");
  return _electron.launch({ args: ["."], env });
}

async function workspacePage(app: ElectronApplication, previous?: Page) {
  const find = () =>
    app
      .windows()
      .find(
        (page) =>
          page !== previous &&
          !isSwitcher(page) &&
          /^(file|https?|arcreel-app):/.test(page.url()),
      );
  await expect.poll(() => !!find(), { timeout: 12000 }).toBe(true);
  return find()!;
}

async function switcher(app: ElectronApplication) {
  await expect.poll(() => app.windows().some(isSwitcher)).toBe(true);
  return app.windows().find(isSwitcher)!.getByRole("button");
}

async function selectFromSwitcher(
  app: ElectronApplication,
  previous: Page,
  label: string,
) {
  const button = await switcher(app);
  await app.evaluate(({ Menu }, target) => {
    const original = Menu.prototype.popup;
    Menu.prototype.popup = function () {
      Menu.prototype.popup = original;
      const choice =
        target === "manage"
          ? this.items.at(-1)
          : this.items.find((i) => i.label === target);
      choice!.click();
    };
  }, label);
  await button.click();
  return workspacePage(app, previous);
}

async function returnToLocal(app: ElectronApplication, page: Page) {
  const host = await app.browserWindow(page);
  await host.evaluate((win) => {
    win.focus();
    win.webContents.focus();
    win.webContents.sendInputEvent({
      type: "keyDown",
      keyCode: "L",
      modifiers: [
        "shift",
        process.platform === "darwin" ? "meta" : "control",
      ],
    });
  });
}

async function movie(windows: Page[]) {
  const paths = await Promise.all(windows.map((page) => page.video()!.path()));
  transcodeRecording(paths, join(output, "phase4-remote-flow.mp4"));
}

test("local startup, authenticated remote workspace, direct export and offline recovery", async () => {
  const root = mkdtempSync(join(tmpdir(), "ArcReelRemote-"));
  const data = join(root, "server");
  const profile = join(root, "profile");
  const drafts = join(root, "drafts");
  mkdirSync(drafts);
  const instance = (...args: string[]) =>
    execFileSync(
      python,
      ["scripts/local_instance.py", ...args, "--data-dir", data],
      { cwd: "..", encoding: "utf8" },
    );
  let running = false;
  let electron: ElectronApplication | undefined;
  try {
    const { base_url: origin, log_file: log } = JSON.parse(
      instance("start", "--skip-build", "--auth", "--password", password),
    );
    running = true;
    const env = {
      ...(process.env as Record<string, string>),
      ARCREEL_DESKTOP_USER_DATA_DIR: profile,
      ARCREEL_DATA_DIR: join(root, "local"),
      ARCREEL_DESKTOP_ALLOW_MULTI_INSTANCE: "1",
      ARCREEL_DESKTOP_PREFERRED_PORT: "0",
    };
    Reflect.deleteProperty(env, "ELECTRON_RUN_AS_NODE");
    const app = (electron = await _electron.launch({
      args: ["."],
      env,
      recordVideo: recordVideo ? { dir: root, size: { width: 1400, height: 900 } } : undefined,
    }));
    const partition = (name: string) =>
      app.evaluate(
        ({ BrowserWindow, session }, id) =>
          BrowserWindow.getAllWindows().length === 1 &&
          BrowserWindow.getAllWindows()[0].webContents.session ===
            session.fromPartition("persist:" + id),
        name,
      );
    const local = await app.firstWindow();
    await local.waitForURL(/^arcreel-app:\/\/local\//, {
      timeout: 90000,
      waitUntil: "domcontentloaded",
    });
    expect(await partition("local")).toBe(true);
    const loopback = await local.evaluate(() => {
      localStorage.setItem("i18nextLng", "zh");
      localStorage.setItem("local-marker", "preserved");
      return window.arcreelDesktop.target.loopbackUrl;
    });
    expect(
      (
        await local.request.post(loopback + "/api/v1/onboarding/seen", {
          data: {},
        })
      ).ok(),
    ).toBe(true);
    const boot = readFileSync(join(profile, "logs/desktop.log"), "utf8")
      .split("\n")
      .find(
        (line) =>
          line.startsWith("__ARCREEL_BOOT__:") && line.includes('"boot"'),
      )!;
    const { pid } = JSON.parse(boot.slice("__ARCREEL_BOOT__:".length));
    expect(process.kill(pid, 0)).toBe(true);
    await local.reload({ waitUntil: "domcontentloaded" });
    await local.getByTestId("lobby-account").click();
    await local.getByText("管理连接…").click();
    await local.getByLabel("连接名称").fill("远山工作室");
    await local.getByLabel("远程实例地址").fill(origin);
    await local.getByText("测试连接").click();
    await expect(local.getByText("连接成功 · 需要登录")).toBeVisible();
    await expectSingleHeader(local);
    await capture(app, local, "settings-connections");
    await local.getByText("连接并切换").click();
    const page = await workspacePage(app, local);
    page.setDefaultTimeout(12000);
    await page.waitForURL(/\/login/, { waitUntil: "domcontentloaded" });
    await page.evaluate(() => localStorage.setItem("i18nextLng", "zh"));
    await page.reload({ waitUntil: "domcontentloaded" });
    await expect(page.locator("#login-username")).toBeVisible();
    expect(() => process.kill(pid, 0)).toThrow();
    const id = await page.evaluate(() => window.arcreelDesktop.target.id);
    expect(await partition("remote-" + id)).toBe(true);
    expect(
      await page.evaluate(() => localStorage.getItem("local-marker")),
    ).toBeNull();
    await expect(page.locator("[data-desktop-drag]")).toHaveCSS(
      "height",
      "50px",
    );
    await expect(page.locator("header[data-desktop-drag]")).toHaveCount(0);
    await expect(await switcher(app)).toHaveAccessibleName(/远山工作室/);
    await capture(app, page, "remote-login");
    const requests = readFileSync(log, "utf8");
    expect(requests).toContain("/api/v1/auth/status");
    expect(requests).not.toContain("/api/v1/system/version");
    const auth = await page.request.post(origin + "/api/v1/auth/token", {
      form: { username: "admin", password },
    });
    const { access_token } = await auth.json();
    expect(access_token).toBeTruthy();
    const { timeline } = await seed(
      page,
      join(data, "data"),
      origin,
      access_token,
    );
    await page.locator("#login-username").fill("admin");
    await page.locator("#login-password").fill(password);
    await page.locator("#login-password").press("Enter");
    await expect(
      page.getByTestId("lobby-topbar").getByText("远山工作室"),
    ).toBeVisible({ timeout: 15000 });
    await expectSingleHeader(page);
    await page.getByTestId("lobby-account").click();
    await expect(page.getByText("切回本机")).toBeVisible();
    await capture(app, page, "remote-lobby");
    await page.keyboard.press("Escape");
    expect(
      await page.evaluate(async () => {
        const h = window.arcreelDesktop;
        const attempts = await Promise.allSettled([
          h.fs.getDataDirInfo(),
          h.fs.changeDataDir("/"),
          h.settings.getKeepAwakeEnabled(),
          h.settings.setKeepAwakeEnabled(true),
          h.diagnostics.openLogsDir(),
          h.diagnostics.exportBundle(),
        ]);
        return {
          mode: h.mode,
          caps: h.capabilities,
          engine: (await h.app.getVersions()).engineVersion,
          denied: attempts.every(
            (item) =>
              item.status === "rejected" &&
              String(item.reason).includes("Local workspace only"),
          ),
        };
      }),
    ).toMatchObject({
      mode: "remote",
      engine: null,
      denied: true,
      caps: {
        keepAwake: false,
        localDataDir: false,
        localDiagnostics: false,
        externalAgentLoopback: false,
      },
    });
    const go = (path: string) =>
      page.evaluate((value) => {
        history.pushState(null, "", value);
        dispatchEvent(new PopStateEvent("popstate"));
      }, path);
    await go("/app/settings?section=external-agent");
    await page.getByText("手动配置", { exact: true }).click();
    await expect(page.locator("code").first()).toHaveText(origin + "/mcp");
    await app.evaluate(({ shell }) => {
      const opened: string[] = [];
      Object.assign(shell, {
        opened,
        openExternal: async (url: string) => opened.push(url),
      });
    });
    await page.evaluate(() => {
      window.open("https://example.org/open");
      location.href = "https://example.org/leave";
    });
    await expect
      .poll(() => app.evaluate(({ shell }) => Reflect.get(shell, "opened")))
      .toEqual(["https://example.org/open", "https://example.org/leave"]);
    expect(page.url()).toContain(origin);
    expect(app.windows().filter((p) => !isSwitcher(p))).toHaveLength(1);
    await go("/app/studio/phase3/episodes/1/edit?tl=" + timeline);
    await exportDraft(page, app, drafts);
    if (recordVideo) await page.waitForTimeout(700);
    instance("stop");
    running = false;
    await page.reload({ waitUntil: "commit" }).catch(() => {});
    await expect(page.locator("#remote-error")).toBeVisible({ timeout: 10000 });
    await expect(page.locator("#address")).toHaveText(origin);
    for (const selector of ["#reconnect", "#edit", "#local"])
      await expect(page.locator(selector)).toBeVisible();
    expect(await page.evaluate(() => !!window.arcreelDesktop)).toBe(false);
    await expect(page.locator("#cause")).toContainText("ERR_");
    await capture(app, page, "connection-error");
    await page.locator("#reconnect").click();
    await expect(page.locator("#cause")).not.toContainText("ERR_");
    await expect(page.locator("#reconnect")).toBeEnabled();
    await page.locator("#edit").click();
    await expect(page.locator("input")).toHaveValue(origin);
    await page.locator("input").fill(origin + "/studio");
    await page.locator("#save").click();
    await expect(page.locator("#address")).toHaveText(origin + "/studio");
    const back = app.waitForEvent("window");
    await page.locator("#local").click();
    const restored = await back;
    await restored.waitForURL(/^arcreel-app:\/\/local\//, {
      timeout: 90000,
      waitUntil: "domcontentloaded",
    });
    await expect(restored.getByTestId("lobby-topbar")).toBeVisible();
    expect(await partition("local")).toBe(true);
    expect(
      await restored.evaluate(() => [
        window.arcreelDesktop.mode,
        localStorage.getItem("local-marker"),
      ]),
    ).toEqual(["local", "preserved"]);
    if (recordVideo) await restored.waitForTimeout(1000);
    await app.close();
    electron = undefined;
    if (recordVideo) await movie([local, page, restored]);
  } catch (error) {
    for (const page of electron?.windows() ?? [])
      console.error(
        page.url(),
        (
          await page
            .locator("body")
            .innerText({ timeout: 1500 })
            .catch(() => "")
        ).slice(-700),
      );
    throw error;
  } finally {
    await electron?.close();
    if (running) instance("stop");
    rmSync(root, { recursive: true, force: true, maxRetries: 5 });
  }
});

test("offline startup and native menu recovery with legacy servers and isolated same-origin accounts", async () => {
  const root = mkdtempSync(join(tmpdir(), "ArcReelLegacy-"));
  const server = createServer((req, res) => {
    if (req.url?.endsWith("/health"))
      res.end('{"status":"ok","version":"0.40.0"}');
    else if (req.url?.endsWith("/api/v1/auth/status")) res.writeHead(404).end();
    else if (req.url === "/redirect")
      res.writeHead(302, { Location: "https://example.org/redirect" }).end();
    else
      res
        .writeHead(200, {
          "Content-Type": "text/html",
          "Content-Security-Policy": "default-src 'none'",
        })
        .end("<main>Legacy workspace</main>");
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  let app: ElectronApplication | undefined;
  try {
    const address = server.address();
    if (!address || typeof address === "string")
      throw Error("Missing legacy server");
    const origin = "http://127.0.0.1:" + address.port;
    const store = new TargetStore(root);
    store.upsertAndActivate({ label: "A", baseUrl: origin + "/a" });
    store.upsertAndActivate({ label: "B", baseUrl: origin + "/b" });
    store.upsertAndActivate({
      label: "Offline",
      baseUrl: "http://127.0.0.1:1",
    });
    app = await launchSavedWorkspace(root);
    const offline = await workspacePage(app);
    await expect(offline.locator("#workspace")).toHaveText("Offline");
    const status = await offline.evaluate(() =>
      window.__arcreelDesktopInternal.getBootState(),
    );
    expect(status).toMatchObject({ mode: "remote-error" });
    expect(status).not.toHaveProperty("dataDir");
    expect(status).not.toHaveProperty("dataDirSource");
    const select = async (index: number, expected: number) => {
      const previous = await workspacePage(app!);
      const checked = await app!.evaluate(({ Menu }, choice) => {
        const options = Menu.getApplicationMenu()!.items.find(
          (item) => item.label === "Workspace" || item.label === "工作区",
        )!.submenu!.items;
        const selected = options.findIndex((item) => item.checked);
        options[choice].click();
        return selected;
      }, index);
      expect(checked).toBe(expected);
      return workspacePage(app!, previous);
    };
    const a = await select(1, 3);
    await expect(a.locator("main")).toHaveText("Legacy workspace");
    expect((await a.locator("main").boundingBox())!.y).toBeGreaterThanOrEqual(
      50,
    );
    await a.evaluate(() => localStorage.setItem("account", "A"));
    await expect(await switcher(app)).toHaveAccessibleName(/0\.40\.0/);
    // A host shortcut must respect a dirty page even if it consumes key events.
    await a.evaluate(() =>
      window.addEventListener("beforeunload", (e) => e.preventDefault(), {
        once: true,
      }),
    );
    await app.evaluate(({ dialog }) => {
      const original = dialog.showMessageBox;
      Object.assign(dialog, {
        showMessageBox: async () => {
          dialog.showMessageBox = original;
          Reflect.set(dialog, "cancelledSwitch", true);
          return { response: 0 };
        },
      });
    });
    await returnToLocal(app, a);
    await expect
      .poll(() =>
        app!.evaluate(({ dialog }) => Reflect.get(dialog, "cancelledSwitch")),
      )
      .toBe(true);
    expect(await a.evaluate(() => localStorage.getItem("account"))).toBe("A");
    const b = await selectFromSwitcher(app, a, "B");
    await expect(b.locator("main")).toHaveText("Legacy workspace");
    expect(await b.evaluate(() => localStorage.getItem("account"))).toBeNull();
    await app.evaluate(({ shell }) => {
      Object.assign(shell, {
        openExternal: async (url: string) => {
          Reflect.set(shell, "lastExternal", url);
        },
      });
    });
    await b.evaluate(() => {
      location.href = "/redirect";
    });
    await expect
      .poll(() =>
        app!.evaluate(({ shell }) => Reflect.get(shell, "lastExternal")),
      )
      .toBe("https://example.org/redirect");
    expect(b.url()).toBe(origin + "/b");
    // Main-initiated loads bypass will-navigate. Even then the preload must withhold both bridges.
    await b.goto(origin.replace("127.0.0.1", "localhost") + "/other");
    expect(
      await b.evaluate(
        () =>
          "arcreelDesktop" in window || "__arcreelDesktopInternal" in window,
      ),
    ).toBe(false);
    const again = await select(1, 2);
    await expect(again.locator("main")).toHaveText("Legacy workspace");
    expect(await again.evaluate(() => localStorage.getItem("account"))).toBe(
      "A",
    );
    // A nonresponsive workspace cannot hold the native switcher hostage.
    await (await app.browserWindow(again)).evaluate((win) => {
      win.webContents.executeJavaScriptInIsolatedWorld = () => new Promise(() => {});
    });
    await app.evaluate(({ dialog }) => {
      const original = dialog.showMessageBox;
      Object.assign(dialog, {
        showMessageBox: async () => {
          dialog.showMessageBox = original;
          return { response: 1 };
        },
      });
    });
    const local = await selectFromSwitcher(app, again, "manage");
    await local.waitForURL(/^arcreel-app:\/\/local\//, {
      waitUntil: "domcontentloaded",
      timeout: 90000,
    });
    await expect(local.locator("#desktop-connections")).toBeVisible({
      timeout: 15000,
    });
    expect(app.windows().some(isSwitcher)).toBe(false);
    expect(new TargetStore(root).getActive()).toEqual({ kind: "local" });

    const legacy = await select(1, 0);
    await legacy.evaluate(() =>
      window.addEventListener("keydown", (e) => e.preventDefault()),
    );
    await returnToLocal(app, legacy);
    await expect
      .poll(() => new TargetStore(root).getActive())
      .toEqual({ kind: "local" });
  } finally {
    await app?.close();
    server.closeAllConnections();
    server.close();
    rmSync(root, { recursive: true, force: true, maxRetries: 5 });
  }
});

test("reconnects after recovery and isolates draft approvals when editing the address", async () => {
  const root = mkdtempSync(join(tmpdir(), "ArcReelApprovals-"));
  const drafts = join(root, "drafts");
  mkdirSync(drafts);
  let online = false;
  let downloads = 0;
  const downloadUrl =
    "/api/v1/projects/demo/edit-timelines/1/jianying-draft/download";
  const server = createServer((req, res) => {
    if (req.url?.endsWith("/health"))
      return res.end(
        JSON.stringify({ status: online ? "ok" : "offline", version: "1.2.0" }),
      );
    if (req.url?.endsWith("/api/v1/auth/status"))
      return res.end('{"enabled":false}');
    if (req.url === downloadUrl) {
      downloads++;
      return res.writeHead(404).end();
    }
    if (!online) return res.destroy();
    res
      .writeHead(200, { "Content-Type": "text/html" })
      .end("<main>" + req.url + "</main>");
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  let app: ElectronApplication | undefined;
  try {
    const address = server.address();
    if (!address || typeof address === "string") throw Error("No listener");
    const origin = "http://127.0.0.1:" + address.port;
    const store = new TargetStore(root);
    store.upsertAndActivate({ label: "Studio", baseUrl: origin + "/first" });
    app = await launchSavedWorkspace(root);
    const page = await workspacePage(app);
    await expect(page.locator("#remote-error")).toBeVisible();
    online = true;
    await page.locator("#reconnect").click();
    await expect(page.locator("main")).toHaveText("/first");
    await app.evaluate(({ dialog }, dir) => {
      Object.assign(dialog, {
        showOpenDialog: async () => ({ canceled: false, filePaths: [dir] }),
        showMessageBox: async () => ({ response: 0 }),
      });
    }, drafts);
    expect(
      await page.evaluate(() => window.arcreelDesktop.fs.pickDirectory()),
    ).toBe(drafts);
    const install = () =>
      page.evaluate(
        (params) => window.arcreelDesktop.export.installJianyingDraft(params),
        { draftRootDir: drafts, downloadUrl },
      );
    await expect(install()).rejects.toThrow("Download failed (404)");
    expect(downloads).toBe(1);
    online = false;
    await page.reload({ waitUntil: "commit" }).catch(() => {});
    await expect(page.locator("#remote-error")).toBeVisible();
    online = true;
    await page.locator("#edit").click();
    await page.locator("input").fill(origin + "/second");
    await page.locator("#save").click();
    await expect(page.locator("main")).toHaveText("/second");
    await expect(install()).rejects.toThrow("Unapproved draft root directory");
    expect(downloads).toBe(1);
  } finally {
    server.close();
    server.closeAllConnections();
    await app?.close();
    rmSync(root, { recursive: true, force: true, maxRetries: 5 });
  }
});
