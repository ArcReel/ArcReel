import type {
  SingleTaskSubmission,
  CharacterDerivativeStatus,
  AssetLibraryAccount,
  AssetLibraryAccountList,
  AssetLibraryBindableCredential,
  AssetLibraryBindingStatus,
  AssetLibraryCredentialType,
  CreateAssetLibraryAccountPayload,
  ProviderAssetImportResult,
  ProviderAssetLink,
  ProviderAssetLinkPanel,
  ProviderAssetPage,
  UpdateAssetLibraryAccountPayload,
  RenderedPromptPreview,
} from "@/types";
import type {
  Asset,
  AssetType,
  AssetCreatePayload,
  AssetIdentity,
  AssetListPage,
  AssetUpdatePayload,
} from "@/types/assets/asset";
import type {
  AssetRegenerationImpact,
  AssetSheetBatchPreview,
  AssetSheetBatchScope,
  AssetSheetBatchSubmitted,
  AssetSheetStatusRow,
  AssetSheetType,
} from "@/types/assets/asset-sheet";
import i18n from "@/i18n";
import {
  API_BASE,
  handleUnauthorized,
  withAuth,
  apiTransport,
  postFileUpload,
} from "./transport";
import type {
  AssetCreateResult,
  AssetDeletionPreview,
  AssetMergeResult,
  AssetRenameResult,
  MergeableAssetType,
  ProjectAssetType,
  ShotUploadResult,
  SuccessResponse,
} from "./types";

const ASSET_TYPE_PATH: Record<ProjectAssetType, string> = {
  character: "characters",
  scene: "scenes",
  prop: "props",
  product: "products",
};

export const CHARACTER_DERIVATIVE_RESOURCE_TYPE = "character_derivatives";

export function derivativeResourceId(characterName: string, derivativeName: string): string {
  return `${characterName}/${derivativeName}`;
}

function derivativesPath(projectName: string, charName: string): string {
  return `/projects/${encodeURIComponent(projectName)}/characters/${encodeURIComponent(charName)}/derivatives`;
}

export const assetsApi = {
  async addCharacter(
    projectName: string,
    name: string,
    description: string,
    voiceStyle: string = ""
  ): Promise<AssetCreateResult> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/characters`,
      {
        method: "POST",
        body: JSON.stringify({
          name,
          description,
          voice_style: voiceStyle,
        }),
      }
    );
  },

  async updateCharacter(
    projectName: string,
    charName: string,
    updates: Record<string, unknown>
  ): Promise<SuccessResponse> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/characters/${encodeURIComponent(charName)}`,
      {
        method: "PATCH",
        body: JSON.stringify(updates),
      }
    );
  },

  async addCharacterDerivative(
    projectName: string,
    charName: string,
    name: string,
    description: string
  ): Promise<SuccessResponse> {
    return apiTransport.request(
      derivativesPath(projectName, charName),
      {
        method: "POST",
        body: JSON.stringify({ name, description }),
      }
    );
  },

  async updateCharacterDerivative(
    projectName: string,
    charName: string,
    derivativeName: string,
    description: string
  ): Promise<SuccessResponse> {
    return apiTransport.request(
      `${derivativesPath(projectName, charName)}/${encodeURIComponent(derivativeName)}`,
      {
        method: "PATCH",
        body: JSON.stringify({ description }),
      }
    );
  },

  async renameCharacterDerivative(
    projectName: string,
    charName: string,
    derivativeName: string,
    newName: string
  ): Promise<SuccessResponse> {
    return apiTransport.request(
      `${derivativesPath(projectName, charName)}/${encodeURIComponent(derivativeName)}/rename`,
      {
        method: "POST",
        body: JSON.stringify({ new_name: newName }),
      }
    );
  },

  async deleteCharacterDerivative(
    projectName: string,
    charName: string,
    derivativeName: string
  ): Promise<SuccessResponse> {
    return apiTransport.request(
      `${derivativesPath(projectName, charName)}/${encodeURIComponent(derivativeName)}`,
      {
        method: "DELETE",
      }
    );
  },

  async getCharacterDerivativeSheets(
    projectName: string,
    charName: string,
    options?: { signal?: AbortSignal }
  ): Promise<{ success: boolean; derivatives: Record<string, CharacterDerivativeStatus> }> {
    return apiTransport.request(derivativesPath(projectName, charName), { signal: options?.signal });
  },

  /**
   * 提交一次衍生资产图生成。指令由衍生自己的外观变化描述加固定守卫构成，请求体没有 prompt。
   * @enqueue
   */
  async generateCharacterDerivative(
    projectName: string,
    charName: string,
    derivativeName: string
  ): Promise<SingleTaskSubmission> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/generate/character/${encodeURIComponent(charName)}/derivatives/${encodeURIComponent(derivativeName)}`,
      { method: "POST" }
    );
  },

  async uploadCharacterDerivativeSheet(
    projectName: string,
    charName: string,
    derivativeName: string,
    file: File
  ): Promise<ShotUploadResult> {
    return postFileUpload<ShotUploadResult>(
      `${derivativesPath(projectName, charName)}/${encodeURIComponent(derivativeName)}/upload`,
      file
    );
  },

  async keepAssetSheet(projectName: string, unitId: string, token: string): Promise<{ unit_id: string }> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/asset-sheets/keep`, {
      method: "POST",
      body: JSON.stringify({ unit_id: unitId, keep_token: token }),
    });
  },

  async getAssetSheetStatus(
    projectName: string,
    options?: { signal?: AbortSignal; include?: "derivative_references" }
  ): Promise<{ assets: AssetSheetStatusRow[] }> {
    const query = options?.include ? `?include=${encodeURIComponent(options.include)}` : "";
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/asset-sheets/status${query}`, {
      signal: options?.signal,
    });
  },

  async previewAssetSheetBatch(
    projectName: string,
    scope: AssetSheetBatchScope,
    options?: { signal?: AbortSignal }
  ): Promise<AssetSheetBatchPreview> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/asset-sheets/batch/preview`, {
      method: "POST",
      body: JSON.stringify(scope),
      signal: options?.signal,
    });
  },

  /**
   * 提交一批，立即返回成员任务；整批终态由调用方按任务跟踪。
   * @enqueue
   */
  async submitAssetSheetBatch(
    projectName: string,
    scope: AssetSheetBatchScope
  ): Promise<AssetSheetBatchSubmitted> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/asset-sheets/batch`, {
      method: "POST",
      body: JSON.stringify(scope),
    });
  },

  async getAssetRegenerationImpact(
    projectName: string,
    assetType: AssetSheetType,
    name: string,
    derivativeName?: string,
    options?: { signal?: AbortSignal },
  ): Promise<AssetRegenerationImpact> {
    const query = derivativeName ? `?${new URLSearchParams({ derivative_name: derivativeName })}` : "";
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/asset-sheets/${assetType}/${encodeURIComponent(name)}/regeneration-impact${query}`,
      { signal: options?.signal },
    );
  },

  async previewAssetPrompt(
    projectName: string,
    assetType: ProjectAssetType,
    name: string,
    description: string,
    options?: { signal?: AbortSignal; derivativeName?: string },
  ): Promise<RenderedPromptPreview> {
    const derivativePath = options?.derivativeName === undefined
      ? ""
      : `/derivatives/${encodeURIComponent(options.derivativeName)}`;
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/${ASSET_TYPE_PATH[assetType]}/${encodeURIComponent(name)}${derivativePath}/prompt-preview`,
      { method: "POST", body: JSON.stringify({ description }), signal: options?.signal },
    );
  },

  async addProjectScene(
    projectName: string,
    name: string,
    description: string
  ): Promise<AssetCreateResult> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/scenes`,
      {
        method: "POST",
        body: JSON.stringify({ name, description }),
      }
    );
  },

  async updateProjectScene(
    projectName: string,
    sceneName: string,
    updates: Record<string, unknown>
  ): Promise<SuccessResponse> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/scenes/${encodeURIComponent(sceneName)}`,
      {
        method: "PATCH",
        body: JSON.stringify(updates),
      }
    );
  },

  async addProjectProp(
    projectName: string,
    name: string,
    description: string
  ): Promise<AssetCreateResult> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/props`,
      {
        method: "POST",
        body: JSON.stringify({ name, description }),
      }
    );
  },

  async updateProjectProp(
    projectName: string,
    propName: string,
    updates: Record<string, unknown>
  ): Promise<SuccessResponse> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/props/${encodeURIComponent(propName)}`,
      {
        method: "PATCH",
        body: JSON.stringify(updates),
      }
    );
  },

  async addProjectProduct(
    projectName: string,
    name: string,
    description: string,
    brand?: string,
    sellingPoints?: string[]
  ): Promise<AssetCreateResult> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/products`,
      {
        method: "POST",
        body: JSON.stringify({
          name,
          description,
          ...(brand ? { brand } : {}),
          ...(sellingPoints?.length ? { selling_points: sellingPoints } : {}),
        }),
      }
    );
  },

  async updateProjectProduct(
    projectName: string,
    productName: string,
    updates: Record<string, unknown>
  ): Promise<SuccessResponse> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/products/${encodeURIComponent(productName)}`,
      {
        method: "PATCH",
        body: JSON.stringify(updates),
      }
    );
  },

  async renameProjectAsset(
    projectName: string,
    assetType: ProjectAssetType,
    name: string,
    newName: string,
    options: { dryRun?: boolean; signal?: AbortSignal } = {}
  ): Promise<AssetRenameResult> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/${ASSET_TYPE_PATH[assetType]}/${encodeURIComponent(name)}/rename`,
      {
        method: "POST",
        body: JSON.stringify({ new_name: newName, dry_run: options.dryRun ?? false }),
        signal: options.signal,
      }
    );
  },

  async mergeProjectAsset(
    projectName: string,
    assetType: MergeableAssetType,
    name: string,
    target: string,
    options: { asDerivative?: boolean; dryRun?: boolean; signal?: AbortSignal } = {}
  ): Promise<AssetMergeResult> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/${ASSET_TYPE_PATH[assetType]}/${encodeURIComponent(name)}/merge`,
      {
        method: "POST",
        body: JSON.stringify({
          target,
          as_derivative: options.asDerivative ?? false,
          dry_run: options.dryRun ?? false,
        }),
        signal: options.signal,
      }
    );
  },

  async previewProjectAssetDeletion(
    projectName: string,
    assetType: ProjectAssetType,
    name: string,
    options: { signal?: AbortSignal } = {}
  ): Promise<AssetDeletionPreview> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/${ASSET_TYPE_PATH[assetType]}/${encodeURIComponent(name)}?dry_run=true`,
      { method: "DELETE", signal: options.signal }
    );
  },

  async deleteProjectAsset(
    projectName: string,
    assetType: ProjectAssetType,
    name: string
  ): Promise<SuccessResponse> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/${ASSET_TYPE_PATH[assetType]}/${encodeURIComponent(name)}`,
      { method: "DELETE" }
    );
  },

  async deleteCharacterReferenceAudio(
    projectName: string,
    characterName: string
  ): Promise<SuccessResponse> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/characters/${encodeURIComponent(characterName)}/reference-audio`,
      { method: "DELETE" }
    );
  },

  async listAssetLibraryAccounts(options: { signal?: AbortSignal } = {}): Promise<AssetLibraryAccountList> {
    return apiTransport.request("/asset-library/accounts", { signal: options.signal });
  },

  async createAssetLibraryAccount(data: CreateAssetLibraryAccountPayload): Promise<AssetLibraryAccount> {
    return apiTransport.request("/asset-library/accounts", { method: "POST", body: JSON.stringify(data) });
  },

  async updateAssetLibraryAccount(
    accountId: number,
    data: UpdateAssetLibraryAccountPayload,
  ): Promise<AssetLibraryAccount> {
    return apiTransport.request(`/asset-library/accounts/${accountId}`, { method: "PATCH", body: JSON.stringify(data) });
  },

  async deleteAssetLibraryAccount(accountId: number): Promise<void> {
    return apiTransport.request(`/asset-library/accounts/${accountId}`, { method: "DELETE" });
  },

  async listAssetLibraryBindings(
    options: { signal?: AbortSignal } = {},
  ): Promise<{ credentials: AssetLibraryBindableCredential[] }> {
    return apiTransport.request("/asset-library/bindings", { signal: options.signal });
  },

  async confirmAssetLibraryBinding(
    credentialType: AssetLibraryCredentialType,
    credentialId: number,
    accountId: number,
  ): Promise<{ account_id: number; status: AssetLibraryBindingStatus }> {
    return apiTransport.request(`/asset-library/bindings/${credentialType}/${credentialId}`, {
      method: "PUT",
      body: JSON.stringify({ account_id: accountId }),
    });
  },

  async deleteAssetLibraryBinding(credentialType: AssetLibraryCredentialType, credentialId: number): Promise<void> {
    return apiTransport.request(`/asset-library/bindings/${credentialType}/${credentialId}`, { method: "DELETE" });
  },

  async listProviderAssets(
    accountId: number,
    params: { page: number; pageSize: number },
    options: { signal?: AbortSignal } = {},
  ): Promise<ProviderAssetPage> {
    const query = new URLSearchParams({ page: String(params.page), page_size: String(params.pageSize) });
    return apiTransport.request(`/asset-library/accounts/${accountId}/assets?${query.toString()}`, { signal: options.signal });
  },

  async getProviderAssetLinks(
    projectName: string,
    resourceType: string,
    resourceId: string,
    options: { signal?: AbortSignal } = {},
  ): Promise<ProviderAssetLinkPanel> {
    const query = new URLSearchParams({ resource_type: resourceType, resource_id: resourceId });
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/provider-asset-links?${query.toString()}`, {
      signal: options.signal,
    });
  },

  async uploadToProviderAssetLibrary(
    projectName: string,
    body: { resource_type: string; resource_id: string; account_id: number },
  ): Promise<ProviderAssetLink> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/provider-asset-links`, {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  async importProviderAsset(
    projectName: string,
    body: { resource_type: string; resource_id: string; account_id: number; asset_id: string },
  ): Promise<ProviderAssetImportResult> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/provider-asset-links/import`, {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  async unlinkProviderAsset(projectName: string, linkId: number): Promise<void> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/provider-asset-links/${linkId}`, {
      method: "DELETE",
    });
  },

  async refreshProviderAssetLink(projectName: string, linkId: number): Promise<ProviderAssetLink> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/provider-asset-links/${linkId}/refresh`, {
      method: "POST",
    });
  },

  async listAssets(
    params: { type?: AssetType; q?: string; limit?: number; offset?: number } = {},
    options: RequestInit = {},
  ) {
    const usp = new URLSearchParams();
    if (params.type) usp.set("type", params.type);
    if (params.q) usp.set("q", params.q);
    if (params.limit) usp.set("limit", String(params.limit));
    if (params.offset) usp.set("offset", String(params.offset));
    return apiTransport.request<AssetListPage>(`/assets?${usp.toString()}`, options);
  },

  async getAsset(id: string) {
    return apiTransport.request<{ asset: Asset }>(`/assets/${encodeURIComponent(id)}`);
  },

  async findAssetByName(type: AssetType, name: string, signal: AbortSignal) {
    const query = new URLSearchParams({ type, name });
    return apiTransport.request<{ asset: AssetIdentity | null }>(`/assets/by-name?${query}`, { signal });
  },

  async createAsset(payload: AssetCreatePayload & { image?: File }) {
    const form = new FormData();
    form.append("type", payload.type);
    form.append("name", payload.name);
    form.append("description", payload.description ?? "");
    form.append("voice_style", payload.voice_style ?? "");
    if (payload.image) form.append("image", payload.image);
    const endpoint = "/assets";
    const url = `${API_BASE}${endpoint}`;
    const response = await fetch(url, withAuth(endpoint, { method: "POST", body: form }));
    if (!response.ok) {
      handleUnauthorized(response);
      const error = (await response.json().catch(() => ({ detail: response.statusText }))) as {
        detail?: string;
      };
      throw new Error(typeof error.detail === "string" ? error.detail : i18n.t("errors:request_failed"));
    }
    return response.json() as Promise<{ asset: Asset }>;
  },

  async updateAsset(id: string, patch: AssetUpdatePayload) {
    return apiTransport.request<{ asset: Asset }>(`/assets/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    });
  },

  async replaceAssetImage(id: string, image: File) {
    const form = new FormData();
    form.append("image", image);
    const endpoint = `/assets/${encodeURIComponent(id)}/image`;
    const url = `${API_BASE}${endpoint}`;
    const response = await fetch(url, withAuth(endpoint, { method: "POST", body: form }));
    if (!response.ok) {
      handleUnauthorized(response);
      const error = (await response.json().catch(() => ({ detail: response.statusText }))) as {
        detail?: string;
      };
      throw new Error(typeof error.detail === "string" ? error.detail : i18n.t("errors:request_failed"));
    }
    return response.json() as Promise<{ asset: Asset }>;
  },

  async deleteAsset(id: string): Promise<void> {
    return apiTransport.request(`/assets/${encodeURIComponent(id)}`, { method: "DELETE" });
  },

  async addAssetFromProject(payload: {
    project_name: string;
    resource_type: AssetType;
    resource_id: string;
    override_name?: string;
    overwrite?: boolean;
    overwrite_asset_id?: string;
  }) {
    return apiTransport.request<{ asset: Asset }>(`/assets/from-project`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  async applyAssetsToProject(payload: {
    asset_ids: string[];
    target_project: string;
    conflict_policy: "skip" | "overwrite" | "rename";
  }) {
    return apiTransport.request<{
      succeeded: Array<{ id: string; name: string }>;
      skipped: Array<{ id: string; name: string }>;
      failed: Array<{ id: string; reason: string; message?: string }>;
    }>(`/assets/apply-to-project`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  getGlobalAssetUrl(path: string | null, fp?: string | null): string | null {
    if (!path) return null;
    const parts = path.split("/");
    if (parts.length < 3 || parts[0] !== "global_assets") return null;
    const type = parts[1];
    const filename = parts.slice(2).join("/");
    const qs = fp ? `?fp=${encodeURIComponent(fp)}` : "";
    return `${API_BASE}/global-assets/${type}/${filename}${qs}`;
  },
};
