import {
  stripScriptsPrefix,
} from "@/utils/tasks/task-target";
import type {
  ProjectOverview,
  AdShot,
  DramaScene,
  NarrationSegment,
  ItemPromptPreview,
  ScriptReviewState,
  AuthorPromptsRequest,
  AuthorPromptsResponse,
  PlanScriptRequest,
  PlanScriptResponse,
  GenerateAdScriptRequest,
  DramaNormalizedScript,
  NarrationScriptPlanDraft,
  ReferenceScriptPlanDraft,
} from "@/types";
import type {
  EpisodeNextStep,
} from "@/types/workflow";
import type {
  EpisodeEditOverview,
} from "@/types/edit-timeline";
import type {
  CreateEpisodeBody,
  EpisodeDeletionResponse,
  EpisodePlanningResponse,
  StopEpisodePlanningResponse,
  SourceKind,
  EpisodeSource,
  WholeSource,
} from "@/types/projects/episodes-view";
import i18n from "@/i18n";
import {
  API_BASE,
  requestJson,
  throwIfNotOk,
  withAuth,
  apiTransport,
  postFileUpload,
} from "./transport";
import type {
  ScriptEditResult,
} from "./errors";
import type {
  EpisodeScriptSnapshot,
  ScriptEditCommand,
  ScriptRevision,
  SuccessResponse,
} from "./types";

export const episodesApi = {
  async getScript(
    projectName: string,
    scriptFile: string,
    options: { signal?: AbortSignal; speculative?: boolean; onVersion?: (version: string | null) => void } = {}
  ): Promise<EpisodeScriptSnapshot | null> {
    const normalized = stripScriptsPrefix(scriptFile);
    const endpoint = `/projects/${encodeURIComponent(projectName)}/scripts/${encodeURIComponent(normalized)}`;
    if (options.onVersion) {
      return requestJson(endpoint, {
        signal: options.signal,
        cache: "no-store",
        headers: { "X-ArcReel-Optional-Read": "1", "X-ArcReel-Script-Version": "include" },
      }, (headers) => {
        const version = headers.get("X-ArcReel-Script-Version");
        if (version) options.onVersion?.(version === "missing" ? null : version);
      });
    }
    return apiTransport.request(
      endpoint,
      {
        signal: options.signal,
        ...(options.speculative && { headers: { "X-ArcReel-Optional-Read": "1" } }),
      }
    );
  },

  getScriptVersion(projectName: string, filename: string, signal: AbortSignal): Promise<{ file_version: string | null }> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/scripts/${encodeURIComponent(filename)}`, {
      signal, headers: { "X-ArcReel-Script-Version": "only" }, cache: "no-store",
    });
  },

  getScriptHistory(
    projectName: string,
    filename: string,
    revision?: number,
  ): Promise<EpisodeScriptSnapshot & { history: ScriptRevision[] }> {
    const file = encodeURIComponent(stripScriptsPrefix(filename));
    const query = revision ? `?revision=${revision}` : "";
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/scripts/${file}/history${query}`);
  },

  estimateScriptTiming(
    projectName: string,
    script: Record<string, unknown>,
    signal: AbortSignal,
  ): Promise<Record<string, number>> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/script-timing`, {
      method: "POST", body: JSON.stringify(script), signal,
    });
  },

  async editScriptBatch(
    projectName: string,
    command: ScriptEditCommand
  ): Promise<ScriptEditResult> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/script-edits`, {
      method: "POST",
      body: JSON.stringify(command),
    });
  },

  async updateScene(
    projectName: string,
    baseRevision: number | null,
    sceneId: string,
    scriptFile: string,
    updates: Record<string, unknown>
  ): Promise<SuccessResponse> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/script-scenes/${encodeURIComponent(sceneId)}`,
      {
        method: "PATCH",
        body: JSON.stringify({ script_file: scriptFile, base_revision: baseRevision, updates }),
      }
    );
  },

  async previewScriptItemPrompts(
    projectName: string,
    itemId: string,
    scriptFile: string,
    options?: { signal?: AbortSignal },
  ): Promise<ItemPromptPreview> {
    const query = new URLSearchParams({ script_file: scriptFile }).toString();
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/script-items/${encodeURIComponent(itemId)}/prompt-preview?${query}`,
      { signal: options?.signal },
    );
  },

  async updateEpisode(
    projectName: string,
    episode: number,
    updates: { title: string }
  ): Promise<SuccessResponse> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/episodes/${episode}`,
      {
        method: "PATCH",
        body: JSON.stringify(updates),
      }
    );
  },


  getEpisodeSource(project: string, episode: number) {
    return apiTransport.request<EpisodeSource>(`/projects/${encodeURIComponent(project)}/episodes/${episode}/source`);
  },

  updateEpisodeSource(project: string, episode: number, body: {
    revision: string;
    source_kind?: SourceKind;
    text?: string;
    replacements?: {old_text:string;new_text:string}[];
  }) {
    return apiTransport.request<EpisodeSource>(`/projects/${encodeURIComponent(project)}/episodes/${episode}/source`, {
      method: "PUT", body: JSON.stringify(body),
    });
  },

  previewSource(project: string, file: File) {
    return postFileUpload<{text:string}>(`/projects/${encodeURIComponent(project)}/source/preview`, file);
  },

  getWholeSource(project: string) {
    return apiTransport.request<WholeSource|null>(`/projects/${encodeURIComponent(project)}/whole-source`);
  },

  cutEpisode(project: string, revision: string, end: number) {
    return apiTransport.request<{episode:number}>(`/projects/${encodeURIComponent(project)}/whole-source/cut`, {
      method: "POST", body: JSON.stringify({ revision, end }),
    });
  },

  async getScriptReview(
    projectName: string,
    episode: number,
    options: { signal?: AbortSignal } = {}
  ): Promise<ScriptReviewState> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/episodes/${episode}/script-review`,
      { signal: options.signal }
    );
  },

  async saveScriptReviewContent(
    projectName: string,
    episode: number,
    content: DramaNormalizedScript | NarrationScriptPlanDraft | ReferenceScriptPlanDraft,
    baseFingerprint?: string | null
  ): Promise<ScriptReviewState> {
    const query = baseFingerprint
      ? `?base_fingerprint=${encodeURIComponent(baseFingerprint)}`
      : "";
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/episodes/${episode}/script-review/content${query}`,
      {
        method: "PUT",
        body: JSON.stringify(content),
      }
    );
  },

  /**
   * 提示词编写（「AI 编写 / AI 重写」），提交即返生成批次。
   * 显式重写会覆盖已有内容而未带有效 `overwrite_revision` 时 409，`diagnostic.prompt_overwrite` 带丢失清单。
   * 附加指令随请求按集保存。
   * @enqueue
   */
  async authorPrompts(
    projectName: string,
    episode: number,
    body: AuthorPromptsRequest
  ): Promise<AuthorPromptsResponse> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/episodes/${episode}/prompt-authoring`,
      { method: "POST", body: JSON.stringify(body) }
    );
  },

  async savePromptAuthoringInstructions(
    projectName: string,
    episode: number,
    instructions: string
  ): Promise<{ success: boolean }> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/episodes/${episode}/prompt-authoring/instructions`,
      { method: "PUT", body: JSON.stringify({ instructions }) }
    );
  },

  /**
   * AI 规划脚本，提交即返生成批次。
   * 新的脚本规划整份替换本集现有的规划与草稿，替换前的确认由调用方负责。附加指令随请求按集保存。
   * @enqueue
   */
  async planScript(
    projectName: string,
    episode: number,
    body: PlanScriptRequest
  ): Promise<PlanScriptResponse> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/episodes/${episode}/script-plan`,
      { method: "POST", body: JSON.stringify(body) }
    );
  },

  /**
   * 广告/短片「AI 生成脚本」，提交即返生成批次，结果直接写成正式脚本。
   * 整份重做（`regenerate`）会替换已有正式脚本而未带有效 `overwrite_revision` 时 409，`diagnostic.script_overwrite` 带丢失清单。
   * @enqueue
   */
  async generateAdScript(
    projectName: string,
    episode: number,
    body: GenerateAdScriptRequest
  ): Promise<PlanScriptResponse> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/episodes/${episode}/ad-script`,
      { method: "POST", body: JSON.stringify(body) }
    );
  },

  async saveScriptPlanInstructions(
    projectName: string,
    episode: number,
    instructions: string
  ): Promise<{ success: boolean }> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/episodes/${episode}/script-plan/instructions`,
      { method: "PUT", body: JSON.stringify({ instructions }) }
    );
  },

  async confirmScriptReview(
    projectName: string,
    episode: number,
    options: { overwriteRevision?: string } = {}
  ): Promise<ScriptReviewState> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/episodes/${episode}/script-review/confirm`,
      {
        method: "POST",
        body: JSON.stringify({ overwrite_revision: options.overwriteRevision ?? null }),
      }
    );
  },

  async updateSegment(
    projectName: string,
    segmentId: string,
    updates: Record<string, unknown>
  ): Promise<SuccessResponse> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/segments/${encodeURIComponent(segmentId)}`,
      {
        method: "PATCH",
        body: JSON.stringify(updates),
      }
    );
  },

  async updateShot(
    projectName: string,
    baseRevision: number | null,
    shotId: string,
    scriptFile: string,
    updates: Record<string, unknown>
  ): Promise<SuccessResponse & { shot?: AdShot }> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/script-shots/${encodeURIComponent(shotId)}`,
      {
        method: "PATCH",
        body: JSON.stringify({ script_file: scriptFile, base_revision: baseRevision, updates }),
      }
    );
  },

  async moveScriptItem(
    projectName: string,
    baseRevision: number | null,
    scriptFile: string,
    itemId: string,
    afterId: string | null
  ): Promise<SuccessResponse> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/script-items/${encodeURIComponent(itemId)}/move`,
      {
        method: "POST",
        body: JSON.stringify({ script_file: scriptFile, base_revision: baseRevision, after_id: afterId }),
      }
    );
  },

  async insertScriptItem(
    projectName: string,
    baseRevision: number | null,
    scriptFile: string,
    options: { afterId?: string; novelText?: string } = {}
  ): Promise<SuccessResponse & { item: NarrationSegment | DramaScene | AdShot | null }> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/script-items`, {
      method: "POST",
      body: JSON.stringify({
        script_file: scriptFile,
        base_revision: baseRevision,
        ...(options.afterId !== undefined ? { after_id: options.afterId } : {}),
        ...(options.novelText !== undefined ? { novel_text: options.novelText } : {}),
      }),
    });
  },

  async startBlankScript(projectName: string, episode: number): Promise<SuccessResponse & { script_file: string }> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/episodes/${episode}/blank-script`, {
      method: "POST",
    });
  },

  async removeScriptItem(
    projectName: string,
    baseRevision: number | null,
    itemId: string,
    scriptFile: string
  ): Promise<SuccessResponse> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/script-items/${encodeURIComponent(itemId)}?base_revision=${baseRevision}&script_file=${encodeURIComponent(scriptFile)}`,
      { method: "DELETE" }
    );
  },

  async getEpisodeNextSteps(
    projectName: string,
    options: { signal?: AbortSignal; episodes?: number[]; cursor?: string } = {}
  ): Promise<{ episodes: EpisodeNextStep[]; next_cursor: string | null }> {
    const params = new URLSearchParams();
    for (const episode of options.episodes ?? []) params.append("episodes", String(episode));
    if (options.cursor !== undefined) params.set("cursor", options.cursor);
    const query = params.size ? `?${params}` : "";
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/workflow-status/episodes${query}`, {
      signal: options.signal,
    });
  },

  async getEpisodeEditOverview(
    projectName: string,
    episode: number,
    options: { signal?: AbortSignal } = {}
  ): Promise<EpisodeEditOverview> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/episodes/${episode}/edit-overview`, {
      signal: options.signal,
    });
  },

  async getSourceContent(
    projectName: string,
    filename: string,
    options: { signal?: AbortSignal } = {}
  ): Promise<string> {
    const url = `/projects/${encodeURIComponent(projectName)}/source/${encodeURIComponent(filename)}`;
    const response = await fetch(
      `${API_BASE}${url}`,
      withAuth(url, { signal: options.signal })
    );
    await throwIfNotOk(response, i18n.t("errors:file_content_load_failed"));
    return response.text();
  },

  /**
   * 从整本上次停下的位置逐窗续切。
   * @enqueue
   */
  async planEpisodes(
    projectName: string,
    instructions: string | null,
  ): Promise<EpisodePlanningResponse> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/episode-planning`, {
      method: "POST",
      body: JSON.stringify({ instructions }),
    });
  },

  async createEpisode(projectName: string, body: CreateEpisodeBody): Promise<{ episode: number }> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/episodes`, {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  async moveEpisode(projectName: string, episode: number, after: number | null): Promise<void> {
    await apiTransport.request(`/projects/${encodeURIComponent(projectName)}/episodes/${episode}/move`, {
      method: "POST",
      body: JSON.stringify({ after }),
    });
  },

  async deleteEpisode(
    projectName: string,
    episode: number,
    revision: string | null = null
  ): Promise<EpisodeDeletionResponse> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/episodes/${episode}/delete`, {
      method: "POST",
      body: JSON.stringify({ revision }),
    });
  },

  async stopEpisodePlanning(projectName: string): Promise<StopEpisodePlanningResponse> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/episode-planning/stop`, { method: "POST" });
  },

  async generateOverview(
    projectName: string
  ): Promise<{ success: boolean; overview: ProjectOverview }> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/generate-overview`,
      {
        method: "POST",
      }
    );
  },

  async updateOverview(
    projectName: string,
    updates: Partial<ProjectOverview>
  ): Promise<SuccessResponse> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/overview`,
      {
        method: "PATCH",
        body: JSON.stringify(updates),
      }
    );
  },
};
