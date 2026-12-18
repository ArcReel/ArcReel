import { createRequire } from "node:module";
import { ConfigStore } from "./config-store";
import { ActivityMonitor, type Notice } from "./activity-monitor";
import { DesktopUpdater } from "./updater";
import { detectJianyingDraftDir, installJianyingDraft } from "./jianying";
import { diagnosticsBundle } from "./diagnostics";
import {
  app,
  BrowserWindow,
  clipboard,
  dialog,
  ipcMain,
  nativeTheme,
  Notification,
  powerSaveBlocker,
  protocol,
  screen,
  session,
  shell,
  type IpcMainEvent,
  type IpcMainInvokeEvent,
} from "electron";
import {
  appendFileSync,
  mkdirSync,
  readFileSync,
  writeFileSync,
} from "node:fs";
import { stat, statfs, writeFile } from "node:fs/promises";
import { join, resolve, isAbsolute } from "node:path";
import { pathToFileURL } from "node:url";
import {
  LOCAL_APP_ORIGIN,
  LOCAL_APP_SCHEME,
  WINDOWS_OVERLAY_HEIGHT,
} from "../shared/desktop-bridge";
import {
  channel,
  UPDATE_EVENT,
  NAVIGATE_EVENT,
  DOWNLOAD_EVENT,
  HOST_INFO,
  BOOT_EVENT,
  type Commands,
  type HostInfo,
} from "../shared/ipc-channels";
import { BootStateMachine } from "./boot-state-machine";
import { localProxy, trustedLocalURL } from "./local-proxy";
import { defaultDataDir, isOneDrivePath } from "./paths";
import { preflight } from "./preflight";
import { locateRuntime, type Runtime } from "./runtime-locator";
import { spawnSidecar } from "./sidecar-manager";
import {
  getChromeInsets,
  minimum,
  restoreWindowState,
  saveWindowState,
} from "./window-state";

protocol.registerSchemesAsPrivileged([
  {
    scheme: LOCAL_APP_SCHEME,
    privileges: {
      standard: true,
      secure: true,
      supportFetchAPI: true,
      stream: true,
      corsEnabled: true,
    },
  },
]);
const env = process.env;
const profile = resolve(
  env.ARCREEL_DESKTOP_USER_DATA_DIR ||
    join(app.getPath("appData"), "ArcReel Desktop"),
);
mkdirSync(profile, { recursive: true });
app.setPath("userData", profile);
app.setPath("sessionData", profile);
const statusURL = pathToFileURL(
  join(import.meta.dirname, "../renderer/index.html"),
).href;
const config = new ConfigStore(profile);
let dataDir = resolve(
  env.ARCREEL_DATA_DIR ||
    config.dataDir ||
    defaultDataDir(process.platform, app.getPath("home"), env),
);
const logs = join(profile, "logs");
const themePath = join(profile, "theme");
const boundsPath = join(profile, "window.json");
const mac = process.platform === "darwin";
let win: BrowserWindow;
let machine: BootStateMachine;
let quitting = false;
let confirming = false;
let updater: DesktopUpdater;
const loopback = () => "http://127.0.0.1:" + machine.snapshot.port;
const zh = () => app.getLocale().startsWith("zh");
const activity = new ActivityMonitor({
  mode: "local",
  enabled: () => config.keepAwakeEnabled,
  blocker: powerSaveBlocker,
  background: () =>
    !win.isDestroyed() && (!win.isFocused() || win.isMinimized()),
  notify,
});

function send(event: string, value: unknown) {
  if (!win.isDestroyed() && trustedLocalURL(win.webContents.getURL()))
    win.webContents.send(event, value);
}
function notify({ kind, path }: Notice) {
  if (!Notification.isSupported()) return;
  const messages = {
    succeeded: ["任务已完成", "Tasks completed"],
    failed: ["任务失败", "Tasks failed"],
    approval: ["Agent 等待审批", "Agent needs approval"],
    question: ["Agent 等待回答", "Agent has a question"],
  };
  const notice = new Notification({
    title: "ArcReel",
    body: messages[kind][zh() ? 0 : 1],
  });
  notice.on("click", () => {
    if (win.isDestroyed()) return;
    if (win.isMinimized()) win.restore();
    win.show();
    win.focus();
    send(NAVIGATE_EVENT, path);
  });
  notice.show();
}

async function shutdown() {
  quitting = true;
  activity.stop();
  await machine.stop();
}

async function requestQuit() {
  if (quitting || confirming) return;
  confirming = true;
  try {
    await activity.refresh();
    if (activity.hasActiveWork() && !win.isDestroyed()) {
      const answer = await dialog.showMessageBox(win, {
        type: "warning",
        message: zh()
          ? "仍有任务或 Agent 会话正在进行，确定退出？"
          : "Tasks or agent sessions are active. Quit anyway?",
        buttons: zh() ? ["取消", "退出"] : ["Cancel", "Quit"],
        defaultId: 0,
        cancelId: 0,
      });
      if (answer.response !== 1) return;
    }
    await shutdown();
    app.quit();
  } finally {
    confirming = false;
  }
}

if (
  env.ARCREEL_DESKTOP_ALLOW_MULTI_INSTANCE !== "1" &&
  !app.requestSingleInstanceLock()
) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (!win || win.isDestroyed()) return;
    if (win.isMinimized()) win.restore();
    win.show();
    win.focus();
  });
  app.on("window-all-closed", () => app.quit());
  app.on("before-quit", (event) => {
    if (!machine || machine.snapshot.state === "stopped") return;
    event.preventDefault();
    void requestQuit();
  });
  void app.whenReady().then(launch);
}

function canvasColor() {
  return nativeTheme.shouldUseDarkColors ? "#0C0D10" : "#ECEEF1";
}

function titleBarOverlay() {
  const dark = nativeTheme.shouldUseDarkColors;
  return {
    color: "#00000000",
    symbolColor: dark ? "#ECEEF2" : "#141820",
    height: WINDOWS_OVERLAY_HEIGHT,
  };
}
function isTheme(value: string): value is Electron.NativeTheme["themeSource"] {
  return ["dark", "light", "system"].includes(value);
}
async function openExternal(value: string) {
  const url = new URL(value);
  if (!["http:", "https:"].includes(url.protocol))
    throw Error("Only web links are supported");
  await shell.openExternal(url.href);
}

async function launch() {
  mkdirSync(logs, { recursive: true });
  try {
    const stored = readFileSync(themePath, "utf8");
    if (isTheme(stored)) nativeTheme.themeSource = stored;
  } catch {
    /* Use system appearance on first launch. */
  }
  const local = session.fromPartition("persist:local");
  local.protocol.handle(LOCAL_APP_SCHEME, (request) =>
    localProxy(request, machine.snapshot.port),
  );
  const { isMaximized, ...bounds } = restoreWindowState(boundsPath, [
    screen.getPrimaryDisplay().workArea,
    ...screen.getAllDisplays().map((d) => d.workArea),
  ]);
  win = new BrowserWindow({
    ...bounds,
    minWidth: minimum.width,
    minHeight: minimum.height,
    backgroundColor: canvasColor(),
    ...(mac
      ? ({
          titleBarStyle: "hiddenInset",
          trafficLightPosition: { x: 18, y: 19 },
        } as const)
      : ({ titleBarStyle: "hidden", titleBarOverlay: titleBarOverlay() } as const)),
    autoHideMenuBar: true,
    webPreferences: {
      session: local,
      preload: join(import.meta.dirname, "../preload/index.cjs"),
      sandbox: true,
      contextIsolation: true,
      nodeIntegration: false,
      webSecurity: true,
    },
  });
  if (isMaximized) win.maximize();
  win.on("close", (event) => {
    if (!quitting && machine) {
      event.preventDefault();
      void requestQuit();
    }
  });
  win.on("close", () =>
    saveWindowState(boundsPath, {
      ...win.getNormalBounds(),
      isMaximized: win.isMaximized(),
    }),
  );
  nativeTheme.on("updated", () => {
    if (win.isDestroyed()) return;
    win.setBackgroundColor(canvasColor());
    if (!mac) win.setTitleBarOverlay(titleBarOverlay());
  });
  const contents = win.webContents;
  contents.on("will-navigate", (event) => {
    if (!trustedLocalURL(event.url)) event.preventDefault();
  });
  contents.on("will-redirect", (event) => {
    if (!trustedLocalURL(event.url)) event.preventDefault();
  });
  contents.setWindowOpenHandler(({ url }) => {
    if (/^https?:/i.test(url)) void openExternal(url).catch(console.error);
    return { action: "deny" };
  });
  local.on("will-download", (_, item, source) => {
    if (source !== contents || !trustedLocalURL(contents.getURL())) return;
    item.once("done", (_, state) => {
      if (state === "completed") send(DOWNLOAD_EVENT, item.getSavePath());
    });
  });
  updater = new DesktopUpdater(
    (state) => send(UPDATE_EVENT, state),
    app.isPackaged
      ? createRequire(import.meta.url)("electron-updater").autoUpdater
      : undefined,
    app.isPackaged ? undefined : env.ARCREEL_DESKTOP_TEST_UPDATE,
  );
  void updater.check();
  if (app.isPackaged)
    setInterval(() => void updater.check(), 6 * 60 * 60 * 1000).unref();
  let runtime: Runtime;
  machine = new BootStateMachine({
    preflight() {
      runtime = locateRuntime(
        resolve(app.getAppPath(), ".."),
        process.resourcesPath,
        env.ARCREEL_DESKTOP_RUNTIME_DIR,
        app.isPackaged,
      );
      const result = preflight(runtime, dataDir, env);
      for (const message of [...result.warnings, result.hardFailure])
        if (message) appendFileSync(join(logs, "desktop.log"), message + "\n");
      return result;
    },
    spawn: (report) => spawnSidecar(runtime, dataDir, logs, report),
    publish(snapshot) {
      if (quitting || win.isDestroyed()) return;
      if (snapshot.state === "ready") activity.start(loopback());
      else activity.stop();
      if (snapshot.state === "ready")
        void win.loadURL(LOCAL_APP_ORIGIN + "/").catch(console.error);
      else if (contents.getURL() === statusURL)
        contents.send(BOOT_EVENT, snapshot);
      else if (
        snapshot.state === "stopping" ||
        snapshot.state === "retrying" ||
        snapshot.state === "maintenance"
      )
        void win.loadURL(statusURL).catch(console.error);
    },
  });
  registerIPC();
  await win.loadURL(statusURL);
  if (!quitting) await machine.start();
}

function registerIPC() {
  function allowed(
    event: IpcMainEvent | IpcMainInvokeEvent,
    scope: "status" | "app" | "both",
  ) {
    const frame = event.senderFrame;
    if (
      !frame ||
      win.isDestroyed() ||
      event.sender !== win.webContents ||
      frame !== win.webContents.mainFrame
    )
      return false;
    return (
      (scope !== "app" && frame.url === statusURL) ||
      (scope !== "status" &&
        trustedLocalURL(frame.url) &&
        machine.snapshot.state === "ready")
    );
  }
  function handle<K extends keyof Commands>(
    key: K,
    fn: Commands[K],
    scope: "status" | "app" | "both" = "app",
  ) {
    ipcMain.handle(channel(key), (event, ...args) => {
      if (!allowed(event, scope)) throw Error("Untrusted sender");
      return Reflect.apply(fn, null, args);
    });
  }
  ipcMain.on(HOST_INFO, (event) => {
    event.returnValue = allowed(event, "app")
      ? ({
          os: mac ? "darwin" : "win32",
          insets: getChromeInsets(process.platform),
          target: {
            id: "local",
            label: "ArcReel",
            baseUrl: null,
            loopbackUrl: loopback(),
          },
        } satisfies HostInfo)
      : null;
  });
  const versions = () => ({
    releaseVersion: app.isPackaged
      ? app.getVersion()
      : (machine.snapshot.engineVersion ?? app.getVersion()),
    engineVersion: machine.snapshot.engineVersion ?? null,
  });
  handle("versions", async () => versions());
  handle("getUpdateState", async () => updater.state);
  handle("checkForUpdates", () => updater.check());
  handle("restartToUpdate", async () => {
    if (!activity.hasActiveWork()) await activity.refresh();
    return updater.restart(
      activity.hasActiveWork() || confirming || quitting,
      shutdown,
    );
  });
  handle("getKeepAwakeEnabled", async () => config.keepAwakeEnabled);
  handle("setKeepAwakeEnabled", async (enabled) => {
    config.setKeepAwakeEnabled(enabled);
    activity.syncPower();
  });
  handle("changeDataDir", async (path) => {
    try {
      await activity.refresh();
      if (
        quitting ||
        confirming ||
        machine.snapshot.state !== "ready" ||
        activity.hasActiveWork()
      )
        return { ok: false, error: "busy" };
      config.changeDataDir(path);
      dataDir = path;
      await machine.restart();
      return { ok: true };
    } catch (error) {
      return { ok: false, error: String(error) };
    }
  });
  handle("detectJianyingDraftDir", async () =>
    detectJianyingDraftDir(process.platform, app.getPath("home"), env),
  );
  handle("installJianyingDraft", (params) =>
    installJianyingDraft(params, loopback()),
  );
  handle("exportBundle", async () => {
    try {
      const { filePath, canceled } = await dialog.showSaveDialog(win, {
        defaultPath: "arcreel-desktop-diagnostics-" + Date.now() + ".zip",
        filters: [{ name: "ZIP", extensions: ["zip"] }],
      });
      if (canceled || !filePath) return { savedPath: null };
      const bytes = await diagnosticsBundle({
        snapshot: machine.snapshot,
        home: app.getPath("home"),
        log: join(logs, "desktop.log"),
        releaseVersion: versions().releaseVersion,
        data: await dataInfo(),
      });
      await writeFile(filePath, bytes);
      return { savedPath: filePath };
    } catch (error) {
      return { savedPath: null, error: String(error) };
    }
  });
  handle("external", openExternal);
  handle("theme", (preference) => {
    if (!isTheme(preference)) return;
    nativeTheme.themeSource = preference;
    writeFileSync(themePath, preference);
  });
  handle("directory", async (opts) => {
    const answer = await dialog.showOpenDialog(win, {
      title: opts?.title,
      defaultPath: opts?.defaultPath,
      properties: ["openDirectory", "createDirectory"],
    });
    return answer.canceled ? null : (answer.filePaths[0] ?? null);
  });
  handle("reveal", async (path) => {
    if (!isAbsolute(path) || !(await stat(path).catch(() => null)))
      return false;
    shell.showItemInFolder(path);
    return true;
  });
  handle("open", async (path) => {
    if (
      !isAbsolute(path) ||
      !(await stat(path).catch(() => null))?.isDirectory()
    )
      return false;
    return (await shell.openPath(path)) === "";
  });
  async function dataInfo() {
    const disk = await statfs(dataDir).catch(() => null);
    return {
      path: dataDir,
      freeBytes: disk ? disk.bavail * disk.bsize : null,
      isOneDrive: isOneDrivePath(dataDir, env),
    };
  }
  handle("data", dataInfo);
  handle(
    "logs",
    async () => {
      await shell.openPath(logs);
    },
    "both",
  );
  handle("state", async () => machine.snapshot, "status");
  handle(
    "retry",
    async () => {
      if (machine.snapshot.state === "maintenance") await machine.retry();
    },
    "status",
  );
  handle(
    "copy",
    async () => clipboard.writeText(JSON.stringify(machine.snapshot, null, 2)),
    "status",
  );
}
