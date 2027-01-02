import userEvent from "@testing-library/user-event";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useProjectsStore } from "@/stores/projects-store";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { useAssistantStore } from "@/stores/assistant-store";
import { useTasksStore } from "@/stores/tasks-store";
import { useStudioStore } from "../studio-store";
import { shotFacts, useShotsView } from "./episode-shots";
import { shotDraftKey, useShotDrafts } from "./shot-draft";
import { ShotBatchBar } from "./ShotBatchBar";

afterEach(() => {
  vi.restoreAllMocks();
  useAssistantStore.setState(useAssistantStore.getInitialState(), true);
  useStudioStore.setState(useStudioStore.getInitialState(), true);
  useTasksStore.setState(useTasksStore.getInitialState(), true);
  useShotDrafts.setState({ drafts: {} });
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
});

it("quotes the composite total and shows conflicting settings before submitting", async () => {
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
  fireEvent.click(screen.getByText("宫格"));
  const user = userEvent.setup();
  const count = screen.getByRole("combobox", { name: "生成数量" });
  expect(count).toHaveTextContent("每组 1 张");
  await user.click(count);
  await user.click(await screen.findByRole("option", { name: "每组 4 张" }));
  expect(screen.getByTestId("shot-batch-summary")).toHaveTextContent("已选 2 镜 · 每组 4 张 · 生成联合图后可切分落格");
  expect(await screen.findByRole("button", { name: /生成 2 镜 · .*12.00/ })).toBeEnabled();
  expect(screen.queryByText("生成项")).not.toBeInTheDocument();
  await user.click(count);
  await user.click(await screen.findByRole("option", { name: "每组 3 张" }));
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
  useShotDrafts.getState().put(key, { base: 1, sync: { status: "editing" }, original: shots[1].row, patch: { voiceover_text: "换新季" } });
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
  const user = userEvent.setup();
  await user.click(screen.getByRole("combobox", { name: "生成数量" }));
  await user.click(await screen.findByRole("option", { name: "每镜 3 张" }));
  fireEvent.click(screen.getByRole("button", { name: "旁白配音" }));
  expect(screen.queryByLabelText("生成数量")).not.toBeInTheDocument();
  expect(screen.queryByText("宫格")).not.toBeInTheDocument();
  expect(await screen.findByRole("button", { name: "生成 1 段旁白" })).toBeEnabled();
  const request = { scope: "batch", action: "narration_audio", episode_id: 1, unit_ids: ["S01", "S03", "S04"], force: false };
  expect(estimate).toHaveBeenLastCalledWith("demo", request, expect.anything());
  fireEvent.click(screen.getByRole("button", { name: "跳过 3 镜" }));
  expect(screen.getByText(/已有旁白配音/)).toBeInTheDocument();
  expect(screen.getByText("无旁白")).toBeInTheDocument();
  expect(screen.getByText("未保存修改")).toBeInTheDocument();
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
  const submit = vi.spyOn(API, "submitGeneration");
  const estimate = vi.spyOn(API, "estimateGeneration").mockResolvedValue({ targets: [], skipped: [], estimated_cost: null, unpriced_count: 0 });
  const context = { location: { project: "demo", episode: 1 } } as StudioContextValue;
  render(<StudioContext.Provider value={context}>
    <ShotBatchBar picked={["A"]} read={{ kind: "video_units", status: "ready", file: "a.json", revision: 1, shots }} />
  </StudioContext.Provider>);
  fireEvent.click(screen.getByRole("button", { name: "旁白配音" }));
  expect(await screen.findByText("当前项目使用后期配音，无需批量生成")).toBeVisible();
  expect(screen.queryByRole("button", { name: /生成 .* 段旁白/ })).not.toBeInTheDocument();
  expect(submit).not.toHaveBeenCalled();
  expect(estimate.mock.calls.some(([, req]) => req.action === "narration_audio")).toBe(false);
});

it("支持样片转正片批量估算、目标分辨率切换与混合跳过原因展示", async () => {
  useProjectsStore.setState({
    currentProjectName: "demo",
    currentProjectData: { title: "Demo", style: "", characters: {}, episodes: [], content_mode: "drama" },
  });
  const s1 = {
    ...shotFacts({ scene_id: "E1S01" }, "scenes"),
    video: "videos/E1S01.mp4",
    status: {
      storyboard_status: "current" as const,
      video_status: "current" as const,
      storyboard_version_count: 1,
      video_version_count: 1,
      kept_from_older_prompt: false,
      storyboard_stale_diff: null,
      current_video_role: "draft" as const,
      current_video_draft_status: "expiring_soon" as const,
      current_video_draft_resolution: "480p",
      current_video_draft_upgrade_resolutions: ["1080p", "4k"],
    },
  };
  const s2 = {
    ...shotFacts({ scene_id: "E1S02" }, "scenes"),
    video: "videos/E1S02.mp4",
    status: {
      storyboard_status: "current" as const,
      video_status: "current" as const,
      storyboard_version_count: 1,
      video_version_count: 1,
      kept_from_older_prompt: false,
      storyboard_stale_diff: null,
      current_video_role: "final" as const,
    },
  };
  vi.spyOn(API, "listGrids").mockResolvedValue([]);
  const estimate = vi.spyOn(API, "estimateGeneration").mockImplementation(async (_, req) => {
    if (req.action === "video_upgrade") {
      return {
        targets: [{ unit_id: "E1S01", source_version: 2, target_resolution: req.resolution ?? "1080p" }],
        skipped: [{ unit_id: "E1S02", reason: "already_final" }],
        estimated_cost: { CNY: req.resolution === "4k" ? 8 : 4 },
        unpriced_count: 0,
      };
    }
    return { targets: [], skipped: [], estimated_cost: null, unpriced_count: 0 };
  });
  const submit = vi.spyOn(API, "submitGeneration").mockResolvedValue({
    generation_batch: {
      project: "demo",
      batch_id: "b-up",
      done: false,
      skipped: [],
      members: [
        {
          unit_id: "E1S01",
          task_id: "t-up-1",
          task_type: "video",
          status: "queued",
          task: null,
          receipt: "submitted",
          deduped: false,
        },
      ],
    },
  });
  const openFocus: StudioContextValue["openFocus"] = vi.fn();
  const context = { openFocus, location: { project: "demo", episode: 1 } } as StudioContextValue;
  render(
    <StudioContext.Provider value={context}>
      <ShotBatchBar
        picked={["E1S01", "E1S02"]}
        read={{ kind: "scenes", status: "ready", file: "episode_1.json", revision: 1, shots: [s1, s2] }}
      />
    </StudioContext.Provider>,
  );

  fireEvent.click(screen.getByRole("button", { name: "重新生成" }));
  fireEvent.click(screen.getByRole("button", { name: "样片转正片" }));
  expect(screen.queryByLabelText("生成数量")).not.toBeInTheDocument();
  const user = userEvent.setup();
  expect(await screen.findByRole("button", { name: /1 镜转正片.*4.00/ })).toBeEnabled();
  expect(screen.getAllByText(/4\.00/)).toHaveLength(1);
  expect(screen.queryByText("生成项")).not.toBeInTheDocument();
  expect(screen.getByText("1 镜即将到期")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "跳过 1 镜" }));
  expect(screen.getByText("已是正片")).toBeVisible();

  const sizes = within(screen.getByRole("group", { name: "目标分辨率" })).getAllByRole("button");
  expect(sizes.map(b => b.textContent)).toEqual(["1080p", "4K"]);
  await user.click(sizes[1]);
  expect(await screen.findByRole("button", { name: /1 镜转正片.*8.00/ })).toHaveTextContent("8");
  expect(estimate).toHaveBeenLastCalledWith(
    "demo",
    {
      scope: "batch",
      action: "video_upgrade",
      episode_id: 1,
      unit_ids: ["E1S01", "E1S02"],
      force: false,
      resolution: "4k",
    },
    expect.anything(),
  );

  fireEvent.click(screen.getByRole("button", { name: "交给 Agent" }));
  expect(useAssistantStore.getState().input).toContain("样片转高清正片");
  expect(useAssistantStore.getState().input).toContain("4K");
  expect(useAssistantStore.getState().input).not.toContain("重新生成");
  fireEvent.click(screen.getByRole("button", { name: /1 镜转正片.*8.00/ }));
  expect(submit).toHaveBeenCalledWith("demo", {
    scope: "batch",
    action: "video_upgrade",
    episode_id: 1,
    unit_ids: ["E1S01"],
    source_versions: { E1S01: 2 },
    force: false,
    resolution: "4k",
  });
  expect(await screen.findByTestId("shot-batch-receipt")).toHaveTextContent("E1S02 · 已是高清正片");
});

it("无可转目标时按原因合并镜号，批量重做只选择过期镜头且不自动提交", async () => {
  useProjectsStore.setState({ currentProjectName: "demo" });
  vi.spyOn(API, "listGrids").mockResolvedValue([]);
  const submit = vi.spyOn(API, "submitGeneration");
  const ids = ["S01", "S02", "S03", "S04"];
  const shots = ids.map((id, index) => ({
    ...shotFacts({ scene_id: id }, "scenes"),
    status: {
      storyboard_status: "current" as const, video_status: "current" as const, storyboard_version_count: 1,
      video_version_count: 1, kept_from_older_prompt: false, storyboard_stale_diff: null,
      current_video_role: index < 2 ? "draft" as const : "final" as const,
      current_video_draft_status: index < 2 ? "expired" as const : null,
    },
  }));
  const estimate = vi.spyOn(API, "estimateGeneration").mockImplementation(async (_, req) => ({
    targets: [], estimated_cost: null, unpriced_count: 0,
    skipped: req.action === "video_upgrade" ? ids.map((unit_id, index) => ({
      unit_id, reason: index < 2 ? "draft_expired" : "already_final",
    })) : [],
  }));
  function Batch() {
    const [{ picked }] = useShotsView();
    return <ShotBatchBar picked={picked.length ? picked : ids}
      read={{ kind: "scenes", shots, status: "ready", file: "episode_1.json", revision: 1 }} />;
  }
  const context = { location: { project: "demo", episode: 1 } } as StudioContextValue;
  render(<StudioContext.Provider value={context}><Batch /></StudioContext.Provider>);
  fireEvent.click(screen.getByRole("button", { name: "样片转正片" }));
  expect(await screen.findByText("样片已过期")).toBeVisible();
  expect(screen.getByRole("button", { name: "暂无可转样片" })).toBeDisabled();
  expect(screen.getByText("S01、S02")).toBeVisible();
  expect(screen.getByText("S03、S04")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "重新生成这 2 镜正片" }));
  expect(screen.getByRole("button", { name: "重新生成" })).toHaveAttribute("aria-pressed", "true");
  await waitFor(() => expect(estimate).toHaveBeenLastCalledWith("demo",
    { scope: "batch", action: "video", episode_id: 1, unit_ids: ["S01", "S02"], force: true }, expect.anything()));
  expect(submit).not.toHaveBeenCalled();
});

it("图片与视频共用分组跳过列表，批量样片与正片分别报价，部分报价不显示总价", async () => {
  const user = userEvent.setup();
  useProjectsStore.setState({ currentProjectName: "demo" });
  vi.spyOn(API, "listGrids").mockResolvedValue([]);
  vi.spyOn(API, "getVideoCapabilities").mockResolvedValue({
    provider_id: "kling", model: "kling-4.5-preview", supported_durations: [5, 10], max_duration: 10,
    first_frame: true, last_frame: true, max_reference_images: null, source: "registry", voice_consistency: "none",
    supports_reference_audio: false, supports_reference_audio_with_end_frame: false,
    duration_constraints: { resolution: "480p", uses_reference_images: false, allowed: [5, 10], excluded: {} },
    draft: { supported: true, can_upgrade: true, trigger: "resolution", draft_resolutions: ["480p"],
      upgrade_resolutions: ["1080p"], ttl_hours: 336 },
  });
  const estimate = vi.spyOn(API, "estimateGeneration").mockImplementation(async (_, req) => ({
    targets: [{ unit_id: "S01" }, { unit_id: "S02" }],
    skipped: ["S03", "S04"].map(unit_id => ({ unit_id, reason: "reuse" })),
    estimated_cost: { CNY: 5 }, unpriced_count: req.draft ? 1 : 0,
  }));
  const openFocus: StudioContextValue["openFocus"] = vi.fn();
  const context = { openFocus, location: { project: "demo", episode: 1 } } as StudioContextValue;
  render(<StudioContext.Provider value={context}>
    <ShotBatchBar picked={["S01", "S02", "S03", "S04"]}
      read={{ kind: "scenes", shots: [], status: "ready", file: "episode_1.json", revision: 1 }} />
  </StudioContext.Provider>);
  await user.click(await screen.findByRole("button", { name: "跳过 2 镜" }));
  expect(screen.getByText("已有分镜图")).toBeVisible();
  expect(screen.getByText("S03、S04")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "视频" }));
  const tabs = within(await screen.findByRole("group", { name: "视频生成方式" })).getAllByRole("button");
  expect(tabs.map(b => b.textContent)).toEqual(["样片 480p", "正片"]);
  expect(tabs[1]).toHaveAttribute("aria-pressed", "true");
  expect(await screen.findByRole("button", { name: "生成 2 镜正片 · CN¥5.00" })).toBeEnabled();
  expect(estimate).toHaveBeenLastCalledWith("demo", expect.objectContaining({ resolution: "1080p" }), expect.anything());
  fireEvent.click(screen.getByRole("button", { name: "交给 Agent" }));
  expect(useAssistantStore.getState().input).toContain("正片");
  expect(useAssistantStore.getState().input).toContain("1080p");
  await user.click(tabs[0]);
  await user.click(screen.getByRole("combobox", { name: "生成数量" }));
  await user.click(await screen.findByRole("option", { name: "每镜 8 条" }));
  expect(await screen.findByRole("button", { name: "生成 2 镜样片" })).toBeEnabled();
  expect(estimate).toHaveBeenLastCalledWith("demo",
    expect.objectContaining({ draft: true, resolution: "480p", count: 8 }), expect.anything());
  fireEvent.click(screen.getByRole("button", { name: "交给 Agent" }));
  expect(useAssistantStore.getState().input).toContain("样片");
  expect(useAssistantStore.getState().input).toContain("480p");
  expect(screen.getByTestId("shot-batch-summary")).toHaveTextContent("已选 4 镜 · 每镜 8 条");
  await user.click(screen.getByRole("button", { name: "跳过 2 镜" }));
  expect(screen.getByText("已有视频")).toBeVisible();
  expect(screen.getByText("S03、S04")).toBeVisible();
});
