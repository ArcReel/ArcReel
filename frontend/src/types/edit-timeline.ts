export type TimelineNarration = "with_narration" | "without_narration";

export type EditTimelineAuthorKind = "creator" | "arcreel_agent" | "external_agent";

export interface EditTimelineAuthor {
  kind: EditTimelineAuthorKind;
  user_id: string | null;
}

export interface EditTimelineRef {
  id: string;
  name: string;
}

export interface EditTimelineSummary extends EditTimelineRef {
  episode: number;
  revision: number;
  clip_count: number;
  created_at: string;
  updated_at: string;
  updated_by: EditTimelineAuthor;
  update_summary: string;
}

export type EditClipStatus = "missing" | "ready" | "video_missing" | "unit_deleted" | "video_short" | "range_unknown" | "video_unreadable";

export interface EditClipTrim {
  source_in: number;
  source_out: number;
  basis_version: number | null;
}

export interface EditClipTransition {
  type: string;
  duration: number;
}

export interface EditClipNarration {
  start: number;
  end: number | null;
}

export type EditClip = ({
  source_kind: "shot";
  unit_id: string;
  material_id?: null;
  media_type?: "video";
  name?: null;
  content_version_id?: null;
} | {
  source_kind: "material";
  unit_id: null;
  material_id: string;
  media_type: "image" | "video";
  name: string | null;
  content_version_id: string;
}) & {
  id: string;
  status: EditClipStatus;
  start: number;
  duration: number;
  video_version: number | null;
  video_resource_type?: "videos" | "reference_videos" | null;
  source_duration: number | null;
  missing?: number | null;
  trim: EditClipTrim | null;
  source_volume: number;
  hold: number;
  carries_narration: boolean;
  narration: EditClipNarration | null;
  reason: string | null;
  transition_to_next: EditClipTransition | null;
  /** 当前剪法实际出现的字幕：index 沿用镜头内原序号，text 是这个片段实际显示的文字。旧替身省略时按无字幕处理。 */
  subtitles?: EditSubtitleLine[];
}

export interface EditSubtitleLine {
  index: number;
  source: string;
  text: string;
}

export const AUDIO_ROLES = ["music", "sfx", "ambience", "voiceover"] as const;
export type AudioRole = (typeof AUDIO_ROLES)[number];

export interface AudioClip {
  id: string;
  material_id: string;
  content_version_id: string | null;
  role: AudioRole;
  lane: number;
  status: "ready" | "missing";
  name: string | null;
  source_duration: number | null;
  start: number;
  end: number;
  source_in: number;
  source_out: number;
  volume: number;
  fade_in: number;
  fade_out: number;
}

export type EditTimelineIssueCode =
  | "video_short"
  | "range_unknown"
  | "video_unreadable"
  | "unit_deleted"
  | "unit_unused"
  | "video_missing"
  | "hold_too_long"
  | "narration_missing"
  | "narration_overrun"
  | "narration_source_collision"
  | "subtitle_missing_glyphs"
  | "material_missing";

export interface EditTimelineIssue {
  code: EditTimelineIssueCode;
  severity: "info" | "warning" | "blocking";
  applies_to: "all" | "with_narration";
  clip_ids: string[];
  unit_id: string | null;
  params: Record<string, unknown>;
}

export interface EditSubtitleOverride {
  clip: string;
  index: number;
  unit_id: string;
  source: string;
  text: string;
  /** 原句已改或被裁掉时为 false，改字仍保留。 */
  active: boolean;
}

export interface EditTimelineReadout {
  schema_version: 3;
  timeline: EditTimelineRef & { episode: number };
  revision: number;
  latest_revision: number;
  duration: number;
  clips: EditClip[];
  audio_clips: AudioClip[];
  /** 服务端总会返回；旧替身省略时按无改字处理。 */
  subtitle_overrides?: EditSubtitleOverride[];
  issues: EditTimelineIssue[];
}

type Trim = Pick<EditClipTrim, "source_in" | "source_out">;
type AudioPatch = { trim?: Trim } & Partial<Pick<AudioClip, "start" | "role" | "material_id" | "volume" | "fade_in" | "fade_out">>;

export type TimelineOperation =
  | { op: "insert"; unit_id: string; after: string | null; source_volume?: number; trim?: Trim | null; hold?: number; transition_to_next?: EditClipTransition | null }
  | { op: "delete" | "delete_audio" | "place_narration"; clip: string }
  | { op: "insert"; material_id: string; after: string | null; duration?: number; trim?: Trim; source_volume?: number; hold?: number; transition_to_next?: EditClipTransition | null }
  | { op: "rebind_material"; clip: string; material_id: string }
  | { op: "move"; clip: string; after: string | null }
  | { op: "split"; expected_video_version?: number; clip: string; source_at: number }
  | { op: "set_trim"; expected_video_version?: number; use_recommended_out?: boolean; clip: string; trim: Trim | null }
  | { op: "set_hold"; clip: string; hold: number }
  | { op: "set_volume"; clip: string; volume: number }
  | { op: "set_transition"; clip: string; transition: PanelTransition | null }
  | ({ op: "add_audio"; material_id: string; role: AudioRole; start: number } & AudioPatch)
  | ({ op: "update_audio"; clip: string } & AudioPatch)
  | { op: "set_subtitle"; clip: string; index?: number | null; source: string; text: string | null };

export interface EditTimelineRequest {
  base_revision: number;
  summary: string;
  operations: TimelineOperation[];
}

export interface EditTimelineResult extends Omit<EditTimelineReadout, "latest_revision" | "subtitle_overrides"> {
  base_revision: number;
  message: string;
  deleted_clip_ids: string[];
}

export const EDIT_TRANSITIONS = ["dissolve", "fade_black", "fade_white"] as const;
export type PanelTransition = { type: (typeof EDIT_TRANSITIONS)[number]; duration: number };

interface PlacedAudio {
  clip_id: string;
  start_us: number;
  duration_us: number;
  audio_path: string;
}

export interface EditTimelinePreviewMedia {
  timeline_id: string;
  revision: number;
  narration: TimelineNarration;
  schedule: {
    duration_us: number;
    clips: {
      clip_id: string;
      unit_id: string | null;
      material_id?: string | null;
      video_path: string;
      video_version: number | null;
      content_version_id: string | null;
      is_image: boolean;
      media_duration_us: number;
      missing_us: number;
      start_us: number;
      source_in_us: number;
      source_duration_us: number;
      volume: number;
      hold_us: number;
      transition_to_next: { type: string; duration_us: number } | null;
      fade_in_us: number;
      fade_out_us: number;
    }[];
    narrations: PlacedAudio[];
    /** text 是实际显示的文字；这条剪法改过字时 source_text 是原句。sentence 是镜头内第几句，与 clip_id 一起定位改字。 */
    subtitles: { clip_id: string; start_us: number; duration_us: number; text: string; source_text?: string | null; sentence: number }[];
    audio_clips: (PlacedAudio & {
      material_id: string;
      role: AudioRole;
      source_in_us: number;
      volume: number;
      fade_in_us: number;
      fade_out_us: number;
    })[];
  };
}

export interface TimelineMaterial {
  id: string;
  name: string;
  relative_path: string;
  content_version_id: string;
  media_type: "image" | "video" | "audio";
  duration_seconds: number | null;
}
