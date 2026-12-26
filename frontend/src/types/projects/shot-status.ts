type Currency = "current" | "stale" | "missing" | "blocked";

export interface StaleBasisDiff {
  previous_text: string | null;
  current_text: string | null;
  reasons: ("description_changed" | "prompt_changed" | "reference_changed" | "style_changed" | "other")[];
  keep_token: string | null;
  snapshot: string | null;
}

export interface ShotArtifactStatus {
  storyboard_status: Currency;
  video_status: Currency;
  storyboard_version_count: number;
  video_version_count: number;
  kept_from_older_prompt: boolean;
  storyboard_stale_diff: StaleBasisDiff | null;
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
