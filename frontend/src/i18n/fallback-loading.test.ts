import { describe, expect, it } from "vitest";
import i18n, { SUPPORTED_LANGUAGES } from "./index";

describe("i18n fallback loading", () => {
  it("does not fall back to zh for supported complete locales or their regional variants", () => {
    const utils = i18n.services.languageUtils;
    for (const lang of SUPPORTED_LANGUAGES) {
      expect(utils.getFallbackCodes(i18n.options.fallbackLng, lang)).toEqual([]);
      expect(utils.getFallbackCodes(i18n.options.fallbackLng, `${lang}-XX`)).toEqual([]);
    }
    expect(utils.getFallbackCodes(i18n.options.fallbackLng, "en-US")).toEqual([]);
    expect(utils.getFallbackCodes(i18n.options.fallbackLng, "ru-RU")).toEqual([]);
    expect(utils.getFallbackCodes(i18n.options.fallbackLng, "vi-VN")).toEqual([]);
  });

  it("falls back to zh for unsupported or empty locales", () => {
    const utils = i18n.services.languageUtils;
    expect(utils.getFallbackCodes(i18n.options.fallbackLng, "fr-FR")).toEqual(["zh"]);
    expect(utils.getFallbackCodes(i18n.options.fallbackLng, "ja")).toEqual(["zh"]);
    expect(utils.getFallbackCodes(i18n.options.fallbackLng, undefined)).toEqual(["zh"]);
  });

  it("normalizes regional codes via languageOnly load strategy", () => {
    expect(i18n.options.load).toBe("languageOnly");
  });
});
