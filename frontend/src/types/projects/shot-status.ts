type Currency = "current" | "stale" | "missing" | "blocked";

export interface ShotStaleDiff {
  generated_prompt: string | null;
  current_prompt: string | null;
  prompt_changed: boolean;
  reasons: ("prompt_changed" | "reference_changed" | "style_changed" | "other")[];
  keep_token: string | null;
  snapshot: string | null;
}

export interface ShotArtifactStatus {
  storyboard_status: Currency;
  video_status: Currency;
  storyboard_version_count: number;
  video_version_count: number;
  kept_from_older_prompt: boolean;
  storyboard_stale_diff: ShotStaleDiff | null;
}

export interface EpisodeShotStatusResponse {
  episode: number;
  shots: Record<string, ShotArtifactStatus>;
}

export interface KeepStoryboardRequest {
  episode_id: number;
  unit_id: string;
  keep_token: string;
}
