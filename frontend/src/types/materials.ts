export type MediaType = "image" | "video" | "audio";
export type ReferenceInput = {
  kind:
    | "material"
    | "global_material"
    | "project_path"
    | "asset_sheet"
    | "storyboard"
    | "start_frame"
    | "end_frame"
    | "extra_ref"
    | "style_reference";
  locator?: string | null;
  material_id?: string | null;
  role?: string | null;
  label?: string | null;
};
export interface FreeGenerationEstimateRequest {
  media_type: "image" | "video";
  prompt: string;
  count: number;
  model?: string;
  aspect_ratio: string;
  resolution?: string;
  duration_seconds?: number;
  generate_audio?: boolean;
  reference_inputs: ReferenceInput[];
}
export interface FreeGenerationRequest extends FreeGenerationEstimateRequest {
  client_request_id: string;
}
interface ParametersSnapshot
  extends Omit<
    FreeGenerationEstimateRequest,
    "reference_inputs" | "prompt" | "duration_seconds" | "generate_audio" | "resolution"
  > {
  model: string;
  resolution: string | null;
  duration_seconds: number | null;
  generate_audio: boolean | null;
  references: ReferenceInput[];
  candidate_group_id?: string;
  candidate_index?: number;
  evaluation?: import("./media-evaluation").MediaEvaluation;
}
export interface FreeGenerationEstimateResponse {
  billing_mode?: "metered" | "subscription";
  target_count: number;
  count_per_target: number;
  total_calls: number;
  estimated_cost: number | string | null;
  currency: string | null;
  model: string;
  resolved_params: ParametersSnapshot;
  capabilities: { max_reference_images: unknown; resolutions: string[]; durations: number[] };
}
export interface FreeGenerationResponse {
  batch_id: string;
  task_id: string;
  status: string;
  existing_task_id: string | null;
  candidate_group_id: string;
  deduped: boolean;
  tasks: { task_id: string; status: string; candidate_index: number }[];
}
export interface MaterialRecord {
  id: string;
  scope: "project" | "global";
  media_type: MediaType;
  name: string;
  favorite: boolean;
  relative_path: string;
  extension: string;
  content_version_id: string;
  content_digest: string;
  size_bytes: number;
  width: number | null;
  height: number | null;
  duration_seconds: number | null;
  has_audio: boolean | null;
  loudness_lufs: number | null;
  source_kind:
    | "generated"
    | "upload"
    | "import"
    | "saved_from_target"
    | "adopted_from_global"
    | "promoted_from_project"
    | "legacy_bgm";
  source_detail: Record<string, unknown> | null;
  prompt: string | null;
  generation_params: Partial<ParametersSnapshot> | null;
  created_at: string;
  updated_at: string;
}
export interface ProjectSourceItem {
  read_only: true;
  source_category: "asset_sheet" | "storyboard" | "end_frame" | "shot_video" | "grid";
  media_type: "image" | "video";
  resource_type: string;
  resource_id: string;
  name: string;
  version: number | null;
  current: boolean;
  relative_path: string;
}
export type LibraryItem = MaterialRecord | ProjectSourceItem;
interface TimelineUsage {
  timeline_id: string;
  name: string;
  episode: number;
  revision: number;
  paths: string[];
}
export interface MaterialImpact {
  material_id: string;
  active_usages: { file: string; path: string }[];
  active_tasks: { task_id: string; status: string }[];
  current_timelines: TimelineUsage[];
  historical_revisions: TimelineUsage[];
}
export type MaterialTarget =
  | { target_kind: "storyboard" | "end_frame"; script_file: string; unit_id: string }
  | { target_kind: "asset_sheet"; asset_type: string; asset_name: string; derivative_name?: string }
  | { target_kind: "style_reference" };
