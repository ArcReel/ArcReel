import { contextBridge, ipcRenderer } from "electron";
import {
  LOCAL_APP_ORIGIN,
  type DesktopHost,
  type StatusBridge,
  type StatusSnapshot,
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

function invoke<K extends keyof Commands>(
  key: K,
  ...args: Parameters<Commands[K]>
): Promise<Awaited<ReturnType<Commands[K]>>> {
  return ipcRenderer.invoke(channel(key), ...args);
}
function subscribe<T>(event: string, callback: (value: T) => void) {
  const listener = (_: unknown, value: T) => callback(value);
  ipcRenderer.on(event, listener);
  return () => {
    ipcRenderer.removeListener(event, listener);
  };
}
function exposeHost({ os, target, insets, mode, capabilities }: HostInfo) {
  // Reserve the native controls until the React shell supplies its own title bar.
  window.addEventListener(
    "DOMContentLoaded",
    () => {
      const style = document.createElement("style");
      style.textContent = `
      #app-root:not(:empty):not(:has([data-desktop-chrome])) {
        --chrome: ${insets.height}px;
        &::before {
          content: "ArcReel";
          display: grid;
          place-items: center;
          height: var(--chrome);
          background: var(--sg-canvas);
          color: var(--sg-ink-2);
          font: 500 13px system-ui;
          app-region: drag;
          user-select: none;
        }
        & .surface-canvas.h-dvh { height: calc(100dvh - var(--chrome)); }
        & .surface-canvas.min-h-dvh { min-height: calc(100dvh - var(--chrome)); }
      }
    `;
      document.head.append(style);
    },
    { once: true },
  );
  const host: DesktopHost = {
    bridgeVersion: 1,
    os,
    mode,
    target,
    capabilities,
    app: {
      getVersions: () => invoke("versions"),
      getUpdateState: (...args) => invoke("getUpdateState", ...args),
      onUpdateState: (cb) => subscribe(UPDATE_EVENT, cb),
      checkForUpdates: (...args) => invoke("checkForUpdates", ...args),
      restartToUpdate: (...args) => invoke("restartToUpdate", ...args),
      openExternal: (url) => invoke("external", url),
    },
    window: {
      setRemoteSession: (...args) => invoke("setRemoteSession", ...args),
      getChromeInsets: () => insets,
      setTheme: (pref, dark) => {
        void invoke("theme", pref, dark);
      },
      onNavigateRequest: (cb) => subscribe(NAVIGATE_EVENT, cb),
    },
    settings: {
      getKeepAwakeEnabled: (...args) => invoke("getKeepAwakeEnabled", ...args),
      setKeepAwakeEnabled: (...args) => invoke("setKeepAwakeEnabled", ...args),
    },
    fs: {
      onDownloadComplete: (cb) => subscribe(DOWNLOAD_EVENT, cb),
      pickDirectory: (opts) => invoke("directory", opts),
      revealInFileManager: (path) => invoke("reveal", path),
      openPath: (path) => invoke("open", path),
      getDataDirInfo: () => invoke("data"),
      changeDataDir: (...args) => invoke("changeDataDir", ...args),
    },
    export: {
      detectJianyingDraftDir: (...args) =>
        invoke("detectJianyingDraftDir", ...args),
      installJianyingDraft: (...args) =>
        invoke("installJianyingDraft", ...args),
    },
    diagnostics: {
      openLogsDir: () => invoke("logs"),
      exportBundle: (...args) => invoke("exportBundle", ...args),
    },
    connections: {
      list: () => invoke("list"),
      probeRemote: (url) => invoke("probeRemote", url),
      switchToLocal: () => invoke("switchToLocal"),
      switchToRemote: (conn) => invoke("switchToRemote", conn),
      remove: (id) => invoke("remove", id),
    },
  };
  contextBridge.exposeInMainWorld("arcreelDesktop", host);
}
if (
  process.isMainFrame &&
  (location.origin === LOCAL_APP_ORIGIN ||
    location.protocol === "http:" ||
    location.protocol === "https:")
) {
  const info: HostInfo | null = ipcRenderer.sendSync(HOST_INFO);
  if (info) exposeHost(info);
}
if (
  process.isMainFrame &&
  location.protocol === "file:" &&
  ipcRenderer.sendSync(STATUS_INFO)
) {
  const status: StatusBridge = {
    updateRemoteUrl: (url) => invoke("updateRemoteUrl", url),
    switchToLocal: () => invoke("switchToLocal"),
    getBootState: () => invoke("state"),
    retry: () => invoke("retry"),
    recoverDataDir: (action) => invoke("recoverDataDir", action),
    openLogsDir: () => invoke("logs"),
    copyDiagnostics: () => invoke("copy"),
    onBootState(cb) {
      const listener = (_: unknown, state: StatusSnapshot) => cb(state);
      ipcRenderer.on(BOOT_EVENT, listener);
      return () => {
        ipcRenderer.removeListener(BOOT_EVENT, listener);
      };
    },
  };
  contextBridge.exposeInMainWorld("__arcreelDesktopInternal", status);
}
