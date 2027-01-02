import type {
  VoiceSourceKind,
  SingleTaskSubmission,
  TaskItem,
  TaskStats,
  ReferenceUnitPromptPreview,
  RenderedPromptPreview,
  VideoCapabilities,
  EpisodeItemRef,
  GenerationEstimate,
  GenerationEstimateRequest,
  GenerationSubmission,
  BatchProgress,
} from "@/types";
import type { ReferenceViews } from "@/types/assets/asset-sheet";
import type { GridGeneration } from "@/types/generation/grid";
import type { TaskListFilters, VideoCapabilitiesQuery } from "./types";
import i18n from "@/i18n";
import { API_BASE, apiTransport, throwIfNotOk, withAuth } from "./transport";

function videoCapabilitiesQuery(options: VideoCapabilitiesQuery): string {
  const params = new URLSearchParams();
  if (options.videoBackend) params.set("video_backend", options.videoBackend);
  if (options.resolution !== undefined) params.set("resolution", options.resolution ?? "");
  if (options.usesReferenceImages !== undefined) {
    params.set("uses_reference_images", String(options.usesReferenceImages));
  }
  return params.size > 0 ? `?${params.toString()}` : "";
}

export type VoiceSampleSelection =
  | string
  | { voice_source_kind: "preset"; voice: string; direction: string }
  | { voice_source_kind: "design"; voice_description: string }
  | { voice_source_kind: "reference"; reference_audio: File };

export const generationApi = {
  async getVideoCapabilities(
    name: string,
    options: VideoCapabilitiesQuery = {}
  ): Promise<VideoCapabilities> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(name)}/video-capabilities${videoCapabilitiesQuery(options)}`,
      { signal: options.signal },
    );
  },

  async getModelVideoCapabilities(
    videoBackend: string,
    options: Omit<VideoCapabilitiesQuery, "videoBackend"> = {}
  ): Promise<VideoCapabilities> {
    return apiTransport.request(`/providers/video-capabilities${videoCapabilitiesQuery({ ...options, videoBackend })}`, {
      signal: options.signal,
    });
  },

  /** @enqueue */
  async generateTts(project: string, file: string, unit: string): Promise<SingleTaskSubmission> {
    return apiTransport.request(`/projects/${encodeURIComponent(project)}/generate/tts/${encodeURIComponent(unit)}`, {
      method: "POST",
      body: JSON.stringify({ script_file: file }),
    });
  },

  async getAudioBackendVoices(
    projectName: string,
    options: { signal?: AbortSignal } = {}
  ): Promise<{
    configured: boolean;
    provider_id: string | null;
    model: string | null;
    supported_voice_sources?: VoiceSourceKind[];
    supports_direction?: boolean;
    closed_voices?: boolean;
    voices: { id: string; label: string }[];
  }> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/audio-backend/voices`, {
      signal: options.signal,
    });
  },

  /**
   * 提交角色 TTS 试听样本生成任务（预览用，需再调用 confirmCharacterVoiceSample 才落资产）
   * @param projectName - 项目名称
   * @param charName - 角色名称
   * @param text - 待合成文本
   * @param voice - 预设音色 ID、设计描述或克隆录音
   * @enqueue
   */
  async generateCharacterVoiceSample(
    projectName: string,
    charName: string,
    text: string,
    voice: VoiceSampleSelection,
  ): Promise<SingleTaskSubmission> {
    const url = `/projects/${encodeURIComponent(projectName)}/characters/${encodeURIComponent(charName)}/voice-sample`;
    if (typeof voice !== "string" && voice.voice_source_kind === "reference") {
      const body = new FormData();
      body.append("voice_source_kind", "reference");
      body.append("reference_audio", voice.reference_audio);
      return apiTransport.request(url, { method: "POST", headers: {}, body });
    }
    return apiTransport.request(url, {
      method: "POST",
      body: JSON.stringify(typeof voice === "string" ? { text, voice } : { text, ...voice }),
    });
  },

  async confirmCharacterVoiceSample(
    projectName: string,
    charName: string,
    taskId: string
  ): Promise<{ success: boolean; path: string; url: string }> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/characters/${encodeURIComponent(charName)}/voice-sample/confirm`,
      {
        method: "POST",
        body: JSON.stringify({ task_id: taskId }),
      }
    );
  },

  /**
   * 提交图片指令式编辑任务：以当前图为唯一底图、指令为唯一 prompt 走 i2i，
   * 新图覆盖 current、旧图进版本历史。分镜（resourceType="storyboard"）须带 scriptFile。
   * @enqueue
   */
  async editImage(
    projectName: string,
    params: {
      resourceType: "character" | "scene" | "prop" | "product" | "storyboard" | "character_derivative" | "scene_derivative" | "character_view";
      resourceId: string;
      instruction: string;
      scriptFile?: string | null;
    }
  ): Promise<SingleTaskSubmission> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/edit/image`,
      {
        method: "POST",
        body: JSON.stringify({
          resource_type: params.resourceType,
          resource_id: params.resourceId,
          instruction: params.instruction,
          script_file: params.scriptFile ?? null,
        }),
      }
    );
  },

  async getTask(taskId: string, options: { signal?: AbortSignal } = {}): Promise<TaskItem> {
    const { task } = await apiTransport.request<{ task: TaskItem }>(
      `/tasks/${encodeURIComponent(taskId)}`,
      { signal: options.signal },
    );
    return task;
  },

  getActiveTasks(
    projectName: string | null,
    options: { signal?: AbortSignal } = {},
  ): Promise<{ items: TaskItem[]; truncated: boolean }> {
    const query = projectName ? "?" + new URLSearchParams({ project_name: projectName }).toString() : "";
    return apiTransport.request(`/tasks/active${query}`, { signal: options.signal });
  },

  batchesForTasks(project: string, ids: string[], signal: AbortSignal): Promise<BatchProgress[]> {
    return apiTransport.request(`/projects/${encodeURIComponent(project)}/generation/batches`, {
      method: "POST", signal, body: JSON.stringify({ task_ids: ids }),
    });
  },

  lookupTasks(taskIds: string[], projectName: string | null, signal: AbortSignal): Promise<{ items: TaskItem[]; missing_ids: string[] }> {
    return apiTransport.request("/tasks/lookup", {
      method: "POST", signal, body: JSON.stringify({ task_ids: taskIds, project_name: projectName }),
    });
  },

  async listTasks(
    filters: TaskListFilters = {},
    options: { signal?: AbortSignal } = {},
  ): Promise<{ items: TaskItem[]; total: number; page: number; page_size: number }> {
    const params = new URLSearchParams();
    if (filters.scope) params.set("scope", filters.scope);
    if (filters.projectName) params.append("project_name", filters.projectName);
    if (filters.status) params.append("status", filters.status);
    if (filters.resourceId) params.append("resource_id", filters.resourceId);
    if (filters.taskType) params.append("task_type", filters.taskType);
    if (filters.source) params.append("source", filters.source);
    if (filters.page) params.append("page", String(filters.page));
    if (filters.pageSize) params.append("page_size", String(filters.pageSize));
    const query = params.toString();
    return apiTransport.request(`/tasks${query ? "?" + query : ""}`, { signal: options.signal });
  },

  async getTaskStats(
    projectName: string | null = null,
    options: { signal?: AbortSignal } = {},
  ): Promise<{ stats: TaskStats }> {
    const params = new URLSearchParams();
    if (projectName) params.append("project_name", projectName);
    const query = params.toString();
    return apiTransport.request(`/tasks/stats${query ? "?" + query : ""}`, { signal: options.signal });
  },

  async cancelPreview(
    taskId: string,
    options: { signal?: AbortSignal } = {},
  ): Promise<{
    task: {
      task_id: string;
      task_type: string;
      resource_id: string;
      resource_ref?: EpisodeItemRef | null;
      status: string;
    };
    cascaded: { task_id: string; task_type: string; resource_id: string; resource_ref?: EpisodeItemRef | null }[];
  }> {
    return apiTransport.request(`/tasks/${encodeURIComponent(taskId)}/cancel-preview`, {
      signal: options.signal,
    });
  },

  async cancelTask(
    taskId: string
  ): Promise<{
    cancelled: TaskItem[];
    skipped_terminal: TaskItem[];
  }> {
    return apiTransport.request(`/tasks/${encodeURIComponent(taskId)}/cancel`, {
      method: "POST",
    });
  },

  async retryTaskDownload(taskId: string): Promise<{ task: TaskItem }> {
    return apiTransport.request(`/tasks/${encodeURIComponent(taskId)}/retry-download`, {
      method: "POST",
    });
  },

  async cancelAllPreview(
    projectName: string,
    options: { signal?: AbortSignal } = {},
  ): Promise<{ queued_count: number }> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/tasks/cancel-all-preview`, {
      signal: options.signal,
    });
  },

  async cancelAllQueued(
    projectName: string
  ): Promise<{ cancelled_count: number; skipped_running_count: number }> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/tasks/cancel-all`,
      { method: "POST" }
    );
  },

  /** 单动作、批量与导出共用的预检：只读，返回可执行目标、跳过原因和估算金额（未知不计 0）。 */
  async estimateGeneration(
    projectName: string,
    request: GenerationEstimateRequest,
    options: { signal?: AbortSignal } = {},
  ): Promise<GenerationEstimate> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/generation/estimate`, {
      method: "POST",
      body: JSON.stringify(request),
      signal: options.signal,
    });
  },

  /** @enqueue */
  async submitGeneration(projectName: string, request: GenerationEstimateRequest): Promise<GenerationSubmission> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/generation/submit`, {
      method: "POST",
      body: JSON.stringify(request),
    });
  },

  async listGrids(
    projectName: string,
    options: { signal?: AbortSignal; reviewEpisode?: number } = {}
  ): Promise<GridGeneration[]> {
    const query = options.reviewEpisode === undefined ? "" : `?review_episode=${options.reviewEpisode}`;
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/grids${query}`, {
      signal: options.signal,
    });
  },

  async getGridPreview(projectName: string, gridId: string, options: { signal?: AbortSignal } = {}) {
    const url = `/projects/${encodeURIComponent(projectName)}/grids/${encodeURIComponent(gridId)}/preview`;
    const response = await fetch(`${API_BASE}${url}`, withAuth({ signal: options.signal, cache: "no-store" }));
    const failure = i18n.t("errors:file_view_load_failed");
    await throwIfNotOk(response, failure);
    const digest = response.headers.get("X-ArcReel-SHA256");
    if (!digest) throw new Error(failure);
    return { blob: await response.blob(), digest };
  },

  async discardGrid(
    projectName: string,
    gridId: string,
    options: { expectedSha256?: string } = {},
  ): Promise<{ success: boolean }> {
    const query = options.expectedSha256 ? `?expected_sha256=${encodeURIComponent(options.expectedSha256)}` : "";
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/grids/${encodeURIComponent(gridId)}${query}`,
      { method: "DELETE" },
    );
  },

  /** 带上预览摘要时，联合图被替换会返回 409，不写任何镜头。 */
  async splitGrid(
    projectName: string,
    gridId: string,
    options?: { expectedSha256: string },
  ): Promise<{
    success: boolean;
    split_at: string | null;
    updated_scene_ids: string[];
    missing_scene_ids: string[];
    asset_fingerprints: Record<string, number>;
  }> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/grids/${encodeURIComponent(gridId)}/split`,
      options
        ? { method: "POST", body: JSON.stringify({ expected_sha256: options.expectedSha256 }) }
        : { method: "POST" }
    );
  },

  async previewPrompt(projectName: string, file: string, itemId: string, options?: { signal?: AbortSignal; extraRefMaterialIds?: string[] }): Promise<{
    item_id: string;
    content_mode: string;
    storyboard_image: RenderedPromptPreview & {
      references: { index: number; label: string; path: string; logical_type: string; material_id?: string }[];
    };
    video: RenderedPromptPreview;
  }> {
    const params = new URLSearchParams({ script_file: file });
    for (const id of options?.extraRefMaterialIds ?? []) params.append("extra_ref_material_ids", id);
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/script-items/${encodeURIComponent(itemId)}/prompt-preview?${params}`,
      { signal: options?.signal },
    );
  },

  async previewReferenceUnitPrompt(
    projectName: string,
    episode: number,
    unitId: string,
    prompt: string,
    options?: { signal?: AbortSignal; reference_views?: ReferenceViews | null },
  ): Promise<ReferenceUnitPromptPreview> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/reference-videos/episodes/${episode}/units/${encodeURIComponent(unitId)}/prompt-preview`,
      { method: "POST", body: JSON.stringify({ prompt, reference_views: options?.reference_views }), signal: options?.signal },
    );
  },
};
