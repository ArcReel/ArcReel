import type {
  ItemLocationsResponse,
  ProjectData,
  ProjectSummary,
  WorkspaceResponse,
  PendingItem,
  ImportConflictPolicy,
  ImportProjectResponse,
  ExportDiagnostics,
  FinalCutStatus,
  JianyingDraftStatus,
  JianyingVersion,
  RenderOptions,
  StoryboardExportStatus,
  StoryboardFormat,
  RenderSubmission,
  SubtitleMode,
  ImportFailureDiagnostics,
  EpisodeScript,
  ProjectChangeBatchPayload,
  ProjectEventSnapshotPayload,
  ProjectDeletedPayload,
  TaskProgress,
  AssistantSessionActivityPayload,
} from "@/types";
import type {
  PresentationReadModel,
  PresentationRequestOptions,
  PresentationResourceType,
} from "@/types/generation/presentation";
import type {
  DeletedProjectListing,
  FileViewListing,
  RestoreResult,
  TrashListing,
  TrashRecord,
} from "@/types/file-view";
import type {
  WorkflowMigrationReport,
  WorkflowPlan,
  WorkflowPlanRequest,
  WorkflowStatus,
} from "@/types/workflow";
import type {
  EditTimelinePreviewMedia,
  EditTimelineReadout,
  EditTimelineRequest,
  EditTimelineResult,
  EditTimelineSummary,
  ProjectBgm,
  TimelineNarration,
} from "@/types/edit-timeline";
import type {
  SourceKind,
} from "@/types/projects/episodes-view";
import i18n from "@/i18n";
import {
  openSseStream,
  type SseStreamHandle,
} from "@/utils/sse-stream";
import {
  API_BASE,
  handleUnauthorized,
  parseSseJson,
  sseErrorHandler,
  sseHeaders,
  throwIfNotOk,
  withAuth,
  apiTransport,
  postFileUpload,
} from "./transport";
import {
  ConflictError,
  type ImportErrorPayload,
} from "./errors";
import type {
  AgentProfileStatus,
  CreateProjectPayload,
  ProjectEventStreamOptions,
  SuccessResponse,
  VersionInfo,
} from "./types";
import {
  CHARACTER_DERIVATIVE_RESOURCE_TYPE,
} from "./assets";

export type FileUrlWidth = 160 | 320 | 640 | 1280;

export interface FileUrlOptions {
  width?: FileUrlWidth;
}

function parseSessionActivity(
  payload: Record<string, unknown>,
  projectName: string,
): AssistantSessionActivityPayload | null {
  const { project_name, session_id, status, attention, resumed } = payload;
  if (project_name !== projectName || typeof session_id !== "string" || !session_id.trim()) return null;
  if (status !== "idle" && status !== "running" && status !== "completed" && status !== "error" && status !== "interrupted") return null;
  if (attention !== null && attention !== "approval" && attention !== "question") return null;
  if (typeof resumed !== "boolean") return null;
  return { project_name, session_id, status, attention, resumed };
}

function versionsResourcePath(projectName: string, resourceType: string, resourceId: string): string {
  const base = `/projects/${encodeURIComponent(projectName)}/versions`;
  if (resourceType === CHARACTER_DERIVATIVE_RESOURCE_TYPE) {
    const [owner = "", derivative = ""] = resourceId.split("/");
    return `${base}/character-derivative/${encodeURIComponent(owner)}/${encodeURIComponent(derivative)}`;
  }
  return `${base}/${encodeURIComponent(resourceType)}/${encodeURIComponent(resourceId)}`;
}

function presentationEndpoint(
  projectName: string,
  resourceType: PresentationResourceType,
  resourceId: string,
  options: PresentationRequestOptions,
  suffix = "",
): string {
  const query = new URLSearchParams({ variant: options.variant ?? "post_production" });
  if (options.videoVersion !== undefined) query.set("video_version", String(options.videoVersion));
  if (options.audioVersion !== undefined) query.set("audio_version", String(options.audioVersion));
  return `/projects/${encodeURIComponent(projectName)}/presentations/${resourceType}/${encodeURIComponent(resourceId)}${suffix}?${query.toString()}`;
}

function normalizeDiagnosticsBucket(value: unknown): { code: string; message: string; location?: string }[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value
    .filter(
      (item): item is { code: string; message: string; location?: string } =>
        Boolean(item)
        && typeof item === "object"
        && typeof (item as { code?: unknown }).code === "string"
        && typeof (item as { message?: unknown }).message === "string"
    )
    .map((item) => ({
      code: item.code,
      message: item.message,
      ...(typeof item.location === "string" ? { location: item.location } : {}),
    }));
}

function normalizeImportFailureDiagnostics(value: unknown): ImportFailureDiagnostics {
  const payload = (value && typeof value === "object") ? value as Record<string, unknown> : {};
  return {
    blocking: normalizeDiagnosticsBucket(payload.blocking),
    auto_fixable: normalizeDiagnosticsBucket(payload.auto_fixable),
    warnings: normalizeDiagnosticsBucket(payload.warnings),
  };
}

function normalizeExportDiagnostics(value: unknown): ExportDiagnostics {
  const payload = (value && typeof value === "object") ? value as Record<string, unknown> : {};
  return {
    blocking: normalizeDiagnosticsBucket(payload.blocking),
    auto_fixed: normalizeDiagnosticsBucket(payload.auto_fixed),
    warnings: normalizeDiagnosticsBucket(payload.warnings),
  };
}

interface RenderDownloadOptions {
  projectName: string;
  timelineId: string;
  downloadToken: string;
}

function editTimelinePath(projectName: string, timelineId: string): string {
  return `/projects/${encodeURIComponent(projectName)}/edit-timelines/${encodeURIComponent(timelineId)}`;
}

export const projectsApi = {
  async listProjects(options: { signal?: AbortSignal } = {}): Promise<{ projects: ProjectSummary[] }> {
    return apiTransport.request("/projects", { signal: options.signal });
  },

  async createProject(
    payload: CreateProjectPayload,
  ): Promise<{ success: boolean; name: string; project: ProjectData }> {
    return apiTransport.request("/projects", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  async getPendingItems(name: string, signal?: AbortSignal): Promise<{ pending_items: PendingItem[] }> {
    return apiTransport.request(`/projects/${encodeURIComponent(name)}/pending-items`, { signal });
  },

  async getWorkspace(
    name: string,
    options: { signal?: AbortSignal; episodes?: readonly number[]; includeEpisodes?: boolean } = {}
  ): Promise<WorkspaceResponse> {
    const params = new URLSearchParams();
    for (const episode of [...new Set(options.episodes)].sort((a, b) => a - b)) params.append("episodes", String(episode));
    if (options.includeEpisodes === false) params.set("include_episodes", "false");
    const query = params.size ? `?${params}` : "";
    return apiTransport.request(`/projects/${encodeURIComponent(name)}/workspace${query}`, { signal: options.signal });
  },

  async getProject(
    name: string,
    options: { signal?: AbortSignal } = {}
  ): Promise<{
    project: ProjectData;
    scripts: Record<string, EpisodeScript>;
    asset_fingerprints?: Record<string, number>;
  }> {
    return apiTransport.request(`/projects/${encodeURIComponent(name)}`, { signal: options.signal });
  },

  async locateItems(
    projectName: string,
    itemIds: string[],
    options: { signal?: AbortSignal } = {}
  ): Promise<ItemLocationsResponse> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/item-locations`, {
      method: "POST",
      body: JSON.stringify({ item_ids: itemIds }),
      signal: options.signal,
    });
  },

  async updateProject(
    name: string,
    updates: Partial<ProjectData> & { clear_style_image?: boolean }
  ): Promise<{ success: boolean; project: ProjectData }> {
    if ("content_mode" in updates) {
      throw new Error(i18n.t("errors:content_mode_immutable"));
    }
    return apiTransport.request(`/projects/${encodeURIComponent(name)}`, {
      method: "PATCH",
      body: JSON.stringify(updates),
    });
  },

  async getAgentProfileStatus(
    name: string,
    options: { signal?: AbortSignal } = {}
  ): Promise<AgentProfileStatus> {
    return apiTransport.request(`/projects/${encodeURIComponent(name)}/agent-profile`, { signal: options.signal });
  },

  async resetAgentProfile(name: string): Promise<AgentProfileStatus> {
    return apiTransport.request(`/projects/${encodeURIComponent(name)}/agent-profile/reset`, {
      method: "POST",
    });
  },

  async getFileView(
    projectName: string,
    path: string,
    options: { signal?: AbortSignal } = {}
  ): Promise<FileViewListing> {
    const query = new URLSearchParams({ path }).toString();
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/file-view?${query}`, { signal: options.signal });
  },

  async getFileViewContent(
    projectName: string,
    path: string,
    options: { download?: boolean; signal?: AbortSignal } = {}
  ): Promise<Blob> {
    const query = new URLSearchParams({ path, ...(options.download ? { download: "true" } : {}) }).toString();
    const url = `/projects/${encodeURIComponent(projectName)}/file-view/content?${query}`;
    const response = await fetch(`${API_BASE}${url}`, withAuth(url, { signal: options.signal }));
    await throwIfNotOk(response, i18n.t("errors:file_view_load_failed"));
    return response.blob();
  },

  async deleteFileViewEntry(projectName: string, path: string): Promise<{ record: TrashRecord }> {
    const query = new URLSearchParams({ path }).toString();
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/file-view?${query}`, { method: "DELETE" });
  },

  async getTrash(projectName: string, options: { signal?: AbortSignal } = {}): Promise<TrashListing> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/trash`, { signal: options.signal });
  },

  async restoreTrashRecord(projectName: string, recordId: string): Promise<RestoreResult> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/trash/${encodeURIComponent(recordId)}/restore`,
      { method: "POST" },
    );
  },

  async downloadTrashRecordFile(projectName: string, recordId: string, path: string): Promise<Blob> {
    const query = new URLSearchParams({ path }).toString();
    const url = `/projects/${encodeURIComponent(projectName)}/trash/${encodeURIComponent(recordId)}/files?${query}`;
    const response = await fetch(`${API_BASE}${url}`, withAuth(url));
    await throwIfNotOk(response, i18n.t("errors:file_view_load_failed"));
    return response.blob();
  },

  async purgeTrashRecord(projectName: string, recordId: string): Promise<{ success: boolean }> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/trash/${encodeURIComponent(recordId)}`, {
      method: "DELETE",
    });
  },

  async emptyTrash(projectName: string): Promise<{ purged: number }> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/trash`, { method: "DELETE" });
  },

  async deleteProject(name: string): Promise<SuccessResponse> {
    return apiTransport.request(`/projects/${encodeURIComponent(name)}`, {
      method: "DELETE",
    });
  },

  async listDeletedProjects(options: { signal?: AbortSignal } = {}): Promise<DeletedProjectListing> {
    return apiTransport.request("/deleted-projects", { signal: options.signal });
  },

  async restoreDeletedProject(id: string): Promise<{ name: string }> {
    return apiTransport.request(`/deleted-projects/${encodeURIComponent(id)}/restore`, { method: "POST" });
  },

  async purgeDeletedProject(id: string): Promise<{ success: boolean }> {
    return apiTransport.request(`/deleted-projects/${encodeURIComponent(id)}`, { method: "DELETE" });
  },

  async requestExportToken(
    projectName: string,
    scope: "full" | "current" = "full"
  ): Promise<{ download_token: string; expires_in: number; diagnostics: ExportDiagnostics }> {
    const payload = await apiTransport.request<{
      download_token: string;
      expires_in: number;
      diagnostics?: unknown;
    }>(
      `/projects/${encodeURIComponent(projectName)}/export/token?scope=${encodeURIComponent(scope)}`,
      {
        method: "POST",
      }
    );
    return {
      download_token: payload.download_token,
      expires_in: payload.expires_in,
      diagnostics: normalizeExportDiagnostics(payload.diagnostics),
    };
  },

  getExportDownloadUrl(
    projectName: string,
    downloadToken: string,
    scope: "full" | "current" = "full"
  ): string {
    return `${API_BASE}/projects/${encodeURIComponent(projectName)}/export?download_token=${encodeURIComponent(downloadToken)}&scope=${encodeURIComponent(scope)}`;
  },

  async createEditTimeline(projectName: string, episode: number, name: string): Promise<EditTimelineReadout> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/episodes/${episode}/edit-timelines`, {
      method: "POST",
      body: JSON.stringify({ from: "script", name }),
    });
  },

  async getFinalCutStatus(
    projectName: string,
    timelineId: string,
    options: { narration?: TimelineNarration; subtitles?: SubtitleMode; signal?: AbortSignal } = {}
  ): Promise<FinalCutStatus> {
    const query = new URLSearchParams();
    if (options.narration) query.set("narration", options.narration);
    if (options.subtitles) query.set("subtitles", options.subtitles);
    const suffix = query.toString() ? `?${query.toString()}` : "";
    return apiTransport.request(`${editTimelinePath(projectName, timelineId)}/final-cut${suffix}`, {
      signal: options.signal,
    });
  },

  /**
   * 入队渲染成片（默认最新修订）。组件经 actions/render 调用。
   * @enqueue
   */
  async renderFinalCut(
    projectName: string,
    timelineId: string,
    options: Partial<RenderOptions> = {}
  ): Promise<RenderSubmission> {
    return apiTransport.request(`${editTimelinePath(projectName, timelineId)}/final-cut`, {
      method: "POST",
      body: JSON.stringify(options),
    });
  },

  async getJianyingDraftStatus(
    projectName: string,
    timelineId: string,
    options: { narration?: TimelineNarration; signal?: AbortSignal } = {}
  ): Promise<JianyingDraftStatus> {
    const suffix = options.narration ? `?${new URLSearchParams({ narration: options.narration }).toString()}` : "";
    return apiTransport.request(`${editTimelinePath(projectName, timelineId)}/jianying-draft${suffix}`, {
      signal: options.signal,
    });
  },

  /**
   * 入队导出剪映草稿（默认最新修订，旁白版本省略时按项目默认）。组件经 actions/render 调用。
   * @enqueue
   */
  async exportJianyingDraft(
    projectName: string,
    timelineId: string,
    options: { narration?: TimelineNarration; revision?: number } = {}
  ): Promise<RenderSubmission> {
    return apiTransport.request(`${editTimelinePath(projectName, timelineId)}/jianying-draft`, {
      method: "POST",
      body: JSON.stringify(options),
    });
  },

  async getStoryboardExportStatus(
    project: string, timeline: string, kind: StoryboardFormat, revision: number, signal: AbortSignal,
  ): Promise<StoryboardExportStatus> {
    return apiTransport.request(`${editTimelinePath(project, timeline)}/storyboards/${kind}?revision=${revision}`, { signal });
  },

  /** @enqueue */
  async exportStoryboards(
    project: string, timeline: string, kind: StoryboardFormat, revision: number,
  ): Promise<RenderSubmission> {
    return apiTransport.request(`${editTimelinePath(project, timeline)}/storyboards/${kind}?revision=${revision}`, { method: "POST" });
  },

  getStoryboardDownloadUrl({
    projectName, timelineId, kind, version, revision, downloadToken,
  }: RenderDownloadOptions & { kind: StoryboardFormat; version: number; revision: number | null }): string {
    const query = new URLSearchParams({ version: String(version), download_token: downloadToken });
    if (revision !== null) query.set("revision", String(revision));
    return `${API_BASE}${editTimelinePath(projectName, timelineId)}/storyboards/${kind}/download?${query}`;
  },

  getFinalCutDownloadUrl({
    projectName, timelineId, narration, subtitles, version, downloadToken,
  }: RenderDownloadOptions & { narration: TimelineNarration; subtitles: SubtitleMode; version: number }): string {
    const query = new URLSearchParams({
      narration, subtitles, version: String(version), download_token: downloadToken,
    });
    return `${API_BASE}${editTimelinePath(projectName, timelineId)}/final-cut/download?${query}`;
  },

  getJianyingDraftDownloadUrl({
    projectName, timelineId, draftPath, downloadToken, jianyingVersion, narration, version,
  }: RenderDownloadOptions & {
    draftPath: string;
    jianyingVersion: JianyingVersion;
    narration?: TimelineNarration;
    version?: number;
  }): string {
    const query = new URLSearchParams({
      draft_path: draftPath,
      download_token: downloadToken,
      jianying_version: jianyingVersion,
      ...(version !== undefined ? { version: String(version) } : {}),
      ...(narration ? { narration } : {}),
    });
    return `${API_BASE}${editTimelinePath(projectName, timelineId)}/jianying-draft/download?${query.toString()}`;
  },

  async getPresentation(
    projectName: string,
    resourceType: PresentationResourceType,
    resourceId: string,
    options: PresentationRequestOptions = {},
  ): Promise<PresentationReadModel> {
    const endpoint = presentationEndpoint(projectName, resourceType, resourceId, options);
    return apiTransport.request(endpoint, { signal: options.signal });
  },

  async downloadPresentationBundle(
    projectName: string,
    resourceType: PresentationResourceType,
    resourceId: string,
    options: PresentationRequestOptions = {},
  ): Promise<{ blob: Blob; filename: string }> {
    const endpoint = presentationEndpoint(projectName, resourceType, resourceId, options, "/bundle");
    const response = await fetch(`${API_BASE}${endpoint}`, withAuth(endpoint));
    await throwIfNotOk(response, `HTTP ${response.status}`);
    const disposition = response.headers.get("Content-Disposition") ?? "";
    const filename = disposition.match(/filename="?([^";]+)"?/)?.[1] ?? `${resourceId}_presentation.zip`;
    return { blob: await response.blob(), filename };
  },

  async listEditTimelines(
    projectName: string,
    episode: number,
    options: { signal?: AbortSignal } = {},
  ): Promise<{ timelines: EditTimelineSummary[] }> {
    return apiTransport.request(
      `/projects/${encodeURIComponent(projectName)}/edit-timelines?episode=${episode}`,
      { signal: options.signal },
    );
  },

  async getEditTimeline(
    projectName: string,
    timelineId: string,
    options: { signal?: AbortSignal; revision?: number } = {},
  ): Promise<EditTimelineReadout> {
    const suffix = options.revision === undefined ? "" : `?revision=${options.revision}`;
    return apiTransport.request(
      editTimelinePath(projectName, timelineId) + suffix,
      { signal: options.signal },
    );
  },

  async editTimeline(projectName: string, timelineId: string, draft: EditTimelineRequest): Promise<EditTimelineResult> {
    return apiTransport.request(`${editTimelinePath(projectName, timelineId)}/edit`, {
      method: "POST",
      body: JSON.stringify(draft),
    });
  },

  async renameEditTimeline(
    projectName: string,
    timelineId: string,
    name: string,
  ): Promise<EditTimelineSummary> {
    return apiTransport.request(
      editTimelinePath(projectName, timelineId),
      { method: "PATCH", body: JSON.stringify({ name }) },
    );
  },

  async deleteEditTimeline(projectName: string, timelineId: string): Promise<void> {
    await apiTransport.request(
      editTimelinePath(projectName, timelineId),
      { method: "DELETE" },
    );
  },

  async getEditTimelinePreviewMedia(
    projectName: string,
    timelineId: string,
    options: { signal?: AbortSignal; revision?: number } = {},
  ): Promise<EditTimelinePreviewMedia> {
    const suffix = options.revision === undefined ? "" : `?revision=${options.revision}`;
    return apiTransport.request(
      `${editTimelinePath(projectName, timelineId)}/preview-media${suffix}`,
      { signal: options.signal },
    );
  },

  async listProjectBgm(projectName: string, options: { signal?: AbortSignal } = {}): Promise<{ bgm: ProjectBgm[] }> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/bgm`, { signal: options.signal });
  },

  async uploadBgm(projectName: string, file: File): Promise<{ success: boolean; bgm: ProjectBgm }> {
    return postFileUpload(`/projects/${encodeURIComponent(projectName)}/upload/bgm`, file);
  },

  async importProject(
    file: File,
    conflictPolicy: ImportConflictPolicy = "prompt",
    options: { confirmReport?: boolean } = {},
  ): Promise<ImportProjectResponse> {
    const formData = new FormData();
    formData.append("file", file);
    formData.append("conflict_policy", conflictPolicy);
    if (options.confirmReport) formData.append("confirm_report", "true");

    const response = await fetch(
      `${API_BASE}/projects/import`,
      withAuth("/projects/import", {
        method: "POST",
        body: formData,
      })
    );

    if (!response.ok) {
      handleUnauthorized(response);

      const payload = await response
        .json()
        .catch(() => ({ detail: response.statusText, errors: [], warnings: [] })) as ImportErrorPayload;
      const detail = typeof payload.detail === "string" ? payload.detail : i18n.t("errors:import_failed");
      const error = new Error(detail) as Error & {
        status?: number;
        detail?: string;
        errors?: string[];
        warnings?: string[];
        conflict_project_name?: string;
        confirmation_required?: boolean;
        migration_report?: WorkflowMigrationReport;
        migration_report_episodes?: { episode: number; title: string }[];
        diagnostics?: ImportFailureDiagnostics;
      };
      error.status = response.status;
      error.detail = detail;
      error.errors = Array.isArray(payload.errors) ? payload.errors : [];
      error.warnings = Array.isArray(payload.warnings) ? payload.warnings : [];
      if (typeof payload.conflict_project_name === "string") {
        error.conflict_project_name = payload.conflict_project_name;
      }
      if (payload.confirmation_required === true && payload.migration_report) {
        error.confirmation_required = true;
        error.migration_report = payload.migration_report as WorkflowMigrationReport;
        error.migration_report_episodes = Array.isArray(payload.episodes)
          ? (payload.episodes as { episode: number; title: string }[])
          : [];
      }
      error.diagnostics = normalizeImportFailureDiagnostics(payload.diagnostics);
      throw error;
    }

    const payload = await response.json() as ImportProjectResponse & { diagnostics?: { auto_fixed?: unknown[]; warnings?: unknown[] } };
    return {
      ...payload,
      diagnostics: {
        auto_fixed: normalizeDiagnosticsBucket(payload?.diagnostics?.auto_fixed),
        warnings: normalizeDiagnosticsBucket(payload?.diagnostics?.warnings),
      },
    };
  },

  async uploadFile(
    projectName: string,
    uploadType: string,
    file: File,
    name: string | null = null,
    options: {
      onConflict?: "fail" | "replace" | "rename";
      role?: "whole_source" | "episode";
      sourceKind?: SourceKind;
      signal?: AbortSignal;
    } = {}
  ): Promise<{
    success: boolean;
    path?: string;
    url?: string;
    filename?: string;
    episode?: number;
    normalized?: boolean;
    overview_error?: string;
    original_kept?: boolean;
    original_filename?: string;
    used_encoding?: string | null;
    chapter_count?: number;
  }> {
    const formData = new FormData();
    formData.append("file", file);

    const qsParts: string[] = [];
    if (name) qsParts.push(`name=${encodeURIComponent(name)}`);
    if (uploadType === "source" && options.onConflict) {
      qsParts.push(`on_conflict=${encodeURIComponent(options.onConflict)}`);
    }
    if (uploadType === "source" && options.role) {
      qsParts.push(`role=${encodeURIComponent(options.role)}`);
    }
    if (uploadType === "source" && options.sourceKind) {
      qsParts.push(`source_kind=${options.sourceKind}`);
    }
    const qs = qsParts.join("&");
    const url = `/projects/${encodeURIComponent(projectName)}/upload/${uploadType}${qs ? "?" + qs : ""}`;

    const response = await fetch(`${API_BASE}${url}`, withAuth(url, {
      method: "POST",
      body: formData,
      signal: options.signal,
    }));

    if (uploadType === "source" && response.status === 409) {
      let detail: { existing?: string; suggested_name?: string; message?: string } | null = null;
      try {
        const body = (await response.json()) as { detail?: { existing?: string; suggested_name?: string; message?: string } };
        detail = body?.detail ?? null;
      } catch (parseErr) {
        console.warn("[api/projects] failed to parse 409 upload conflict payload", parseErr);
      }
      if (!detail?.existing || !detail?.suggested_name) {
        throw new Error(i18n.t("errors:upload_conflict_incomplete", { filename: file.name }));
      }
      throw new ConflictError(
        detail.existing,
        detail.suggested_name,
        detail.message ?? "conflict",
      );
    }

    await throwIfNotOk(response, i18n.t("errors:upload_failed"));
    return (await response.json()) as {
      success: boolean;
      path?: string;
      url: string;
      filename?: string;
      normalized?: boolean;
      overview_error?: string;
    original_kept?: boolean;
      original_filename?: string;
      used_encoding?: string | null;
      chapter_count?: number;
    };
  },

  async getWorkflowPlan(
    projectName: string,
    request: WorkflowPlanRequest = {},
    options: { signal?: AbortSignal } = {}
  ): Promise<WorkflowPlan> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/workflow-plan`, {
      method: "POST",
      body: JSON.stringify(request),
      signal: options.signal,
    });
  },

  async getWorkflowStatus(
    projectName: string,
    options: { signal?: AbortSignal } = {}
  ): Promise<WorkflowStatus> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/workflow-status`, {
      signal: options.signal,
    });
  },

  async retryProjectMigration(projectName: string): Promise<{ success: boolean }> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/migration/retry`, {
      method: "POST",
    });
  },

  async acknowledgeMigrationReport(
    projectName: string,
    migratedAt: string,
  ): Promise<{ success: boolean; acknowledged: boolean }> {
    return apiTransport.request(`/projects/${encodeURIComponent(projectName)}/migration-report/acknowledge`, {
      method: "POST",
      body: JSON.stringify({ migrated_at: migratedAt }),
    });
  },

  getFileUrl(
    projectName: string,
    path: string,
    cacheBust: number | string | null,
    options: FileUrlOptions = {}
  ): string {
    if (path.startsWith("data:")) {
      return path;
    }
    const base = `${API_BASE}/files/${encodeURIComponent(projectName)}/${path}`;
    const params: string[] = [];
    if (cacheBust != null && cacheBust !== "") {
      params.push(`v=${encodeURIComponent(String(cacheBust))}`);
    }
    if (options.width != null) {
      params.push(`w=${options.width}`);
    }
    return params.length ? `${base}?${params.join("&")}` : base;
  },

  openProjectEventStream(options: ProjectEventStreamOptions): SseStreamHandle {
    const url = `${API_BASE}/projects/${encodeURIComponent(options.projectName)}/events/stream`;
    return openSseStream({
      url,
      headers: () => {
        const headers = new Headers(sseHeaders());
        const episode = options.activeEpisode?.();
        if (episode) headers.set("X-ArcReel-Active-Episode", String(episode));
        return headers;
      },
      onMessage(message) {
        const payload = parseSseJson(message.data, "project event");
        if (!payload) return;
        switch (message.event) {
          case "snapshot":
            options.onSnapshot?.(payload as unknown as ProjectEventSnapshotPayload);
            break;
          case "changes":
            options.onChanges?.(payload as unknown as ProjectChangeBatchPayload);
            break;
          case "project_deleted":
            options.onProjectDeleted?.(payload as unknown as ProjectDeletedPayload);
            break;
          case "task_progress":
            options.onTaskProgress?.(payload as unknown as TaskProgress);
            break;
          case "assistant_session_activity": {
            const activity = parseSessionActivity(payload, options.projectName);
            if (activity) options.onAssistantSessionActivity?.(activity);
            break;
          }
          default:
            break;
        }
      },
      onError: sseErrorHandler(options.onError),
    });
  },

  async getVersions(
    projectName: string,
    resourceType: string,
    resourceId: string,
    options?: { signal?: AbortSignal },
  ): Promise<{
    resource_type: string;
    resource_id: string;
    current_version: number;
    versions: VersionInfo[];
  }> {
    return apiTransport.request(versionsResourcePath(projectName, resourceType, resourceId), { signal: options?.signal });
  },

  async restoreVersion(
    projectName: string,
    resourceType: string,
    resourceId: string,
    version: number
  ): Promise<SuccessResponse & { file_path?: string; asset_fingerprints?: Record<string, number> }> {
    return apiTransport.request(
      `${versionsResourcePath(projectName, resourceType, resourceId)}/restore/${version}`,
      {
        method: "POST",
      }
    );
  },

  async uploadStyleImage(
    projectName: string,
    file: File
  ): Promise<{
    success: boolean;
    style_image: string;
    style_description: string;
    url: string;
  }> {
    const formData = new FormData();
    formData.append("file", file);

    const url = `/projects/${encodeURIComponent(projectName)}/style-image`;
    const response = await fetch(
      `${API_BASE}${url}`,
      withAuth(url, {
        method: "POST",
        body: formData,
      })
    );

    await throwIfNotOk(response, i18n.t("errors:upload_failed"));

    return response.json() as Promise<{ success: boolean; style_image: string; style_description: string; url: string }>;
  },
};
