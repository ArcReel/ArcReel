import type {
  BillingMode,
  ProviderInfo,
  CatalogEntryHit,
  CatalogSearchResponse,
  NewCatalogEntry,
  NewEntryHints,
  MediaType,
  ProviderConfigDetail,
  ConnectivityCheckResult,
  ProviderModelTestResult,
  ProviderCredential,
  CustomProviderInfo,
  CustomProviderCreateRequest,
  CustomProviderFullUpdateRequest,
  ProviderMultiplierInfo,
  ProviderModelItem,
  ProviderModelsResponse,
  FetchProviderModelsResponse,
  AddProviderModelRequest,
  AddProviderModelResponse,
  ProviderModelDetail,
  ProviderModelReferences,
  ProviderModelSettingsUpdate,
  CatalogEntryKey,
  DiscoverModelsResponse,
  EndpointDescriptor,
  ComfyuiInferResponse,
  ComfyuiMediaType,
  CustomEndpointInfo,
  MarketEntryAggregate,
  MarketSubmission,
  MarketSubmissionDiagnostic,
  MarketSubmissionDraft,
  MarketEntryListResponse,
  MarketEntryDetail,
  MarketEntryInstallation,
  MarketSkillInstallation,
  OfficialServiceState,
  MarketSourceInfo,
  MarketSourceListResponse,
  EndpointDefinition,
  EndpointValidateResponse,
  EndpointTestParameters,
  EndpointTestCredentials,
  EndpointTestAssets,
  EndpointPreviewResponse,
  EndpointStageReport,
  EndpointTestStage,
  TrialRunInfo,
  TrialRunModelRef,
} from "@/types";
import i18n from "@/i18n";
import {
  API_BASE,
  throwIfNotOk,
  withAuth,
  apiTransport,
} from "./transport";

export interface SubmissionLimits {
  max_files: number;
  max_total_bytes: number;
}

interface SubmissionCapabilities {
  supported_types: string[];
  limits: Partial<Record<string, SubmissionLimits>>;
}

function encodePath(value: string): string {
  return value.split("/").map(encodeURIComponent).join("/");
}

function endpointTestRequest(
  body: unknown,
  assets: EndpointTestAssets = {},
  signal?: AbortSignal,
): RequestInit {
  const files = Object.entries(assets).flatMap(([source, items]) =>
    (items ?? []).map((file) => [source, file] as const),
  );
  if (files.length === 0) return { method: "POST", body: JSON.stringify(body), signal };
  const form = new FormData();
  form.append("payload", JSON.stringify(body));
  for (const [source, file] of files) form.append(source, file);
  return { method: "POST", headers: {}, body: form, signal };
}

export const providersApi = {
  async searchCatalogEntries(
    query: { q?: string; mediaType?: MediaType } = {},
    options: { signal?: AbortSignal } = {}
  ): Promise<CatalogSearchResponse> {
    const params = new URLSearchParams();
    if (query.q) params.set("q", query.q);
    if (query.mediaType) params.set("media_type", query.mediaType);
    const qs = params.toString();
    return apiTransport.request(`/catalog/entries${qs ? `?${qs}` : ""}`, { signal: options.signal });
  },

  async getNewEntryHints(
    query: { name: string; mediaType: MediaType },
    options: { signal?: AbortSignal } = {}
  ): Promise<NewEntryHints> {
    const params = new URLSearchParams({ name: query.name, media_type: query.mediaType });
    return apiTransport.request(`/catalog/new-entry-hints?${params}`, { signal: options.signal });
  },

  async createCatalogEntry(entry: NewCatalogEntry): Promise<CatalogEntryHit> {
    return apiTransport.request("/catalog/entries", { method: "POST", body: JSON.stringify(entry) });
  },

  async getProviders(
    options: { signal?: AbortSignal } = {}
  ): Promise<{ providers: ProviderInfo[] }> {
    return apiTransport.request("/providers", { signal: options.signal });
  },

  async getProviderConfig(
    id: string,
    options: { signal?: AbortSignal } = {}
  ): Promise<ProviderConfigDetail> {
    return apiTransport.request(`/providers/${encodeURIComponent(id)}/config`, { signal: options.signal });
  },

  async patchProviderConfig(
    id: string,
    patch: Record<string, string | null>
  ): Promise<void> {
    return apiTransport.request(`/providers/${encodeURIComponent(id)}/config`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    });
  },

  async getProviderMultiplier(
    id: string,
    options: { signal?: AbortSignal } = {}
  ): Promise<ProviderMultiplierInfo> {
    return apiTransport.request(`/providers/${encodeURIComponent(id)}/multiplier`, { signal: options.signal });
  },

  async setProviderMultiplier(id: string, multiplier: number | null): Promise<ProviderMultiplierInfo> {
    return apiTransport.request(`/providers/${encodeURIComponent(id)}/multiplier`, {
      method: "PUT",
      body: JSON.stringify({ multiplier }),
    });
  },

  async listProviderModels(
    id: string,
    options: { signal?: AbortSignal } = {}
  ): Promise<ProviderModelsResponse> {
    return apiTransport.request(`/providers/${encodeURIComponent(id)}/models`, { signal: options.signal });
  },

  async batchProviderModels(id: string, action: "enable" | "disable" | "delete", modelIds: string[]): Promise<void> {
    return apiTransport.request(`/providers/${encodeURIComponent(id)}/models/batch`, {
      method: "POST",
      body: JSON.stringify({ action, model_ids: modelIds }),
    });
  },

  async syncProviderModels(id: string): Promise<{
    added: number; updated: number; removed: number; skipped: string[]; warnings: string[];
  }> {
    return apiTransport.request(`/providers/${encodeURIComponent(id)}/models/sync`, { method: "POST" });
  },

  async discoverProviderModels(
    id: string,
    options: { signal?: AbortSignal } = {}
  ): Promise<FetchProviderModelsResponse> {
    return apiTransport.request(`/providers/${encodeURIComponent(id)}/models/discover`, {
      method: "POST",
      signal: options.signal,
    });
  },

  async testProviderModel(
    id: string,
    modelId: string,
    options: { signal?: AbortSignal } = {}
  ): Promise<ProviderModelTestResult> {
    return apiTransport.request(`/providers/${encodeURIComponent(id)}/models/test`, {
      method: "POST",
      body: JSON.stringify({ model_id: modelId }),
      signal: options.signal,
    });
  },

  async addProviderModel(id: string, body: AddProviderModelRequest): Promise<AddProviderModelResponse> {
    return apiTransport.request(`/providers/${encodeURIComponent(id)}/models`, {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  async setProviderModelEnabled(id: string, modelId: string, enabled: boolean): Promise<ProviderModelItem> {
    return apiTransport.request(`/providers/${encodeURIComponent(id)}/models/enabled`, {
      method: "PUT",
      body: JSON.stringify({ model_id: modelId, enabled }),
    });
  },

  async getProviderModel(
    id: string,
    modelId: string,
    options: { signal?: AbortSignal } = {}
  ): Promise<ProviderModelDetail> {
    return apiTransport.request(`/providers/${encodeURIComponent(id)}/models/${encodePath(modelId)}`, {
      signal: options.signal,
    });
  },

  async updateProviderModel(
    id: string,
    modelId: string,
    settings: ProviderModelSettingsUpdate
  ): Promise<ProviderModelDetail> {
    return apiTransport.request(`/providers/${encodeURIComponent(id)}/models/${encodePath(modelId)}`, {
      method: "PATCH",
      body: JSON.stringify(settings),
    });
  },

  async restoreCatalogEntry(key: CatalogEntryKey): Promise<void> {
    await apiTransport.request("/catalog/entries/restore-official", { method: "POST", body: JSON.stringify(key) });
  },

  async removeProviderModel(id: string, modelId: string): Promise<void> {
    await apiTransport.request(`/providers/${encodeURIComponent(id)}/models/${encodePath(modelId)}`, { method: "DELETE" });
  },

  async getProviderModelReferences(
    id: string,
    modelId: string,
    options: { signal?: AbortSignal } = {}
  ): Promise<ProviderModelReferences> {
    const params = new URLSearchParams({ model_id: modelId });
    return apiTransport.request(`/providers/${encodeURIComponent(id)}/model-references?${params}`, { signal: options.signal });
  },

  async checkProviderConnectivity(
    id: string,
    credentialId?: number,
    options: { signal?: AbortSignal } = {},
  ): Promise<ConnectivityCheckResult> {
    const params = credentialId != null ? `?credential_id=${credentialId}` : "";
    return apiTransport.request(`/providers/${encodeURIComponent(id)}/test${params}`, {
      method: "POST",
      signal: options.signal,
    });
  },

  async listCredentials(providerId: string, options: { signal?: AbortSignal } = {}): Promise<{ credentials: ProviderCredential[] }> {
    return apiTransport.request(`/providers/${encodeURIComponent(providerId)}/credentials`, { signal: options.signal });
  },

  async createCredential(
    providerId: string,
    data: {
      name: string;
      api_key?: string;
      base_url?: string;
      access_key?: string;
      secret_key?: string;
      billing_mode?: "metered" | "subscription";
    },
  ): Promise<ProviderCredential> {
    return apiTransport.request(`/providers/${encodeURIComponent(providerId)}/credentials`, {
      method: "POST",
      body: JSON.stringify(data),
    });
  },

  async updateCredential(
    providerId: string,
    credId: number,
    data: {
      name?: string;
      api_key?: string;
      base_url?: string;
      access_key?: string;
      secret_key?: string;
      billing_mode?: "metered" | "subscription";
    },
  ): Promise<void> {
    return apiTransport.request(
      `/providers/${encodeURIComponent(providerId)}/credentials/${credId}`,
      { method: "PATCH", body: JSON.stringify(data) },
    );
  },

  async deleteCredential(providerId: string, credId: number): Promise<void> {
    return apiTransport.request(
      `/providers/${encodeURIComponent(providerId)}/credentials/${credId}`,
      { method: "DELETE" },
    );
  },

  async activateCredential(providerId: string, credId: number): Promise<void> {
    return apiTransport.request(
      `/providers/${encodeURIComponent(providerId)}/credentials/${credId}/activate`,
      { method: "POST" },
    );
  },

  async uploadVertexCredential(name: string, file: File, billingMode?: BillingMode): Promise<ProviderCredential> {
    const formData = new FormData();
    formData.append("file", file);
    const params = new URLSearchParams({ name });
    if (billingMode) params.set("billing_mode", billingMode);
    const url = `/providers/gemini-vertex/credentials/upload?${params}`;
    const response = await fetch(
      `${API_BASE}${url}`,
      withAuth({ method: "POST", body: formData }),
    );
    await throwIfNotOk(response, i18n.t("errors:credential_upload_failed"));
    return response.json() as Promise<ProviderCredential>;
  },

  async listCustomProviders(
    options: { signal?: AbortSignal } = {}
  ): Promise<{ providers: CustomProviderInfo[] }> {
    return apiTransport.request("/custom-providers", { signal: options.signal });
  },

  async listEndpointCatalog(): Promise<{ endpoints: EndpointDescriptor[] }> {
    return apiTransport.request("/custom-providers/endpoints");
  },

  async createCustomProvider(data: CustomProviderCreateRequest): Promise<CustomProviderInfo> {
    return apiTransport.request("/custom-providers", { method: "POST", body: JSON.stringify(data) });
  },

  async getCustomProvider(id: number, options: { signal?: AbortSignal } = {}): Promise<CustomProviderInfo> {
    return apiTransport.request(`/custom-providers/${id}`, { signal: options.signal });
  },

  async updateCustomProvider(id: number, data: Partial<Omit<CustomProviderCreateRequest, "discovery_format" | "models" | "image_max_workers" | "video_max_workers" | "audio_max_workers">>): Promise<void> {
    return apiTransport.request(`/custom-providers/${id}`, { method: "PATCH", body: JSON.stringify(data) });
  },

  async fullUpdateCustomProvider(id: number, data: CustomProviderFullUpdateRequest): Promise<CustomProviderInfo> {
    return apiTransport.request(`/custom-providers/${id}`, { method: "PUT", body: JSON.stringify(data) });
  },

  async deleteCustomProvider(id: number): Promise<void> {
    return apiTransport.request(`/custom-providers/${id}`, { method: "DELETE" });
  },

  async discoverModels(
    data: { discovery_format: string; base_url: string; api_key: string },
    options: { signal?: AbortSignal } = {}
  ): Promise<DiscoverModelsResponse> {
    return apiTransport.request("/custom-providers/discover", {
      method: "POST",
      body: JSON.stringify(data),
      signal: options.signal,
    });
  },

  async checkCustomConnectivity(
    data: { discovery_format: string; base_url: string; api_key: string },
    options: { signal?: AbortSignal } = {},
  ): Promise<ConnectivityCheckResult> {
    return apiTransport.request("/custom-providers/test", {
      method: "POST",
      body: JSON.stringify(data),
      signal: options.signal,
    });
  },

  async checkCustomConnectivityById(
    id: number,
    options: { signal?: AbortSignal } = {},
  ): Promise<ConnectivityCheckResult> {
    return apiTransport.request(`/custom-providers/${id}/test`, {
      method: "POST",
      signal: options.signal,
    });
  },

  async listMarketSources(
    options: { signal?: AbortSignal } = {},
  ): Promise<MarketSourceListResponse> {
    return apiTransport.request("/market/sources", { signal: options.signal });
  },

  async addMarketSource(body: {
    address: string;
    display_name?: string;
  }): Promise<MarketSourceInfo> {
    return apiTransport.request("/market/sources", { method: "POST", body: JSON.stringify(body) });
  },

  async updateMarketSource(
    id: number,
    patch: { display_name?: string; is_enabled?: boolean },
  ): Promise<MarketSourceInfo> {
    return apiTransport.request(`/market/sources/${id}`, { method: "PATCH", body: JSON.stringify(patch) });
  },

  async deleteMarketSource(id: number): Promise<void> {
    return apiTransport.request(`/market/sources/${id}`, { method: "DELETE" });
  },

  async reorderMarketSources(ids: number[]): Promise<MarketSourceListResponse> {
    return apiTransport.request("/market/sources/order", { method: "PUT", body: JSON.stringify({ ids }) });
  },

  async refreshMarketSource(id: number): Promise<MarketSourceInfo> {
    return apiTransport.request(`/market/sources/${id}/refresh`, { method: "POST" });
  },

  async refreshMarketSources(
    options: { staleOnly?: boolean; signal?: AbortSignal } = {},
  ): Promise<MarketSourceListResponse> {
    const query = options.staleOnly ? "?stale_only=true" : "";
    return apiTransport.request(`/market/refresh${query}`, { method: "POST", signal: options.signal });
  },

  async listMarketEntries(
    options: { type?: string; project?: string; signal?: AbortSignal } = {},
  ): Promise<MarketEntryListResponse> {
    const query = new URLSearchParams({ type: options.type ?? "endpoint" });
    if (options.project) query.set("project", options.project);
    return apiTransport.request(`/market/entries?${query}`, { signal: options.signal });
  },

  async getMarketEntry(sourceId: number, slug: string, options: { signal?: AbortSignal } = {}): Promise<MarketEntryDetail> {
    return apiTransport.request(`/market/sources/${sourceId}/entries/${encodeURIComponent(slug)}`, options);
  },

  async getMarketEntryDefinition(sourceId: number, slug: string, options: { signal?: AbortSignal } = {}): Promise<{ definition: unknown; entry_matches_definition: boolean; definition_digest: string | null }> {
    return apiTransport.request(`/market/sources/${sourceId}/entries/${encodeURIComponent(slug)}/definition`, options);
  },

  async installMarketEntry(sourceId: number, slug: string, definitionDigest: string, overwriteEndpointId?: number): Promise<{ endpoint: CustomEndpointInfo; installation: MarketEntryInstallation }> {
    return apiTransport.request(`/market/sources/${sourceId}/entries/${encodeURIComponent(slug)}/install`, {
      method: "POST", body: JSON.stringify({ definition_digest: definitionDigest, overwrite_endpoint_id: overwriteEndpointId }),
    });
  },

  previewMarketSkill(sourceId: number, slug: string, signal: AbortSignal) {
    return apiTransport.request<{
      content: string;
      version: string;
      has_scripts: boolean;
      icon?: string | null;
      files: import("./skills").SkillFile[];
      installed_anywhere?: boolean;
      digest: string;
    }>(`/market/sources/${sourceId}/entries/${encodeURIComponent(slug)}/skill`, { signal });
  },

  installMarketSkill(sourceId: number, slug: string, digest: string, project: string | undefined, confirm: boolean) {
    return apiTransport.request<MarketSkillInstallation>(`/market/sources/${sourceId}/entries/${encodeURIComponent(slug)}/skill`, {
      method: "POST", body: JSON.stringify({ digest, project, confirm_overwrite: confirm }),
    });
  },

  async getMarketEntryIcon(
    sourceId: number,
    slug: string,
    version: string,
    options: { signal?: AbortSignal } = {},
  ): Promise<Blob> {
    const url = `/market/sources/${sourceId}/entries/${encodeURIComponent(slug)}/icon?v=${encodeURIComponent(version)}`;
    const response = await fetch(`${API_BASE}${url}`, withAuth({ signal: options.signal }));
    await throwIfNotOk(response, i18n.t("errors:market_icon_load_failed"));
    return response.blob();
  },

  async getOfficialService(options: { signal?: AbortSignal } = {}): Promise<OfficialServiceState> {
    return apiTransport.request("/official-service", { signal: options.signal });
  },

  async updateOfficialService(patch: {
    enabled?: boolean;
    notice_seen?: boolean;
  }): Promise<OfficialServiceState> {
    return apiTransport.request("/official-service", { method: "PATCH", body: JSON.stringify(patch) });
  },

  async resetOfficialInstanceId(): Promise<OfficialServiceState> {
    return apiTransport.request("/official-service/instance-id/reset", { method: "POST" });
  },

  async listMarketEntryAggregates(
    options: { signal?: AbortSignal; type?: "all" | "endpoint" | "skill" } = {},
  ): Promise<{ items: MarketEntryAggregate[] }> {
    return apiTransport.request(`/market/entries/aggregates?type=${options.type ?? "endpoint"}`, { signal: options.signal });
  },

  async rateMarketEntry(sourceId: number, slug: string, stars: number, project?: string): Promise<void> {
    return apiTransport.request(`/market/sources/${sourceId}/entries/${encodeURIComponent(slug)}/rating`, {
      method: "PUT",
      body: JSON.stringify({ stars, project }),
    });
  },

  async getSubmissionCapabilities(options: { signal?: AbortSignal } = {}): Promise<SubmissionCapabilities> {
    return apiTransport.request("/market/submissions/capabilities", { signal: options.signal });
  },

  async checkMarketSubmission(
    draft: MarketSubmissionDraft,
    options: { signal?: AbortSignal } = {},
  ): Promise<{ diagnostics: MarketSubmissionDiagnostic[] }> {
    return apiTransport.request("/market/submissions/check", {
      method: "POST",
      body: JSON.stringify(draft),
      signal: options.signal,
    });
  },

  async createMarketSubmission(
    draft: MarketSubmissionDraft & { github_username: string | null },
  ): Promise<MarketSubmission> {
    return apiTransport.request("/market/submissions", { method: "POST", body: JSON.stringify(draft) });
  },

  async listMarketSubmissions(
    options: { signal?: AbortSignal } = {},
  ): Promise<{ submissions: MarketSubmission[] }> {
    return apiTransport.request("/market/submissions", { signal: options.signal });
  },

  async listCustomEndpoints(
    options: { signal?: AbortSignal } = {},
  ): Promise<{ endpoints: CustomEndpointInfo[] }> {
    return apiTransport.request("/custom-endpoints", { signal: options.signal });
  },

  async createCustomEndpoint(definition: unknown): Promise<CustomEndpointInfo> {
    return apiTransport.request("/custom-endpoints", { method: "POST", body: JSON.stringify(definition) });
  },

  async updateCustomEndpoint(id: number, definition: unknown): Promise<CustomEndpointInfo> {
    return apiTransport.request(`/custom-endpoints/${id}`, { method: "PUT", body: JSON.stringify(definition) });
  },

  async deleteCustomEndpoint(id: number): Promise<void> {
    return apiTransport.request(`/custom-endpoints/${id}`, { method: "DELETE" });
  },

  async validateCustomEndpoint(
    definition: unknown,
    options: { excludeId?: number; mediaType?: ComfyuiMediaType; signal?: AbortSignal } = {},
  ): Promise<EndpointValidateResponse> {
    const params = new URLSearchParams();
    if (options.excludeId !== undefined) params.set("exclude_id", String(options.excludeId));
    if (options.mediaType !== undefined) params.set("media_type", options.mediaType);
    const query = params.size === 0 ? "" : `?${params.toString()}`;
    return apiTransport.request(`/custom-endpoints/validate${query}`, {
      method: "POST",
      body: JSON.stringify(definition),
      signal: options.signal,
    });
  },

  async inferComfyuiBindings(
    payload: unknown,
    options: { mediaType?: ComfyuiMediaType; signal?: AbortSignal } = {},
  ): Promise<ComfyuiInferResponse> {
    const query = options.mediaType === undefined ? "" : `?media_type=${options.mediaType}`;
    return apiTransport.request(`/custom-endpoints/comfyui/infer${query}`, {
      method: "POST",
      body: JSON.stringify(payload),
      signal: options.signal,
    });
  },

  async getBuiltinEndpointDefinition(key: string, options: { signal?: AbortSignal } = {}): Promise<EndpointDefinition> {
    return apiTransport.request(`/custom-providers/endpoints/${encodeURIComponent(key)}/definition`, { signal: options.signal });
  },

  async previewEndpointRequest(
    body: {
      definition: unknown;
      parameters: EndpointTestParameters;
      credentials?: EndpointTestCredentials;
    },
    options: { signal?: AbortSignal; assets?: EndpointTestAssets } = {},
  ): Promise<EndpointPreviewResponse> {
    return apiTransport.request(
      "/custom-endpoints/preview-request",
      endpointTestRequest(body, options.assets, options.signal),
    );
  },

  async checkEndpointResponse(
    body: { definition: unknown; stage: EndpointTestStage; response_body: unknown },
    options: { signal?: AbortSignal } = {},
  ): Promise<EndpointStageReport> {
    return apiTransport.request("/custom-endpoints/check-response", {
      method: "POST",
      body: JSON.stringify(body),
      signal: options.signal,
    });
  },

  async createTrialRun(
    body: {
      definition?: unknown;
      model_ref?: TrialRunModelRef;
      parameters?: EndpointTestParameters;
      credentials?: EndpointTestCredentials;
    },
    assets: EndpointTestAssets = {},
    options: { signal?: AbortSignal } = {},
  ): Promise<TrialRunInfo> {
    return apiTransport.request("/custom-endpoints/trial-runs", endpointTestRequest(body, assets, options.signal));
  },

  async getTrialRun(
    runId: string,
    options: { signal?: AbortSignal } = {},
  ): Promise<TrialRunInfo> {
    return apiTransport.request(`/custom-endpoints/trial-runs/${encodeURIComponent(runId)}`, {
      signal: options.signal,
    });
  },

  async getTrialRunArtifact(
    runId: string,
    options: { signal?: AbortSignal } = {},
  ): Promise<Blob> {
    const endpoint = `/custom-endpoints/trial-runs/${encodeURIComponent(runId)}/artifact`;
    const response = await fetch(`${API_BASE}${endpoint}`, withAuth({ signal: options.signal }));
    await throwIfNotOk(response, `HTTP ${response.status}`);
    return response.blob();
  },

  async cancelTrialRun(runId: string): Promise<void> {
    return apiTransport.request(`/custom-endpoints/trial-runs/${encodeURIComponent(runId)}/cancel`, {
      method: "POST",
    });
  },
};
