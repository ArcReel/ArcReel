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

/** POST generation/estimate 的请求，与审批卡上的 estimate_request 同形。 */
export interface GenerationEstimateRequest {
  scope: "single" | "batch" | "export";
  action: "storyboard" | "asset" | "video";
  episode_id?: number;
  unit_ids?: string[];
  timeline_id?: string;
  force?: boolean;
  /** 只补这一类设定图；省略则覆盖全部类型。 */
  asset_type?: "character" | "scene" | "prop" | "product";
}

export interface GenerationEstimate {
  targets: { unit_id: string }[];
  skipped: { unit_id: string; reason: string }[];
  estimated_cost: CostBreakdown | null;
  unpriced_count: number;
}
