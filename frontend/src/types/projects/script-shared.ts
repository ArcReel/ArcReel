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
  warnings: string[];
}
