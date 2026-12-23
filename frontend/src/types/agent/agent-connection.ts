import type { ConnectivityErrorCode } from "../providers/provider";
import type { ReasoningEffort } from "../system/system";
export type AgentAuthMode = "oauth" | "local_acp";
export type AgentBillingMode = "metered" | "subscription";
export type AgentSourceKind = "provider" | "direct";
export type AgentCredentialType = "builtin" | "custom";
export type AgentWireProtocol = "anthropic" | "openai_responses" | "openai_chat" | "gemini";

export interface ProtocolRoute {
  protocol: AgentWireProtocol;
  default_engine_kind: string;
  supported_engine_kinds: string[];
  available_engine_kinds: string[];
}

export interface ProtocolsResponse {
  protocols: ProtocolRoute[];
}

export interface AgentEngineRouteOption {
  engine_kind: string;
  wire_protocol: AgentWireProtocol;
}

export const DEFAULT_AGENT_REASONING_EFFORTS: readonly ReasoningEffort[] = ["low", "medium", "high"];

export function selectedEffort(levels: readonly ReasoningEffort[], preferred: ReasoningEffort | null) {
  if (preferred && levels.includes(preferred)) return preferred;
  return levels.includes("medium") ? "medium" : levels[0] ?? null;
}

export interface AgentModelOption {
  model_id: string;
  display_name: string;
  default_wire_protocol: AgentWireProtocol;
  default_engine_kind: string;
  engine_options: AgentEngineRouteOption[];
  allowed_reasoning_efforts?: ReasoningEffort[];
}

export interface AgentProviderGroup {
  vendor_id: string;
  vendor_name: string;
  provider_id: string;
  provider_name: string;
  plan_label: string | null;
  credential_type: AgentCredentialType;
  credential_id: number;
  credential_label: string | null;
  billing_mode: AgentBillingMode;
  models: AgentModelOption[];
}

export interface AgentModelOptionsResponse {
  agents: Agent[];
  provider_groups: AgentProviderGroup[];
  direct_model_labels?: Record<string, string>;
  direct_model_efforts?: Record<string, ReasoningEffort[]>;
  /** 收藏键：agent:<ID>[:<模型>]。 */
  favorites?: string[];
}

export interface Agent {
  id: number;
  display_name: string;
  source_kind: AgentAuthMode | "provider";
  provider_id: string | null;
  provider_display_name?: string | null;
  wire_protocol: AgentWireProtocol | null;
  health_status: "ready" | "provider_deleted" | "credential_missing" | "no_eligible_models" | "engine_unavailable";
  eligible_models: string[];
  billing_mode: AgentBillingMode;
  engine_kind: string;
  preset_id: string | null;
  account_ref: string | null;
  account_label: string | null;
  plan_tier: string | null;
  cli_path: string | null;
  cli_args?: string[] | null;
  state_dir: string | null;
  models?: string[] | null;
  is_default: boolean;
  created_at: string | null;
}

export function agentModelChoices(agent: Agent) {
  return new Set<string | null>(agent.provider_id ? agent.eligible_models : [null, ...agent.eligible_models]);
}

export interface CreateAgentRequest {
  display_name?: string | null;
  source_kind?: AgentAuthMode | "provider";
  provider_id?: string | null;
  wire_protocol?: AgentWireProtocol | null;
  billing_mode?: AgentBillingMode | null;
  engine_kind?: string | null;
  preset_id?: string | null;
  account_ref?: string | null;
  account_label?: string | null;
  plan_tier?: string | null;
  cli_path?: string | null;
  cli_args?: string[] | null;
  state_dir?: string | null;
  models?: string[] | null;
  is_default?: boolean | null;
}

export type UpdateAgentRequest = Partial<
  Omit<CreateAgentRequest, "source_kind" | "preset_id" | "is_default">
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
  auth_status?: "authenticated" | "unauthenticated" | "unchecked";
  auth_method: string | null;
  account_ref: string | null;
  account_label: string | null;
  plan_tier: string | null;
  state_dir: string | null;
  limits: AccountLimitWindow[];
  available_models: Record<string, unknown>[];
}

export interface OAuthInteraction {
  kind: "device_code" | "paste_code" | "paste_callback_url" | "browser_only";
  authorize_url: string | null;
  user_code: string | null;
}

export interface OAuthLoginStart {
  login_id: string;
  engine_kind: string;
  mode: "browser" | "remote_callback";
  status: "pending" | "verifying" | "completed" | "failed";
  interaction?: OAuthInteraction | null;
  status_message?: string | null;
  authorize_url: string | null;
  user_code: string | null;
  account_ref: string | null;
  account_label: string | null;
  plan_tier: string | null;
  error: string | null;
}

export interface ConnectionLimitsEntry {
  agent_id: number;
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

type DiagnosisCode =
  | ConnectivityErrorCode
  | "empty_reply"
  | "cli_missing"
  | "oauth_not_logged_in"
  | "acp_handshake_failed"
  | Exclude<Agent["health_status"], "ready">;

export interface AgentTestResult {
  overall: "ok" | "fail";
  reply: string;
  latency_ms: number;
  error: string | null;
  diagnosis: DiagnosisCode | null;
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
  version?: string | null;
  distribution_kind?: "binary" | "npx" | "uvx" | "builtin";
  installed: boolean;
  resolved_path: string | null;
}

export interface AcpRegistryResponse {
  entries: AcpRegistryEntry[];
  source?: "official" | "cache" | "builtin";
}
