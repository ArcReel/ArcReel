export type McpScope = "instance" | "project" | "session";
export type McpTransport = "stdio" | "http";
export type McpOverrideMode = "define" | "toggle";
export type McpOAuthRelayMode = "direct" | "reverse_relay";
export type CliDiscoverySource = "claude_code" | "codex" | "antigravity";

export interface McpOAuthMetadata {
  enabled: boolean;
  relay_mode: McpOAuthRelayMode;
  client_id: string | null;
  has_client_secret: boolean;
  authorization_url: string | null;
  token_url: string | null;
  scopes: string[];
}

export interface McpOAuthMetadataInput {
  enabled?: boolean;
  relay_mode?: McpOAuthRelayMode;
  client_id?: string | null;
  client_secret?: string | null;
  clear_client_secret?: boolean;
  authorization_url?: string | null;
  token_url?: string | null;
  scopes?: string[];
}

export interface McpServerItem {
  id: number;
  scope: McpScope;
  scope_id: string;
  name: string;
  display_name: string | null;
  transport: McpTransport;
  enabled: boolean;
  override_mode: McpOverrideMode;
  command: string | null;
  args: string[];
  cwd: string | null;
  env: Record<string, string>;
  secret_env_keys: string[];
  url: string | null;
  headers: Record<string, string>;
  secret_header_keys: string[];
  oauth: McpOAuthMetadata;
  source: string;
  needs_secrets: boolean;
  missing_secret_keys: string[];
  missing_launch_secret_keys?: string[];
  created_at: string | null;
  updated_at: string | null;
}

export interface EffectiveMcpServerItem {
  name: string;
  display_name: string | null;
  transport: McpTransport;
  enabled: boolean;
  effective_scope: McpScope;
  inherited_from_scope: McpScope | null;
  source_server_id: number | null;
  command: string | null;
  args: string[];
  cwd: string | null;
  env: Record<string, string>;
  secret_env_keys: string[];
  url: string | null;
  headers: Record<string, string>;
  secret_header_keys: string[];
  oauth: McpOAuthMetadata;
  needs_secrets: boolean;
  missing_secret_keys: string[];
}

export interface McpServerListResponse {
  servers: McpServerItem[];
  effective: EffectiveMcpServerItem[];
}

export interface CreateMcpServerRequest {
  name: string;
  scope?: McpScope;
  scope_id?: string;
  display_name?: string | null;
  transport: McpTransport;
  enabled?: boolean;
  override_mode?: McpOverrideMode;
  command?: string | null;
  args?: string[];
  cwd?: string | null;
  env?: Record<string, string>;
  secret_env?: Record<string, string>;
  url?: string | null;
  headers?: Record<string, string>;
  secret_headers?: Record<string, string>;
  oauth?: McpOAuthMetadataInput | null;
}

export interface UpdateMcpServerRequest {
  display_name?: string | null;
  transport?: McpTransport;
  enabled?: boolean;
  override_mode?: McpOverrideMode;
  command?: string | null;
  args?: string[];
  cwd?: string | null;
  env?: Record<string, string>;
  secret_env?: Record<string, string>;
  clear_secret_env_keys?: string[];
  url?: string | null;
  headers?: Record<string, string>;
  secret_headers?: Record<string, string>;
  clear_secret_header_keys?: string[];
  oauth?: McpOAuthMetadataInput | null;
}

export interface DiscoveredMcpServer {
  source_cli: CliDiscoverySource;
  source_path: string;
  name: string;
  transport: McpTransport;
  command: string | null;
  args: string[];
  cwd: string | null;
  env: Record<string, string>;
  url: string | null;
  headers: Record<string, string>;
  stripped_secret_keys: string[];
  oauth_enabled: boolean;
  oauth_client_id: string | null;
  already_configured: boolean;
}

export interface ImportMcpServersRequest {
  scope?: McpScope;
  scope_id?: string;
  items: { source_cli: CliDiscoverySource; name: string }[];
  overwrite?: boolean;
}

export interface ImportMcpServersResponse {
  imported: McpServerItem[];
  skipped: string[];
}
