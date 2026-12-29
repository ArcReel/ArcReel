import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useProjectsStore } from "@/stores/projects-store";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { useTasksStore } from "@/stores/tasks-store";
import { shotFacts } from "./episode-shots";
import { shotDraftKey, useShotDrafts } from "./shot-draft";
import { ShotBatchBar } from "./ShotBatchBar";

afterEach(() => {
  vi.restoreAllMocks();
  useTasksStore.setState(useTasksStore.getInitialState(), true);
  useShotDrafts.setState({ drafts: {} });
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
});

it("uses composite call counts and shows conflicting settings before submitting", async () => {
  useProjectsStore.setState({ currentProjectName: "demo" });
  vi.spyOn(API, "listGrids").mockResolvedValue([]);
  const submit = vi.spyOn(API, "submitGeneration");
  const conflict = "请统一图像模型和分辨率，或重新分组。S01 (p/m · 2K), S02 (p/m · 4K)";
  vi.spyOn(API, "estimateGeneration").mockImplementation(async (_, req) => {
    if (req.action !== "storyboard") throw new Error();
    if (req.storyboard_method === "grid" && req.count === 3) throw new Error(conflict);
    return { targets: [{ unit_id: "S01" }, { unit_id: "S02" }], skipped: [], target_count: 2,
      count_per_target: req.count ?? 1, total_calls: req.storyboard_method === "grid" ? 4 : 8,
      estimated_cost: { USD: 12 }, unpriced_count: 0 };
  });
  const context = { location: { project: "demo", episode: 1 } } as StudioContextValue;
  render(<StudioContext.Provider value={context}><ShotBatchBar picked={["S01", "S02"]} read={{ kind: "scenes", shots: [], status: "ready", file: "episode_1.json", revision: 1 }} /></StudioContext.Provider>);
  fireEvent.click(screen.getByText("宫格图"));
  expect(screen.getByText(/整张审阅/)).toBeVisible();
  fireEvent.change(screen.getByLabelText("每项数量"), { target: { value: "4" } });
  const facts = (await screen.findByText("生成项")).closest("dl");
  expect(facts).toHaveTextContent(/生成项2每项数量4预计调用4估算费用.*12/);
  fireEvent.change(screen.getByLabelText("每项数量"), { target: { value: "3" } });
  expect(await screen.findByText(/请统一图像模型和分辨率/)).toHaveTextContent(conflict);
  expect(submit).not.toHaveBeenCalled();
});

it("旁白按整集补缺，未勾选的口播文案有修改时也要先保存", async () => {
  useProjectsStore.setState({
    currentProjectName: "demo",
    currentProjectData: { title: "Demo", style: "", characters: {}, episodes: [], content_mode: "ad",
      narration_delivery: "use_tts", audio_backend: "p/m", narration_voice: "Alice" },
  });
  const shots = ["S01", "S02"].map(shot_id => shotFacts({ shot_id, voiceover_text: "新品上市" }, "shots"));
  const context = { location: { project: "demo", episode: 1 } } as StudioContextValue;
  const key = shotDraftKey({ project: "demo", episode: 1, id: "S02" });
  useShotDrafts.getState().put(key, { base: 1, original: shots[1].row, patch: { voiceover_text: "换新季" } });
  vi.spyOn(API, "estimateGeneration").mockImplementation(async (_, req) => ({
    targets: req.action === "narration_audio" ? [{ unit_id: "S02" }] : [],
    skipped: [], estimated_cost: null, unpriced_count: 1,
  }));
  const request = vi.spyOn(API, "request").mockResolvedValue({ success: true, task_ids_by_segment: { S02: "task" }, message: "ok" });
  render(<StudioContext.Provider value={context}>
    <ShotBatchBar picked={["S01"]} read={{ kind: "shots", status: "ready", file: "ad.json", revision: 1, shots }} />
  </StudioContext.Provider>);
  const button = await screen.findByRole("button", { name: "补齐本集旁白配音（1 镜）" });
  expect(button).toBeDisabled();
  act(() => useShotDrafts.getState().put(key, undefined));
  fireEvent.click(button);
  expect(request).toHaveBeenCalledWith("/projects/demo/generate/tts", { method: "POST", body: '{"script_file":"ad.json"}' });
  expect(await screen.findByRole("button", { name: "正在生成旁白配音" })).toBeDisabled();
});
