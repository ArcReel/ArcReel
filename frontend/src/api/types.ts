
import type {
  AssistantSessionActivityPayload,
  EpisodeScript,
  ModelSettingEntry,
  NarrationDelivery,
  ProjectChangeBatchPayload,
  ProjectDeletedPayload,
  ProjectEventSnapshotPayload,
} from "@/types";
import type { GenerationRoute } from "@/utils/generation-mode";
import type { SseStreamError } from "@/utils/sse-stream";

export type ProjectAssetType = "character" | "scene" | "prop" | "product";

export type MergeableAssetType = Exclude<ProjectAssetType, "product">;

export interface AssetRenameResult {
  success: boolean;
  dry_run: boolean;
  old_name: string;
  new_name: string;
  episodes: number;
  references: number;
  files: number;
}

export interface AssetMergeEpisodeImpact {
  episode: number;
  script_plan: number;
  script: number;
  draft: number;
  prompt_text: number;
  speaker: number;
  storyboards: number;
  videos: number;
}

export interface AssetMergeResult {
  success: boolean;
  dry_run: boolean;
  source: string;
  target: string;
  as_derivative: boolean;
  aliases_added: string[];
  derivative_created: string | null;
  derivatives_moved: string[];
  derivatives_folded: string[];
  references: number;
  episodes: AssetMergeEpisodeImpact[];
}

export interface AssetDeletionPreview {
  success: boolean;
  dry_run: true;
  name: string;
  references: number;
  episodes: { episode: number; references: number }[];
}

export interface LoginResponse {
  access_token: string;
  token_type: string;
}

export type ScriptEditOperation =
  | { op: "update"; id: string; fields: Record<string, unknown> }
  | { op: "insert_after"; after_id: string | null; item: Record<string, unknown> }
  | { op: "move_after"; id: string; after_id: string | null }
  | { op: "remove"; id: string }
  | { op: "split"; id: string; parts: Record<string, unknown>[] }
  | { op: "undo" | "restore"; revision: number };

export interface ScriptRevision {
  writing_base?: number | null;
  number: number;
  author: { kind: "creator" | "arcreel_agent" | "external_agent" };
  summary: string;
  changed_ids: string[];
  anchors: (string | null)[];
  moved_ids: string[];
  created_at: string;
}

export interface ScriptEditCommand {
  expected_script_file?: string;
  script?: string;
  episode?: number;
  expected_revision: number;
  operations: ScriptEditOperation[];
}

export interface EpisodeScriptSnapshot {
  script: EpisodeScript;
  revision: number;
}

export type FileUrlWidth = 160 | 320 | 640 | 1280;

export interface FileUrlOptions {
  width?: FileUrlWidth;
}

export interface VersionInfo {
  candidate_group_id?: string | null;
  candidate_index?: number | null;
  candidate_failed_count?: number;
  generation_params?: import("@/types/materials").MaterialRecord["generation_params"];
  aspect_ratio?: string;
  execution_provider_id?: string;
  execution_provider_model_id?: string;
  execution_resolution?: string | null;
  execution_aspect_ratio?: string;
  execution_duration_seconds?: number;
  execution_generate_audio?: boolean | null;
  reference_inputs?: import("@/types/materials").ReferenceInput[];
  execution_provider_media?: { role: string; source_locator: string }[];
  generation_prompt?: string | null;
  kept_from_older_prompt?: boolean;
  version: number;
  filename: string;
  file?: string;
  created_at: string;
  file_size: number;
  is_current: boolean;
  restorable?: boolean;
  artifact_image_basis?: { inputs?: { asset?: { description?: string } } };
  file_url?: string;
  prompt?: string;
  restored_from?: number;
  source?: string;
  video_stage?: VideoStageSummary | null;
}

export interface VideoStageSummary {
  role: "draft" | "final";
  draft_status: "upgradable" | "expiring_soon" | "expired" | "invalidated" | "incompatible" | "unsupported" | null;
  draft_resolution: string | null;
  draft_expires_at: string | null;
  draft_remaining_seconds: number | null;
  draft_upgrade_resolutions: string[];
  draft_unavailable_reason: string | null;
  upgraded_from_version: number | null;
  upgraded_target_resolution: string | null;
}

export interface ShotUploadResult {
  success: boolean;
  path: string;
  version: number;
  asset_fingerprints: Record<string, number>;
}

export interface ProjectEventStreamOptions {
  activeEpisode?: () => number | null;
  projectName: string;
  onSnapshot?: (payload: ProjectEventSnapshotPayload) => void;
  onChanges?: (payload: ProjectChangeBatchPayload) => void;
  onProjectDeleted?: (payload: ProjectDeletedPayload) => void;
  onAssistantSessionActivity?: (payload: AssistantSessionActivityPayload) => void;
  onError?: (error: SseStreamError) => void;
}

export interface AssistantEntriesStreamOptions {
  projectName: string;
  sessionId: string;
  after?: number;
  onOpen?: () => void;
  onEvent: (event: string, payload: Record<string, unknown>) => void;
  onError?: (error: SseStreamError) => void;
}

export interface TaskListFilters {
  scope?: "global" | "project";
  resourceId?: string;
  projectName?: string;
  status?: string;
  taskType?: string;
  source?: string;
  page?: number;
  pageSize?: number;
}

export interface UsageRecordsQuery {
  projectName?: string;
  scopeKind?: "project" | "global" | "endpoint_trial";
  providers?: readonly string[];
  models?: readonly string[];
  mediaTypes?: readonly string[];
  statuses?: readonly string[];
  segmentIds?: readonly string[];
  since?: string;
  until?: string;
  limit?: number;
  cursor?: string;
  view?: "generation" | "agent";
}

export interface UsageSessionsQuery {
  projectName?: string;
  providers?: readonly string[];
  models?: readonly string[];
  since?: string;
  until?: string;
  limit?: number;
  cursor?: string;
}

export interface UsageSummaryQuery {
  projectName?: string;
  scopeKind?: "project" | "global" | "endpoint_trial";
  provider?: string;
  model?: string;
  mediaType?: string;
  since?: string;
  until?: string;
  tz?: string;
  view?: "generation" | "agent";
}

export interface SuccessResponse {
  success: boolean;
  message?: string;
}

export interface AssetCreateResult extends SuccessResponse {
  trash_record_id?: string | null;
}

export interface AgentProfileStatus {
  customized: boolean;
  customized_files: string[];
}

export interface CreateProjectPayload {
  from_idea?: boolean;
  source_type?: "novel" | "screenplay" | "idea" | "brief" | "blank";
  title: string;
  name?: string;
  content_mode?: "narration" | "drama" | "ad";
  aspect_ratio?: "9:16" | "16:9";
  generation_mode: GenerationRoute;
  speech_rate_units_per_second?: number | null;
  default_duration?: number | null;
  episode_target_duration?: number | null;
  target_duration?: number;
  brief?: string | null;
  style_template_id?: string | null;
  video_backend?: string | null;
  image_backend?: string | null;
  default_image_backend?: string | null;
  model_settings?: Record<string, ModelSettingEntry>;
  narration_delivery?: NarrationDelivery;
  audio_backend?: string;
  narration_voice?: string;
  narration_direction?: string | null;
  narration_speed?: number | null;
}

export interface VideoCapabilitiesQuery {
  signal?: AbortSignal;
  videoBackend?: string;
  resolution?: string | null;
  usesReferenceImages?: boolean;
}
