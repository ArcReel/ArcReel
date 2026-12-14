export type CliResolutionSource = "explicit" | "managed" | "path" | "none";
export type CliInstallChannel = "managed" | "native_updater" | "homebrew" | "npm" | "pnpm" | "bun" | "unknown" | "none";
export type CliUpdatePolicy = "managed_verified" | "controlled_channel" | "manual_only";
export type CliJobState = "queued" | "running" | "completed" | "failed";

export interface CliJobStatus {
  job_id: string;
  engine_kind: string;
  action: "install" | "update";
  status: CliJobState;
  stage: string;
  progress_percent: number;
  version: string | null;
  message: string | null;
  error: string | null;
  diagnostic?: string | null;
  started_at: string;
  finished_at: string | null;
}

export interface CliEngineStatus {
  engine_kind: string;
  display_name: string;
  installed: boolean;
  resolved_path: string | null;
  real_path: string | null;
  resolved_source: CliResolutionSource;
  explicit_path: string | null;
  version: string | null;
  install_channel: CliInstallChannel;
  update_policy: CliUpdatePolicy;
  supports_managed_distribution: boolean;
  managed_version: string | null;
  managed_versions: string[];
  active_lease_count: number;
  update_command: string[] | null;
  manual_install_hint: string;
  node_available?: boolean | null;
  active_job: CliJobStatus | null;
}

export interface CliStatusListResponse {
  engines: CliEngineStatus[];
}
