import { afterEach, describe, expect, it } from "vitest";

import i18n from "@/i18n";
import comfyuiSuffixesContract from "@/test/contracts/comfyui-artifact-suffixes.json";
import {
  COMFYUI_EXPECTED_SUFFIXES,
  formatCalendarDay,
  formatRatio,
  formatTokenAmount,
  usageProjectLabel,
} from "./usage-record-format";

function dashboardT() {
  return i18n.getFixedT(null, "dashboard");
}

afterEach(async () => {
  await i18n.changeLanguage("zh");
});

describe("formatRatio", () => {

  it("keeps one decimal and shows a dash when the denominator is zero", () => {
    expect(formatRatio(0.5, "en")).toBe("50%");
    expect(formatRatio(0.12345, "en")).toBe("12.3%");
    expect(formatRatio(null, "en")).toBe("—");
  });
});

describe("formatCalendarDay", () => {

  it("reads the day in local time so the date never shifts", () => {
    expect(formatCalendarDay("2026-02-14", "en", { day: "numeric" })).toBe("14");
  });
});

describe("usageProjectLabel", () => {
  it("shows a deleted project by its old name and deletion date, not the stored tombstone", () => {
    const t = dashboardT();
    expect(usageProjectLabel("demo#deleted-20261002T120000Z", t, "zh")).toBe("demo（2026年10月2日删除）");
  });
});

describe("formatTokenAmount", () => {
  it("writes the unit into the value, carrying to 万 and 亿 in Chinese", () => {
    const t = dashboardT();
    expect(formatTokenAmount(950, "zh", t)).toBe("950 token");
    expect(formatTokenAmount(123_000, "zh", t)).toBe("12.3 万 token");
    expect(formatTokenAmount(120_000, "zh", t)).toBe("12 万 token");
    expect(formatTokenAmount(250_000_000, "zh", t)).toBe("2.5 亿 token");
  });
});

describe("COMFYUI_EXPECTED_SUFFIXES", () => {
  it("与后端产物白名单的契约一致", () => {
    expect(COMFYUI_EXPECTED_SUFFIXES).toEqual(comfyuiSuffixesContract);
  });
});
