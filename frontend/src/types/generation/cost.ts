export type CostBreakdown = Record<string, number>;

export interface CostByType {
  image?: CostBreakdown;
  video?: CostBreakdown;
  audio?: CostBreakdown;
  text?: CostBreakdown;
  characters?: CostBreakdown;
  scenes?: CostBreakdown;
  props?: CostBreakdown;
  products?: CostBreakdown;
  unassigned?: CostBreakdown;
}

export interface SegmentCost {
  segment_id: string;
  duration_seconds: number;
  estimate: { image: CostBreakdown; video: CostBreakdown; audio?: CostBreakdown };
  actual: { image: CostBreakdown; video: CostBreakdown; audio?: CostBreakdown };
}

export interface EpisodeCost {
  episode: number;
  title: string;
  segments: SegmentCost[];
  totals: { estimate: CostByType; actual: CostByType };
}

export interface ModelInfo {
  provider: string;
  model: string;
}

export interface UnpricedModel {
  call_type: "image" | "video" | "audio" | "text";
  provider: string;
  provider_name: string;
  model: string;
  count: number;
}

export interface CostEstimateResponse {
  project_name: string;
  models: { image: ModelInfo; video: ModelInfo; audio?: ModelInfo };
  episodes: EpisodeCost[];
  project_totals: { estimate: CostByType; actual: CostByType };
  unpriced: { estimate: UnpricedModel[]; actual: UnpricedModel[] };
  missing_local_calls: boolean;
}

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

/** POST generation/estimate 的请求，与审批卡上的 estimate_request 同形。 */
export type GenerationEstimateRequest =
  | (GenerationSelection & { action: "storyboard"; episode_id: number; storyboard_method?: "single" | "grid" })
  | (GenerationSelection & { action: "video"; episode_id: number } & VideoConfirmation)
  | (GenerationSelection & { action: "asset"; episode_id?: number; asset_type?: never })
  | (MissingOnly & { scope: "batch"; action: "asset"; asset_type: (typeof GENERATION_ASSET_TYPES)[number] })
  | ({ scope: "export"; action: "video"; timeline_id: string; revision?: number; unit_ids?: string[]; episode_id?: never; force?: false } & VideoConfirmation);

export interface GenerationTarget {
  unit_id: string;
  kind?: "new" | "redo";
  shots?: string[];
  depends_on?: string | null;
  estimated_cost?: CostBreakdown | null;
  billing_mode?: string;
}

export interface GenerationEstimate {
  gaps?: { clip_id: string; unit_id: string; reason: string; request_duration_seconds?: number }[];
  targets: GenerationTarget[];
  calls?: { unit_ids: string[] }[];
  skipped: (GenerationTarget & {
    reason: string;
    grid_id?: string;
    /** 需要另行确认档位时附带的报价，不计入本次合计。 */
    request_duration_seconds?: number;
  })[];
  estimated_cost: CostBreakdown | null;
  unpriced_count: number;
}
