import type { ChangeSource, FocusTarget } from "./focus";
import type { ItemLocationStatus } from "../project";
import type { PresentationResourceType } from "../generation/presentation";
import type { SessionAttention, SessionStatus } from "../agent/assistant";

export type ProjectEventSource = "webui" | "worker" | "filesystem";

export interface ProjectChange {
  entity_type:
    | "project"
    | "character"
    | "scene"
    | "prop"
    | "product"
    | "segment"
    | "drama_scene"
    | "shot"
    | "reference_unit"
    | "episode"
    | "overview"
    | "grid"
    | "task"
    | "usage_record"
    | "trash";
  action:
    | "created"
    | "updated"
    | "deleted"
    | "storyboard_ready"
    | "video_ready"
    | "grid_ready"
    | "grid_split_done"
    | "reference_video_ready"
    | "tts_ready"
    | "voice_sample_ready"
    | "task_succeeded"
    | "task_failed"
    | "task_cancelled"
    | "recorded";
  entity_id: string;
  label: string;
  label_key?: string;
  label_params?: Record<string, string | number>;
  script_file?: string;
  episode?: number;
  item_id?: string | null;
  position?: number | null;
  location_status?: ItemLocationStatus;
  task_type?: string;
  status?: string;
  target?: FocusTarget | null;
  fields?: string[];
  important: boolean;
  asset_fingerprints?: Record<string, number>;
}

export interface ProjectChangeBatchPayload {
  project_name: string;
  batch_id: string;
  fingerprint: string;
  generated_at: string;
  source: ProjectEventSource;
  origin: ChangeSource;
  changes: ProjectChange[];
}

export interface ProjectEventSnapshotPayload {
  episode_script?: { episode: number; filename: string | null; file_version: string | null };
  project_name: string;
  fingerprint: string;
  generated_at: string;
}

export interface ProjectDeletedPayload {
  project_name: string;
}

export interface AssistantSessionActivityPayload {
  project_name: string;
  session_id: string;
  status: SessionStatus;
  attention: SessionAttention | null;
  /** 引擎自行开始了新一轮（例如任务完成唤醒），当前打开的会话需要重新接上流。 */
  resumed: boolean;
}

export interface WorkspaceFocusTarget {
  request_id: string;
  type: "character" | "scene" | "prop" | "product" | "segment" | "grid" | "reference_unit";
  id: string;
  route: string;
  highlight: true;
  highlight_style: "flash";
  expires_at: number;
  project?: string;
}

export interface WorkspaceFocusTargetInput {
  request_id?: string;
  type: WorkspaceFocusTarget["type"];
  id: string;
  route?: string;
  highlight?: boolean;
  highlight_style?: WorkspaceFocusTarget["highlight_style"];
  expires_at?: number;
  project?: string;
}

export interface PlaybackStartRequest {
  request_id: string;
  resource_type: PresentationResourceType;
  resource_id: string;
  seconds: number | null;
}

export interface WorkspaceNotification {
  id: string;
  text: string;
  tone: "info" | "success" | "error" | "warning";
  created_at: number;
  read: boolean;
  target?: FocusTarget | null;
}

export interface WorkspaceNotificationInput {
  text: string;
  tone?: WorkspaceNotification["tone"];
  target?: WorkspaceNotification["target"];
  read?: boolean;
}

export interface PendingItem {
  stage: "script" | "assets" | "shots" | "edit";
  shot_number: string | null;
  reason: string;
  action: string;
  target: FocusTarget;
}
