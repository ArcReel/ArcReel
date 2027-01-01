export type CostBreakdown = Record<string, number>;

interface VideoConfirmation {
  confirmed_request_duration_seconds?: number;
  confirmed_request_durations?: Record<string, number>;
}

export const GENERATION_ASSET_TYPES = ["character", "scene", "prop", "product"] as const;

type GenerationSelection =
  | { scope: "single"; unit_ids: [string]; force?: boolean }
  | { scope: "batch"; unit_ids: string[]; force?: boolean }
  | { scope: "batch"; unit_ids?: never; force?: false };

type MissingOnly = { episode_id?: never; unit_ids?: never; force?: false };

interface GenerationRequestOptions {
  target?: string;
  count?: number;
  model?: string;
  resolution?: string;
  aspect_ratio?: string;
  duration_seconds?: number;
  generate_audio?: boolean;
  draft?: boolean;
  extra_ref_material_ids?: string[];
  reference_inputs?: Record<string, unknown>[];
  client_request_id?: string;
}

/** POST generation/estimate 的请求，与审批卡上的 estimate_request 同形。 */
export type GenerationEstimateRequest = (
  | { scope: "batch" | "single"; action: "free_image" | "free_video"; prompt: string; episode_id?: never; unit_ids?: never; force?: false }
  | {
      scope: "batch" | "single";
      action: "image_edits";
      resource_type: string;
      edits: { id: string; instruction: string }[];
      episode_id?: number;
      unit_ids?: never;
      force?: boolean;
    }
  | {
      scope: "batch";
      action: "narration_audio";
      episode_id?: number;
      script_file?: string;
      unit_ids?: string[];
      force?: boolean;
    }
  | (GenerationSelection & { action: "storyboard"; episode_id: number; storyboard_method?: "single" | "grid" })
  | (GenerationSelection & { action: "video"; episode_id: number } & VideoConfirmation)
  | (({ scope: "single"; unit_ids: [string] } | { scope: "batch"; unit_ids?: string[] }) & {
      action: "video_upgrade";
      force?: boolean;
      episode_id: number;
      source_versions?: Record<string, number>;
    })
  | (GenerationSelection & { action: "asset"; episode_id?: number; asset_type?: never })
  | (MissingOnly & { scope: "batch"; action: "asset"; asset_type: (typeof GENERATION_ASSET_TYPES)[number] })
  | ({ scope: "export"; action: "video"; timeline_id: string; revision?: number; unit_ids?: string[]; episode_id?: never; force?: false } & VideoConfirmation)
) &
  GenerationRequestOptions;

export interface GenerationTarget {
  unit_id: string;
  kind?: "new" | "redo";
  shots?: string[];
  depends_on?: string | null;
  estimated_cost?: CostBreakdown | null;
  billing_mode?: string;
  source_version?: number;
  target_resolution?: string;
}

export interface GenerationEstimate {
  target_count?: number;
  count_per_target?: number;
  total_calls?: number;
  gaps?: { clip_id: string; unit_id: string; reason: string; request_duration_seconds?: number }[];
  targets: GenerationTarget[];
  calls?: { unit_ids: string[] }[];
  skipped: (GenerationTarget & {
    reason: string;
    params?: Record<string, unknown>;
    grid_id?: string;
    /** 需要另行确认档位时附带的报价，不计入本次合计。 */
    request_duration_seconds?: number;
  })[];
  estimated_cost: CostBreakdown | null;
  unpriced_count: number;
}
