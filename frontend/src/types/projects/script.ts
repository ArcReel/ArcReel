import type { RenderedPromptPreview, SourceAnchor } from "./script-shared";
export type { RenderedPromptPreview };

export type DurationSeconds = number | null;
export type AssetStatus = "pending" | "storyboard_ready" | "completed";

export interface DialogueUtterance {
  kind: "dialogue";
  speaker: string;
  text: string;
}

export interface VoiceoverUtterance {
  kind: "voiceover";
  speaker?: null;
  text: string;
}

export type Utterance = DialogueUtterance | VoiceoverUtterance;

export interface GeneratedAssets {
  storyboard_image: string | null;
  storyboard_last_image: string | null;
  grid_id: string | null;
  grid_cell_index: number | null;
  video_clip: string | null;
  video_thumbnail: string | null;
  video_uri: string | null;
  narration_audio?: string | null;
  status: AssetStatus;
}

export interface NarrationSegment {
  utterances?: DialogueUtterance[];
  segment_id: string;
  episode: number;
  duration_seconds: DurationSeconds;
  segment_break: boolean;
  novel_text: string;
  source_anchor?: SourceAnchor;
  characters_in_segment: string[];
  scenes?: string[];
  props?: string[];
  image_model?: string | null;
  video_model?: string | null;
  image_resolution?: string | null;
  video_resolution?: string | null;
  image_prompt: string | null;
  video_prompt: string | null;
  note?: string;
  end_frame_image?: string | null;
  generated_assets?: GeneratedAssets;
  pending_authoring?: boolean;
}

export interface DramaScene {
  scene_id: string;
  duration_seconds: DurationSeconds;
  segment_break: boolean;
  characters_in_scene: string[];
  scenes?: string[];
  props?: string[];
  image_model?: string | null;
  video_model?: string | null;
  image_resolution?: string | null;
  video_resolution?: string | null;
  image_prompt: string | null;
  video_prompt: string | null;
  utterances?: Utterance[];
  scene_description?: string;
  source_text?: string;
  source_anchor?: SourceAnchor;
  note?: string;
  end_frame_image?: string | null;
  generated_assets?: GeneratedAssets;
  pending_authoring?: boolean;
}

export interface NovelInfo {
  title: string;
  chapter: string;
}

export interface NarrationEpisodeScript {
  episode: number;
  title: string;
  content_mode: "narration";
  schema_version?: number;
  novel: NovelInfo;
  segments: NarrationSegment[];
}

export interface DramaEpisodeScript {
  episode: number;
  title: string;
  content_mode: "drama";
  schema_version?: number;
  novel: NovelInfo;
  scenes: DramaScene[];
}

export interface AdShot {
  utterances?: DialogueUtterance[];
  source_text?: string;
  source_anchor?: SourceAnchor;
  shot_id: string;
  section: string;
  duration_seconds: DurationSeconds;
  voiceover_text: string;
  characters_in_shot?: string[];
  scenes?: string[];
  props?: string[];
  products_in_shot?: string[];
  image_model?: string | null;
  video_model?: string | null;
  image_resolution?: string | null;
  video_resolution?: string | null;
  image_prompt: string | null;
  video_prompt: string | null;
  note?: string;
  end_frame_image?: string | null;
  generated_assets?: GeneratedAssets;
  pending_authoring?: boolean;
}

export interface AdEpisodeScript {
  episode: number;
  title: string;
  content_mode: "ad";
  schema_version?: number;
  novel: NovelInfo;
  shots: AdShot[];
}

export type EpisodeScript = (NarrationEpisodeScript | DramaEpisodeScript | AdEpisodeScript) & {
  metadata?: { writing?: { revision: number; completed_source_digest?: string | null } };
};
