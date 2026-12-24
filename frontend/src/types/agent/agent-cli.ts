export type CliResolutionSource = "explicit" | "managed" | "bundled" | "path" | "none";
export type CliUpdateStatus = "unknown" | "up_to_date" | "update_available" | "check_failed";

export interface CliJob {
  id: string;
  action: "install" | "update";
  phase: "download" | "install" | "verify" | "publish" | "completed" | "cancelled" | "failed";
  detail?: string | null;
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
  latest_version?: string | null;
  update_status?: CliUpdateStatus;
  checked_at?: string | null;
  in_use?: boolean;
  manual_install_hint: string;
  node_available?: boolean | null;
}

export interface CliStatusListResponse {
  engines: CliEngineStatus[];
}
