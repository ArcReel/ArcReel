import type { DesktopHost, StatusBridge } from "./desktop-bridge";

export const UPDATE_EVENT = "arcreel:update";
export const NAVIGATE_EVENT = "arcreel:navigate";
export const DOWNLOAD_EVENT = "arcreel:download";

export type Commands = DesktopHost["connections"] & {
  setRemoteSession: NonNullable<DesktopHost["window"]["setRemoteSession"]>;
  updateRemoteUrl: StatusBridge["updateRemoteUrl"];
  getUpdateState: DesktopHost["app"]["getUpdateState"];
  checkForUpdates: DesktopHost["app"]["checkForUpdates"];
  restartToUpdate: DesktopHost["app"]["restartToUpdate"];
  getKeepAwakeEnabled: DesktopHost["settings"]["getKeepAwakeEnabled"];
  setKeepAwakeEnabled: DesktopHost["settings"]["setKeepAwakeEnabled"];
  changeDataDir: DesktopHost["fs"]["changeDataDir"];
  detectJianyingDraftDir: DesktopHost["export"]["detectJianyingDraftDir"];
  installJianyingDraft: DesktopHost["export"]["installJianyingDraft"];
  exportBundle: DesktopHost["diagnostics"]["exportBundle"];
  versions: DesktopHost["app"]["getVersions"];
  external: DesktopHost["app"]["openExternal"];
  theme: DesktopHost["window"]["setTheme"];
  directory: DesktopHost["fs"]["pickDirectory"];
  reveal: DesktopHost["fs"]["revealInFileManager"];
  open: DesktopHost["fs"]["openPath"];
  data: DesktopHost["fs"]["getDataDirInfo"];
  logs: StatusBridge["openLogsDir"];
  state: StatusBridge["getBootState"];
  retry: StatusBridge["retry"];
  recoverDataDir: StatusBridge["recoverDataDir"];
  copy: StatusBridge["copyDiagnostics"];
};
export const channel = (key: keyof Commands) => "arcreel:" + key;
export const BOOT_EVENT = "arcreel:boot";
export const STATUS_INFO = "arcreel:status-info";
export const HOST_INFO = "arcreel:host";
export type HostInfo = Pick<
  DesktopHost,
  "target" | "os" | "mode" | "capabilities"
> & {
  insets: ReturnType<DesktopHost["window"]["getChromeInsets"]>;
};
export const WORKSPACE_MENU = "arcreel:workspace-menu";
export const WORKSPACE_VERSION = "arcreel:workspace-version";
