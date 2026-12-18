import {
  app,
  BrowserWindow,
  clipboard,
  dialog,
  ipcMain,
  nativeTheme,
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
import { stat, statfs } from "node:fs/promises";
import { join, resolve, isAbsolute } from "node:path";
import { pathToFileURL } from "node:url";
import {
  LOCAL_APP_ORIGIN,
  LOCAL_APP_SCHEME,
  DESKTOP_CHROME_HEIGHT,
} from "../shared/desktop-bridge";
import {
  channel,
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
const dataDir = resolve(
  env.ARCREEL_DATA_DIR ||
    defaultDataDir(process.platform, app.getPath("home"), env),
);
const logs = join(profile, "logs");
const themePath = join(profile, "theme");
const boundsPath = join(profile, "window.json");
const mac = process.platform === "darwin";
let win: BrowserWindow;
let machine: BootStateMachine;
let quitting = false;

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
    if (quitting) return;
    quitting = true;
    void machine.stop().then(() => app.quit());
  });
  void app.whenReady().then(launch);
}

function palette() {
  const dark = nativeTheme.shouldUseDarkColors;
  return {
    color: dark ? "#0C0D10" : "#ECEEF1",
    symbolColor: dark ? "#ECEEF2" : "#141820",
    height: DESKTOP_CHROME_HEIGHT,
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
    backgroundColor: palette().color,
    ...(mac
      ? ({
          titleBarStyle: "hiddenInset",
          trafficLightPosition: { x: 14, y: 12 },
        } as const)
      : ({ titleBarStyle: "hidden", titleBarOverlay: palette() } as const)),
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
  win.on("close", () =>
    saveWindowState(boundsPath, {
      ...win.getNormalBounds(),
      isMaximized: win.isMaximized(),
    }),
  );
  nativeTheme.on("updated", () => {
    if (win.isDestroyed()) return;
    win.setBackgroundColor(palette().color);
    if (!mac) win.setTitleBarOverlay(palette());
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
      if (snapshot.state === "ready")
        void win.loadURL(LOCAL_APP_ORIGIN + "/").catch(console.error);
      else if (contents.getURL() === statusURL)
        contents.send(BOOT_EVENT, snapshot);
      else if (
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
            loopbackUrl: "http://127.0.0.1:" + machine.snapshot.port,
          },
        } satisfies HostInfo)
      : null;
  });
  handle("versions", async () => ({
    releaseVersion: app.isPackaged
      ? app.getVersion()
      : (machine.snapshot.engineVersion ?? app.getVersion()),
    engineVersion: machine.snapshot.engineVersion ?? null,
  }));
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
  handle("data", async () => {
    const disk = await statfs(dataDir).catch(() => null);
    return {
      path: dataDir,
      freeBytes: disk ? disk.bavail * disk.bsize : null,
      isOneDrive: isOneDrivePath(dataDir, env),
    };
  });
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
