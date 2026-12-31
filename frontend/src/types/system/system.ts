export const ALL_REASONING_EFFORTS = ["off", "low", "medium", "high", "xhigh", "max"] as const;
export type ReasoningEffort = (typeof ALL_REASONING_EFFORTS)[number];

export interface SystemConfigSettings {
  text_generation_model?: string;
  default_video_backend: string;
  default_video_backend_i2v?: string;
  default_video_backend_r2v?: string;
  default_image_backend: string;
  default_image_backend_t2i?: string;
  default_image_backend_i2i?: string;
  default_audio_backend?: string;
  default_decision_backend?: string;
  narration_voice?: string;
  narration_direction?: string | null;
  narration_speed?: number | null;
  video_generate_audio: boolean;
  video_poll_timeout_seconds: number;
  agent_configured?: boolean;
  market_github_proxy_prefix?: string;
}

export interface DecisionTarget {
  provider_id: string;
  model_id: string;
  endpoint: string;
  capabilities: { image_input: boolean; video_input: boolean; audio_input: boolean };
}

export interface SystemConfigOptions {
  decision?: {
    status: "ready" | "off" | "unavailable";
    target: DecisionTarget | null;
    automatic: DecisionTarget | null;
    candidates: DecisionTarget[];
  };
  auxiliary_text_models?: Array<{ value: string; label: string; supports_vision: boolean; is_lightweight: boolean } & (
    | { kind: "http"; provider_id: string; model_id: string }
    | { kind: "agent"; agent_id: number; engine_kind: string; model: string | null }
  )>;
  video_backends: string[];
  image_backends: string[];
  text_backends: string[];
  audio_backends?: string[];
  provider_names?: Record<string, string>;
  model_names?: Record<string, string>;
}

export interface NarrationDefaultsResponse {
  audio_backend: string | null;
  narration_voice: string;
  narration_direction?: string | null;
  narration_speed: number | null;
}

export interface TtsVoiceOption {
  id: string;
  label: string;
}

export type VoiceSourceKind = "preset" | "design" | "reference" | "prompt_only";

export interface TtsAuditionRequest {
  provider: string;
  model: string;
  voice?: string;
  speed?: number;
  direction?: string;
  text?: string;
  language_type?: string;
}

export interface TtsModelCapabilitiesResponse {
  supported_voice_sources?: VoiceSourceKind[];
  supports_dynamic_voices?: boolean;
  closed_voices?: boolean;
  speed_bounds?: [number, number] | null;
  supports_direction?: boolean;
  supports_paralinguistic_tags?: boolean;
  max_reference_audio_count?: number;
  reference_transcript_required?: boolean;
  supports_narration_tts?: boolean;
  voices_unavailable?: boolean;
  supports_speed: boolean;
  voices: TtsVoiceOption[];
}

export interface GetSystemConfigResponse {
  settings: SystemConfigSettings;
  options: SystemConfigOptions;
}

export type GenerationTypeBucket = "t2i" | "i2i" | "i2v" | "r2v";

export type AutoBackendsResponse = Record<GenerationTypeBucket, string | null> & { audio?: string | null };

export interface RecommendationChange {
  media_type: "image" | "video" | "audio";
  provider_id: string;
  recommended: string;
  current: string | null;
}

export interface RecommendationChangesResponse {
  changes: RecommendationChange[];
}

export type BucketDimension = "text_to_image" | "image_to_image" | "max_reference_images" | "first_frame";

export interface FilteredCandidate {
  option: string;
  unmet: BucketDimension[];
}

export interface MediaCandidates {
  default: string[];
  buckets: Partial<Record<GenerationTypeBucket, string[]>>;
  filtered: Partial<Record<GenerationTypeBucket, FilteredCandidate[]>>;
}

export type ModelReferenceLayer = "default" | GenerationTypeBucket;

export interface ModelLifecycleNotice {
  status: "retiring" | "discontinued" | "unavailable";
  shutdown_date: string | null;
  successor: string | null;
  successor_name: string | null;
  switch_targets: Partial<Record<ModelReferenceLayer, string | null>>;
}

export interface ModelCandidatesResponse {
  image: MediaCandidates;
  video: MediaCandidates;
  provider_names: Record<string, string>;
  model_names: Record<string, string>;
  lifecycle: Record<string, ModelLifecycleNotice>;
}

export interface SystemVersionReleaseInfo {
  version: string;
  tag_name: string;
  name: string;
  body: string;
  html_url: string;
  published_at: string;
}

export interface GetSystemVersionResponse {
  current: { version: string };
  latest: SystemVersionReleaseInfo | null;
  has_update: boolean;
  checked_at: string;
  update_check_error: string | null;
}

export interface OnboardingStatus {
  seen: boolean;
}

export type OnboardingStep = "provider" | "agent" | "project";

export interface OnboardingProgress {
  sample_project: string | null;
  first_project: string | null;
  has_project: boolean;
  first_creation: boolean;
}

export interface ExternalLinkEvent {
  category: "provider_key" | "provider_site" | "docs" | "community";
  target_host: string;
  surface: "settings" | "onboarding";
}

export type OnboardingEvent =
  | { event: "exposed" }
  | { event: "step_started" | "step_completed"; step: OnboardingStep };

export interface SystemConfigPatch {
  text_generation_model?: string;
  default_video_backend?: string;
  default_video_backend_i2v?: string;
  default_video_backend_r2v?: string;
  default_image_backend?: string;
  default_image_backend_t2i?: string;
  default_image_backend_i2i?: string;
  default_audio_backend?: string;
  default_decision_backend?: string;
  narration_voice?: string;
  narration_direction?: string | null;
  narration_speed?: number | null;
  video_generate_audio?: boolean;
  video_poll_timeout_seconds?: number;
  market_github_proxy_prefix?: string;
}
