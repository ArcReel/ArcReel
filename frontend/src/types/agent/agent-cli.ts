export type CliResolutionSource = "explicit" | "managed" | "path" | "none";

export interface CliJob {
  id: string;
  action: "install" | "update";
  phase: "download" | "install" | "verify" | "publish" | "completed" | "cancelled" | "failed";
  error: "download" | "install" | "verify" | "storage" | "timeout" | "busy" | "tools" | null;
}

export interface CliEngineStatus {
  can_install?: boolean;
  job?: CliJob | null;
  engine_kind: string;
  display_name: string;
  installed: boolean;
  resolved_path: string | null;
  real_path: string | null;
  resolved_source: CliResolutionSource;
  explicit_path: string | null;
  version: string | null;
  manual_install_hint: string;
  node_available?: boolean | null;
}

export interface CliStatusListResponse {
  engines: CliEngineStatus[];
}
