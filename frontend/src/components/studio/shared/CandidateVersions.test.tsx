import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { projectsApi } from "@/api/projects";
import { apiTransport } from "@/api/transport";
import type { MediaEvaluation, ShotEvaluation } from "@/types/media-evaluation";
import { StudioContext, type StudioContextValue } from "../studio-context";
import type { EditTimelineReadout, EditTimelineSummary } from "@/types/edit-timeline";
import { matchesShot, shotFacts } from "../shots/episode-shots";
import { ShotEvaluationNotice } from "../shots/ShotEvaluationNotice";
import { EvaluationTags } from "./CandidateVersions";

afterEach(() => vi.restoreAllMocks());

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
  const { container } = render(<EvaluationTags evaluation={{ ...flag, verdict: "pass" }} />);
  expect(container).toBeEmptyDOMElement();
});

const timeline = { id: "cut", name: "初剪", revision: 5 } as EditTimelineSummary;

function showNotice(override: typeof flag = flag) {
  const refresh = vi.fn();
  const go = vi.fn();
  const setBusy = vi.fn();
  render(<StudioContext.Provider value={{ go, location: { project: "test", episode: 1 } } as unknown as StudioContextValue}>
    <ShotEvaluationNotice id="X" project="test" episode={1} flag={override} disabled={false} setBusy={setBusy} refresh={refresh} />
  </StudioContext.Provider>);
  return { refresh, go, setBusy };
}

function view(revision: number, end: number) {
  return { timeline, revision, clips: [{ unit_id: "X", video_version: 2, video_resource_type: "videos",
    trim: { source_in: 0, source_out: end } }] } as unknown as EditTimelineReadout;
}

it("rechecks the revision on conflict and never dismisses a successful trim", async () => {
  vi.spyOn(projectsApi, "listEditTimelines").mockResolvedValue({ timelines: [timeline] });
  vi.spyOn(projectsApi, "getEditTimeline").mockResolvedValueOnce(view(5, 6)).mockResolvedValueOnce(view(6, 6)).mockResolvedValue(view(7, 4));
  const post = vi.spyOn(apiTransport, "request").mockRejectedValueOnce(new Error("409")).mockResolvedValue({});
  const { refresh, setBusy } = showNotice();
  const button = () => screen.getByRole("button", { name: "在「初剪」截至 4 秒" });
  await waitFor(() => expect(button()).toBeEnabled());
  fireEvent.click(button());
  await waitFor(() => expect(setBusy).toHaveBeenLastCalledWith(false));
  expect(refresh).not.toHaveBeenCalled();
  await waitFor(() => expect(button()).toBeEnabled());
  fireEvent.click(button());
  expect(await screen.findByText("「初剪」已收紧")).toBeVisible();
  expect(refresh).toHaveBeenCalledOnce();
  expect(post).toHaveBeenLastCalledWith("/projects/test/edit-timelines/cut/trim-rescue", {
    method: "POST", body: JSON.stringify({ base_revision: 6, resource_id: "X", resource_type: "videos", expected_video_version: 2, use_recommended_out: true }),
  });
});

it("requires an explicit timeline when multiple cuts exist", async () => {
  vi.spyOn(projectsApi, "listEditTimelines").mockResolvedValue({ timelines: [timeline, { ...timeline, id: "other", name: "精剪" }] });
  const read = vi.spyOn(projectsApi, "getEditTimeline").mockResolvedValue(view(5, 3));
  showNotice();
  const choice = await screen.findByRole("combobox");
  expect(choice).toHaveValue("");
  expect(screen.getByText("初剪 · r5")).toBeInTheDocument();
  expect(read).not.toHaveBeenCalled();
  fireEvent.change(choice, { target: { value: "cut" } });
  expect(await screen.findByText("「初剪」已收紧")).toBeVisible();
});

it("links to editing when the episode has no timeline", async () => {
  vi.spyOn(projectsApi, "listEditTimelines").mockResolvedValue({ timelines: [] });
  const { go } = showNotice();
  expect(await screen.findByText("本集尚无剪辑时间线")).toBeVisible();
  fireEvent.click(screen.getByText("前往剪辑"));
  expect(go).toHaveBeenCalledWith(expect.objectContaining({ stage: "edit", episode: 1 }));
});

it("dismisses the warning without changing the timeline", async () => {
  const post = vi.spyOn(apiTransport, "request").mockResolvedValue({});
  const { refresh } = showNotice({ ...flag, verdict: "defect" });
  fireEvent.click(screen.getByRole("button", { name: "忽略" }));
  await waitFor(() => expect(refresh).toHaveBeenCalledOnce());
  expect(post).toHaveBeenCalledWith("/projects/test/versions/videos/X/evaluation/2/dismiss", { method: "POST" });
});
