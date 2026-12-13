import type {
  SingleTaskSubmission,
  TaskItem,
  TaskStats,
  CostEstimateResponse,
  ReferenceUnitCapability,
  ReferenceUnitCapabilityMap,
  ReferenceVideoUnit,
  ReferenceDurationPrecheck,
  ReferenceGenerationRequestOptions,
  ReferenceBatchAdmission,
  ReferenceBatchGenerateRequest,
  ReferenceBatchPreview,
  ScriptPreview,
  ReferenceUnitPromptPreview,
  VideoCapabilities,
  EpisodeItemRef,
  GenerationEstimate,
  GenerationEstimateRequest,
  GenerationSubmission,
  BatchProgress,
} from "@/types";
import type {
  GridCapability,
  GridGeneration,
} from "@/types/generation/grid";
import type {
  StoryboardBatchKind,
  StoryboardBatchPreview,
  StoryboardBatchSubmitted,
} from "@/types/storyboard-batch";
import type {
  ShotUploadResult,
  SuccessResponse,
  TaskListFilters,
  VideoCapabilitiesQuery,
} from "./types";
import i18n from "@/i18n";
import {
  API_BASE,
  apiTransport,
  postFileUpload,
  throwIfNotOk,
  withAuth,
} from "./transport";

interface ReferenceUnitsWrite {
  edit_result?: { script: string; before_revision: number; revision: number };
  // 合入并发改稿时，完整能力映射随提交快照一起返回。
  unit_capabilities?: ReferenceUnitCapabilityMap;
}

export interface ReferenceUnitWrite extends ReferenceUnitsWrite {
  units?: ReferenceVideoUnit[];
  unit: ReferenceVideoUnit;
  unit_capability: ReferenceUnitCapability;
}

function videoCapabilitiesQuery(options: VideoCapabilitiesQuery): string {
  const params = new URLSearchParams();
  if (options.videoBackend) params.set("video_backend", options.videoBackend);
  if (options.resolution !== undefined) params.set("resolution", options.resolution ?? "");
  if (options.usesReferenceImages !== undefined) {
    params.set("uses_reference_images", String(options.usesReferenceImages));
  }
  return params.size > 0 ? `?${params.toString()}` : "";
}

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

  async previewStoryboardBatch(
    projectName: string,
    episode: number,
    kind: StoryboardBatchKind,
    options: { signal?: AbortSignal } = {}
  ): Promise<StoryboardBatchPreview> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/episodes/${episode}/${kind}/batch/preview`,
      { method: "POST", signal: options.signal }
    );
  },

  /**
   * 提交一集的分镜图或分镜视频批量；分镜视频整批准入未通过时不建任务，返回结论。
   * @enqueue
   */
  async submitStoryboardBatch(
    projectName: string,
    episode: number,
    kind: StoryboardBatchKind
  ): Promise<StoryboardBatchSubmitted> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/episodes/${episode}/${kind}/batch`, {
      method: "POST",
    });
  },

  async uploadShotMedia(
    projectName: string,
    scriptFile: string,
    shotId: string,
    kind: "storyboard" | "video",
    file: File
  ): Promise<ShotUploadResult> {
    const url =
      `/projects/${encodeURIComponent(projectName)}/shots/${encodeURIComponent(shotId)}` +
      `/upload/${kind}?script_file=${encodeURIComponent(scriptFile)}`;
    return postFileUpload<ShotUploadResult>(url, file);
  },

  async uploadEndFrame(
    projectName: string,
    shotId: string,
    scriptFile: string,
    file: File
  ): Promise<{ success: boolean; end_frame_image: string }> {
    const url =
      `/projects/${encodeURIComponent(projectName)}/shots/${encodeURIComponent(shotId)}` +
      `/end-frame/upload?script_file=${encodeURIComponent(scriptFile)}`;
    return postFileUpload<{ success: boolean; end_frame_image: string }>(url, file);
  },

  async selectEndFrame(
    projectName: string,
    shotId: string,
    scriptFile: string,
    sourcePath: string
  ): Promise<{ success: boolean; end_frame_image: string }> {
    const url =
      `/projects/${encodeURIComponent(projectName)}/shots/${encodeURIComponent(shotId)}` +
      `/end-frame/select`;
    return apiTransport.request(url, {
      method: "POST",
      body: JSON.stringify({ script_file: scriptFile, source_path: sourcePath }),
    });
  },

  async clearEndFrame(
    projectName: string,
    shotId: string,
    scriptFile: string
  ): Promise<SuccessResponse> {
    const url =
      `/projects/${encodeURIComponent(projectName)}/shots/${encodeURIComponent(shotId)}` +
      `/end-frame?script_file=${encodeURIComponent(scriptFile)}`;
    return apiTransport.request(url, { method: "DELETE" });
  },

  async uploadReferenceUnitVideo(
    projectName: string,
    episode: number,
    unitId: string,
    file: File
  ): Promise<ShotUploadResult> {
    const url =
      `/projects/${encodeURIComponent(projectName)}/reference-videos/episodes/${episode}` +
      `/units/${encodeURIComponent(unitId)}/upload-video`;
    return postFileUpload<ShotUploadResult>(url, file);
  },

  /**
   * 生成分镜图
   * @param projectName - 项目名称
   * @param segmentId - 分镜 ID
   * @param prompt - 图片生成 提示词正文（纯文本）
   * @param scriptFile - 剧本文件名
   * @enqueue
   */
  async generateStoryboard(
    projectName: string,
    segmentId: string,
    prompt: string,
    scriptFile: string
  ): Promise<SingleTaskSubmission> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/generate/storyboard/${encodeURIComponent(segmentId)}`,
      {
        method: "POST",
        body: JSON.stringify({ prompt, script_file: scriptFile }),
      }
    );
  },

  /**
   * 生成视频
   * @param projectName - 项目名称
   * @param segmentId - 分镜 ID
   * @param prompt - 视频生成 提示词正文（纯文本）
   * @param scriptFile - 剧本文件名
   * @param durationSeconds - 时长（秒）
   * @enqueue
   */
  async generateVideo(
    projectName: string,
    segmentId: string,
    prompt: string,
    scriptFile: string,
    durationSeconds: number = 4,
  ): Promise<SingleTaskSubmission> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/generate/video/${encodeURIComponent(segmentId)}`,
      {
        method: "POST",
        body: JSON.stringify({
          prompt,
          script_file: scriptFile,
          duration_seconds: durationSeconds,
        }),
      }
    );
  },

  /**
   * 生成单段旁白配音（文本由后端从剧本 novel_text 读取）
   * @param projectName - 项目名称
   * @param segmentId - 分镜 ID
   * @param scriptFile - 剧本文件名
   * @enqueue
   */
  async generateNarrationAudio(
    projectName: string,
    segmentId: string,
    scriptFile: string
  ): Promise<SingleTaskSubmission> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/generate/tts/${encodeURIComponent(segmentId)}`,
      {
        method: "POST",
        body: JSON.stringify({ script_file: scriptFile }),
      }
    );
  },

  /**
   * 批量生成全集旁白配音（只入队缺少旁白且有原文的段）
   * @param projectName - 项目名称
   * @param scriptFile - 剧本文件名
   * @enqueue
   */
  async generateEpisodeNarrationAudio(
    projectName: string,
    scriptFile: string
  ): Promise<{
    success: boolean;
    task_ids: string[];
    task_ids_by_segment: Record<string, string>;
    deduped: boolean;
    message: string;
  }> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/generate/tts`,
      {
        method: "POST",
        body: JSON.stringify({ script_file: scriptFile }),
      }
    );
  },

  async getAudioBackendVoices(
    projectName: string,
    options: { signal?: AbortSignal } = {}
  ): Promise<{
    configured: boolean;
    provider_id: string | null;
    model: string | null;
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
   * @param voice - 音色 id
   * @enqueue
   */
  async generateCharacterVoiceSample(
    projectName: string,
    charName: string,
    text: string,
    voice: string
  ): Promise<SingleTaskSubmission> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/characters/${encodeURIComponent(charName)}/voice-sample`,
      {
        method: "POST",
        body: JSON.stringify({ text, voice }),
      }
    );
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
   * 生成角色资产图
   * @param projectName - 项目名称
   * @param charName - 角色名称
   *
   * 请求体没有 prompt：描述只取项目里存储的条目。
   * @enqueue
   */
  async generateCharacter(
    projectName: string,
    charName: string
  ): Promise<SingleTaskSubmission> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/generate/character/${encodeURIComponent(charName)}`,
      {
        method: "POST",
      }
    );
  },

  /**
   * 生成场景资产图
   * @param projectName - 项目名称
   * @param sceneName - 场景名称
   *
   * 请求体没有 prompt：描述只取项目里存储的条目。
   * @enqueue
   */
  async generateProjectScene(
    projectName: string,
    sceneName: string
  ): Promise<SingleTaskSubmission> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/generate/scene/${encodeURIComponent(sceneName)}`,
      {
        method: "POST",
      }
    );
  },

  /**
   * 生成道具资产图
   * @param projectName - 项目名称
   * @param propName - 道具名称
   *
   * 请求体没有 prompt：描述只取项目里存储的条目。
   * @enqueue
   */
  async generateProjectProp(
    projectName: string,
    propName: string
  ): Promise<SingleTaskSubmission> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/generate/prop/${encodeURIComponent(propName)}`,
      {
        method: "POST",
      }
    );
  },

  /**
   * 生成商品资产图（product sheet）
   * @param projectName - 项目名称
   * @param productName - 商品名称
   *
   * 请求体没有 prompt：描述只取项目里存储的条目。
   * @enqueue
   */
  async generateProjectProduct(
    projectName: string,
    productName: string
  ): Promise<SingleTaskSubmission> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/generate/product/${encodeURIComponent(productName)}`,
      {
        method: "POST",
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
      resourceType: "character" | "scene" | "prop" | "product" | "storyboard" | "character_derivative";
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

  async listProjectTasks(
    projectName: string,
    filters: Omit<TaskListFilters, "projectName"> = {}
  ): Promise<{ items: TaskItem[]; total: number; page: number; page_size: number }> {
    const params = new URLSearchParams();
    if (filters.status) params.append("status", filters.status);
    if (filters.resourceId) params.append("resource_id", filters.resourceId);
    if (filters.taskType) params.append("task_type", filters.taskType);
    if (filters.source) params.append("source", filters.source);
    if (filters.page) params.append("page", String(filters.page));
    if (filters.pageSize) params.append("page_size", String(filters.pageSize));
    const query = params.toString();
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/tasks${query ? "?" + query : ""}`
    );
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

  async getCostEstimate(
    projectName: string,
    options: { signal?: AbortSignal } = {}
  ): Promise<CostEstimateResponse> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/cost-estimate`, {
      signal: options.signal,
    });
  },

  /**
   * 生成 Grid 图像（多场景网格）
   * @param projectName - 项目名称
   * @param episode - 剧集编号
   * @param scriptFile - 剧本文件名
   * @param sceneIds - 可选，指定场景 ID 列表
   * @enqueue
   */
  async generateGrid(
    projectName: string,
    episode: number,
    scriptFile: string,
    sceneIds?: string[]
  ): Promise<{
    success: boolean;
    grid_ids: string[];
    blocked?: Array<{ scene_id: string; code: string; params: Record<string, unknown>; message: string }>;
    task_ids: string[];
    task_ids_by_grid: Record<string, string>;
    unsplit_grid_ids: string[];
    deduped: boolean;
    message: string;
  }> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/generate/grid/${episode}`,
      { method: "POST", body: JSON.stringify({ script_file: scriptFile, scene_ids: sceneIds }) }
    );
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

  async getGridCapability(
    projectName: string,
    options: { signal?: AbortSignal; episode?: number; scriptFile?: string } = {}
  ): Promise<GridCapability> {
    const query = options.episode && options.scriptFile ? `?${new URLSearchParams({ episode: String(options.episode), script_file: options.scriptFile })}` : "";
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/grid-capability${query}`, {
      signal: options.signal,
    });
  },

  async getGrid(
    projectName: string,
    gridId: string,
    options: { signal?: AbortSignal } = {}
  ): Promise<GridGeneration> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/grids/${encodeURIComponent(gridId)}`, {
      signal: options.signal,
    });
  },

  /**
   * 重新生成 Grid 图像
   * @param projectName - 项目名称
   * @param gridId - Grid ID
   * @enqueue
   */
  async regenerateGrid(
    projectName: string,
    gridId: string
  ): Promise<SingleTaskSubmission> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/grids/${encodeURIComponent(gridId)}/regenerate`,
      { method: "POST" }
    );
  },

  async getGridPreview(projectName: string, gridId: string, options: { signal?: AbortSignal } = {}) {
    const url = `/projects/${encodeURIComponent(projectName)}/grids/${encodeURIComponent(gridId)}/preview`;
    const response = await fetch(`${API_BASE}${url}`, withAuth(url, { signal: options.signal, cache: "no-store" }));
    const failure = i18n.t("errors:file_view_load_failed");
    await throwIfNotOk(response, failure);
    const digest = response.headers.get("X-ArcReel-SHA256");
    if (!digest) throw new Error(failure);
    return { blob: await response.blob(), digest };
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

  async uploadGridImage(
    projectName: string,
    gridId: string,
    file: File
  ): Promise<{ success: boolean; path: string; version: number; asset_fingerprints: Record<string, number> }> {
    const url = `/projects/${encodeURIComponent(projectName)}/grids/${encodeURIComponent(gridId)}/upload`;
    return postFileUpload(url, file);
  },

  async listReferenceVideoUnits(
    projectName: string,
    episode: number,
  ): Promise<{ revision?: number; units: ReferenceVideoUnit[]; unit_capabilities: ReferenceUnitCapabilityMap }> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/reference-videos/episodes/${episode}/units`,
    );
  },

  async addReferenceVideoUnit(
    projectName: string,
    episode: number,
    payload: {
      base_revision?: number;
      prompt: string;
      duration_seconds?: number;
      note?: string | null;
      after_unit_id?: string;
    },
  ): Promise<ReferenceUnitWrite> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/reference-videos/episodes/${episode}/units`,
      { method: "POST", body: JSON.stringify(payload) },
    );
  },

  async patchReferenceVideoUnit(
    projectName: string,
    episode: number,
    unitId: string,
    patch: {
      base_revision?: number;
      prompt?: string;
      duration_seconds?: number;
      note?: string | null;
    },
  ): Promise<ReferenceUnitWrite> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/reference-videos/episodes/${episode}/units/${encodeURIComponent(unitId)}`,
      { method: "PATCH", body: JSON.stringify(patch) },
    );
  },

  async deleteReferenceVideoUnit(
    projectName: string,
    episode: number,
    unitId: string,
    baseRevision?: number,
  ): Promise<void> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/reference-videos/episodes/${episode}/units/${encodeURIComponent(unitId)}?base_revision=${baseRevision}`,
      { method: "DELETE" },
    );
  },

  async moveReferenceVideoUnit(
    projectName: string,
    episode: number,
    unitId: string,
    afterUnitId: string | null,
    baseRevision?: number,
  ): Promise<ReferenceUnitsWrite & { units: ReferenceVideoUnit[] }> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/reference-videos/episodes/${episode}/units/${encodeURIComponent(unitId)}/move`,
      { method: "POST", body: JSON.stringify({ after_unit_id: afterUnitId, base_revision: baseRevision }) },
    );
  },

  async precheckReferenceVideoDuration(
    projectName: string,
    episode: number,
    unitId: string,
    options?: { signal?: AbortSignal },
  ): Promise<ReferenceDurationPrecheck> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/reference-videos/episodes/${episode}/units/${encodeURIComponent(unitId)}/duration-precheck`,
      { signal: options?.signal },
    );
  },

  async previewReferenceScript(
    projectName: string,
    episode: number,
    prompt: string,
    options?: { signal?: AbortSignal },
  ): Promise<ScriptPreview> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/reference-videos/episodes/${episode}/script-preview`,
      { method: "POST", body: JSON.stringify({ prompt }), signal: options?.signal },
    );
  },

  async previewReferenceUnitPrompt(
    projectName: string,
    episode: number,
    unitId: string,
    prompt: string,
    options?: { signal?: AbortSignal },
  ): Promise<ReferenceUnitPromptPreview> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/reference-videos/episodes/${episode}/units/${encodeURIComponent(unitId)}/prompt-preview`,
      { method: "POST", body: JSON.stringify({ prompt }), signal: options?.signal },
    );
  },

  /**
   * 提交单个参考视频，按回执判断是否入队。
   * @enqueue
   */
  async generateReferenceVideoUnit(
    projectName: string,
    episode: number,
    unitId: string,
    options: ReferenceGenerationRequestOptions = {},
  ): Promise<SingleTaskSubmission> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/reference-videos/episodes/${episode}/units/${encodeURIComponent(unitId)}/generate`,
      { method: "POST", body: JSON.stringify(options) },
    );
  },

  async previewReferenceVideoBatch(
    projectName: string,
    episode: number,
    payload: ReferenceBatchGenerateRequest,
    options: { signal?: AbortSignal } = {},
  ): Promise<ReferenceBatchPreview> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/reference-videos/episodes/${episode}/units/generate-batch/preview`,
      { method: "POST", body: JSON.stringify(payload), signal: options.signal },
    );
  },

  /**
   * 批量生成的全有或全无准入：一次请求评估全部目标单元。
   *
   * 恒返回 200——`decision` 携带结局，只有 `admitted` 建了任务；
   * `confirmation_required` 与 `blocked` 一个任务也没建，须按结论再决定下一步。
   * @enqueue
   */
  async generateReferenceVideoBatch(
    projectName: string,
    episode: number,
    payload: ReferenceBatchGenerateRequest,
  ): Promise<ReferenceBatchAdmission> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/reference-videos/episodes/${episode}/units/generate-batch`,
      { method: "POST", body: JSON.stringify(payload) },
    );
  },
};
