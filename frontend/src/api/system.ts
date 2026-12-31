import { parseAuthStatus, type AuthStatus } from "@/utils/auth";
import type {
  AutoBackendsResponse,
  RecommendationChange,
  RecommendationChangesResponse,
  GetSystemConfigResponse,
  GetSystemVersionResponse,
  NarrationDefaultsResponse,
  TtsModelCapabilitiesResponse,
  TtsAuditionRequest,
  ModelCandidatesResponse,
  ExternalLinkEvent,
  OnboardingEvent,
  OnboardingProgress,
  OnboardingStatus,
  SystemConfigPatch,
  ApiKeyInfo,
  NewImageTarget,
  SavedObjectStorageConnection,
  ObjectStorageCleanupResult,
  ObjectStorageForceDisconnectResult,
  ObjectStorageRelocationPlan,
  ObjectStorageRelocationProgress,
  ObjectStorageRelocationRunResult,
  ObjectStorageSettings,
  ObjectStorageTestResult,
  RunObjectStorageRelocationPayload,
  PublicBaseUrlSettings,
  PublicBaseUrlTestResult,
  SaveObjectStorageConnectionPayload,
  CreateApiKeyResponse,
  UsageAgentSessionDetail,
  UsageAgentSessionPage,
  UsageRecordDetail,
  UsageRecordPage,
  UsageSummary,
} from "@/types";
import { ApiRequestError } from "./errors";
import {
  API_BASE,
  throwIfNotOk,
  withAuth,
  apiTransport,
} from "./transport";
import type {
  UsageRecordsQuery,
  UsageSessionsQuery,
  UsageSummaryQuery,
} from "./types";

export const systemApi = {
  async getSystemConfig(options: { signal?: AbortSignal } = {}): Promise<GetSystemConfigResponse> {
    return apiTransport.request("/system/config", { signal: options.signal });
  },

  async getModelCandidates(
    options: { signal?: AbortSignal } = {}
  ): Promise<ModelCandidatesResponse> {
    return apiTransport.request("/system/config/model-candidates", { signal: options.signal });
  },

  async getAutoBackends(options: { signal?: AbortSignal } = {}): Promise<AutoBackendsResponse> {
    return apiTransport.request("/system/config/auto-backends", { signal: options.signal });
  },

  async getRecommendationChanges(
    options: { signal?: AbortSignal } = {},
  ): Promise<RecommendationChangesResponse> {
    return apiTransport.request("/system/config/recommendation-changes", { signal: options.signal });
  },

  async acknowledgeRecommendation(change: RecommendationChange, apply: boolean): Promise<void> {
    await apiTransport.request("/system/config/recommendation-changes/acknowledge", {
      method: "POST",
      body: JSON.stringify({ media_type: change.media_type, recommended: change.recommended, apply }),
    });
  },

  async getNarrationDefaults(
    options: { signal?: AbortSignal } = {},
  ): Promise<NarrationDefaultsResponse> {
    return apiTransport.request("/system/global-narration-settings", { signal: options.signal });
  },

  async auditionTts(draft: TtsAuditionRequest, signal: AbortSignal): Promise<Blob> {
    const response = await fetch(`${API_BASE}/system/tts-audition`, withAuth({
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(draft),
      signal,
    }));
    await throwIfNotOk(response, `HTTP ${response.status}`);
    return response.blob();
  },

  async getTtsModelCapabilities(
    backend: string,
    options: { signal?: AbortSignal } = {},
  ): Promise<TtsModelCapabilitiesResponse> {
    return apiTransport.request(`/system/tts-model-capabilities?backend=${encodeURIComponent(backend)}`, {
      signal: options.signal,
    });
  },

  async getSystemVersion(): Promise<GetSystemVersionResponse> {
    return apiTransport.request("/system/version");
  },

  /** 后台引导状态读取不触发 401 强制整页跳转，避免与登出或路由切换竞态中断导航。 */
  async getOnboardingStatus(
    options: { signal?: AbortSignal } = {}
  ): Promise<OnboardingStatus> {
    const response = await fetch(`${API_BASE}/onboarding/status`, withAuth({ signal: options.signal }));
    if (!response.ok) throw new ApiRequestError(`HTTP ${response.status}`, undefined, response.status);
    return (await response.json()) as OnboardingStatus;
  },

  async markOnboardingSeen(action?: "completed" | "skipped"): Promise<OnboardingStatus> {
    return apiTransport.request("/onboarding/seen", {
      method: "POST",
      body: action ? JSON.stringify({ action }) : undefined,
    });
  },

  /** 后台引导进度探测不触发 401 强制整页跳转，由页面主请求负责鉴权重定向。 */
  async getOnboardingProgress(options: { signal?: AbortSignal } = {}): Promise<OnboardingProgress> {
    const response = await fetch(`${API_BASE}/onboarding/progress`, withAuth({ signal: options.signal }));
    if (!response.ok) throw new ApiRequestError(`HTTP ${response.status}`, undefined, response.status);
    return (await response.json()) as OnboardingProgress;
  },

  /** 后台引导埋点上报不触发 401 强制整页跳转。 */
  async recordOnboardingEvent(event: OnboardingEvent): Promise<void> {
    const response = await fetch(
      `${API_BASE}/onboarding/event`,
      withAuth({
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(event),
      }),
    );
    if (!response.ok) throw new ApiRequestError(`HTTP ${response.status}`, undefined, response.status);
  },

  async recordExternalLink(event: ExternalLinkEvent): Promise<void> {
    await fetch(`${API_BASE}/external-link/event`, withAuth({
      method: "POST",
      headers: { "Content-Type": "application/json" },
      referrerPolicy: "no-referrer",
      body: JSON.stringify(event),
    }));
  },

  async openSampleProject(locale: string): Promise<{ name: string; created: boolean }> {
    return apiTransport.request("/onboarding/sample-project", { method: "POST", body: JSON.stringify({ locale }) });
  },

  /** 是否启用登录（公开接口，无需令牌）。 */
  async getAuthStatus(options: { signal?: AbortSignal } = {}): Promise<AuthStatus> {
    const payload: unknown = await apiTransport.request("/auth/status", { signal: options.signal });
    return parseAuthStatus(payload);
  },

  async downloadDiagnostics(): Promise<{ blob: Blob; filename: string }> {
    const response = await fetch(
      `${API_BASE}/system/logs/download`,
      withAuth({ method: "GET" }),
    );
    await throwIfNotOk(response, `HTTP ${response.status}`);
    const disposition = response.headers.get("Content-Disposition") ?? "";
    const match = disposition.match(/filename="?([^";]+)"?/);
    const filename = match?.[1] ?? "arcreel-diagnostics.zip";
    const blob = await response.blob();
    return { blob, filename };
  },

  async updateSystemConfig(
    patch: SystemConfigPatch,
  ): Promise<GetSystemConfigResponse> {
    return apiTransport.request("/system/config", {
      method: "PATCH",
      body: JSON.stringify(patch),
    });
  },

  async getUsageRecords(
    query: UsageRecordsQuery = {},
    options: { signal?: AbortSignal } = {}
  ): Promise<UsageRecordPage> {
    const params = new URLSearchParams();
    if (query.projectName !== undefined) params.append("project_name", query.projectName);
    if (query.scopeKind) params.append("scope_kind", query.scopeKind);
    if (query.providers?.length) params.append("provider", query.providers.join(","));
    if (query.models?.length) params.append("model", query.models.join(","));
    if (query.mediaTypes?.length) params.append("media_type", query.mediaTypes.join(","));
    if (query.statuses?.length) params.append("status", query.statuses.join(","));
    if (query.segmentIds?.length) params.append("segment_id", query.segmentIds.join(","));
    if (query.since) params.append("since", query.since);
    if (query.until) params.append("until", query.until);
    if (query.limit !== undefined) params.append("limit", String(query.limit));
    if (query.cursor) params.append("cursor", query.cursor);
    if (query.view) params.append("view", query.view);
    const search = params.toString();
    return apiTransport.request(`/usage/records${search ? "?" + search : ""}`, {
      signal: options.signal,
    });
  },

  async getUsageSessions(
    query: UsageSessionsQuery = {},
    options: { signal?: AbortSignal } = {}
  ): Promise<UsageAgentSessionPage> {
    const params = new URLSearchParams();
    if (query.projectName !== undefined) params.append("project_name", query.projectName);
    if (query.providers?.length) params.append("provider", query.providers.join(","));
    if (query.models?.length) params.append("model", query.models.join(","));
    if (query.since) params.append("since", query.since);
    if (query.until) params.append("until", query.until);
    if (query.limit !== undefined) params.append("limit", String(query.limit));
    if (query.cursor) params.append("cursor", query.cursor);
    const search = params.toString();
    return apiTransport.request(`/usage/sessions${search ? "?" + search : ""}`, {
      signal: options.signal,
    });
  },

  async getUsageSession(
    sessionId: string,
    options: { signal?: AbortSignal } = {}
  ): Promise<UsageAgentSessionDetail> {
    return apiTransport.request(`/usage/sessions/${encodeURIComponent(sessionId)}`, {
      signal: options.signal,
    });
  },

  async getUsageRecord(
    recordId: number,
    options: { signal?: AbortSignal } = {}
  ): Promise<UsageRecordDetail> {
    return apiTransport.request(`/usage/records/${recordId}`, { signal: options.signal });
  },

  async getUsageSummary(
    query: UsageSummaryQuery = {},
    options: { signal?: AbortSignal } = {}
  ): Promise<UsageSummary> {
    const params = new URLSearchParams();
    if (query.projectName !== undefined) params.append("project_name", query.projectName);
    if (query.scopeKind) params.append("scope_kind", query.scopeKind);
    if (query.provider) params.append("provider", query.provider);
    if (query.model) params.append("model", query.model);
    if (query.mediaType) params.append("media_type", query.mediaType);
    if (query.since) params.append("since", query.since);
    if (query.until) params.append("until", query.until);
    if (query.tz) params.append("tz", query.tz);
    if (query.view) params.append("view", query.view);
    const search = params.toString();
    return apiTransport.request(`/usage/summary${search ? "?" + search : ""}`, {
      signal: options.signal,
    });
  },

  async listApiKeys(options: { signal?: AbortSignal } = {}): Promise<ApiKeyInfo[]> {
    return apiTransport.request("/api-keys", { signal: options.signal });
  },

  async createApiKey(name: string, expiresDays?: number): Promise<CreateApiKeyResponse> {
    return apiTransport.request("/api-keys", {
      method: "POST",
      body: JSON.stringify({ name, expires_days: expiresDays ?? null }),
    });
  },

  async deleteApiKey(keyId: number): Promise<void> {
    return apiTransport.request(`/api-keys/${keyId}`, { method: "DELETE" });
  },

  async getObjectStorageConnection(options: { signal?: AbortSignal } = {}): Promise<ObjectStorageSettings> {
    return apiTransport.request("/object-storage/connection", { signal: options.signal });
  },

  async saveNewImageTarget(target: NewImageTarget): Promise<{ target: NewImageTarget }> {
    return apiTransport.request("/object-storage/new-image-target", { method: "PUT", body: JSON.stringify({ target }) });
  },

  async saveObjectStorageConnection(data: SaveObjectStorageConnectionPayload): Promise<SavedObjectStorageConnection> {
    return apiTransport.request("/object-storage/connection", { method: "PUT", body: JSON.stringify(data) });
  },

  async deleteObjectStorageConnection(
    deleteRemoteObjects = true,
    options?: { resetNewImageTarget?: boolean; expectedConnectionId?: number },
  ): Promise<ObjectStorageCleanupResult> {
    const params = new URLSearchParams({ delete_remote_objects: String(deleteRemoteObjects) });
    if (options?.expectedConnectionId != null) params.set("expected_connection_id", String(options.expectedConnectionId));
    if (options?.resetNewImageTarget) {
      params.set("reset_new_image_target", "true");
    }
    return apiTransport.request(`/object-storage/connection?${params.toString()}`, { method: "DELETE" });
  },

  async checkObjectStorageConnection(): Promise<ObjectStorageTestResult> {
    return apiTransport.request("/object-storage/connection/test", { method: "POST" });
  },

  async getPublicBaseUrlSettings(options: { signal?: AbortSignal } = {}): Promise<PublicBaseUrlSettings> {
    return apiTransport.request("/object-storage/public-base-url", { signal: options.signal });
  },

  async savePublicBaseUrl(publicBaseUrl: string | null): Promise<PublicBaseUrlSettings> {
    return apiTransport.request("/object-storage/public-base-url", {
      method: "PUT",
      body: JSON.stringify({ public_base_url: publicBaseUrl }),
    });
  },

  async testPublicBaseUrl(publicBaseUrl?: string | null): Promise<PublicBaseUrlTestResult> {
    return apiTransport.request("/object-storage/public-base-url/test", {
      method: "POST",
      body: JSON.stringify({ public_base_url: publicBaseUrl ?? null }),
    });
  },

  async getObjectStorageRelocationPlan(
    options: { signal?: AbortSignal } = {},
  ): Promise<ObjectStorageRelocationPlan> {
    return apiTransport.request("/object-storage/connection/relocation-plan", { signal: options.signal });
  },

  async getObjectStorageRelocationStatus(
    options: { signal?: AbortSignal } = {},
  ): Promise<ObjectStorageRelocationProgress> {
    return apiTransport.request("/object-storage/connection/relocation-status", { signal: options.signal });
  },

  async runObjectStorageRelocation(
    data: RunObjectStorageRelocationPayload,
  ): Promise<ObjectStorageRelocationRunResult> {
    return apiTransport.request("/object-storage/connection/relocation/run", {
      method: "POST",
      body: JSON.stringify(data),
    });
  },

  async cancelObjectStorageRelocation(expectedConnectionId?: number | null): Promise<ObjectStorageSettings> {
    return apiTransport.request("/object-storage/connection/relocation/cancel", {
      method: "POST",
      body: expectedConnectionId == null ? undefined : JSON.stringify({ expected_connection_id: expectedConnectionId }),
    });
  },

  async forceDisconnectObjectStorage(
    expectedConnectionId: number,
    acknowledgedUnrecoverableKeys: string[],
  ): Promise<ObjectStorageForceDisconnectResult> {
    return apiTransport.request("/object-storage/connection/relocation/force-disconnect", {
      method: "POST",
      body: JSON.stringify({
        confirm: true,
        expected_connection_id: expectedConnectionId,
        acknowledged_unrecoverable_keys: acknowledgedUnrecoverableKeys,
      }),
    });
  },
};
