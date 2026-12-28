import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import type { MediaEvaluation, ShotEvaluation } from "@/types/media-evaluation";
import { matchesShot, shotFacts } from "../shots/episode-shots";
import { MediaInspectionBadge } from "./MediaInspectionCard";

const flag: ShotEvaluation & MediaEvaluation = {
  resource_type: "videos", version: 2, verdict: "trim_recoverable", auto_selected: false, dismissed: false,
  confidence: 1, score: 3, tags: ["tail_decay"], recommended_out_sec: 4,
};

it("keeps passed and dismissed versions out of the attention filter", () => {
  const shot = shotFacts({ segment_id: "X", generated_assets: { storyboard_image: "img.png", video_clip: "a.mp4" } }, "segments");
  const matches = (item: ShotEvaluation) => matchesShot({ ...shot, flags: [item] }, { filter: "attention", query: "" });
  expect(matches(flag)).toBe(true);
  expect(matches({ resource_type: "videos", version: 2, evaluation_state: "pending" })).toBe(false);
  expect(matches({ ...flag, dismissed: true })).toBe(false);
  expect(matches({ ...flag, verdict: "pass" })).toBe(false);
});

it("忽略诊断后保留自动优选标记", () => {
  const selected = { ...flag, auto_selected: true };
  const { rerender } = render(<MediaInspectionBadge evaluation={selected} />);
  expect(screen.getByText("尾段异常")).toBeVisible();
  rerender(<MediaInspectionBadge evaluation={{ ...selected, dismissed: true }} />);
  expect(screen.queryByText("尾段异常")).not.toBeInTheDocument();
  expect(screen.getByText("已自动优选")).toBeVisible();
});
