import { afterEach, expect, it } from "vitest";
import i18n, { SUPPORTED_LANGUAGES } from "@/i18n";
import { skipReasonText } from "./generation-text";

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
