import type { ReferenceViews } from "@/types/assets/asset-sheet";
import type { RenderedPromptPreview, SourceAnchor } from "../projects/script-shared";

export type AssetKind = "product" | "character" | "scene" | "prop";

export type UnitPersistedStatus = "pending" | "storyboard_ready" | "completed";

export interface UnitGeneratedAssets {
  storyboard_image: string | null;
  storyboard_last_image: string | null;
  grid_id?: string | null;
  grid_cell_index?: number | null;
  video_clip: string | null;
  video_uri: string | null;
  video_thumbnail?: string | null;
  narration_audio?: string | null;
  status: UnitPersistedStatus;
  video_generated_at: string | null;
  source_signature?: string | null;
}

export interface ReferenceVideoUnit {
  reference_views?: ReferenceViews | null;
  video_model?: string | null;
  image_resolution?: string | null;
  video_resolution?: string | null;
  unit_id: string;
  text: string;
  voiceover?: string;
  duration_seconds: number | null;
  note: string | null;
  generated_assets?: UnitGeneratedAssets;
  needs_replan?: boolean;
  pending_authoring?: boolean;
  source_text?: string;
  source_anchor?: SourceAnchor;
}

export interface ReferenceProjectionLocation {
  path: (string | number)[];
  line: number | null;
}

export interface ReferenceProjectionProblem {
  code: string;
  blocking: boolean;
  unit_id: string;
  locations: ReferenceProjectionLocation[];
  params: Record<string, unknown>;
  reason?: string;
  action: string;
  message?: string;
}

export interface ReferenceProjectionAdmission {
  allowed: false;
  kind: "reference_request_projection";
  unit_id: string;
  problems: ReferenceProjectionProblem[];
}

export interface ReferenceUnitPromptPreview extends RenderedPromptPreview {
  references: { type: AssetKind; name: string; path: string }[];
}
