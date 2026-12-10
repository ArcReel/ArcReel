export type NewAssetType = "character" | "scene" | "prop";

export type NewAssetDecision = "register" | "merge" | "derivative" | "skip";

export interface PlanNewAsset {
  type: NewAssetType;
  name: string;
  decision: NewAssetDecision;
  reason: string;
  description: string;
  aliases: string[];
  target: string;
  asset_name: string;
}

export interface PromptPreviewGap {
  code: string;
  asset_type: string | null;
  name: string | null;
}

export interface RenderedPromptPreview {
  unavailable_code?: string;
  gaps?: PromptPreviewGap[];
  reference_count?: number;
  max_reference_images?: number | null;
  previous_storyboard?: string | null;
  text: string | null;
  unavailable: string | null;
  is_text_form: boolean;
  warnings: string[];
}
