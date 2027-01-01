import type { CustomProviderInfo, CustomProviderModelInfo } from "@/types";

export function model(id: number, modelId: string, endpoint = "openai-chat"): CustomProviderModelInfo {
  return {
    id,
    model_id: modelId,
    display_name: modelId,
    endpoint,
    is_default: false,
    is_enabled: true,
    resolution: null,
    qualities: [],
    multiplier: 1,
    entry_binding: null,
    matched_entry: null,
    capability_overrides: null,
    system_capabilities: null,
    path_overrides: null,
    requests: [],
  };
}

export function provider(models: CustomProviderModelInfo[]): CustomProviderInfo {
  return {
    id: 3,
    display_name: "我的中转站",
    discovery_format: "openai",
    base_url: "https://api.example.invalid",
    api_key_masked: "sk-***",
    models,
    created_at: "2026-01-01T00:00:00Z",
    image_max_workers: null,
    video_max_workers: null,
    audio_max_workers: null,
  };
}
