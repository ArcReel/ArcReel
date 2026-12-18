export type CliResolutionSource = "explicit" | "path" | "none";

export interface CliEngineStatus {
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
