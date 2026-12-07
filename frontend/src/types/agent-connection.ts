export type AgentAuthMode = "subscription" | "api_key";
export type AgentBillingMode = "metered" | "subscription";
export type AgentWireProtocol = "anthropic" | "openai_responses" | "openai_chat" | "gemini";

export interface PresetProvider {
  id: string;
  display_name: string;
  icon_key: string;
  messages_url: string;
  discovery_url: string | null;
  default_model: string;
  suggested_models: string[];
  docs_url: string | null;
  api_key_url: string | null;
  notes: string | null;
  api_key_pattern: string | null;
  is_recommended: boolean;
}

export interface PresetProvidersResponse {
  providers: PresetProvider[];
  custom_sentinel_id: string;
}

export interface ProtocolRoute {
  protocol: AgentWireProtocol;
  default_engine_kind: string;
  supported_engine_kinds: string[];
  available_engine_kinds: string[];
  supports_presets: boolean;
}

export interface ProtocolsResponse {
  protocols: ProtocolRoute[];
}

export type AgentConnectionTier = "model" | "haiku" | "sonnet" | "opus" | "subagent";

export interface AgentConnectionTierStatus {
  tier: AgentConnectionTier;
  model_name: string | null;
  entry_display_name: string | null;
  manually_bound: boolean;
  binding_stale: boolean;
  priced: boolean;
}

export interface AgentConnection {
  id: number;
  display_name: string;
  auth_mode: AgentAuthMode;
  billing_mode: AgentBillingMode;
  protocol: AgentWireProtocol | null;
  engine_kind: string;
  engine_override: boolean;
  preset_id: string | null;
  icon_key: string | null;
  base_url: string | null;
  api_key_masked: string | null;
  account_ref: string | null;
  account_label: string | null;
  plan_tier: string | null;
  cli_path: string | null;
  cli_args?: string[] | null;
  state_dir: string | null;
  model: string | null;
  haiku_model: string | null;
  sonnet_model: string | null;
  opus_model: string | null;
  subagent_model: string | null;
  multiplier: number;
  tiers: AgentConnectionTierStatus[];
  is_active: boolean;
  created_at: string | null;
}

export interface CreateAgentConnectionRequest {
  display_name?: string | null;
  auth_mode?: AgentAuthMode;
  billing_mode?: AgentBillingMode | null;
  protocol?: AgentWireProtocol | null;
  engine_kind?: string | null;
  preset_id?: string | null;
  base_url?: string | null;
  api_key?: string;
  from_custom_provider_id?: number;
  account_ref?: string | null;
  account_label?: string | null;
  plan_tier?: string | null;
  cli_path?: string | null;
  cli_args?: string[] | null;
  state_dir?: string | null;
  model?: string | null;
  haiku_model?: string | null;
  sonnet_model?: string | null;
  opus_model?: string | null;
  subagent_model?: string | null;
  multiplier?: number;
  tier_bindings?: Partial<Record<AgentConnectionTier, string | null>>;
  activate?: boolean | null;
}

export type UpdateAgentConnectionRequest = Partial<
  Omit<CreateAgentConnectionRequest, "auth_mode" | "protocol" | "preset_id" | "activate" | "from_custom_provider_id">
>;

export interface AccountLimitWindow {
  window_id: string;
  label: string;
  utilization_percent: number | null;
  resets_at: string | null;
  status: "ok" | "warning" | "limited" | "unknown";
}

export interface EngineAuthProbe {
  engine_kind: string;
  cli_installed: boolean;
  cli_path: string | null;
  cli_version: string | null;
  logged_in: boolean;
  auth_method: string | null;
  account_ref: string | null;
  account_label: string | null;
  plan_tier: string | null;
  state_dir: string | null;
  limits: AccountLimitWindow[];
  available_models: Record<string, unknown>[];
}

export interface OAuthLoginStart {
  login_id: string;
  engine_kind: string;
  mode: "browser" | "remote_callback";
  status: "pending" | "completed" | "failed";
  authorize_url: string | null;
  instructions: string | null;
  account_ref: string | null;
  account_label: string | null;
  plan_tier: string | null;
  error: string | null;
}

export interface ConnectionLimitsEntry {
  connection_id: number;
  display_name: string;
  engine_kind: string;
  account_ref: string | null;
  account_label: string | null;
  plan_tier: string | null;
  windows: AccountLimitWindow[];
}

export interface AccountLimitsResponse {
  accounts: ConnectionLimitsEntry[];
}

export interface ProbeResult {
  success: boolean;
  status_code: number | null;
  latency_ms: number | null;
  error: string | null;
}

export type DiagnosisCode =
  | "openai_compat_only"
  | "auth_failed"
  | "model_not_found"
  | "model_required"
  | "rate_limited"
  | "network"
  | "timeout"
  | "cli_missing"
  | "oauth_not_logged_in"
  | "unknown";

export interface SuggestionAction {
  kind: "check_api_key" | "run_discovery" | "see_docs";
  suggested_value: string | null;
}

export interface TestConnectionResponse {
  overall: "ok" | "fail";
  messages_probe: ProbeResult;
  diagnosis: DiagnosisCode | null;
  suggestion: SuggestionAction | null;
  messages_url: string;
}

export interface TestConnectionRequest {
  protocol?: AgentWireProtocol | null;
  preset_id?: string | null;
  base_url?: string | null;
  api_key: string;
  model?: string | null;
}

export type AcpDistributionPolicy = "managed_verified" | "manual_confirm";

export interface AcpRegistryEntry {
  entry_id: string;
  display_name: string;
  description: string;
  icon_key: string | null;
  command: string;
  args: string[];
  supports_google_oauth: boolean;
  distribution_policy: AcpDistributionPolicy;
  has_verified_checksum: boolean;
  locks_transitive_deps: boolean;
  allow_silent_auto_update: boolean;
  requires_explicit_confirmation: boolean;
  install_hint: string;
  homepage_url: string | null;
  installed: boolean;
  resolved_path: string | null;
}

export interface AcpRegistryResponse {
  entries: AcpRegistryEntry[];
}

export interface AcpRegistryInstallResponse {
  entry_id: string;
  status: "queued" | "manual_confirmed";
  job_id: string | null;
  install_hint: string;
  allow_silent_auto_update: boolean;
}
