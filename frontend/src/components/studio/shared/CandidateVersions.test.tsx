import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { projectsApi } from "@/api/projects";
import { apiTransport } from "@/api/transport";
import type { ShotEvaluation } from "@/types/media-evaluation";
import type { EditTimelineSummary } from "@/types/edit-timeline";
import { matchesShot, shotFacts } from "../shots/episode-shots";
import { ShotEvaluationNotice } from "../shots/ShotEvaluationNotice";
import { EvaluationTags } from "./CandidateVersions";

afterEach(() => vi.restoreAllMocks());

const flag: ShotEvaluation = {
  resource_type: "videos", version: 2, verdict: "trim_recoverable", auto_selected: false, dismissed: false,
  confidence: 1, score: 3, tags: ["tail_decay"], recommended_out_sec: 4,
};

it("keeps passed and dismissed versions out of the attention filter", () => {
  const shot = shotFacts({ segment_id: "X", generated_assets: { storyboard_image: "img.png", video_clip: "a.mp4" } }, "segments");
  const matches = (item: ShotEvaluation) => matchesShot({ ...shot, flags: [item] }, { filter: "attention", query: "" });
  expect(matches(flag)).toBe(true);
  expect(matches({ ...flag, dismissed: true })).toBe(false);
  expect(matches({ ...flag, verdict: "pass" })).toBe(false);
  const { container } = render(<EvaluationTags evaluation={{ ...flag, verdict: "pass" }} />);
  expect(container).toBeEmptyDOMElement();
});

it("sends the displayed version and selected timeline revision and refreshes after a trim", async () => {
  const timeline = { id: "cut", name: "初剪", updated_at: "2026-01-01", revision: 5 } as EditTimelineSummary;
  const list = vi.spyOn(projectsApi, "listEditTimelines")
    .mockResolvedValueOnce({ timelines: [timeline] })
    .mockResolvedValue({ timelines: [{ ...timeline, revision: 6 }] });
  const post = vi.spyOn(apiTransport, "request").mockRejectedValueOnce(new Error("409")).mockResolvedValue({});
  const refresh = vi.fn();
  render(<ShotEvaluationNotice id="X" project="test" episode={1} flag={flag} disabled={false} refresh={refresh} />);
  fireEvent.click(await screen.findByRole("button", { name: "在时间线裁至 4.0 秒" }));
  await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
  expect(refresh).not.toHaveBeenCalled();
  fireEvent.click(await screen.findByRole("button", { name: "在时间线裁至 4.0 秒" }));
  await waitFor(() => expect(refresh).toHaveBeenCalledOnce());
  expect(post).toHaveBeenLastCalledWith("/projects/test/edit-timelines/cut/trim-rescue", {
    method: "POST", body: JSON.stringify({ base_revision: 6, resource_id: "X", resource_type: "videos", version: 2 }),
  });
});

it("dismisses the warning without changing the timeline", async () => {
  const post = vi.spyOn(apiTransport, "request").mockResolvedValue({});
  const refresh = vi.fn();
  render(<ShotEvaluationNotice id="X" project="test" episode={1} flag={{ ...flag, verdict: "defect" }} disabled={false} refresh={refresh} />);
  fireEvent.click(screen.getByRole("button", { name: "忽略提示" }));
  await waitFor(() => expect(refresh).toHaveBeenCalledOnce());
  expect(post).toHaveBeenCalledWith("/projects/test/versions/videos/X/evaluation/2/dismiss", { method: "POST" });
});
