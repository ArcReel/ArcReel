import {
  stripScriptsPrefix,
} from "@/utils/tasks/task-target";
import type { EpisodeShotStatusResponse, KeepStoryboardRequest, ProjectOverview } from "@/types";
import type {
  CreateEpisodeBody,
  EpisodePlanningResponse,
  StopEpisodePlanningResponse,
  SourceKind,
  EpisodeSource,
  WholeSource,
} from "@/types/projects/episodes-view";
import { requestJson, apiTransport, postFileUpload } from "./transport";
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
  getEpisodeShotStatus(project: string, episode: number, options: { signal?: AbortSignal } = {}): Promise<EpisodeShotStatusResponse> {
    return apiTransport.request(`/projects/${encodeURIComponent(project)}/episodes/${episode}/shot-status`, {
      signal: options.signal, cache: "no-store",
    });
  },

  keepStoryboardImage(project: string, request: KeepStoryboardRequest): Promise<{ unit_id: string }> {
    return apiTransport.request(`/projects/${encodeURIComponent(project)}/storyboards/keep`, {
      method: "POST", body: JSON.stringify(request),
    });
  },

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

  async startBlankScript(projectName: string, episode: number): Promise<SuccessResponse & { script_file: string }> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/episodes/${episode}/blank-script`, {
      method: "POST",
    });
  },

  /**
   * 根据本集原文写稿。
   * @enqueue
   */
  writeScript(project: string, episode: number, redo?: number): Promise<EpisodePlanningResponse> {
    return apiTransport.request(`/projects/${encodeURIComponent(project)}/script-writing`, {
      method: "POST",
      body: JSON.stringify({ episode_id: episode, ...(redo && { base_revision: redo, confirmed: true }) }),
    });
  },

  stopScriptWriting(project: string, taskId: string): Promise<void> {
    return apiTransport.request(`/projects/${encodeURIComponent(project)}/script-writing/${encodeURIComponent(taskId)}/stop`, {
      method: "POST",
    });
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

  updateEpisodeTitle(project: string, episode: number, title: string) {
    return apiTransport.request<SuccessResponse & { episode: { episode: number; title: string } }>(
      `/projects/${encodeURIComponent(project)}/episodes/${episode}`,
      { method: "PATCH", body: JSON.stringify({ title }) },
    );
  },

  moveEpisode(project: string, episode: number, after: number | null) {
    return apiTransport.request<SuccessResponse>(`/projects/${encodeURIComponent(project)}/episodes/${episode}/move`, {
      method: "POST", body: JSON.stringify({ after }),
    });
  },

  deleteEpisode(project: string, episode: number, revision?: string) {
    return apiTransport.request<
      | { status: "confirmation_required"; impact: { revision: string; text: string } }
      | { status: "deleted"; impact: { revision: string } }
    >(`/projects/${encodeURIComponent(project)}/episodes/${episode}/delete`, {
      method: "POST", body: JSON.stringify({ revision }),
    });
  },

  async createEpisode(projectName: string, body: CreateEpisodeBody): Promise<{ episode: number }> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/episodes`, {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  async stopEpisodePlanning(projectName: string): Promise<StopEpisodePlanningResponse> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/episode-planning/stop`, { method: "POST" });
  },

  async generateOverview(projectName: string): Promise<
    { overview: ProjectOverview; updated_at: string } | { overview: null; overview_error: string }
  > {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/overview/generate`, { method: "POST" });
  },

  /** 只提交改动的故事设定字段，并附上编辑前读到的原值；被别处改过时返回 409。 */
  async updateOverview(
    projectName: string,
    changes: Omit<ProjectOverview, "generated_at">,
    base: Omit<ProjectOverview, "generated_at">
  ): Promise<{ success: boolean; overview: ProjectOverview; updated_at: string }> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/overview`,
      {
        method: "PATCH",
        body: JSON.stringify({ ...changes, base }),
      }
    );
  },
};
