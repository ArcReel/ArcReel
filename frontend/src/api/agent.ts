import { createParser } from "eventsource-parser";
import type {
  ActiveAgentSession,
  ActiveAgentSessionsResponse,
  SessionMeta,
  AgentSessionConfigPatch,
  AgentSessionConfigSwitchResponse,
  AgentSessionDefaultsResponse,
  AgentModelCapabilitiesResponse,
  ImagePayload,
  EntriesResponse,
  AcceptedMessageResponse,
  QueuedMessage,
  QueuedMessageAction,
  SkillInfo,
  CliEngineStatus,
  CliStatusListResponse,
  CreateMcpServerRequest,
  DiscoveredMcpServer,
  ImportMcpServersRequest,
  ImportMcpServersResponse,
  McpScope,
  McpServerItem,
  McpServerListResponse,
  UpdateMcpServerRequest,
} from "@/types";
import type {
  AgentMemoryOverview,
  MemoryFact, MemoryInput, MemoryOverview,
  AgentMemoryScope,
  AgentMemorySearchResponse,
} from "@/types/agent/agent-memory";
import type {
  AccountLimitsResponse,
  AcpRegistryInstallResponse,
  AcpRegistryResponse,
  Agent,
  AgentModelOptionsResponse,
  ConnectionLimitsEntry,
  CreateAgentRequest,
  EngineAuthProbe,
  OAuthLoginStart,
  ProtocolsResponse,
  AgentTestResult,
  UpdateAgentRequest,
} from "@/types/agent/agent-connection";
import type {
  ApprovalDecision,
  EngineCapabilities,
} from "@/types/agent/assistant";
import { isSessionAttention, isSessionStatus } from "@/types/agent/assistant";
import i18n from "@/i18n";
import {
  consumeSseBody,
  openSseStream,
  type SseStreamHandle,
} from "@/utils/sse-stream";
import {
  API_BASE,
  parseSseJson,
  sseErrorHandler,
  sseHeaders,
  throwIfNotOk,
  withAuth,
  apiTransport,
} from "./transport";
import type {
  AssistantEntriesStreamOptions,
  SuccessResponse,
} from "./types";

function agentMemoryBase(scope: AgentMemoryScope): string {
  return scope.level === "user"
    ? "/agent/memory"
    : `/projects/${encodeURIComponent(scope.projectName)}/agent-memory`;
}

function assistantBase(projectName: string): string {
  return `/projects/${encodeURIComponent(projectName)}/assistant`;
}

function isActiveAgentSession(value: unknown): value is ActiveAgentSession {
  if (!value || typeof value !== "object") return false;
  return "id" in value && typeof value.id === "string" && !!value.id.trim()
    && "project_name" in value && typeof value.project_name === "string" && !!value.project_name.trim()
    && "title" in value && typeof value.title === "string"
    && "updated_at" in value && typeof value.updated_at === "string"
    && "status" in value && isSessionStatus(value.status)
    && "attention" in value && isSessionAttention(value.attention)
    && "episode_id" in value && (value.episode_id === null
      || (typeof value.episode_id === "number" && Number.isSafeInteger(value.episode_id) && value.episode_id > 0));
}

export const agentApi = {
  async getMemoryFacts(scope: AgentMemoryScope, options: { signal?: AbortSignal } = {}): Promise<MemoryOverview> {
    return apiTransport.request(`${agentMemoryBase(scope)}/facts`, options);
  },

  async setMemoryEnabled(scope: AgentMemoryScope, enabled: boolean): Promise<MemoryOverview> {
    return apiTransport.request(`${agentMemoryBase(scope)}/settings`, {
      method: "PUT", body: JSON.stringify({ enabled }),
    });
  },

  async saveMemoryFact(scope: AgentMemoryScope, input: MemoryInput, id?: string): Promise<MemoryFact> {
    const path = `${agentMemoryBase(scope)}/facts${id ? "/" + encodeURIComponent(id) : ""}`;
    return apiTransport.request(path, { method: id ? "PUT" : "POST", body: JSON.stringify(input) });
  },

  async deleteMemoryFact(scope: AgentMemoryScope, id: string): Promise<{ archived: string }> {
    return apiTransport.request(`${agentMemoryBase(scope)}/facts/${encodeURIComponent(id)}`, { method: "DELETE" });
  },

  async getAgentMemory(
    scope: AgentMemoryScope,
    options: { signal?: AbortSignal } = {}
  ): Promise<AgentMemoryOverview> {
    return apiTransport.request(agentMemoryBase(scope), { signal: options.signal });
  },

  async getAgentMemoryFile(
    scope: AgentMemoryScope,
    filename: string,
    options: { signal?: AbortSignal } = {}
  ): Promise<string> {
    const url = `${agentMemoryBase(scope)}/files/${encodeURIComponent(filename)}`;
    const response = await fetch(`${API_BASE}${url}`, withAuth({ signal: options.signal }));
    await throwIfNotOk(response, i18n.t("errors:memory_file_load_failed"));
    return response.text();
  },

  async saveAgentMemoryFile(
    scope: AgentMemoryScope,
    filename: string,
    content: string
  ): Promise<{ name: string }> {
    const url = `${agentMemoryBase(scope)}/files/${encodeURIComponent(filename)}`;
    const response = await fetch(
      `${API_BASE}${url}`,
      withAuth({
        method: "PUT",
        headers: { "Content-Type": "text/plain" },
        body: content,
      })
    );
    await throwIfNotOk(response, i18n.t("errors:memory_file_save_failed"));
    return response.json() as Promise<{ name: string }>;
  },

  async deleteAgentMemoryFile(
    scope: AgentMemoryScope,
    filename: string
  ): Promise<{ name: string }> {
    return apiTransport.request(`${agentMemoryBase(scope)}/files/${encodeURIComponent(filename)}`, {
      method: "DELETE",
    });
  },

  async clearAgentMemory(scope: AgentMemoryScope): Promise<{ cleared: boolean }> {
    return apiTransport.request(`${agentMemoryBase(scope)}/clear`, { method: "POST" });
  },

  async searchAgentMemory(
    scope: AgentMemoryScope,
    query: string,
    options: { limit?: number; rebuild?: boolean; signal?: AbortSignal } = {}
  ): Promise<AgentMemorySearchResponse> {
    const params = new URLSearchParams({ q: query });
    if (options.limit !== undefined) params.set("limit", String(options.limit));
    if (options.rebuild) params.set("rebuild", "true");
    return apiTransport.request(`${agentMemoryBase(scope)}/search?${params.toString()}`, {
      signal: options.signal,
    });
  },

  async rebuildAgentMemoryIndex(
    scope: AgentMemoryScope
  ): Promise<{ rebuilt: boolean; indexed_files: number }> {
    return apiTransport.request(`${agentMemoryBase(scope)}/rebuild-index`, { method: "POST" });
  },

  /** 跨项目运行中或等你确认的会话，供大厅顶栏胶囊直达。 */
  async listActiveAgentSessions(options: { signal?: AbortSignal } = {}): Promise<ActiveAgentSessionsResponse> {
    const data = await apiTransport.request<unknown>("/agent/sessions/active", { signal: options.signal });
    if (!data || typeof data !== "object" || !("sessions" in data)
      || !Array.isArray(data.sessions) || !data.sessions.every(isActiveAgentSession)) {
      throw new TypeError("Invalid active agent sessions response");
    }
    return { sessions: data.sessions };
  },

  async listAssistantSessions(
    projectName: string,
    status: string | null = null,
    options: { signal?: AbortSignal } = {}
  ): Promise<{ sessions: SessionMeta[] }> {
    const params = new URLSearchParams();
    if (status) params.append("status", status);
    const query = params.toString();
    return apiTransport.request(
      `${assistantBase(projectName)}/sessions${query ? "?" + query : ""}`,
      { signal: options.signal }
    );
  },

  async getAssistantSession(
    projectName: string,
    sessionId: string,
    options: { signal?: AbortSignal } = {}
  ): Promise<{ session: SessionMeta }> {
    return apiTransport.request(
      `${assistantBase(projectName)}/sessions/${encodeURIComponent(sessionId)}`,
      { signal: options.signal }
    );
  },

  async listAssistantEntries(
    projectName: string,
    sessionId: string,
    after: number = -1,
    options: { signal?: AbortSignal } = {}
  ): Promise<EntriesResponse> {
    const query = after >= 0 ? `?after=${after}` : "";
    return apiTransport.request(
      `${assistantBase(projectName)}/sessions/${encodeURIComponent(sessionId)}/entries${query}`,
      { signal: options.signal }
    );
  },

  async sendAssistantMessage(
    projectName: string,
    content: string,
    sessionId?: string | null,
    images?: ImagePayload[],
    clientKey?: string,
    sessionConfig?: AgentSessionConfigPatch,
    episodeId?: number,
  ): Promise<AcceptedMessageResponse> {
    const body: Record<string, unknown> = {
      content,
      episode_id: episodeId,
      session_id: sessionId || undefined,
      images: images || [],
      client_key: clientKey || undefined,
    };
    if (!sessionId && sessionConfig) {
      if (sessionConfig.agent_id !== undefined) body.agent_id = sessionConfig.agent_id;
      if (sessionConfig.model !== undefined) body.model = sessionConfig.model;
      if (sessionConfig.reasoning_effort !== undefined) body.reasoning_effort = sessionConfig.reasoning_effort;
      if (sessionConfig.permission_mode !== undefined) body.permission_mode = sessionConfig.permission_mode;
    }
    return apiTransport.request(`${assistantBase(projectName)}/sessions/send`, {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  async updateAssistantSessionConfig(
    projectName: string,
    sessionId: string,
    patch: AgentSessionConfigPatch
  ): Promise<AgentSessionConfigSwitchResponse> {
    return apiTransport.request(
      `${assistantBase(projectName)}/sessions/${encodeURIComponent(sessionId)}/config`,
      {
        method: "PATCH",
        body: JSON.stringify(patch),
      }
    );
  },

  async rewriteAssistantMessage(
    projectName: string,
    sessionId: string,
    anchorEntryUuid: string,
    content: string,
    images?: ImagePayload[],
    clientKey?: string
  ): Promise<AcceptedMessageResponse & { origin_session_id: string | null }> {
    return apiTransport.request(
      `${assistantBase(projectName)}/sessions/${encodeURIComponent(sessionId)}/rewrite`,
      {
        method: "POST",
        body: JSON.stringify({
          anchor_entry_uuid: anchorEntryUuid,
          content,
          images: images || [],
          client_key: clientKey || undefined,
        }),
      }
    );
  },

  async branchAssistantSessionFromSummary(
    projectName: string,
    sessionId: string,
    content = "",
    anchorEntryUuid?: string,
    images?: ImagePayload[],
    clientKey?: string
  ): Promise<AcceptedMessageResponse & { origin_session_id: string | null; branch_mode: "summary" }> {
    return apiTransport.request(
      `${assistantBase(projectName)}/sessions/${encodeURIComponent(sessionId)}/branch-from-summary`,
      {
        method: "POST",
        body: JSON.stringify({
          anchor_entry_uuid: anchorEntryUuid || undefined,
          content,
          images: images || [],
          client_key: clientKey || undefined,
        }),
      }
    );
  },

  async updateQueuedMessage(
    projectName: string,
    sessionId: string,
    { id, revision }: QueuedMessage,
    action: QueuedMessageAction,
  ): Promise<{ id: string; outcome?: "next" | "sent" | "queued" | "unknown" }> {
    const path = `${assistantBase(projectName)}/sessions/${encodeURIComponent(sessionId)}/queued-messages/${encodeURIComponent(id)}`;
    if (action === "send") return apiTransport.request(`${path}/send-now?revision=${revision}`, { method: "POST" });
    if (action === "delete") return apiTransport.request(`${path}?revision=${revision}`, { method: "DELETE" });
    return apiTransport.request(path, { method: "PATCH", body: JSON.stringify({ ...action, revision }) });
  },

  async interruptAssistantSession(
    projectName: string,
    sessionId: string
  ): Promise<SuccessResponse> {
    return apiTransport.request(
      `${assistantBase(projectName)}/sessions/${encodeURIComponent(sessionId)}/interrupt`,
      {
        method: "POST",
      }
    );
  },

  async answerAssistantQuestion(
    projectName: string,
    sessionId: string,
    questionId: string,
    answers: Record<string, string>
  ): Promise<SuccessResponse> {
    return apiTransport.request(
      `${assistantBase(projectName)}/sessions/${encodeURIComponent(sessionId)}/questions/${encodeURIComponent(questionId)}/answer`,
      {
        method: "POST",
        body: JSON.stringify({ answers }),
      }
    );
  },

  async respondAssistantApproval(
    projectName: string,
    sessionId: string,
    approvalId: string,
    decision: ApprovalDecision,
    feedback?: string | null
  ): Promise<SuccessResponse & { status?: "accepted" }> {
    return apiTransport.request(
      `${assistantBase(projectName)}/sessions/${encodeURIComponent(sessionId)}/approvals/${encodeURIComponent(approvalId)}/respond`,
      {
        method: "POST",
        body: JSON.stringify({ decision, feedback: feedback ?? null }),
      }
    );
  },

  getAssistantEntriesStreamUrl(
    projectName: string,
    sessionId: string,
    after: number = -1
  ): string {
    const base = `${API_BASE}${assistantBase(projectName)}/sessions/${encodeURIComponent(sessionId)}/entries/stream`;
    return after >= 0 ? `${base}?after=${after}` : base;
  },

  openAssistantEntriesStream(options: AssistantEntriesStreamOptions): SseStreamHandle {
    return openSseStream({
      url: agentApi.getAssistantEntriesStreamUrl(options.projectName, options.sessionId, options.after ?? -1),
      headers: sseHeaders,
      onOpen: options.onOpen,
      onMessage(message) {
        const payload = parseSseJson(message.data, "session");
        if (payload) options.onEvent(message.event, payload);
      },
      onError: sseErrorHandler(options.onError),
    });
  },

  async listAssistantSkills(
    projectName: string,
    options: { signal?: AbortSignal } = {}
  ): Promise<{ skills: SkillInfo[] }> {
    return apiTransport.request(
      `${assistantBase(projectName)}/skills`,
      { signal: options.signal }
    );
  },

  async deleteAssistantSession(
    projectName: string,
    sessionId: string
  ): Promise<SuccessResponse> {
    return apiTransport.request(
      `${assistantBase(projectName)}/sessions/${encodeURIComponent(sessionId)}`,
      {
        method: "DELETE",
      }
    );
  },

  async getAgentModelOptions(options: { signal?: AbortSignal } = {}): Promise<AgentModelOptionsResponse> {
    return apiTransport.request("/agent/model-options", { signal: options.signal });
  },

  /** 覆盖模型收藏，按传入顺序保存。 */
  async updateAgentModelFavorites(favorites: string[]): Promise<{ favorites: string[] }> {
    return apiTransport.request("/agent/model-favorites", { method: "PUT", body: JSON.stringify({ favorites }) });
  },

  async listAgentProtocols(options: { signal?: AbortSignal } = {}): Promise<ProtocolsResponse> {
    return apiTransport.request("/agent/protocols", { signal: options.signal });
  },

  async listAcpRegistry(options: { signal?: AbortSignal; refresh?: boolean } = {}): Promise<AcpRegistryResponse> {
    const query = options.refresh ? "?refresh=true" : "";
    return apiTransport.request(`/agent/acp/registry${query}`, { signal: options.signal });
  },

  async installAcpRegistryEntry(
    entryId: string,
    payload: { confirmed: boolean; version?: string | null },
  ): Promise<AcpRegistryInstallResponse> {
    return apiTransport.request(`/agent/acp/registry/${encodeURIComponent(entryId)}/install`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  async listAgentEngines(options: { signal?: AbortSignal } = {}): Promise<{ engines: EngineCapabilities[] }> {
    return apiTransport.request("/agent/engines", { signal: options.signal });
  },

  async listAgents(options: { signal?: AbortSignal } = {}): Promise<{ agents: Agent[] }> {
    return apiTransport.request("/agent/agents", { signal: options.signal });
  },

  async getAgentSessionDefaults(
    options: { signal?: AbortSignal } = {}
  ): Promise<AgentSessionDefaultsResponse> {
    return apiTransport.request("/agent/session-defaults", { signal: options.signal });
  },

  async updateAgentSessionDefaults(
    patch: AgentSessionConfigPatch
  ): Promise<AgentSessionDefaultsResponse> {
    return apiTransport.request("/agent/session-defaults", {
      method: "PUT",
      body: JSON.stringify(patch),
    });
  },

  async getAgentModelCapabilities(
    params: {
      agent_id?: number | null;
      model?: string | null;
    },
    options: { signal?: AbortSignal } = {}
  ): Promise<AgentModelCapabilitiesResponse> {
    const query = new URLSearchParams();
    if (params.agent_id !== undefined && params.agent_id !== null) {
      query.set("agent_id", String(params.agent_id));
    }
    if (params.model !== undefined && params.model !== null && params.model.trim()) {
      query.set("model", params.model.trim());
    }
    const qs = query.toString();
    return apiTransport.request(`/agent/model-capabilities${qs ? `?${qs}` : ""}`, { signal: options.signal });
  },

  async createAgent(
    data: CreateAgentRequest,
  ): Promise<Agent> {
    return apiTransport.request("/agent/agents", {
      method: "POST",
      body: JSON.stringify(data),
    });
  },

  async updateAgent(
    id: number,
    data: UpdateAgentRequest,
  ): Promise<Agent> {
    return apiTransport.request(`/agent/agents/${id}`, {
      method: "PATCH",
      body: JSON.stringify(data),
    });
  },

  async cloneAgent(id: number): Promise<Agent> {
    return apiTransport.request(`/agent/agents/${id}/clone`, { method: "POST" });
  },

  async deleteAgent(id: number): Promise<void> {
    return apiTransport.request(`/agent/agents/${id}`, { method: "DELETE" });
  },

  async setDefaultAgent(id: number): Promise<{ agent_id: number }> {
    return apiTransport.request(`/agent/agents/${id}/default`, { method: "POST" });
  },

  // This POST starts a real request. Reconnecting would submit a second test.
  async streamTestAgent(id: number, options: {
    signal: AbortSignal;
    onStatus: (phase: "probing" | "sending") => void;
    onDelta: (text: string) => void;
    onDone: (result: AgentTestResult) => void;
  }): Promise<void> {
    const { signal, onStatus, onDelta, onDone } = options;
    const response = await fetch(`${API_BASE}/agent/agents/${id}/test/stream`, withAuth({
      method: "POST", signal, headers: { Accept: "text/event-stream" },
    }));
    await throwIfNotOk(response, i18n.t("errors:event_stream_connect_failed"));
    if (!response.body) throw new Error(i18n.t("errors:event_stream_ended"));
    let finished = false;
    const parser = createParser({
      onEvent({ event, data }) {
        if (finished || signal.aborted) return;
        const payload = parseSseJson(data, "agent test");
        if (!payload) return;
        if (event === "status" && (payload.phase === "probing" || payload.phase === "sending")) {
          onStatus(payload.phase);
        } else if (event === "delta" && typeof payload.text === "string") {
          onDelta(payload.text);
        } else if (event === "done" && (payload.overall === "ok" || payload.overall === "fail")
          && typeof payload.reply === "string" && typeof payload.latency_ms === "number") {
          finished = true;
          onDone({
            overall: payload.overall, reply: payload.reply, latency_ms: payload.latency_ms,
            diagnosis: payload.diagnosis as AgentTestResult["diagnosis"],
            error: typeof payload.error === "string" ? payload.error : null,
          });
        }
      },
    });
    await consumeSseBody(response.body, parser, () => signal.aborted || finished);
    if (!signal.aborted && !finished) throw new Error(i18n.t("errors:event_stream_ended"));
  },

  async probeAgentOAuth(
    params: { engine_kind?: string; cli_path?: string; state_dir?: string } = {},
    options: { signal?: AbortSignal } = {},
  ): Promise<EngineAuthProbe> {
    const query = new URLSearchParams();
    if (params.engine_kind) query.set("engine_kind", params.engine_kind);
    if (params.cli_path) query.set("cli_path", params.cli_path);
    if (params.state_dir) query.set("state_dir", params.state_dir);
    const qs = query.toString();
    return apiTransport.request(`/agent/oauth/probe${qs ? `?${qs}` : ""}`, { signal: options.signal });
  },

  async startAgentOAuthLogin(data: {
    engine_kind?: string;
    mode?: "browser" | "remote_callback";
    cli_path?: string | null;
    state_dir?: string | null;
  }): Promise<OAuthLoginStart> {
    return apiTransport.request("/agent/oauth/login", {
      method: "POST",
      body: JSON.stringify(data),
    });
  },

  async pollAgentOAuthLogin(loginId: string, engineKind = "claude_code", options: { signal?: AbortSignal } = {}): Promise<OAuthLoginStart> {
    return apiTransport.request(`/agent/oauth/login/${encodeURIComponent(loginId)}?engine_kind=${encodeURIComponent(engineKind)}`, { signal: options.signal });
  },

  async completeAgentOAuthCallback(
    loginId: string,
    data: { engine_kind?: string; callback_url?: string | null; code?: string | null },
  ): Promise<OAuthLoginStart> {
    return apiTransport.request(`/agent/oauth/login/${encodeURIComponent(loginId)}/callback`, {
      method: "POST",
      body: JSON.stringify(data),
    });
  },

  async getAgentLimits(options: { signal?: AbortSignal } = {}): Promise<AccountLimitsResponse> {
    return apiTransport.request("/agent/limits", { signal: options.signal });
  },

  async getAgentAccountLimits(
    id: number,
    options: { signal?: AbortSignal } = {},
  ): Promise<ConnectionLimitsEntry> {
    return apiTransport.request(`/agent/agents/${id}/limits`, { signal: options.signal });
  },

  async listAgentCliStatuses(options: { signal?: AbortSignal } = {}): Promise<CliStatusListResponse> {
    return apiTransport.request("/agent/cli/status", { signal: options.signal });
  },

  async setAgentCliPath(engineKind: string, cliPath: string | null): Promise<CliEngineStatus> {
    return apiTransport.request(`/agent/cli/${encodeURIComponent(engineKind)}/path`, {
      method: "PUT",
      body: JSON.stringify({ cli_path: cliPath }),
    });
  },

  async listMcpServers(
    params: {
      scope?: McpScope;
      scope_id?: string;
      project_name?: string;
      session_id?: string;
      include_effective?: boolean;
    } = {},
    options: { signal?: AbortSignal } = {},
  ): Promise<McpServerListResponse> {
    const query = new URLSearchParams();
    if (params.scope) query.set("scope", params.scope);
    if (params.scope_id !== undefined) query.set("scope_id", params.scope_id);
    if (params.project_name) query.set("project_name", params.project_name);
    if (params.session_id) query.set("session_id", params.session_id);
    if (params.include_effective !== undefined) query.set("include_effective", String(params.include_effective));
    const qs = query.toString();
    return apiTransport.request(`/mcp-servers${qs ? `?${qs}` : ""}`, { signal: options.signal });
  },

  async createMcpServer(data: CreateMcpServerRequest): Promise<McpServerItem> {
    return apiTransport.request("/mcp-servers", {
      method: "POST",
      body: JSON.stringify(data),
    });
  },

  async updateMcpServer(id: number, data: UpdateMcpServerRequest): Promise<McpServerItem> {
    return apiTransport.request(`/mcp-servers/${id}`, {
      method: "PATCH",
      body: JSON.stringify(data),
    });
  },

  async deleteMcpServer(id: number): Promise<void> {
    return apiTransport.request(`/mcp-servers/${id}`, { method: "DELETE" });
  },

  async discoverLocalMcpServers(
    params: { scope?: McpScope; scope_id?: string } = {},
    options: { signal?: AbortSignal } = {},
  ): Promise<{ discovered: DiscoveredMcpServer[] }> {
    const query = new URLSearchParams();
    if (params.scope) query.set("scope", params.scope);
    if (params.scope_id) query.set("scope_id", params.scope_id);
    const qs = query.toString();
    return apiTransport.request(`/mcp-servers/discover${qs ? `?${qs}` : ""}`, { signal: options.signal });
  },

  async importLocalMcpServers(data: ImportMcpServersRequest): Promise<ImportMcpServersResponse> {
    return apiTransport.request("/mcp-servers/import", {
      method: "POST",
      body: JSON.stringify(data),
    });
  },
};
