import type { DesktopHost, StatusBridge } from "./desktop-bridge";

export interface Commands {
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
  copy: StatusBridge["copyDiagnostics"];
}
export const channel = (key: keyof Commands) => "arcreel:" + key;
export const BOOT_EVENT = "arcreel:boot";
export const HOST_INFO = "arcreel:host";
export type HostInfo = Pick<DesktopHost, "target" | "os"> & {
  insets: ReturnType<DesktopHost["window"]["getChromeInsets"]>;
};
