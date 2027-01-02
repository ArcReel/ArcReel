import { createRequire } from "node:module";
import { TargetStore, normalizeRemoteUrl } from "./target-store";
import { probeRemote } from "./remote-probe";
import { installMenu } from "./menu";
import { attachWorkspaceSwitcher } from "./workspace-switcher";
import { BootTelemetry, sendTelemetry } from "./telemetry";
import { ConfigStore } from "./config-store";
import { ActivityMonitor, type Notice } from "./activity-monitor";
import { DesktopUpdater } from "./updater";
import { detectJianyingDraftDir, installJianyingDraft } from "./jianying";
import { diagnosticsBundle, redact } from "./diagnostics";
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
  createLocalCapabilities,
  createRemoteCapabilities,
  probeErrors,
  type RemoteError,
  type StatusSnapshot,
  type RemoteProbeResult,
  type SavedConnection,
  LOCAL_APP_SCHEME,
  WINDOWS_OVERLAY_HEIGHT,
} from "../shared/desktop-bridge";
import {
  channel,
  UPDATE_EVENT,
  NAVIGATE_EVENT,
  DOWNLOAD_EVENT,
  HOST_INFO,
  STATUS_INFO,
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
const defaultDir = defaultDataDir(process.platform, app.getPath("home"), env);
const dataDirSource = (): "env" | "config" | "default" =>
  env.ARCREEL_DATA_DIR ? "env" : config.dataDir ? "config" : "default";
let dataDir = resolve(env.ARCREEL_DATA_DIR || config.dataDir || defaultDir);
const logs = join(profile, "logs");
const themePath = join(profile, "theme");
const boundsPath = join(profile, "window.json");
const mac = process.platform === "darwin";
let win: BrowserWindow;
let loadingStatusFor: BrowserWindow | undefined;
let machine: BootStateMachine;
const targets = new TargetStore(profile);
const active = targets.getActive();
let remote =
  active.kind === "remote"
    ? targets.list().find((c) => c.id === active.id)
    : undefined;
let remoteError: RemoteError | undefined;
let setLegacyVersion: ReturnType<typeof attachWorkspaceSwitcher> | undefined;
let workspaceMenu: ReturnType<typeof installMenu>;
let localLanding = "/";
let switching = false;
let quitting = false;
const trustedTargetOrigin = () =>
  remote ? new URL(remote.baseUrl).origin : LOCAL_APP_ORIGIN;
function trustedURL(value: string) {
  if (!remote) return trustedLocalURL(value);
  const url = URL.parse(value);
  return (
    !!url &&
    ["http:", "https:"].includes(url.protocol) &&
    url.origin === trustedTargetOrigin()
  );
}
let confirming = false;
let updater: DesktopUpdater;
const loopback = () => "http://127.0.0.1:" + machine.snapshot.port;
const zh = () => app.getLocale().startsWith("zh");
function monitor() {
  return new ActivityMonitor({
    mode: remote ? "remote" : "local",
    enabled: () => config.keepAwakeEnabled,
    blocker: powerSaveBlocker,
    background: () =>
      !win.isDestroyed() && (!win.isFocused() || win.isMinimized()),
    notify,
  });
}
let activity = monitor();

function send(event: string, value: unknown) {
  if (
    win &&
    !win.isDestroyed() &&
    trustedURL(win.webContents.getURL()) &&
    win.webContents.mainFrame.origin === trustedTargetOrigin()
  )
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
  const owner = win;
  const notice = new Notification({
    title: "ArcReel",
    body: messages[kind][zh() ? 0 : 1],
  });
  notice.on("click", () => {
    if (owner !== win || win.isDestroyed()) return;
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

async function confirmActiveWork(switchTarget: boolean) {
  await activity.refresh();
  if (!activity.hasActiveWork() || win.isDestroyed()) return true;
  const action = switchTarget
    ? zh()
      ? "切换"
      : "Switch"
    : zh()
      ? "退出"
      : "Quit";
  const answer = await dialog.showMessageBox(win, {
    type: "warning",
    message: switchTarget
      ? zh()
        ? "仍有任务或 Agent 会话正在进行，确定切换工作区？"
        : "Tasks or agent sessions are active. Switch workspace?"
      : zh()
        ? "仍有任务或 Agent 会话正在进行，确定退出？"
        : "Tasks or agent sessions are active. Quit anyway?",
    buttons: [zh() ? "取消" : "Cancel", action],
    defaultId: 0,
    cancelId: 0,
  });
  return answer.response === 1;
}

async function requestQuit() {
  if (quitting || confirming) return;
  confirming = true;
  try {
    if (!(await confirmActiveWork(false))) return;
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
  app.on("window-all-closed", () => {
    if (!switching) app.quit();
  });
  app.on("before-quit", (event) => {
    if (!machine || quitting) return;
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
  nativeTheme.on("updated", () => {
    if (!win || win.isDestroyed()) return;
    win.setBackgroundColor(canvasColor());
    if (!mac) win.setTitleBarOverlay(titleBarOverlay());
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
  const boot = new BootTelemetry();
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
    spawn: (report) =>
      spawnSidecar(
        runtime,
        dataDir,
        logs,
        report,
        config.ensureInstanceId(),
        app.isPackaged,
      ),
    publish(snapshot) {
      const sample = boot.observe(snapshot);
      if (quitting || remote || win.isDestroyed()) return;
      if (snapshot.instanceId) config.setInstanceId(snapshot.instanceId);
      if (sample) {
        recordDesktop("desktop_boot", {
          ...sample,
          data_dir_source: dataDirSource(),
          is_onedrive_path: isOneDrivePath(dataDir, env),
        });
      }
      const contents = win.webContents;
      if (snapshot.state === "ready") activity.start(loopback());
      else activity.stop();
      if (snapshot.state === "ready") {
        loadingStatusFor = undefined;
        void win.loadURL(LOCAL_APP_ORIGIN + localLanding).catch(console.error);
        localLanding = "/";
      } else if (contents.getURL() === statusURL)
        contents.send(BOOT_EVENT, statusSnapshot());
      else if (
        loadingStatusFor !== win &&
        (snapshot.state === "stopping" ||
          snapshot.state === "retrying" ||
          snapshot.state === "maintenance")
      )
        void win.loadURL(statusURL).catch(console.error);
    },
  });
  registerIPC();
  await openTarget();
}

function recordDesktop(
  event: "desktop_boot" | "delivery_completed",
  properties: Record<string, unknown>,
) {
  void sendTelemetry(
    config,
    env,
    dataDir,
    app.isPackaged,
    app.getVersion(),
    event,
    properties,
  );
}

function rememberWindow(window: BrowserWindow) {
  saveWindowState(boundsPath, {
    ...window.getNormalBounds(),
    isMaximized: window.isMaximized(),
  });
}

function createMainWindow(partitionName: string) {
  const partition = session.fromPartition(partitionName);
  const { isMaximized, ...bounds } = restoreWindowState(boundsPath, [
    screen.getPrimaryDisplay().workArea,
    ...screen.getAllDisplays().map((d) => d.workArea),
  ]);
  const window = new BrowserWindow({
    ...bounds,
    minWidth: minimum.width,
    minHeight: minimum.height,
    backgroundColor: canvasColor(),
    ...(mac
      ? ({
          titleBarStyle: "hiddenInset",
          trafficLightPosition: { x: 18, y: 19 },
        } as const)
      : ({
          titleBarStyle: "hidden",
          titleBarOverlay: titleBarOverlay(),
        } as const)),
    autoHideMenuBar: true,
    webPreferences: {
      session: partition,
      preload: join(import.meta.dirname, "../preload/index.cjs"),
      sandbox: true,
      contextIsolation: true,
      nodeIntegration: false,
      webSecurity: true,
    },
  });
  if (isMaximized) window.maximize();
  window.on("close", (event) => {
    if (!quitting && machine) {
      event.preventDefault();
      void requestQuit();
    }
  });
  window.on("close", () => rememberWindow(window));
  const contents = window.webContents;
  const external = (url: string) => {
    if (/^https?:/i.test(url)) void openExternal(url).catch(console.error);
  };
  const guard = (
    event: Electron.Event & { url: string; isMainFrame: boolean },
  ) => {
    if (trustedURL(event.url)) return;
    event.preventDefault();
    external(event.url);
    if (event.isMainFrame && remote && !trustedURL(contents.getURL()))
      void showRemoteError(remote, probeErrors.server);
  };
  contents.on("will-navigate", guard);
  contents.on("will-redirect", guard);
  contents.setWindowOpenHandler(({ url }) => {
    external(url);
    return { action: "deny" };
  });
  contents.on("did-navigate", () => {
    if (window === win && remote) activity.stop();
  });
  contents.on("did-fail-load", (_, code, description, url, main) => {
    if (window === win && remote && main && code !== -3 && url !== statusURL)
      void showRemoteError(remote, description || probeErrors.unreachable);
  });
  const download = (
    _: Electron.Event,
    item: Electron.DownloadItem,
    source: Electron.WebContents,
  ) => {
    if (source !== contents || !trustedURL(contents.getURL())) return;
    item.once("done", (_, state) => {
      if (window === win && state === "completed")
        send(DOWNLOAD_EVENT, item.getSavePath());
    });
  };
  partition.on("will-download", download);
  window.once("closed", () => partition.off("will-download", download));
  return window;
}

function rebuildMenu() {
  workspaceMenu = installMenu(
    zh(),
    remote,
    targets.list(),
    (next) => {
      if (remote?.id === next?.id) return;
      void switchWorkspace(next, "menu")
        .catch(console.error)
        .finally(rebuildMenu);
    },
    () => {
      void switchWorkspace(undefined, "manage").catch(console.error);
    },
  );
}

async function showRemoteError(connection: SavedConnection, error: string) {
  if (remote !== connection || quitting || win.isDestroyed()) return;
  activity.stop();
  remoteError = { ...connection, mode: "remote-error", error };
  if (win.webContents.getURL() === statusURL)
    win.webContents.send(BOOT_EVENT, remoteError);
  else await win.loadURL(statusURL).catch(console.error);
}

async function connect(connection: SavedConnection, probe?: RemoteProbeResult) {
  const result = probe ?? (await probeRemote(connection.baseUrl));
  if (remote !== connection || quitting || win.isDestroyed()) return;
  setLegacyVersion?.(result.ok ? result.legacyVersion : undefined);
  if (!result.ok) return showRemoteError(connection, result.error);
  remoteError = undefined;
  // did-fail-load owns the error page. An aborted navigation can also be a normal redirect.
  await win.loadURL(connection.baseUrl).catch(() => {});
}

async function openTarget(probe?: RemoteProbeResult) {
  const previous = win;
  if (previous) rememberWindow(previous);
  win = createMainWindow(
    remote ? "persist:remote-" + remote.id : "persist:local",
  );
  previous?.destroy();
  rebuildMenu();
  setLegacyVersion = undefined;
  if (remote) {
    const owner = win;
    // A page can consume menu accelerators. Handle this one before dispatch.
    owner.webContents.on("before-input-event", (event, input) => {
      const command = mac
        ? input.meta && !input.control
        : input.control && !input.meta;
      if (
        owner !== win ||
        input.type !== "keyDown" ||
        input.code !== "KeyL" ||
        !command ||
        !input.shift ||
        input.alt
      )
        return;
      event.preventDefault();
      if (!input.isAutoRepeat)
        void switchWorkspace(undefined, "menu").catch(console.error);
    });
    setLegacyVersion = attachWorkspaceSwitcher(owner, remote.label, () => {
      if (owner === win && !quitting) workspaceMenu().popup({ window: owner });
    });
    // A slow remote document must never lock the native workspace menu.
    void connect(remote, probe);
    return;
  }
  const owner = win;
  loadingStatusFor = owner;
  const statusLoad = owner
    .loadURL(statusURL)
    .catch((error: unknown) => {
      // Starting the sidecar in parallel can supersede the initial status page load.
      if ((error as { code?: string } | null)?.code !== "ERR_ABORTED")
        throw error;
    })
    .finally(() => {
      if (loadingStatusFor === owner) loadingStatusFor = undefined;
    });
  const bootStart =
    !quitting && owner === win ? machine.start() : Promise.resolve();
  await Promise.all([statusLoad, bootStart]);
}

// Native actions bypass the SPA leave guard. Ask the current document before
// destroying it, but keep the user in control even if the renderer is stuck.
async function confirmWorkspaceLeave() {
  const contents = win.webContents;
  if (!trustedURL(contents.getURL())) return true;
  const allowed = await Promise.race([
    contents
      .executeJavaScriptInIsolatedWorld(1001, [
        {
          code: 'window.dispatchEvent(new Event("beforeunload", { cancelable: true }))',
        },
      ])
      .catch(() => undefined),
    new Promise<undefined>((resolve) => setTimeout(resolve, 1000)),
  ]);
  if (allowed === true) return true;
  const answer = await dialog.showMessageBox(win, {
    type: "warning",
    message: zh()
      ? "切换工作区可能会丢失未保存的修改，仍要切换吗？"
      : "Switch workspaces? Unsaved changes may be lost.",
    buttons: zh() ? ["取消", "仍要切换"] : ["Cancel", "Switch anyway"],
    defaultId: 0,
    cancelId: 0,
  });
  return answer.response === 1;
}

async function switchWorkspace(
  next?: Omit<SavedConnection, "id">,
  action?: "remove" | "manage" | "menu",
) {
  if (switching || quitting || confirming || (!remote && !next)) return;
  switching = true;
  try {
    const baseUrl = next && normalizeRemoteUrl(next.baseUrl);
    const result = baseUrl ? await probeRemote(baseUrl) : undefined;
    // Keep a new, mistyped address out of the profile. Saved connections can
    // still be selected offline so that the recovery page can repair them.
    if (
      result &&
      !result.ok &&
      !targets.list().some((c) => c.baseUrl === baseUrl)
    )
      throw Error(result.error);
    if (quitting || confirming) return;
    confirming = true;
    try {
      if (!(await confirmActiveWork(true))) return;
      if (
        (action === "menu" || action === "manage") &&
        !(await confirmWorkspaceLeave())
      )
        return;
      const wasLocal = !remote;
      if (next) remote = targets.upsertAndActivate(next);
      else {
        if (action === "remove" && remote) targets.remove(remote.id);
        else targets.setLocal();
        remote = undefined;
        localLanding =
          action === "manage"
            ? "/app/settings?section=general#desktop-connections"
            : "/";
      }
      remoteError = undefined;
      activity.stop();
      if (wasLocal) await machine.stop();
      activity = monitor();
    } finally {
      confirming = false;
    }
    await openTarget(result);
  } finally {
    switching = false;
  }
}

function statusSnapshot(): StatusSnapshot {
  if (remote) return remoteError ?? { state: "idle", generation: 0 };
  const snapshot = machine.snapshot;
  if (snapshot.state !== "maintenance" || snapshot.failureCause !== "data_dir")
    return snapshot;
  // Only the local maintenance document needs the failed path.
  return { ...snapshot, dataDir, dataDirSource: dataDirSource() };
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
        trustedURL(frame.url) &&
        frame.origin === trustedTargetOrigin() &&
        (!!remote || machine.snapshot.state === "ready"))
    );
  }
  function handle<K extends keyof Commands>(
    key: K,
    fn: Commands[K],
    scope: "status" | "app" | "both" = "app",
  ) {
    ipcMain.handle(channel(key), (event, ...args) => {
      if (!allowed(event, scope)) throw Error("Untrusted sender");
      if (
        remote &&
        [
          "data",
          "changeDataDir",
          "recoverDataDir",
          "logs",
          "copy",
          "exportBundle",
          "getKeepAwakeEnabled",
          "setKeepAwakeEnabled",
        ].includes(key)
      )
        throw Error("Local workspace only");
      return Reflect.apply(fn, null, args);
    });
  }
  ipcMain.on(STATUS_INFO, (event) => {
    event.returnValue = allowed(event, "status");
  });
  ipcMain.on(HOST_INFO, (event) => {
    event.returnValue = allowed(event, "app")
      ? ({
          os: mac ? "darwin" : "win32",
          insets: getChromeInsets(process.platform),
          mode: remote ? "remote" : "local",
          capabilities: remote
            ? createRemoteCapabilities()
            : createLocalCapabilities(),
          target: remote
            ? { ...remote, loopbackUrl: null }
            : {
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
    engineVersion: remote ? null : (machine.snapshot.engineVersion ?? null),
  });
  handle("versions", async () => versions());
  handle("getUpdateState", async () => updater.state);
  handle("checkForUpdates", () => updater.check());
  handle("restartToUpdate", async () => {
    if (!activity.hasActiveWork()) await activity.refresh();
    return updater.restart(
      activity.hasActiveWork() || switching || confirming || quitting,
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
      if (env.ARCREEL_DATA_DIR) return { ok: false, error: "ARCREEL_DATA_DIR" };
      await activity.refresh();
      if (
        quitting ||
        switching ||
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
  const approvedDraftRoots = new Map<string, Set<string>>();
  // Editing a saved connection keeps its id, even across different deployments.
  const draftTarget = () =>
    remote ? remote.id + ":" + remote.baseUrl : "local";
  const draftApprovals = (key = draftTarget()) => {
    let roots = approvedDraftRoots.get(key);
    if (!roots) approvedDraftRoots.set(key, (roots = new Set<string>()));
    return roots;
  };
  const currentOrigin = () => (remote ? trustedTargetOrigin() : loopback());
  handle("detectJianyingDraftDir", async () => {
    const detected = detectJianyingDraftDir(
      process.platform,
      app.getPath("home"),
      env,
    );
    if (detected.path) draftApprovals().add(resolve(detected.path));
    return detected;
  });
  handle("installJianyingDraft", async (params) => {
    if (!isAbsolute(params.draftRootDir)) throw Error("Invalid draft request");
    const targetKey = draftTarget();
    const origin = currentOrigin();
    const root = resolve(params.draftRootDir);
    const approvals = draftApprovals(targetKey);
    if (!approvals.has(root)) {
      const detected = detectJianyingDraftDir(
        process.platform,
        app.getPath("home"),
        env,
      );
      if (detected.path && resolve(detected.path) === root) {
        approvals.add(root);
      } else {
        const answer = await dialog.showMessageBox(win, {
          type: "question",
          buttons: [
            zh() ? "取消" : "Cancel",
            zh() ? "允许写入" : "Allow write",
          ],
          defaultId: 0,
          cancelId: 0,
          message: zh()
            ? "允许将剪映草稿写入此目录？"
            : "Allow writing JianYing draft to this folder?",
          detail: root,
        });
        if (answer.response !== 1)
          throw Error("Unapproved draft root directory");
        if (draftTarget() !== targetKey || currentOrigin() !== origin)
          throw Error("Workspace changed");
        approvals.add(root);
      }
    }
    let ok = false;
    try {
      const result = await installJianyingDraft(
        { ...params, draftRootDir: root },
        origin,
      );
      ok = true;
      return result;
    } finally {
      if (targetKey === "local")
        recordDesktop("delivery_completed", {
          kind: "jianying_draft",
          step: "jianying_installed",
          source: "desktop",
          ok,
        });
    }
  });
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
    const targetKey = draftTarget();
    const answer = await dialog.showOpenDialog(win, {
      title: opts?.title,
      defaultPath: opts?.defaultPath,
      properties: ["openDirectory", "createDirectory"],
    });
    const picked = answer.canceled ? null : (answer.filePaths[0] ?? null);
    if (targetKey !== draftTarget()) throw Error("Workspace changed");
    if (picked) draftApprovals(targetKey).add(resolve(picked));
    return picked;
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
      overriddenByEnv: !!env.ARCREEL_DATA_DIR,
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
  handle("list", async () => targets.list());
  handle("probeRemote", probeRemote);
  handle("switchToRemote", ({ label, baseUrl }) =>
    switchWorkspace({ label, baseUrl }),
  );
  handle("switchToLocal", () => switchWorkspace(), "both");
  handle("remove", async (id) => {
    if (remote && remote.id === id) return switchWorkspace(undefined, "remove");
    targets.remove(id);
    rebuildMenu();
  });
  handle("setRemoteSession", async (authenticated, token) => {
    if (!remote) throw Error("Remote workspace only");
    if (authenticated)
      activity.start(trustedTargetOrigin(), token ?? undefined);
    else activity.stop();
  });
  handle("state", async () => statusSnapshot(), "status");
  handle(
    "recoverDataDir",
    async (action) => {
      const failed = machine.snapshot;
      const canRecover = () =>
        !remote &&
        !switching &&
        !confirming &&
        !quitting &&
        !env.ARCREEL_DATA_DIR &&
        machine.snapshot === failed &&
        failed.state === "maintenance" &&
        failed.failureCause === "data_dir";
      if (!canRecover()) throw Error("Data folder recovery unavailable");
      if (action === "choose") {
        const { canceled, filePaths } = await dialog.showOpenDialog(win, {
          properties: ["openDirectory", "createDirectory"],
        });
        if (canceled || !filePaths[0] || !canRecover()) return;
        config.changeDataDir(filePaths[0]);
      } else if (action === "reset" && config.dataDir) {
        config.resetDataDir(defaultDir);
      } else throw Error("Invalid recovery action");
      dataDir = resolve(config.dataDir ?? defaultDir);
      await machine.retry();
    },
    "status",
  );
  handle(
    "updateRemoteUrl",
    async (url) => {
      if (!remote || !remoteError) throw Error("No failed connection");
      remote = targets.updateUrl(remote.id, url);
      rebuildMenu();
      await connect(remote);
    },
    "status",
  );
  let retrying = false;
  handle(
    "retry",
    async () => {
      if (remote) return connect(remote);
      if (retrying || machine.snapshot.state !== "maintenance") return;
      retrying = true;
      try {
        await machine.retry();
      } finally {
        retrying = false;
      }
    },
    "status",
  );
  handle(
    "copy",
    async () =>
      clipboard.writeText(
        redact(JSON.stringify(machine.snapshot, null, 2), app.getPath("home")),
      ),
    "status",
  );
}
