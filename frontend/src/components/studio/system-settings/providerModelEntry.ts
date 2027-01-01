import type { TFunction } from "i18next";
import type { CapabilityKey, ProviderModelEntryInfo, ProviderModelItem } from "@/types";
import { priceTableOf, type PriceTable } from "./price-editor/priceTable";

export interface EntryDraft {
  display_name: string;
  facts: Record<string, unknown>;
  price: PriceTable;
}

export function entryDraftOf(entry: ProviderModelEntryInfo | null): EntryDraft | null {
  return entry ? { display_name: entry.display_name, facts: entry.facts, price: priceTableOf(entry.price) } : null;
}

export const EDITABLE_FACTS: Record<ProviderModelItem["media_type"], CapabilityKey[]> = {
  text: ["image_input", "structured_output", "max_output_tokens"],
  image: ["text_to_image", "image_to_image", "resolutions"],
  video: ["durations", "duration_constraints", "resolutions"],
  audio: [],
  decision: [
    "image_input", "video_input", "audio_input",
    "max_questions_per_request", "max_images_per_request", "max_images_per_question",
  ],
};

export function providerNames(t: TFunction, entry: ProviderModelEntryInfo): string {
  return entry.shared_with
    .map((p) => t("pm_entry_provider_name", { name: p.display_name }))
    .join(t("pm_entry_provider_separator"));
}

export function sameJson(a: unknown, b: unknown): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

export function updateInvalidKeys(prev: ReadonlySet<string>, key: string, valid: boolean): ReadonlySet<string> {
  if (prev.has(key) === !valid) return prev;
  const next = new Set(prev);
  if (valid) next.delete(key);
  else next.add(key);
  return next;
}
