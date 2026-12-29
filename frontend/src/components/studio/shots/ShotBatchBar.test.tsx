import { fireEvent, render, screen } from "@testing-library/react";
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

it("旁白只估算已保存的勾选镜头，保留跳过原因，按模式切换重新生成并显示回执", async () => {
  useProjectsStore.setState({
    currentProjectName: "demo",
    currentProjectData: { title: "Demo", style: "", characters: {}, episodes: [], content_mode: "ad",
      narration_delivery: "use_tts", audio_backend: "p/m", narration_voice: "Alice" },
  });
  const shots = ["S01", "S02", "S03", "S04", "S05"].map(shot_id => shotFacts({ shot_id, voiceover_text: "新品上市" }, "shots"));
  const context = { location: { project: "demo", episode: 1 } } as StudioContextValue;
  const key = shotDraftKey({ project: "demo", episode: 1, id: "S02" });
  useShotDrafts.getState().put(key, { base: 1, original: shots[1].row, patch: { voiceover_text: "换新季" } });
  const estimate = vi.spyOn(API, "estimateGeneration").mockImplementation(async (_, req) => ({
    targets: [{ unit_id: "S01" }, ...(req.force ? [{ unit_id: "S03", kind: "redo" as const }] : [])],
    skipped: [{ unit_id: "S04", reason: "tts_not_applicable" }, ...(req.force ? [] : [{ unit_id: "S03", reason: "reuse" }])],
    estimated_cost: null, unpriced_count: 1,
  }));
  const submit = vi.spyOn(API, "submitGeneration").mockResolvedValue({ generation_batch: {
    project: "demo", batch_id: "batch", done: false, skipped: [],
    members: ["S01", "S03"].map(unit_id => ({ unit_id, task_id: unit_id, task_type: "tts", status: "queued",
      task: null, receipt: "submitted", deduped: false })),
  } });
  render(<StudioContext.Provider value={context}>
    <ShotBatchBar picked={["S01", "S02", "S03", "S04"]} read={{ kind: "shots", status: "ready", file: "ad.json", revision: 1, shots }} />
  </StudioContext.Provider>);
  fireEvent.change(screen.getByLabelText("每项数量"), { target: { value: "3" } });
  fireEvent.click(screen.getByRole("button", { name: "旁白配音" }));
  expect(screen.queryByLabelText("每项数量")).not.toBeInTheDocument();
  expect(screen.queryByText("宫格图")).not.toBeInTheDocument();
  expect(await screen.findByRole("button", { name: "生成 1 段旁白" })).toBeEnabled();
  const request = { scope: "batch", action: "narration_audio", episode_id: 1, unit_ids: ["S01", "S03", "S04"], force: false };
  expect(estimate).toHaveBeenLastCalledWith("demo", request, expect.anything());
  expect(screen.getByText(/已有旁白配音/)).toBeInTheDocument();
  expect(screen.getByText(/无旁白文案/)).toBeInTheDocument();
  expect(screen.getByText(/有未保存改动/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "重新生成" }));
  fireEvent.click(await screen.findByRole("button", { name: "生成 2 段旁白" }));
  expect(submit).toHaveBeenCalledWith("demo", { ...request, unit_ids: ["S01", "S03"], force: true });
  expect(await screen.findByTestId("shot-batch-receipt")).toHaveTextContent("S04 · 无旁白文案");
});

it("参考生视频也可选旁白，后期配音模式不请求估算或提交", async () => {
  useProjectsStore.setState({
    currentProjectName: "demo",
    currentProjectData: { title: "Demo", style: "", characters: {}, episodes: [], content_mode: "drama",
      narration_delivery: "post_production" },
  });
  const shots = [shotFacts({ unit_id: "A", voiceover: "日出" }, "video_units")];
  const estimate = vi.spyOn(API, "estimateGeneration").mockResolvedValue({ targets: [], skipped: [], estimated_cost: null, unpriced_count: 0 });
  const context = { location: { project: "demo", episode: 1 } } as StudioContextValue;
  render(<StudioContext.Provider value={context}>
    <ShotBatchBar picked={["A"]} read={{ kind: "video_units", status: "ready", file: "a.json", revision: 1, shots }} />
  </StudioContext.Provider>);
  fireEvent.click(screen.getByRole("button", { name: "旁白配音" }));
  expect(await screen.findByText("当前项目使用后期配音，无需批量生成")).toBeVisible();
  expect(screen.queryByRole("button", { name: /生成 .* 段旁白/ })).not.toBeInTheDocument();
  expect(estimate.mock.calls.some(([, req]) => req.action === "narration_audio")).toBe(false);
});
