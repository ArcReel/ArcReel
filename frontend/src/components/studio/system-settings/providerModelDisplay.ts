import type { TFunction } from "i18next";
import type { PriceSummary, ProviderModelItem } from "@/types";
import { formatCurrencyAmount } from "@/utils/providers/cost-format";

export const MEDIA_COLOR = {
  text: "bg-warn",
  image: "bg-good",
  video: "bg-primary",
  audio: "bg-destructive",
  decision: "bg-primary",
};

export const capabilities = [
  ["video", "media_type_video", MEDIA_COLOR.video],
  ["image", "tool_summary_media_type_image", MEDIA_COLOR.image],
  ["text", "media_type_text", MEDIA_COLOR.text],
  ["audio", "endpoint_audio_group", MEDIA_COLOR.audio],
  ["decision", "media_type_decision", MEDIA_COLOR.decision],
];

export const MEDIA_LABEL_KEY: Record<ProviderModelItem["media_type"], string> = {
  text: "media_type_text",
  image: "media_type_image",
  video: "media_type_video",
  audio: "media_type_audio",
  decision: "media_type_decision",
};

const PRICE_ITEM_KEY: Record<string, string> = {
  uncached_input_tokens: "pm_price_input_tokens",
  output_tokens: "pm_price_output_tokens",
  output_images: "pm_price_output_images",
  input_images: "pm_price_input_images",
  audio_input_tokens: "pm_price_audio_input_tokens",
  image_output_tokens: "pm_price_image_output_tokens",
  output_seconds: "pm_price_output_seconds",
  video_tokens: "pm_price_video_tokens",
  characters: "pm_price_characters",
  audio_output_tokens: "pm_price_audio_output_tokens",
  requests: "pm_price_requests",
};

const PRICE_DIGITS = { minimumFractionDigits: 0, maximumFractionDigits: 4 };

function priceRange(currency: string, min: number, max: number): string {
  const low = formatCurrencyAmount(currency, min, PRICE_DIGITS);
  if (min === max) return low;
  return `${low}–${max.toLocaleString("en", PRICE_DIGITS)}`;
}

export function priceSummaryText(t: TFunction, price: PriceSummary): string {
  return price.items
    .filter((item) => PRICE_ITEM_KEY[item.meter])
    .map((item) => t(PRICE_ITEM_KEY[item.meter], { price: priceRange(price.currency, item.min_price, item.max_price) }))
    .join(t("pm_price_separator"));
}
