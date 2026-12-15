import { describe, expect, it } from "vitest";
import type { EditTimelineIssueRef } from "@/types";
import { blockingIssues, issueUnitIds, composition, missingShots } from "./edit-render-model";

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


it("同一镜头的多段画面按使用次数统计，补片按镜头去重且排除不可生成的缺口", () => {
  const clips = [
    { id: "c1", unit_id: "A", status: "ready" },
    { id: "c2", unit_id: "B", status: "video_missing" },
    { id: "c3", unit_id: "B", status: "video_missing" },
    { id: "c4", unit_id: "C", status: "unit_deleted" },
  ];
  expect(composition(clips, [
    { clip_id: "c1", video_path: "a.mp4", is_image: false },
    { clip_id: "c2", video_path: "b.jpg", is_image: true },
    { clip_id: "c3", video_path: "b.jpg", is_image: true },
  ])).toEqual({ video: 1, image: 2, placeholder: 1 });
  expect(missingShots(clips)).toEqual(["B"]);
});
