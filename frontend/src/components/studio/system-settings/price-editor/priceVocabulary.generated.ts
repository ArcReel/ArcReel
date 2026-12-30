// 由 scripts/generate_price_vocabulary.py 从 arcreel_catalog_core.vocabulary 生成，不要手改。
// 计量项与选择维度的封闭集合以代码为准，集合改动后重新运行脚本。

export const PRICE_CURRENCIES = ["USD", "CNY"] as const;
export const PRICE_SERVICE_TIERS = ["standard", "flex", "fast"] as const;
export const PRICE_VIDEO_STAGES = ["direct", "draft", "draft_upgrade"] as const;
export const CJK_DOUBLE_METER = "characters";

/** 计量项：`kind` 为 token 的是同一份 token 总量拆出的各部分；`per` 是单价对应的计数量。 */
export const METERS = {
  uncached_input_tokens: { kind: "token", per: 1000000, mediaTypes: ["text", "image", "audio", "decision"] },
  cache_read_tokens: { kind: "token", per: 1000000, mediaTypes: ["text", "image", "decision"] },
  cache_write_5m_tokens: { kind: "token", per: 1000000, mediaTypes: ["text"] },
  cache_write_1h_tokens: { kind: "token", per: 1000000, mediaTypes: ["text"] },
  output_tokens: { kind: "token", per: 1000000, mediaTypes: ["text", "image"] },
  audio_input_tokens: { kind: "token", per: 1000000, mediaTypes: ["text", "decision"] },
  output_images: { kind: "count", per: 1, mediaTypes: ["image"] },
  input_images: { kind: "count", per: 1, mediaTypes: ["image", "video", "decision"] },
  uncached_image_input_tokens: { kind: "token", per: 1000000, mediaTypes: ["image"] },
  image_cache_read_tokens: { kind: "token", per: 1000000, mediaTypes: ["image"] },
  image_output_tokens: { kind: "token", per: 1000000, mediaTypes: ["image"] },
  output_seconds: { kind: "count", per: 1, mediaTypes: ["video"] },
  video_tokens: { kind: "count", per: 1000000, mediaTypes: ["video", "decision"] },
  input_video_seconds: { kind: "count", per: 1, mediaTypes: ["video"] },
  characters: { kind: "count", per: 10000, mediaTypes: ["audio"] },
  audio_output_tokens: { kind: "token", per: 1000000, mediaTypes: ["audio"] },
  requests: { kind: "count", per: 1, mediaTypes: ["text", "image", "video", "audio", "decision"] },
} as const;

/** 选择维度：`kind` 是取值形态。 */
export const DIMENSIONS = {
  context_tier: { kind: "tier", mediaTypes: ["text", "image", "audio", "decision"] },
  resolution: { kind: "label", mediaTypes: ["image", "video", "decision"] },
  quality: { kind: "label", mediaTypes: ["image"] },
  audio: { kind: "flag", mediaTypes: ["video"] },
  service_tier: { kind: "service_tier", mediaTypes: ["text", "image", "video", "decision"] },
  duration: { kind: "seconds", mediaTypes: ["video"] },
  input_video: { kind: "flag", mediaTypes: ["video"] },
  reference_to_video: { kind: "flag", mediaTypes: ["video"] },
  video_stage: { kind: "video_stage", mediaTypes: ["video"] },
} as const;
