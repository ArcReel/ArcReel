import { describe, expect, it } from "vitest";
import type { EditTimelineIssueRef, RenderKind } from "@/types";
import { blockingIssues, exportIssues, issueUnitIds } from "./edit-render-model";

describe("blocking issues", () => {
  const issues: EditTimelineIssueRef[] = [
    { code: "unit_unused", severity: "info", applies_to: "all", unit_id: "E1S01" },
    { code: "video_missing", severity: "blocking", applies_to: "all", unit_id: "E1S03" },
    { code: "hold_too_long", severity: "warning", applies_to: "all", unit_id: "E1S02" },
    { code: "video_missing", severity: "blocking", applies_to: "all", unit_id: "E1S03" },
    { code: "video_missing", severity: "blocking", applies_to: "all", unit_id: "E1S05" },
  ];
  const narrationMissing: EditTimelineIssueRef = {
    code: "narration_missing",
    severity: "blocking",
    applies_to: "with_narration",
    unit_id: "E1S04",
  };

  it("只取阻断级 issue", () => {
    expect(blockingIssues(issues).map((issue) => issue.code)).toEqual([
      "video_missing",
      "video_missing",
      "video_missing",
    ]);
  });

  it("只阻断带旁白版本的 issue 只在选了带旁白版本时算作阻断", () => {
    expect(blockingIssues([narrationMissing])).toEqual([]);
    expect(blockingIssues([narrationMissing], "without_narration")).toEqual([]);
    expect(blockingIssues([narrationMissing], "with_narration")).toEqual([narrationMissing]);
  });

  it("涉及的视频单元去重并保持顺序", () => {
    expect(issueUnitIds(blockingIssues(issues))).toEqual(["E1S03", "E1S05"]);
  });
});

describe("导出弹窗列出的问题", () => {
  const issue = (code: EditTimelineIssueRef["code"], applies_to: EditTimelineIssueRef["applies_to"], severity: EditTimelineIssueRef["severity"] = "warning") =>
    ({ code, applies_to, severity, unit_id: "E1S01" });
  const issues = [
    issue("unit_unused", "all", "info"),
    issue("video_missing", "all", "blocking"),
    issue("hold_too_long", "all"),
    issue("narration_overrun", "with_narration"),
    issue("narration_source_collision", "with_narration"),
    issue("subtitle_missing_glyphs", "all"),
    issue("narration_missing", "with_narration", "blocking"),
    issue("material_missing", "all", "blocking"),
  ];
  const codes = (kind: RenderKind, options: Partial<Parameters<typeof exportIssues>[1]> = {}) =>
    exportIssues(issues, { kind, narration: "with_narration", narrationAvailable: true, subtitles: "burned_subtitles", ...options })
      .map(({ code }) => code);
  const voiced = [
    "narration_missing", "material_missing",
    "hold_too_long", "narration_overrun", "narration_source_collision", "subtitle_missing_glyphs",
  ];

  it.each<[RenderKind, string[]]>([
    ["final_cut", voiced],
    ["jianying_draft", voiced],
    ["animatic", ["material_missing", "narration_overrun", "subtitle_missing_glyphs"]],
    ["pdf", ["subtitle_missing_glyphs"]],
    ["images", []],
  ])("%s 只列出影响该文件的问题，阻断在前", (kind, expected) => {
    expect(codes(kind)).toEqual(expected);
  });

  it("不带旁白时不列旁白问题，预演的旁白跟随项目而不是弹窗选项", () => {
    const narration = "without_narration";
    expect(codes("final_cut", { narration })).toEqual(["material_missing", "hold_too_long", "subtitle_missing_glyphs"]);
    expect(codes("animatic", { narration })).toContain("narration_overrun");
    expect(codes("animatic", { narration, narrationAvailable: false })).not.toContain("narration_overrun");
  });

  it("不烧字幕只免除成片的缺字警告", () => {
    expect(codes("final_cut", { subtitles: "no_subtitles" })).not.toContain("subtitle_missing_glyphs");
    expect(codes("jianying_draft", { subtitles: "no_subtitles" })).toContain("subtitle_missing_glyphs");
  });
});
