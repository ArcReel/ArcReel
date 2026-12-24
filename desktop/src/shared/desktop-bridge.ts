export const LOCAL_APP_SCHEME = "arcreel-app";
export const LOCAL_APP_ORIGIN = "arcreel-app://local";
export const WINDOWS_OVERLAY_HEIGHT = 50;
export const DEFAULT_LOCAL_PORT = 12410;

export type ChromeInsets = { left: number; right: number; height: number };
export type BootStage =
  "boot" | "importing" | "migrating" | "starting_workers" | "ready" | "error";
export interface BootStatusSnapshot {
  state:
    | "idle"
    | "preflighting"
    | "spawning"
    | "stage"
    | "ready"
    | "retrying"
    | "maintenance"
    | "stopping"
    | "stopped";
  generation: number;
  stage?: BootStage;
  port?: number;
  engineVersion?: string;
  instanceId?: string;
  failureCause?: string;
  failureErrno?: string;
  failureOp?: string;
  failedStage?: string;
  conclusion?: { zh: string; en: string };
  tail?: string[];
}
export type DesktopUpdateState =
  | { status: "idle" | "checking" | "unavailable" }
  | {
      status: "available" | "downloading" | "ready";
      version: string;
      progress?: number;
      releaseNotes?: string;
    }
  | { status: "error"; error: string };
export type SavedConnection = { id: string; label: string; baseUrl: string };
export const probeErrors = {
  invalid: "Enter an HTTP or HTTPS address without credentials.",
  timeout: "Connection timed out. Please try again.",
  server: "This address did not return a valid ArcReel response.",
  unreachable: "Check the address, network and server availability.",
};
export type RemoteProbeResult =
  | { ok: true; authEnabled: boolean | null; legacyVersion?: string }
  | { ok: false; error: string };

export type BackendTarget =
  | { kind: "local"; dataDir: string }
  | { kind: "remote"; id: string; label: string; baseUrl: string };
export interface DesktopCapabilities {
  windowChrome: boolean;
  appUpdater: boolean;
  nativeNotifications: boolean;
  keepAwake: boolean;
  revealFile: boolean;
  jianyingDirectExport: boolean;
  localDataDir: boolean;
  localDiagnostics: boolean;
  externalAgentLoopback: boolean;
  remoteConnections: boolean;
}
export interface DesktopHost {
  readonly bridgeVersion: 1;
  readonly os: "darwin" | "win32";
  readonly mode: "local" | "remote";
  readonly capabilities: DesktopCapabilities;
  readonly target: {
    readonly id: string;
    readonly label: string;
    readonly baseUrl: string | null;
    readonly loopbackUrl: string | null;
  };

  app: {
    getVersions(): Promise<{
      releaseVersion: string;
      engineVersion: string | null;
    }>;
    getUpdateState(): Promise<DesktopUpdateState>;
    onUpdateState(cb: (state: DesktopUpdateState) => void): () => void;
    checkForUpdates(): Promise<void>;
    restartToUpdate(): Promise<{ blockedByActiveTasks: boolean }>;
    openExternal(url: string): Promise<void>;
  };

  window: {
    getChromeInsets(): ChromeInsets;
    setTheme(
      preference: "light" | "dark" | "system",
      resolvedDark: boolean,
    ): void;
    setRemoteSession?(
      authenticated: boolean,
      token: string | null,
    ): Promise<void>;
    onNavigateRequest(cb: (path: string) => void): () => void;
  };

  settings: {
    getKeepAwakeEnabled(): Promise<boolean>;
    setKeepAwakeEnabled(enabled: boolean): Promise<void>;
  };

  fs: {
    pickDirectory(opts?: {
      title?: string;
      defaultPath?: string;
    }): Promise<string | null>;
    onDownloadComplete(cb: (path: string) => void): () => void;
    revealInFileManager(path: string): Promise<boolean>;
    openPath(path: string): Promise<boolean>;
    getDataDirInfo(): Promise<{
      path: string;
      freeBytes: number | null;
      isOneDrive: boolean;
      overriddenByEnv?: boolean;
    }>;
    changeDataDir(nextPath: string): Promise<{ ok: boolean; error?: string }>;
  };

  export: {
    detectJianyingDraftDir(): Promise<{
      path: string | null;
      detected: boolean;
    }>;
    installJianyingDraft(params: {
      downloadUrl: string;
      draftRootDir: string;
      authToken?: string | null;
    }): Promise<{ installedPath: string }>;
  };

  diagnostics: {
    openLogsDir(): Promise<void>;
    exportBundle(): Promise<{ savedPath: string | null; error?: string }>;
  };

  connections: {
    list(): Promise<SavedConnection[]>;
    probeRemote(baseUrl: string): Promise<RemoteProbeResult>;
    switchToLocal(): Promise<void>;
    switchToRemote(conn: { label: string; baseUrl: string }): Promise<void>;
    remove(id: string): Promise<void>;
  };
}

export function createLocalCapabilities(): DesktopCapabilities {
  return {
    windowChrome: true,
    appUpdater: true,
    nativeNotifications: true,
    keepAwake: true,
    revealFile: true,
    jianyingDirectExport: true,
    localDataDir: true,
    localDiagnostics: true,
    externalAgentLoopback: true,
    remoteConnections: true,
  };
}
export function createRemoteCapabilities(): DesktopCapabilities {
  return {
    ...createLocalCapabilities(),
    localDataDir: false,
    localDiagnostics: false,
    keepAwake: false,
    externalAgentLoopback: false,
  };
}

export type RemoteError = SavedConnection & {
  mode: "remote-error";
  error: string;
};
export type LocalStatusSnapshot = BootStatusSnapshot & {
  dataDir?: string;
  dataDirSource?: "env" | "config" | "default";
};
export type StatusSnapshot = LocalStatusSnapshot | RemoteError;
export interface StatusBridge {
  updateRemoteUrl(url: string): Promise<void>;
  switchToLocal(): Promise<void>;
  getBootState(): Promise<StatusSnapshot>;
  onBootState(cb: (state: StatusSnapshot) => void): () => void;
  retry(): Promise<void>;
  recoverDataDir(action: "choose" | "reset"): Promise<void>;
  openLogsDir(): Promise<void>;
  copyDiagnostics(): Promise<void>;
}
