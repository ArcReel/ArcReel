import { afterEach, expect, it } from "vitest";
import i18n, { SUPPORTED_LANGUAGES } from "@/i18n";
import { shotSkipReasonText, skipReasonText } from "./generation-text";

afterEach(async () => { await i18n.changeLanguage("zh"); });

it.each(SUPPORTED_LANGUAGES)("renders actionable video skip reasons in %s", async (language) => {
  await i18n.changeLanguage(language);
  const params = { model: "DemoV", names: "Ari, Kim", limit: 2, count: 4, provider: "DemoCo" };
  for (const reason of [
    "video_reference_images_exceeded", "video_reference_images_unreadable",
    "model_not_selected", "external_image_supply_unavailable",
  ]) {
    const text = skipReasonText({ reason, params });
    expect(text).toBe(i18n.t(`errors:${reason}`, params));
    expect(text).not.toContain("{{");
    const brief = skipReasonText({ reason });
    expect(brief).not.toBe(i18n.t("workflow:problem_fallback_unknown"));
    expect(brief).not.toContain("{{");
  }
});

it.each(SUPPORTED_LANGUAGES)("explains skipped narration without exposing problem codes in %s", async (language) => {
  await i18n.changeLanguage(language);
  const reasons = ["tts_not_applicable", "reuse", "unsaved", "mixed_speech"];
  const labels = reasons.map(reason => shotSkipReasonText({ reason }, "narration"));
  expect(new Set(labels).size).toBe(reasons.length);
  expect(labels).not.toContain(i18n.t("workflow:problem_fallback_unknown"));
  expect(shotSkipReasonText({ reason: "reuse" }, "narration")).not.toBe(skipReasonText({ reason: "reuse" }));
});
