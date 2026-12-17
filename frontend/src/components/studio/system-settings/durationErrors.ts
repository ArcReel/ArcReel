import type { TFunction } from "i18next";
import { DurationParseError, parseDurationInput, type DurationParseErrorCode } from "@/utils/duration_format";

export const DURATION_ERROR_KEY: Record<DurationParseErrorCode, string> = {
  empty_segment: "supported_durations_err_empty_segment",
  non_positive: "supported_durations_err_non_positive",
  unsafe_integer: "supported_durations_err_unsafe_integer",
  too_many_values: "supported_durations_err_too_many_values",
  range_inverted: "supported_durations_err_range_inverted",
  unparseable: "supported_durations_err_unparseable",
};

export function durationsError(t: TFunction, text: string): string | null {
  if (!text.trim()) return null;
  try {
    parseDurationInput(text);
    return null;
  } catch (e) {
    if (e instanceof DurationParseError) return t(DURATION_ERROR_KEY[e.code], e.params);
    return t(DURATION_ERROR_KEY.unparseable, { seg: "" });
  }
}
