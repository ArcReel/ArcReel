import { replacePrompt } from "@/test/replacePrompt";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { materialsApi } from "@/api/materials";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { createDeferred } from "@/test/deferred";
import type { ProviderInfo, VideoDraftStatus } from "@/types";
import { API } from "@/api";
import { makeTask } from "@/test/factories";
import { seedTasks } from "@/test/task-state";
import { EpisodeGridsProvider } from "./ShotGridSplit";
import { episodesApi } from "@/api/episodes";
import { useTasksStore } from "@/stores/tasks-store";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { useStudioStore } from "../studio-store";
import { shotFacts, ShotReadContext, shotsViewKey, type EpisodeScriptRead } from "./episode-shots";
import { shotDraftKey, useShotDrafts } from "./shot-draft";
import { StoryboardImagePromptEditor } from "./StoryboardImagePromptEditor";
import { ShotInspector } from "./ShotInspector";

const target = { project: "demo", episode: 1, id: "E1S01" };
const context = { location: { ...target, view: "workbench", stage: "shots", selection: { kind: "shot", shot_id: target.id } }, go: vi.fn() } as unknown as StudioContextValue;
const original = { segment_id: target.id, novel_text: "旧文", image_prompt: "旧画面" };
const read: EpisodeScriptRead = { kind: "segments", file: "episode_1.json", revision: 3, status: "ready",
  shots: [shotFacts(original, "segments"), shotFacts({ segment_id: "E1S02" }, "segments")] };

function inspector(script = read, inlineId?: string, navigation?: ReturnType<typeof memoryLocation>) {
  const view = (value: EpisodeScriptRead, id = target.id) => <StudioContext.Provider value={{
    ...context, location: { ...context.location, selection: { kind: "shot", shot_id: id } },
  }}>
    <ShotReadContext.Provider value={value}><ShotInspector inlineId={inlineId} /></ShotReadContext.Provider>
  </StudioContext.Provider>;
  const { rerender } = render(view(script), {
    wrapper: navigation ? ({ children }) => <Router hook={navigation.hook}>{children}</Router> : undefined,
  });
  return { update: (value: EpisodeScriptRead, id?: string) => rerender(view(value, id)) };
}

beforeEach(() => {
  useAppStore.setState((s) => ({ capabilitiesRevision: s.capabilitiesRevision + 1 }));
  useStudioStore.setState(useStudioStore.getInitialState(), true);
  useShotDrafts.setState({ drafts: {} });
  vi.spyOn(API, "listGrids").mockResolvedValue([]);
  vi.spyOn(API, "getSystemConfig").mockRejectedValue(new Error("offline"));
  vi.spyOn(API, "estimateGeneration").mockResolvedValue({ targets: [], skipped: [], estimated_cost: null, unpriced_count: 0 });
});
afterEach(() => {
  vi.restoreAllMocks();
  useTasksStore.setState(useTasksStore.getInitialState(), true);
  useProjectsStore.setState({ currentProjectName: null, currentProjectData: null });
});

it("分镜引用栏按场景变体加载缩略图，点击定位变体，添加时保留完整名称", async () => {
  const openFocus = vi.fn();
  const patch = vi.fn();
  useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: {
    title: "Demo", content_mode: "drama", style: "", episodes: [], characters: {},
    scenes: { 客厅: { description: "", scene_sheet: "day.png", derivatives: {
      夜景: { description: "月光", scene_sheet: "night.png" }, 反打: { description: "门口" },
    } } },
  } });
  render(<StudioContext.Provider value={{ ...context, openFocus }}>
    <ShotReadContext.Provider value={read}>
      <StoryboardImagePromptEditor file={read.file!} dirty={false} beforePreview={vi.fn()} id={target.id} kind="segments" value={{ scenes: ["客厅/夜景"] }} patch={patch} disabled={false} extra={[]} setExtra={vi.fn()} />
    </ShotReadContext.Provider>
  </StudioContext.Provider>);
  const linked = screen.getByRole("button", { name: "客厅 / 夜景" });
  expect(screen.getByRole("img", { name: "客厅 / 夜景" })).toHaveAttribute("src", expect.stringContaining("night.png"));
  fireEvent.click(linked);
  expect(openFocus).toHaveBeenCalledWith({ kind: "asset", asset_type: "scene", asset_id: "客厅/夜景" });
  fireEvent.click(screen.getByRole("button", { name: "添加参考图" }));
  expect(screen.getByRole("button", { name: "资产", pressed: true })).toBeInTheDocument();
  fireEvent.change(screen.getByRole("textbox", { name: "搜索资产" }), { target: { value: "反打" } });
  fireEvent.click(screen.getByRole("button", { name: "客厅/反打" }));
  expect(patch).toHaveBeenCalledWith({ scenes: ["客厅/夜景", "客厅/反打"] });
});

it("只在舞台未展示联合图时提供检查器审阅入口", async () => {
  catalogWithoutDefaults();
  vi.mocked(API.listGrids).mockResolvedValue([{
    id: "grid-1", episode: 1, script_file: "episode_1.json", scene_ids: read.shots.map(shot => shot.id),
    grid_image_path: "grids/grid-1.png", rows: 2, cols: 2, cell_count: 4, frame_chain: [],
    status: "completed", prompt: null, provider: "p", model: "m", grid_size: "grid_4",
    created_at: "2026-07-16T00:00:00Z", error_message: null, split_at: null,
  }]);
  const setPreview = (preview: "image" | "video" | "compare", grid = false) =>
    act(() => useStudioStore.getState().setViewState(shotsViewKey(1), { filter: "all", query: "", picked: [], grid, preview }));
  const review = () => screen.queryByRole("button", { name: "查看联合图并切分" });
  setPreview("video");
  const view = (script: EpisodeScriptRead) => <StudioContext.Provider value={context}>
    <ShotReadContext.Provider value={script}><EpisodeGridsProvider enabled><ShotInspector /></EpisodeGridsProvider></ShotReadContext.Provider>
  </StudioContext.Provider>;
  const { rerender } = render(view(read));
  expect(await screen.findByRole("button", { name: "查看联合图并切分" })).toBeVisible();
  setPreview("image");
  expect(review()).not.toBeInTheDocument();
  setPreview("compare");
  expect(review()).not.toBeInTheDocument();
  setPreview("image", true);
  expect(review()).toBeVisible();
  setPreview("image");
  rerender(view({ ...read, shots: [{ ...read.shots[0], task: makeTask({ status: "failed" }) }] }));
  expect(review()).toBeVisible();
  rerender(view(withPreview));
  expect(review()).toBeVisible();
});

it("protects a filtered-out shot until the editor explicitly resumes", async () => {
  useStudioStore.getState().setViewState(shotsViewKey(1), { filter: "all", query: "E1S02", picked: [] });
  inspector();
  expect(screen.getByTestId("shot-filtered-out")).toHaveTextContent("只读");
  const prompt = screen.getByRole("combobox", { name: "分镜图提示词" });
  expect(prompt).toHaveAttribute("contenteditable", "false");
  expect(await screen.findByRole("button", { name: /生成分镜图/ })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "继续编辑 E1S01" }));
  expect(prompt).toHaveAttribute("contenteditable", "true");
  expect(screen.queryByTestId("shot-filtered-out")).not.toBeInTheDocument();
});

it("counts narration as speech even without a dialogue row", async () => {
  vi.spyOn(episodesApi, "estimateScriptTiming").mockResolvedValue({ draft: 8 });
  inspector();
  expect(await screen.findByText(/旁白约 8s/)).toBeVisible();
  expect(screen.queryByText(/纯画面/)).not.toBeInTheDocument();
});

it("rebases the edited prompt on the remote revision and retries only the local change", async () => {
  useShotDrafts.getState().put(shotDraftKey(target), {
    base: 3, original, patch: { image_prompt: "我的画面" },
    sync: { status: "conflict", notice: "conflict", revision: 7, current: { ...original, novel_text: "新版正文" } },
  });
  const edit = vi.spyOn(episodesApi, "editScriptBatch").mockResolvedValue({
    success: true, revision: 8, before_revision: 7, affected_ids: [target.id], script: read.file!, episode: 1, problems: [],
  });
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  inspector();
  fireEvent.click(screen.getByRole("button", { name: /基于此版/ }));
  expect(screen.getByDisplayValue("新版正文")).toBeInTheDocument();
  expect(screen.getByRole("combobox", { name: "分镜图提示词" })).toHaveTextContent("我的画面");
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  await waitFor(() => expect(edit).toHaveBeenCalledWith("demo", expect.objectContaining({
    expected_revision: 7, operations: [{ op: "update", id: target.id, fields: { image_prompt: "我的画面" } }],
  })));
});

function catalogWithoutDefaults(image_backends: string[] = [], video_backends: string[] = []) {
  vi.mocked(API.getSystemConfig).mockResolvedValue({
    settings: {
      default_video_backend: "", default_image_backend: "",
      video_generate_audio: false,
      video_poll_timeout_seconds: 3600,
    },
    options: { image_backends, video_backends, text_backends: [] },
  });
  useProjectsStore.setState({ currentProjectName: target.project });
}

const withPreview = { ...read, shots: [{ ...read.shots[0], image: "a.png", video: "a.mp4" }] };

it("用当前集脚本和镜号提交分镜图片编辑，提示词未保存或沿用旧图执行中时禁止编辑", async () => {
  const edit = vi.spyOn(API, "editImage").mockResolvedValue({ task_id: "edit-1", deduped: false });
  const { update } = inspector();
  expect(screen.queryByRole("button", { name: "图片编辑" })).not.toBeInTheDocument();
  update(withPreview);
  const trigger = screen.getByRole("button", { name: "图片编辑" });
  const prompt = screen.getByRole("combobox", { name: "分镜图提示词" });
  await replacePrompt(prompt, "新构图");
  expect(trigger).toBeDisabled();
  await replacePrompt(prompt, original.image_prompt);
  fireEvent.click(trigger);
  const dialog = within(await screen.findByRole("dialog"));
  fireEvent.change(dialog.getByRole("textbox"), { target: { value: "  去掉路人  " } });
  await act(async () => { fireEvent.click(dialog.getByRole("button", { name: "提交编辑" })); });
  expect(edit).toHaveBeenCalledWith("demo", {
    resourceType: "storyboard", resourceId: target.id, scriptFile: read.file, instruction: "去掉路人",
  });
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(trigger).toBeDisabled();
});

const scoredVideo = {
  resource_type: "videos", version: 2, score: 64, confidence: 1, auto_selected: false,
} as const;

function staleStoryboard(inlineId?: string) {
  useProjectsStore.setState({ currentProjectName: target.project });
  vi.mocked(API.estimateGeneration).mockResolvedValue({
    targets: [{ unit_id: target.id }], skipped: [], estimated_cost: { USD: 1 }, unpriced_count: 0,
  });
  const retryStatus = vi.fn();
  inspector({ ...withPreview, retryStatus, shots: [{ ...withPreview.shots[0], flags: [scoredVideo], status: {
    storyboard_status: "stale", video_status: "current", storyboard_version_count: 1, video_version_count: 2,
    kept_from_older_prompt: false, storyboard_stale_diff: {
      previous_text: "原提示词", current_text: "旧画面", reasons: ["prompt_changed"], snapshot: "a.png", keep_token: "seen",
    },
  } }] }, inlineId);
  return retryStatus;
}

it("resolves a stale storyboard inline even with a video and locks regeneration until keep completes", async () => {
  const pending = createDeferred<{ unit_id: string }>();
  vi.spyOn(API, "keepStoryboardImage").mockReturnValue(pending.promise);
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  const retryStatus = staleStoryboard(target.id);
  const prompt = screen.getByRole("combobox", { name: "分镜图提示词" });
  expect(prompt).toHaveTextContent("旧画面");
  expect(screen.getByRole("button", { name: "查看改动" })).toAppearBefore(prompt);
  const generate = screen.getByRole("button", { name: /更新分镜图/ });
  await waitFor(() => expect(generate).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "沿用旧图" }));
  expect(generate).toBeDisabled();
  pending.resolve({ unit_id: target.id });
  await waitFor(() => expect(retryStatus).toHaveBeenCalledOnce());
});

it("only blocks storyboard writes for edits that affect the storyboard", async () => {
  const user = userEvent.setup();
  const pendingKeep = createDeferred<{ unit_id: string }>();
  vi.spyOn(API, "keepStoryboardImage").mockReturnValue(pendingKeep.promise);
  staleStoryboard();
  expect(screen.getByRole("button", { name: /重新生成视频/ })).toBeDisabled();
  expect(screen.getByText("需先更新或保留分镜图")).toBeVisible();
  expect(screen.queryByText("视频 64分")).not.toBeInTheDocument();
  const board = within(screen.getByRole("region", { name: "分镜图" }));
  const keep = board.getByRole("button", { name: "沿用旧图" });
  const editTrigger = board.getByRole("button", { name: "图片编辑" });
  const videoPrompt = screen.getByRole("textbox", { name: "视频提示词" });
  await user.type(videoPrompt, "镜头拉近");
  expect(videoPrompt).toHaveTextContent("镜头拉近");
  expect(keep).toBeEnabled();
  expect(editTrigger).toBeEnabled();
  await waitFor(() => expect(board.getByRole("button", { name: /更新分镜图/ })).toBeEnabled());
  fireEvent.click(keep);
  expect(editTrigger).toBeDisabled();
  pendingKeep.reject(new Error("offline"));
  await waitFor(() => expect(editTrigger).toBeEnabled());
  await replacePrompt(board.getByRole("combobox", { name: "分镜图提示词" }), "未保存");
  expect(keep).toBeDisabled();
  expect(keep).toHaveAttribute("title", expect.stringContaining("保存"));
  const imageCount = board.queryAllByRole("img").length;
  fireEvent.click(board.getByRole("button", { name: "查看改动" }));
  expect(board.queryAllByRole("img")).toHaveLength(imageCount);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(board.getByText("旧画面")).toBeVisible();
  expect(keep).toAppearBefore(board.getByRole("combobox", { name: "分镜图提示词" }));
  expect(keep).toBeDisabled();
});

it("locks keep while a storyboard submission awaits its receipt", async () => {
  const pending = createDeferred<Awaited<ReturnType<typeof API.submitGeneration>>>();
  vi.spyOn(API, "submitGeneration").mockReturnValue(pending.promise);
  staleStoryboard();
  const generate = screen.getByRole("button", { name: /更新分镜图/ });
  await waitFor(() => expect(generate).toBeEnabled());
  fireEvent.click(generate);
  const keep = screen.getByRole("button", { name: "沿用旧图" });
  expect(keep).toBeDisabled();
  pending.reject(new Error("offline"));
  await waitFor(() => expect(keep).toBeEnabled());
});

it("explains the reference limit next to the disabled video button and in its title", async () => {
  useProjectsStore.setState({ currentProjectName: target.project });
  vi.mocked(API.estimateGeneration).mockImplementation(async (_, request) => ({
    targets: [], estimated_cost: null, unpriced_count: 0,
    skipped: request.action === "video" ? [{
      unit_id: target.id, reason: "video_reference_images_exceeded",
      params: { model: "Veo", limit: 3, count: 5, names: "小王, 酒馆" },
    }] : [],
  }));
  inspector(withPreview);
  const hint = await screen.findByText(/模型 Veo 最多接受 3 张参考图，本次共 5 张。超出的参考图：小王, 酒馆/);
  const button = screen.getByRole("button", { name: /重新生成视频/ });
  expect(button).toBeDisabled();
  expect(button).toHaveAttribute("title", hint.textContent);
});

it("keeps disabled actions during loading and links missing providers to global settings", async () => {
  catalogWithoutDefaults();
  const capabilities = vi.spyOn(API, "getVideoCapabilities");
  let resolveEstimate!: (result: Awaited<ReturnType<typeof API.estimateGeneration>>) => void;
  vi.mocked(API.estimateGeneration).mockReturnValue(new Promise(resolve => { resolveEstimate = resolve; }));
  const expectDisabledActions = () => {
    expect(screen.getByRole("button", { name: /重新生成$/ })).toBeDisabled();
    expect(screen.getByRole("button", { name: /重新生成视频/ })).toBeDisabled();
    expect(screen.queryByLabelText("生成数量")).not.toBeInTheDocument();
  };
  const router = memoryLocation({ path: "/app/studio/demo/episodes/1/shots?shot=E1S01", record: true });
  inspector(withPreview, undefined, router);
  expectDisabledActions();
  expect(await screen.findByText("需要配置图像和视频模型")).toBeVisible();
  expectDisabledActions();
  resolveEstimate({ targets: [], skipped: [{ unit_id: target.id, reason: "reference_asset_missing" }], estimated_cost: null, unpriced_count: 0 });
  expect(await screen.findByText("引用的资产还没有资产图。")).toBeVisible();
  expectDisabledActions();
  expect(capabilities).not.toHaveBeenCalled();
  expect(screen.queryByTestId("shot-inspector-footer")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "去配置" }));
  expect(router.history.at(-1)).toBe("/app/settings?section=providers");
});

it.each(["openai/gpt-image-2", "agent-7/gpt-image"])("offers %s as a shot override without defaults", async (model) => {
  catalogWithoutDefaults([model], ["google/veo"]);
  const edit = vi.spyOn(episodesApi, "editScriptBatch").mockResolvedValue({
    success: true, revision: 4, before_revision: 3, affected_ids: [target.id], script: read.file!, episode: 1, problems: [],
  });
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  vi.mocked(API.estimateGeneration).mockResolvedValue({
    targets: [{ unit_id: target.id }], skipped: [], estimated_cost: { USD: 1 }, unpriced_count: 0,
  });
  const { update } = inspector();
  expect(await screen.findByText("请先选择图像模型")).toBeVisible();
  expect(screen.getByText("请先选择视频模型")).toBeVisible();
  expect(screen.getByRole("button", { name: /生成分镜图/ })).toBeDisabled();
  expect(screen.getByRole("button", { name: /生成视频/ })).toBeDisabled();
  expect(screen.getByRole("button", { name: /选择视频模型/ })).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "去配置" }));
  expect(context.go).toHaveBeenCalledWith(expect.objectContaining({ view: "settings", settingsTab: "models" }));
  fireEvent.click(screen.getByRole("button", { name: /选择图像模型/ }));
  fireEvent.click(await screen.findByLabelText("图像模型"));
  fireEvent.click(await screen.findByRole("option", { name: /gpt-image/ }));
  await waitFor(() => expect(edit).toHaveBeenCalledWith("demo", expect.objectContaining({
    operations: [{ op: "update", id: target.id, fields: { image_model: model } }],
  })));
  await userEvent.keyboard("{Escape}");
  update({ ...read, revision: 4, shots: [shotFacts({ ...original, image_model: model }, "segments")] });
  await waitFor(() => expect(screen.getByRole("button", { name: /生成分镜图/ })).toBeEnabled());
  expect(screen.getByText("需要配置视频模型")).toBeVisible();
  expect(screen.queryByText("请先选择图像模型")).not.toBeInTheDocument();
});

it("keeps storyboard controls stable when applying and discarding the estimated video duration", async () => {
  catalogWithoutDefaults();
  vi.spyOn(episodesApi, "estimateScriptTiming").mockResolvedValue({ draft: 3 });
  vi.mocked(API.estimateGeneration).mockResolvedValue({
    targets: [], skipped: [{ unit_id: target.id, reason: "image_default_model_not_set" }], estimated_cost: null, unpriced_count: 0,
  });
  inspector(withPreview);
  const board = within(screen.getByRole("region", { name: "分镜图" }));
  const expectStableBoard = () => {
    expect(board.getByRole("button", { name: /重新生成$/ })).toBeDisabled();
    expect(board.queryByLabelText("生成数量")).not.toBeInTheDocument();
    expect(board.getByRole("button", { name: "从库选图" })).toBeEnabled();
  };
  const adopt = await screen.findByRole("button", { name: "采用估算的 3 秒" });
  expectStableBoard();
  fireEvent.click(adopt);
  expect(screen.getByRole("spinbutton")).toHaveValue(3);
  expectStableBoard();
  fireEvent.click(screen.getByRole("button", { name: "放弃" }));
  expect(screen.getByRole("button", { name: "采用估算的 3 秒" })).toBeVisible();
  expect(screen.getByRole("spinbutton")).toHaveValue(null);
  expectStableBoard();
});

it("shows resolved project default models and effective project params in the media cards", async () => {
  useProjectsStore.setState({
    currentProjectName: target.project,
    currentProjectData: {
      title: "Demo",
      content_mode: "narration",
      style: "",
      aspect_ratio: "16:9",
      episodes: [],
      characters: {},
      image_provider_t2i: "volcengine/seedream-4.0",
      image_provider_i2i: "openai/gpt-image-2",
      video_backend: "google/veo-3.1",
      video_generate_audio: true,
      model_settings: {
        "volcengine/seedream-4.0": { resolution: "2K" },
        "google/veo-3.1": { resolution: "1080p" },
      },
    },
  });
  vi.mocked(API.getSystemConfig).mockResolvedValue({
    settings: {
      default_video_backend: "google/veo-3.1",
      default_image_backend: "volcengine/seedream-4.0",
      video_generate_audio: true,
      video_poll_timeout_seconds: 3600,
    },
    options: {
      image_backends: ["volcengine/seedream-4.0"],
      video_backends: ["google/veo-3.1"],
      text_backends: [],
      provider_names: { volcengine: "火山方舟", google: "Google" },
      model_names: { "volcengine/seedream-4.0": "Seedream 4.0", "google/veo-3.1": "Veo 3.1" },
    },
  });
  vi.spyOn(API, "getVideoCapabilities").mockResolvedValue({
    provider_id: "google",
    model: "veo-3.1",
    supported_durations: [4, 6, 8],
    max_duration: 8,
    max_reference_images: null,
    first_frame: true,
    last_frame: false,
    source: "registry",
    voice_consistency: "none",
    supports_reference_audio: false,
    supports_reference_audio_with_end_frame: false,
    duration_constraints: { resolution: "1080p", uses_reference_images: false, allowed: [4, 6, 8], excluded: {} },
  });
  vi.mocked(API.estimateGeneration).mockResolvedValue({
    targets: [{ unit_id: target.id }], skipped: [], estimated_cost: { USD: 1 }, unpriced_count: 0,
  });
  inspector({ ...read, shots: [{ ...read.shots[1], image: "previous.png" }, read.shots[0]] });
  expect(await screen.findByRole("button", { name: "Seedream 4.0 · 2K · 16:9" })).toHaveAttribute("title", "火山方舟 · Seedream 4.0");
  expect(await screen.findByRole("button", { name: "Veo 3.1 · 1080p · 含音频" })).toBeVisible();
  expect(screen.queryByText(/跟随项目/)).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "生成视频" })).toBeDisabled();
  expect(screen.getByText("需先生成分镜图")).toBeVisible();
  const user = userEvent.setup();
  const board = within(screen.getByRole("region", { name: "分镜图" }));
  const boardAction = board.getByRole("button", { name: /生成分镜图/ });
  await waitFor(() => expect(boardAction).toBeEnabled());
  await user.type(screen.getByRole("textbox", { name: "视频提示词" }), "推近");
  expect(boardAction).toBeEnabled();
  expect(boardAction).toBeVisible();
  await replacePrompt(screen.getByRole("combobox", { name: "分镜图提示词" }), "新画面");
  expect(boardAction).toBeDisabled();
});

it.each([false, true])("warns only when the shot override cannot use the requested audio (end frame %s)", async (endFrame) => {
  catalogWithoutDefaults([], ["ark/seedance", "custom-1/talking"]);
  useProjectsStore.setState({ currentProjectData: {
    title: "Demo", content_mode: "drama", generation_mode: "storyboard", style: "", episodes: [], characters: {},
    video_provider_i2v: "custom-1/talking", character_voice_binding: "reference_audio",
  } });
  const capabilities = vi.spyOn(API, "getVideoCapabilities").mockResolvedValue({
    provider_id: "ark", model: "seedance", supported_durations: [4], max_duration: 4,
    first_frame: true, last_frame: true, max_reference_images: null, source: "registry",
    voice_consistency: endFrame ? "native" : "soft",
    supports_reference_audio: endFrame, supports_reference_audio_with_end_frame: false,
    duration_constraints: { resolution: null, uses_reference_images: false, allowed: [4], excluded: {} },
  });
  inspector({ ...read, kind: "scenes", shots: [shotFacts({
    scene_id: target.id, video_model: "ark/seedance", end_frame_image: endFrame ? "last.png" : undefined,
  }, "scenes")] });
  expect(await screen.findByText(/此镜头所选模型不支持参考音频/)).toBeVisible();
  expect(capabilities).toHaveBeenCalledWith("demo", expect.objectContaining({ videoBackend: "ark/seedance", usesReferenceImages: false }));
  act(() => useProjectsStore.setState(s => ({ currentProjectData: { ...s.currentProjectData!, character_voice_binding: "prompt" } })));
  expect(screen.queryByText(/此镜头所选模型不支持参考音频/)).not.toBeInTheDocument();
});

function setupDuration(slots: number[]) {
  useProjectsStore.setState({
    currentProjectName: target.project,
    currentProjectData: {
      title: "Demo",
      content_mode: "narration",
      style: "",
      aspect_ratio: "16:9",
      episodes: [],
      characters: {},
      video_backend: "gemini-aistudio/gemini-omni-1.2-flash",
    },
  });
  vi.mocked(API.getSystemConfig).mockResolvedValue({
    settings: {
      default_video_backend: "gemini-aistudio/gemini-omni-1.2-flash",
      default_image_backend: "",
      video_generate_audio: false,
      video_poll_timeout_seconds: 3600,
    },
    options: {
      image_backends: [],
      video_backends: ["gemini-aistudio/gemini-omni-1.2-flash"],
      text_backends: [],
      provider_names: { "gemini-aistudio": "AI Studio" },
      model_names: { "gemini-aistudio/gemini-omni-1.2-flash": "Gemini Omni 1.2 Flash" },
    },
  });
  vi.spyOn(API, "getVideoCapabilities").mockResolvedValue({
    provider_id: "gemini-aistudio",
    model: "gemini-omni-1.2-flash",
    supported_durations: slots,
    max_duration: 15,
    max_reference_images: null,
    first_frame: true,
    last_frame: false,
    source: "registry",
    voice_consistency: "none",
    supports_reference_audio: false,
    supports_reference_audio_with_end_frame: false,
    duration_constraints: { resolution: "1080p", uses_reference_images: false, allowed: slots, excluded: {} },
  });
}

it("syncs a continuous range with typed values and clamps incomplete input only on commit", async () => {
  setupDuration(Array.from({ length: 13 }, (_, i) => i + 3));
  vi.spyOn(episodesApi, "estimateScriptTiming").mockResolvedValue({ draft: 8 });
  inspector();
  const slider = await screen.findByRole("slider", { name: "时长（秒）" });
  const number = screen.getByRole("spinbutton", { name: "时长（秒）" });
  expect(screen.getByText("3–15s")).toBeVisible();
  fireEvent.change(slider, { target: { value: "6" } });
  expect(number).toHaveValue(6);
  fireEvent.click(await screen.findByRole("button", { name: /延长至 8/ }));
  expect(slider).toHaveValue("8");
  expect(number).toHaveValue(8);
  number.focus();
  fireEvent.change(number, { target: { value: "1" } });
  expect(slider).toHaveValue("8");
  fireEvent.change(number, { target: { value: "12" } });
  expect(slider).toHaveValue("12");
  fireEvent.change(number, { target: { value: "99" } });
  fireEvent.keyDown(number, { key: "Enter" });
  expect(slider).toHaveValue("15");
  expect(number).toHaveValue(15);
  fireEvent.change(number, { target: { value: "-1" } });
  fireEvent.blur(number);
  expect(slider).toHaveValue("3");
  fireEvent.change(number, { target: { value: "" } });
  fireEvent.blur(number);
  expect(number).toHaveValue(3);
  fireEvent.click(screen.getByRole("button", { name: "放弃" }));
  expect(number).toHaveValue(null);
});

it("uses a compact select dropdown for a non-contiguous duration list", async () => {
  setupDuration([3, 5, 8, 10, 15]);
  inspector();
  const trigger = await screen.findByRole("combobox", { name: "时长（秒）" });
  expect(trigger).toBeVisible();
  expect(screen.queryByRole("spinbutton", { name: "时长（秒）" })).not.toBeInTheDocument();
});

it("switches inline editing from video to storyboard when the image is missing or becomes stale without a diff", async () => {
  const { update } = inspector(withPreview, target.id);
  expect(screen.getByRole("button", { name: /重新生成视频/ })).toBeVisible();
  update({ ...read, shots: [{ ...withPreview.shots[0], image: null }] });
  expect(screen.getByRole("button", { name: /生成分镜图/ })).toBeVisible();
  update({ ...read, shots: [{ ...withPreview.shots[0], status: {
    storyboard_status: "stale", video_status: "current", storyboard_version_count: 1, video_version_count: 1,
    kept_from_older_prompt: false, storyboard_stale_diff: null,
  } }] });
  expect(await screen.findByRole("button", { name: /更新分镜图/ })).toBeVisible();
  expect(screen.queryByRole("button", { name: /重新生成视频/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "沿用旧图" })).not.toBeInTheDocument();
});

it("直接选择其他镜头的分镜图作为尾帧，构图参考只随分镜生成请求送出", async () => {
  useProjectsStore.setState({currentProjectName:target.project});
  vi.spyOn(useProjectsStore.getState(),"refreshProject").mockResolvedValue("success");
  const image = {read_only:true,source_category:"storyboard",media_type:"image",resource_type:"storyboards",
    resource_id:"E1S02",name:"E1S02",current:true,version:2,relative_path:"storyboards/scene_E1S02.png"} as const;
  vi.spyOn(materialsApi,"sources").mockResolvedValue({items:[image],total:1,limit:50,offset:0});
  vi.spyOn(materialsApi,"list").mockResolvedValue({items:[],total:0,limit:50,offset:0});
  const save = vi.spyOn(materialsApi,"saveFromTarget").mockResolvedValue({id:"mat_ref",name:"样张",relative_path:"materials/ref.png",media_type:"image"} as Awaited<ReturnType<typeof materialsApi.saveFromTarget>>);
  const end = vi.spyOn(materialsApi,"selectEnd").mockResolvedValue({});
  inspector();
  async function choose(label:string) {
    fireEvent.click(screen.getByRole("button",{name:label}));
    fireEvent.click(await screen.findByRole("button",{name:/项目已有/}));
    fireEvent.click(await screen.findByRole("button",{name:/E1S02.*分镜图/}));
  }
  await choose("选择尾帧");
  await waitFor(()=>expect(end).toHaveBeenCalledWith("demo",target.id,read.file,image.relative_path));
  expect(save).not.toHaveBeenCalled();
  await waitFor(()=>expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "添加参考图" }));
  await choose("素材图");
  vi.mocked(API.estimateGeneration).mockRejectedValue(new Error("参考图超出模型限制"));
  fireEvent.click(screen.getByRole("button",{name:"选择 · 1"}));
  await waitFor(()=>expect(API.estimateGeneration).toHaveBeenCalledWith("demo",expect.objectContaining({
    action:"storyboard",unit_ids:[target.id],extra_ref_material_ids:["mat_ref"],
  }),expect.anything()));
  expect(await screen.findByText(/参考图超出模型限制/)).toBeVisible();
  const references = within(screen.getByRole("region", { name: "参考图" }));
  expect(references.getByText("样张")).toBeVisible();
  expect(references.getByRole("img", { name: "样张" })).toHaveAttribute("src", expect.stringContaining("materials/ref.png"));
  fireEvent.click(references.getByRole("button", { name: "移除参考图 · 样张" }));
  expect(references.queryByText("样张")).not.toBeInTheDocument();
  expect(useShotDrafts.getState().drafts).toEqual({});
  expect(screen.getByRole("combobox",{name:"分镜图提示词"})).toHaveTextContent(original.image_prompt);
});

it("剪辑页分段镜头粘贴对白时仅保留文字", () => {
  inspector({ ...read, shots: [{ ...read.shots[0], image: "a.png" }] }, target.id);
  fireEvent.paste(screen.getByRole("textbox", { name: "视频提示词" }), {
    clipboardData: { getData: (type: string) => type === "text/plain" ? '<say who="演员">你好</say>' : "" },
  });
  expect(useShotDrafts.getState().drafts[shotDraftKey(target)]?.patch.video_prompt).toBe("你好");
});

it.each([
  { resource: "storyboard", requested: 8 },
  { resource: "video", requested: 4 },
  { resource: "reference_video", requested: 4 },
] as const)("quotes and submits $requested candidates for $resource and resets only after acceptance", async ({ resource, requested }) => {
  useProjectsStore.setState({ currentProjectName: target.project });
  vi.mocked(API.estimateGeneration).mockResolvedValue({
    targets: [{ unit_id: target.id }], skipped: [], estimated_cost: { USD: 1 }, unpriced_count: 0,
  });
  const pending = createDeferred<Awaited<ReturnType<typeof API.submitGeneration>>>();
  const submit = vi.spyOn(API, "submitGeneration").mockReturnValueOnce(pending.promise).mockResolvedValueOnce({ generation_batch: {
    batch_id: "batch", project: target.project, done: false, skipped: [],
    members: [{ unit_id: target.id, task_id: "1", task_type: resource, task: null, status: "queued", receipt: "submitted", deduped: false }],
  } });
  const kind = resource === "reference_video" ? "video_units" : "segments";
  const shot = { ...read.shots[0], image: resource === "storyboard" ? null : "a.png", reference: kind === "video_units" };
  await act(async () => {
    inspector({ ...read, kind, shots: [shot] }, target.id);
  });
  const user = userEvent.setup();
  const count = screen.getByRole("combobox", { name: "生成数量" });
  const unit = resource === "storyboard" ? "张" : "条";
  expect(count).toHaveTextContent("1 " + unit);
  await user.click(count);
  const selected = requested + " " + unit;
  const options = within(await screen.findByRole("listbox"));
  expect(options.queryByRole("option", { name: "9 " + unit })).not.toBeInTheDocument();
  await user.click(options.getByRole("option", { name: selected }));
  const button = await screen.findByRole("button", { name: resource === "storyboard" ? /生成分镜图 · .*1.00/ : /生成 4 条视频 · .*1.00/ });
  expect(button).toBeEnabled();
  const selection = {
    count: requested, action: resource === "storyboard" ? "storyboard" : "video", scope: "single", unit_ids: [target.id],
  };
  expect(API.estimateGeneration).toHaveBeenCalledWith("demo", expect.objectContaining(selection), expect.anything());
  vi.useFakeTimers();
  fireEvent.click(button);
  expect(submit).toHaveBeenNthCalledWith(1, "demo", expect.objectContaining(selection));
  expect(count).toHaveTextContent(selected);
  await act(async () => pending.reject(new Error("未接受")));
  await act(() => vi.runOnlyPendingTimersAsync());
  expect(button).toBeEnabled();
  expect(count).toHaveTextContent(selected);
  await act(async () => { fireEvent.click(button); });
  expect(submit).toHaveBeenNthCalledWith(2, "demo", expect.objectContaining(selection));
  expect(count).toHaveTextContent("1 " + unit);
});

it("分镜图过期时仅在行内编辑器显示评分，视频可用后仍能看到视频评分", () => {
  catalogWithoutDefaults();
  const shot = { ...read.shots[0], image: "board.png", video: "clip.mp4" };
  const view = (current: typeof read.shots[number], inlineId?: string) =>
    <StudioContext.Provider value={context}>
      <ShotReadContext.Provider value={{ ...read, shots: [current] }}><ShotInspector inlineId={inlineId} /></ShotReadContext.Provider>
    </StudioContext.Provider>;
  const { rerender } = render(view({ ...shot, flags: [
    { resource_type: "videos", version: 2, evaluation_state: "pending" },
    { resource_type: "storyboards", version: 1, score: 31, confidence: 1, auto_selected: false },
  ] }));
  expect(screen.getByLabelText("分镜图提示词")).toBeVisible();
  expect(screen.getByRole("textbox", { name: "视频提示词" })).toBeVisible();
  expect(screen.queryByText(/31分|评估中…/)).not.toBeInTheDocument();

  const board = { resource_type: "storyboards", version: 1, evaluation_state: "pending" } as const;
  const stale = {
    storyboard_status: "stale", video_status: "current", storyboard_version_count: 1, video_version_count: 2,
    kept_from_older_prompt: false, storyboard_stale_diff: null,
  } as const;
  rerender(view({ ...shot, video: null, status: stale, flags: [board] }, target.id));
  expect(screen.getByText("分镜图 评估中…")).toBeVisible();
  rerender(view({ ...shot, status: stale, flags: [board, scoredVideo] }, target.id));
  expect(screen.getByText("视频 64分")).toBeVisible();
});

it("updates the mixed-speech warning when editing the dedicated reference-video voiceover", () => {
  useProjectsStore.setState({
    currentProjectName: target.project,
    currentProjectData: {
      title: "Demo",
      content_mode: "drama",
      generation_mode: "reference_video",
      style: "",
      episodes: [],
      characters: { 林晓: { description: "女主" } },
    },
  });
  const refRead: EpisodeScriptRead = {
    kind: "video_units",
    file: "episode_1.json",
    revision: 3,
    status: "ready",
    shots: [
      shotFacts(
        { unit_id: target.id, text: '@[林晓]转身，<say who="林晓">快走！</say>', voiceover: "", duration_seconds: 5 },
        "video_units",
      ),
    ],
  };
  inspector(refRead);

  expect(screen.queryByTestId("mixed-speech-alert")).not.toBeInTheDocument();
  const voBox = screen.getByRole("textbox", { name: "画外音" });
  fireEvent.change(voBox, { target: { value: "夜色渐沉。" } });
  expect(screen.getByTestId("mixed-speech-alert")).toBeVisible();

  fireEvent.change(voBox, { target: { value: "" } });
  expect(screen.queryByTestId("mixed-speech-alert")).not.toBeInTheDocument();
});

it("warns on storyboard drama shots when inline <say> dialogue and dedicated voiceover coexist", () => {
  useProjectsStore.setState({
    currentProjectName: target.project,
    currentProjectData: {
      title: "Demo",
      content_mode: "drama",
      generation_mode: "storyboard",
      style: "",
      episodes: [],
      characters: { 林晓: { description: "女主" } },
    },
  });
  const dramaRead: EpisodeScriptRead = {
    kind: "scenes",
    file: "episode_1.json",
    revision: 3,
    status: "ready",
    shots: [
      shotFacts(
        {
          scene_id: target.id,
          scene_description: "雨夜走廊",
          image_prompt: "中景",
          video_prompt: '推近 <say who="林晓">谁在那里？</say>',
          voiceover: "夜色渐沉。",
        },
        "scenes",
      ),
    ],
  };
  inspector(dramaRead);

  expect(screen.getByTestId("mixed-speech-alert")).toBeVisible();
  expect(screen.queryByRole("button", { name: /旁白配音/ })).not.toBeInTheDocument();
  expect(screen.getByTestId("say-speaker-badge")).toHaveTextContent("林晓");
  expect(screen.getByRole("textbox", { name: "画外音" })).toHaveValue("夜色渐沉。");
});

it("saves empty string when clearing persisted voiceover", async () => {
  const user = userEvent.setup();
  const submit = vi.spyOn(episodesApi, "editScriptBatch").mockResolvedValue({
    success: true,
    revision: 4,
    before_revision: 3,
    affected_ids: [target.id],
    script: "episode_1.json",
    episode: 1,
    problems: [],
  });
  useProjectsStore.setState({
    currentProjectName: target.project,
    currentProjectData: {
      title: "Demo",
      content_mode: "drama",
      generation_mode: "reference_video",
      style: "",
      episodes: [],
      characters: {},
    },
  });
  const refRead: EpisodeScriptRead = {
    kind: "video_units",
    file: "episode_1.json",
    revision: 3,
    status: "ready",
    shots: [
      shotFacts(
        { unit_id: target.id, text: "远景列车驶离", voiceover: "旧旁白", duration_seconds: 5 },
        "video_units",
      ),
    ],
  };
  inspector(refRead);
  const voBox = screen.getByRole("textbox", { name: "画外音" });
  expect(voBox).toHaveValue("旧旁白");
  await user.clear(voBox);
  await user.click(screen.getByRole("button", { name: "保存" }));
  await waitFor(() =>
    expect(submit).toHaveBeenCalledWith(
      target.project,
      expect.objectContaining({
        operations: [{ op: "update", id: target.id, fields: { voiceover: "" } }],
      }),
    ),
  );
});

const voicedProject = {
  title: "Demo", content_mode: "drama", style: "", characters: {},
  narration_delivery: "use_tts", audio_backend: "provider/model", narration_voice: "Alice",
} as const;

it("只提交已保存的画外音，提交中、排队和运行时都不能重复生成", async () => {
  useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: { ...voicedProject, episodes: [] } });
  const request = vi.spyOn(API, "request").mockResolvedValue({ task_id: "tts-1", deduped: false });
  const scene = { scene_id: target.id, voiceover: "夜色渐沉。" };
  inspector({ ...read, kind: "scenes", shots: [shotFacts(scene, "scenes")] });
  const card = screen.getByRole("region", { name: "旁白配音" });
  expect(screen.getByRole("region", { name: "视频" })).not.toContainElement(card);
  const input = within(card).getByRole("textbox", { name: "画外音" });
  fireEvent.change(input, { target: { value: "天亮了。" } });
  const button = screen.getByRole("button", { name: "生成旁白配音" });
  expect(button).toBeDisabled();
  expect(screen.getByText("保存改动后再生成")).toBeVisible();
  fireEvent.change(input, { target: { value: scene.voiceover } });
  fireEvent.click(button);
  expect(button).toBeDisabled();
  expect(request).toHaveBeenCalledWith("/projects/demo/generate/tts/E1S01", {
    method: "POST", body: JSON.stringify({ script_file: "episode_1.json" }),
  });
  for (const status of ["queued", "running"] as const) {
    const task = makeTask({ project_name: "demo", resource_id: target.id, task_id: "tts-1", task_type: "tts", media_type: "audio", status });
    await act(async () => seedTasks([task]));
    expect(screen.getByRole("button", { name: status === "queued" ? "旁白配音排队中" : "正在生成旁白配音" })).toBeDisabled();
  }
});

it("只试听可复用的旁白音频，使用全局模型和音色重新生成", async () => {
  catalogWithoutDefaults();
  vi.mocked(API.getSystemConfig).mockResolvedValue({
    settings: { default_image_backend: "", default_video_backend: "", default_audio_backend: "provider/model", narration_voice: "Alice", video_generate_audio: true, video_poll_timeout_seconds: 60 },
    options: { image_backends: [], video_backends: [], text_backends: [] },
  });
  useProjectsStore.setState({
    currentProjectData: { ...voicedProject, episodes: [], audio_backend: null, narration_voice: null },
    assetFingerprints: { "audio/E1S01.wav": 37 },
  });
  const generate = vi.spyOn(API, "generateTts").mockResolvedValue({ task_id: "tts", deduped: false });
  vi.mocked(API.estimateGeneration).mockImplementation(async (_, request) => ({
    targets: [], estimated_cost: null, unpriced_count: 0,
    skipped: request.action === "narration_audio" ? [{ unit_id: target.id, reason: "reuse" }] : [],
  }));
  const unit = { unit_id: target.id, text: "远景", voiceover: "列车驶离。", generated_assets: { narration_audio: "audio/E1S01.wav" } };
  inspector({ ...read, kind: "video_units", shots: [shotFacts(unit, "video_units")] });
  const card = screen.getByRole("region", { name: "旁白配音" });
  expect(within(card).getByRole("textbox", { name: "画外音" })).toHaveValue("列车驶离。");
  await within(card).findByRole("button", { name: "播放" });
  const audio = card.querySelector("audio");
  expect(audio).not.toHaveAttribute("controls");
  expect(audio).toHaveAttribute("preload", "metadata");
  expect(audio).toHaveAttribute("src", expect.stringMatching(/\/files\/demo\/audio\/E1S01.wav\?v=37$/));
  fireEvent.click(screen.getByRole("button", { name: "重新生成配音" }));
  expect(generate).toHaveBeenCalledWith("demo", "episode_1.json", target.id);
});

it("后期配音项目可试听已有音频", () => {
  useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: { ...voicedProject, episodes: [], narration_delivery: "post_production" } });
  useProjectsStore.setState({ assetFingerprints: { "audio/old.wav": 12 } });
  inspector({ ...read, shots: [shotFacts({ ...original, generated_assets: { narration_audio: "audio/old.wav" } }, "segments")] });
  const card = screen.getByRole("region", { name: "旁白配音" });
  expect(card.querySelector("audio")).toHaveAttribute("src", expect.stringContaining("audio/old.wav?v=12"));
  expect(within(card).queryByRole("button", { name: /生成/ })).not.toBeInTheDocument();
});

it("后期配音没有音频时解释交付方式，设置入口直达配音页", () => {
  useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: { ...voicedProject, episodes: [], narration_delivery: "post_production" } });
  inspector();
  expect(screen.getByText(/当前使用后期配音/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "配音设置" }));
  expect(context.go).toHaveBeenCalledWith(expect.objectContaining({ view: "settings", settingsTab: "voice" }));
  expect(screen.queryByRole("button", { name: "生成旁白配音" })).not.toBeInTheDocument();
});


it("画外音为空时只显示输入框，有文案但缺音色时提示配置", () => {
  useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: { ...voicedProject, episodes: [], narration_voice: "" } });
  inspector({ ...read, kind: "scenes", shots: [shotFacts({ scene_id: target.id }, "scenes")] });
  const card = within(screen.getByRole("region", { name: "旁白配音" }));
  expect(card.queryByRole("button")).not.toBeInTheDocument();
  fireEvent.change(card.getByRole("textbox", { name: "画外音" }), { target: { value: "夜幕降临。" } });
  expect(card.getByText("需先配置配音模型和音色")).toBeVisible();
  expect(card.getByRole("button", { name: "去配音设置" })).toBeEnabled();
});

function draftWorkspace(status: VideoDraftStatus, trigger: "flag" | "resolution" = "resolution") {
  const flag = trigger === "flag";
  const provider = flag ? "ark" : "kling";
  const model = flag ? "seedance-2.5" : "kling-4.5-preview";
  const backend = provider + "/" + model;
  catalogWithoutDefaults([], [backend]);
  vi.spyOn(API, "getProviders").mockResolvedValue({ providers: [{
    id: provider, models: { [model]: { resolutions: flag ? ["480p", "720p", "1080p", "4k"] : ["480p", "1080p"] } },
  } as unknown as ProviderInfo] });
  vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });
  useProjectsStore.setState({
    currentProjectName: "demo",
    currentProjectData: {
      title: "Demo",
      style: "",
      characters: {},
      episodes: [],
      content_mode: "drama",
      video_backend: backend,
      model_settings: { [backend]: { resolution: flag ? "1080p" : "480p" } },
    },
  });
  vi.spyOn(API, "getVideoCapabilities").mockResolvedValue({
    provider_id: provider,
    model,
    supported_durations: [5, 10],
    max_duration: 10,
    max_reference_images: null,
    first_frame: true,
    last_frame: true,
    source: "registry",
    voice_consistency: "none",
    supports_reference_audio: false,
    supports_reference_audio_with_end_frame: false,
    duration_constraints: { resolution: "1080p", uses_reference_images: false, allowed: [5, 10], excluded: {} },
    draft: {
      supported: true,
      can_upgrade: true,
      trigger,
      draft_resolutions: ["480p"],
      upgrade_resolutions: flag ? ["1080p", "4k"] : ["1080p"],
      ttl_hours: 336,
    },
  });
  const estimate = vi.spyOn(API, "estimateGeneration").mockImplementation(async (_, req) => {
    if (req.action === "video_upgrade") {
      return {
        targets: [{ unit_id: req.unit_ids![0], source_version: 1, target_resolution: req.resolution ?? "1080p" }],
        skipped: [],
        estimated_cost: { CNY: 3.5 },
        unpriced_count: 0,
      };
    }
    return {
      targets: [{ unit_id: target.id }],
      skipped: [],
      estimated_cost: { CNY: req.draft ? 1 : 4.5 },
      unpriced_count: 0,
    };
  });
  const submit = vi.spyOn(API, "submitGeneration").mockResolvedValue({
    generation_batch: {
      project: "demo",
      batch_id: "b-draft-up",
      done: false,
      skipped: [],
      members: [
        {
          unit_id: target.id,
          task_id: "t-up",
          task_type: "video",
          status: "queued",
          task: null,
          receipt: "submitted",
          deduped: false,
        },
      ],
    },
  });
  const draftShot = {
    ...shotFacts(
      { ...original, generated_assets: { storyboard_image: "storyboards/E1S01.png", video_clip: "videos/E1S01.mp4" } },
      "segments",
    ),
    status: {
      storyboard_status: "current" as const,
      video_status: "current" as const,
      storyboard_version_count: 1,
      video_version_count: 3,
      kept_from_older_prompt: false,
      storyboard_stale_diff: null,
      current_video_role: "draft" as const,
      current_video_draft_status: status,
      current_video_draft_expires_at: new Date(Date.now() + 18 * 3600_000).toISOString(),
      current_video_draft_resolution: "480p",
      current_video_draft_upgrade_resolutions: flag ? ["1080p", "4k"] : ["1080p"],
    },
  };
  const script = { ...read, shots: [draftShot, { ...draftShot, id: "E1S02" }] };
  return { script, estimate, submit };
}

it("样片转正片时保留创作字段，切镜重置意图，修改后退出转正片，提交沿用报价版本", async () => {
  const { script, estimate, submit } = draftWorkspace("upgradable");
  const { update } = inspector(script);
  const video = within(screen.getByRole("region", { name: "视频" }));
  const prompt = video.getByLabelText("视频提示词");
  expect(prompt).toBeVisible();
  expect(video.getByText("时长")).toBeVisible();
  expect(video.getByRole("button", { name: "选择尾帧" })).toBeVisible();
  const tabs = within(video.getByRole("group", { name: "视频生成方式" })).getAllByRole("button");
  expect(tabs.map(b => b.textContent)).toEqual(["转为正片", "生成样片", "生成正片"]);
  expect(tabs[0]).toHaveAttribute("aria-pressed", "true");
  expect(video.getByText("1080p")).toBeVisible();
  expect(video.queryByLabelText("目标分辨率")).not.toBeInTheDocument();
  expect(await video.findByRole("button", { name: /转为 1080p 正片 · .*3.50/ })).toBeEnabled();
  expect(estimate.mock.calls.some(([, req]) => req.action === "video")).toBe(false);
  fireEvent.click(tabs[1]);
  expect(video.getByLabelText("视频提示词")).toBe(prompt);
  expect(video.queryByRole("button", { name: /转为 1080p/ })).not.toBeInTheDocument();
  expect(await video.findByRole("button", { name: /重新生成样片 · .*1.00/ })).toBeEnabled();
  update(script, "E1S02");
  const intent = within(screen.getByRole("group", { name: "视频生成方式" }));
  const upgrade = intent.getByRole("button", { name: "转为正片" });
  expect(upgrade).toHaveAttribute("aria-pressed", "true");
  await replacePrompt(screen.getByLabelText("分镜图提示词"), "改稿");
  expect(upgrade).toBeDisabled();
  expect(intent.getByRole("button", { name: "生成样片" })).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByRole("button", { name: "重新生成样片" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "放弃" }));
  expect(upgrade).toBeEnabled();
  update(script);
  fireEvent.click(await screen.findByRole("button", { name: /转为 1080p 正片 · .*3.50/ }));
  expect(submit).toHaveBeenCalledWith("demo", {
    scope: "single", action: "video_upgrade", episode_id: 1, unit_ids: [target.id],
    source_versions: { [target.id]: 1 }, resolution: "1080p",
  });
});

it("临期参考视频只对所选转正片目标报价", async () => {
  const { script, estimate } = draftWorkspace("expiring_soon", "flag");
  inspector({ ...script, kind: "video_units", shots: [{ ...script.shots[0], reference: true }] });
  expect(screen.getByText(/剩余 18 小时 可转为正片/)).toBeVisible();
  expect(screen.getByText("时长")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "4K" }));
  expect(await screen.findByRole("button", { name: /转为 4K 正片 · .*3.50/ })).toBeEnabled();
  expect(estimate).toHaveBeenLastCalledWith("demo",
    expect.objectContaining({ action: "video_upgrade", resolution: "4k" }), expect.anything());
  fireEvent.click(screen.getByRole("button", { name: "生成正片" }));
  expect(await screen.findByRole("button", { name: /生成正片 · .*4.50/ })).toBeEnabled();
  expect(screen.queryByLabelText("目标分辨率")).not.toBeInTheDocument();
  expect(screen.queryByText(/剩余 18 小时 可转为正片/)).not.toBeInTheDocument();
});

it("Kling 将 480p 留给样片，正片固定 1080p，切镜记住样片偏好", async () => {
  const { script, estimate } = draftWorkspace("upgradable");
  const plain = { ...script, shots: script.shots.map(shot => ({ ...shot, status: undefined })) };
  const { update } = inspector(plain);
  const tabs = within(await screen.findByRole("group", { name: "视频生成方式" })).getAllByRole("button");
  expect(tabs.map(b => b.textContent)).toEqual(["样片 480p", "正片"]);
  expect(tabs[1]).toHaveAttribute("aria-pressed", "true");
  await waitFor(() => expect(estimate).toHaveBeenCalledWith("demo",
    expect.objectContaining({ action: "video", resolution: "1080p" }), expect.anything()));
  const user = userEvent.setup();
  const video = within(screen.getByRole("region", { name: "视频" }));
  fireEvent.click(video.getByRole("button", { name: /kling.*1080p/ }));
  expect(await screen.findByText("1080p")).toBeVisible();
  expect(screen.queryByRole("combobox", { name: "分辨率" })).not.toBeInTheDocument();
  await user.keyboard("{Escape}");
  await act(async () => { fireEvent.click(tabs[0]); });
  expect(video.getByText(/样片固定 480p，生成后 14 天内/)).toBeVisible();
  expect(window.localStorage.getItem("arcreel.video_draft_mode")).toBe("draft");
  expect(estimate).toHaveBeenCalledWith("demo",
    expect.objectContaining({ action: "video", unit_ids: [target.id], draft: true, resolution: "480p" }), expect.anything());
  update(plain, "E1S02");
  expect(screen.getByRole("button", { name: /重新生成样片/ })).toBeVisible();
});

it("Seedance 正片支持 480p，样片锁定 480p 并保留正片分辨率", async () => {
  const user = userEvent.setup();
  const { script, estimate } = draftWorkspace("upgradable", "flag");
  const shot = script.shots[0];
  inspector({ ...script, shots: [{ ...shot, status: undefined, row: { ...shot.row, video_resolution: "720p" } }] });
  await user.click(await screen.findByRole("button", { name: /seedance.*720p/ }));
  await user.click(await screen.findByRole("combobox", { name: "分辨率" }));
  expect(await screen.findByRole("option", { name: "沿用项目默认 · 1080p" })).toBeVisible();
  expect(screen.getByRole("option", { name: "480p" })).toBeVisible();
  await user.keyboard("{Escape}{Escape}");
  fireEvent.click(screen.getByRole("button", { name: "样片 480p" }));
  fireEvent.click(screen.getByRole("button", { name: /seedance.*480p/ }));
  expect(await screen.findByText("固定 480p")).toBeVisible();
  expect(screen.queryByRole("button", { name: "恢复项目默认" })).not.toBeInTheDocument();
  await waitFor(() => expect(estimate).toHaveBeenCalledWith("demo", expect.objectContaining({ action: "video", draft: true }), expect.anything()));
  await user.keyboard("{Escape}");
  fireEvent.click(screen.getByRole("button", { name: "正片" }));
  expect(screen.getByRole("button", { name: /seedance.*720p/ })).toBeVisible();
  expect(window.localStorage.getItem("arcreel.video_draft_mode")).toBe("final");
  expect(useShotDrafts.getState().drafts[shotDraftKey(target)]).toBeUndefined();
});

it("过期样片直接进入表单，改用正片只切换偏好并聚焦按钮", async () => {
  window.localStorage.setItem("arcreel.video_draft_mode", "draft");
  const { script, estimate, submit } = draftWorkspace("expired");
  inspector(script);
  expect(screen.getByText("样片已过期")).toBeVisible();
  expect(screen.getByLabelText("视频提示词")).toBeVisible();
  expect(await screen.findByRole("button", { name: /重新生成样片/ })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "切到正片" }));
  await waitFor(() => expect(screen.getByRole("button", { name: /生成正片 ·/ })).toHaveFocus());
  expect(window.localStorage.getItem("arcreel.video_draft_mode")).toBe("final");
  expect(estimate.mock.calls.some(([, req]) => req.action === "video_upgrade")).toBe(false);
  expect(submit).not.toHaveBeenCalled();
});

it("通道不匹配提供模型设置入口，失效提示与已转正片来源随版本更新", async () => {
  const { script } = draftWorkspace("incompatible");
  const { update } = inspector(script);
  fireEvent.click(screen.getByRole("button", { name: "项目设置" }));
  expect(context.go).toHaveBeenCalledWith(expect.objectContaining({ view: "settings", settingsTab: "models" }));
  const shot = script.shots[0];
  update({ ...script, shots: [{ ...shot, status: { ...shot.status, current_video_draft_status: "invalidated" } }] });
  expect(screen.getByText("样片已失效")).toBeVisible();
  update({ ...script, shots: [{ ...shot, status: { ...shot.status, current_video_role: "final", current_video_upgraded_from_version: 1 } }] });
  expect(screen.getByText("正片 · 来自 v1")).toBeVisible();
});

it("分镜图未定价时按钮仅显示动作，规格弹层显示计费提示并支持恢复项目默认", async () => {
  const user = userEvent.setup();
  catalogWithoutDefaults(["p/image"]);
  vi.spyOn(API, "getProviders").mockResolvedValue({ providers: [{
    id: "p", models: { image: { resolutions: ["2K", "4K"] } },
  } as unknown as ProviderInfo] });
  vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });
  vi.mocked(API.estimateGeneration).mockResolvedValue({
    targets: [{ unit_id: target.id }], estimated_cost: null, unpriced_count: 1, skipped: [],
  });
  const project = { ...voicedProject, episodes: [], image_provider_t2i: "p/image",
    model_settings: { "p/image": { resolution: "2K" } } };
  useProjectsStore.setState({ currentProjectData: project });
  const edit = vi.spyOn(episodesApi, "editScriptBatch").mockResolvedValue({
    success: true, revision: 4, before_revision: 3, affected_ids: [target.id], script: read.file!, episode: 1, problems: [],
  });
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  const { update } = inspector({ ...read, shots: [shotFacts({ ...original, image_model: "p/image", image_resolution: "4K" }, "segments")] });
  const action = screen.getByRole("button", { name: "生成分镜图" });
  await waitFor(() => expect(action).toBeEnabled());
  expect(action).toHaveTextContent(/^生成分镜图$/);
  await user.click(await screen.findByRole("button", { name: "image · 4K · 16:9" }));
  expect(await screen.findByText("暂无单价，按实际用量计费")).toBeVisible();
  expect(screen.getByRole("combobox", { name: "分辨率" })).toHaveTextContent("4K");
  await user.click(screen.getByRole("button", { name: "恢复项目默认" }));
  expect(edit).toHaveBeenCalledWith("demo", expect.objectContaining({
    operations: [{ op: "update", id: target.id, fields: { image_model: null, image_resolution: null } }],
  }));
  update({ ...read, revision: 4 });
  await user.click(await screen.findByRole("button", { name: "image · 2K · 16:9" }));
  expect(screen.queryByRole("button", { name: "恢复项目默认" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /16:9 · 项目设置/ }));
  expect(context.go).toHaveBeenCalledWith(expect.objectContaining({ view: "settings", settingsTab: "models" }));
});

it("按脚本顺序引用上一镜，跨集换镜后显示缺图并能清除", async () => {
  const user = userEvent.setup();
  catalogWithoutDefaults();
  useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: {
    title: "Demo", content_mode: "narration", style: "", characters: {},
    episodes: [
      { episode: 1, title: "雨夜", script_file: "episode_1.json" },
      { episode: 2, title: "未写稿", script_file: "episode_2.json", script_status: "none" },
      { episode: 3, title: "清晨", script_file: "episode_3.json" },
    ],
  } });
  const getScript = vi.spyOn(API, "getScript").mockResolvedValue({ revision: 1, script: {
    episode: 3, title: "清晨", content_mode: "narration", novel: { title: "", chapter: "" },
    segments: [{ episode: 3, segment_id: "E3S01", novel_text: "天亮", characters_in_segment: [],
      duration_seconds: 4, image_prompt: "晨光", video_prompt: null }],
  } });
  const view = inspector();
  const previous = () => screen.queryByRole("button", { name: "上一镜" });
  expect(previous()).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "添加参考图" }));
  await user.click(screen.getByRole("button", { name: "镜头" }));
  expect(screen.queryByRole("button", { name: /引用上一镜/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /E1S01.*旧文/ })).not.toBeInTheDocument();
  await user.keyboard("{Escape}");
  view.update({ ...read, shots: [{ ...read.shots[0], image: "previous.png" }, read.shots[1]] }, "E1S02");
  await user.click(screen.getByRole("button", { name: "上一镜" }));
  expect(previous()).not.toBeInTheDocument();
  const chip = screen.getByRole("button", { name: "连戏 · E1S01" });
  expect(screen.getByRole("img", { name: "连戏 · E1S01" })).toHaveAttribute("src", expect.stringContaining("previous.png"));
  await user.click(chip);
  expect(screen.getByRole("button", { name: "镜头", pressed: true })).toBeVisible();
  expect(screen.getByRole("button", { name: /E1S01.*旧文/ })).toBeVisible();
  await user.click(screen.getByRole("combobox", { name: "分集" }));
  await user.click(await screen.findByRole("option", { name: /清晨/ }));
  await user.click(await screen.findByRole("button", { name: /E3S01.*天亮/ }));
  const crossEpisode = screen.getByRole("button", { name: "连戏 · 第 3 集 · E3S01" });
  expect(getScript).toHaveBeenCalledWith("demo", "episode_3.json", expect.objectContaining({ speculative: true }));
  expect(await screen.findByText("引用镜头尚无分镜图")).toHaveAttribute("role", "status");
  await user.click(crossEpisode);
  expect(screen.getByRole("combobox", { name: "分集" })).toHaveTextContent(/清晨/);
  await user.click(screen.getByRole("combobox", { name: "分集" }));
  await user.click(await screen.findByRole("option", { name: /未写稿/ }));
  expect(screen.getByText("本集没有其他可选镜头")).toBeVisible();
  expect(screen.getByText("引用镜头尚无分镜图")).toBeVisible();
  expect(getScript).not.toHaveBeenCalledWith("demo", "episode_2.json", expect.anything());
  await user.keyboard("{Escape}");
  await user.click(screen.getByRole("button", { name: "清除镜头引用" }));
  expect(crossEpisode).not.toBeInTheDocument();
  expect(previous()).toBeVisible();
  expect(screen.queryByText("引用镜头尚无分镜图")).not.toBeInTheDocument();
});

it("剪辑页可以从添加参考图的镜头页直接引用脚本中的上一镜", async () => {
  const user = userEvent.setup();
  catalogWithoutDefaults();
  inspector({ ...read, shots: [shotFacts({ segment_id: "E1S09" }, "segments"), read.shots[0]] }, target.id);
  await user.click(screen.getByRole("button", { name: "添加参考图" }));
  await user.click(screen.getByRole("button", { name: "镜头" }));
  await user.click(screen.getByRole("button", { name: "引用上一镜 E1S09" }));
  expect(screen.getByRole("button", { name: "连戏 · E1S09" })).toBeVisible();
  expect(useShotDrafts.getState().drafts[shotDraftKey(target)]?.patch.shot_reference).toEqual({ episode: 1, shot_id: "E1S09" });
});

it("镜头已删除时仍可从参考图中清除已保存的连戏引用", async () => {
  inspector({ ...read, shots: [shotFacts({ ...original, shot_reference: { episode: 1, shot_id: "E1S99" } }, "segments")] });
  expect(screen.getByText("引用的镜头不存在，请更换或清除引用")).toHaveAttribute("role", "status");
  fireEvent.click(screen.getByRole("button", { name: "清除镜头引用" }));
  expect(useShotDrafts.getState().drafts[shotDraftKey(target)]?.patch.shot_reference).toBeNull();
});

const viewProject = {
  title: "Demo", content_mode: "narration" as const, style: "", episodes: [],
  characters: { 林夏: { description: "", character_sheet: "primary.png", derivatives: {
    礼服: { description: "", character_sheet: "dress.png", views: { side: "side.png", back: "back.png" } },
  } } },
};

it("角色造型可叠选第二个角度，缺图时可直接前往该造型", async () => {
  const openFocus = vi.fn();
  const patch = vi.fn();
  useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: viewProject });
  render(<StudioContext.Provider value={{ ...context, openFocus }}>
    <ShotReadContext.Provider value={read}>
      <StoryboardImagePromptEditor file={read.file!} dirty={false} beforePreview={vi.fn()} id={target.id} kind="segments" value={{ characters_in_segment: ["林夏/礼服"], reference_views: { "林夏/礼服": ["side"] } }}
        patch={patch} disabled={false} extra={[]} setExtra={vi.fn()} />
    </ShotReadContext.Provider>
  </StudioContext.Provider>);
  expect(screen.getByRole("img", { name: "林夏 / 礼服" })).toHaveAttribute("src", expect.stringContaining("side.png"));
  const trigger = screen.getByTestId("shot-view-picker-trigger-林夏/礼服");
  fireEvent.click(trigger);
  expect(await screen.findByTestId("shot-view-option-closeup")).toBeDisabled();
  fireEvent.click(screen.getByTestId("shot-view-toggle-multi-back"));
  expect(patch).toHaveBeenCalledWith({ reference_views: { "林夏/礼服": ["side", "back"] } });
  fireEvent.click(trigger);
  fireEvent.click(await screen.findByRole("button", { name: "前往资产" }));
  expect(openFocus).toHaveBeenCalledWith({ kind: "asset", asset_type: "character", asset_id: "林夏/礼服" });
});

it("保存角度草稿，切回正面时清空最后一个覆盖项", async () => {
  useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: viewProject });
  const edit = vi.spyOn(episodesApi, "editScriptBatch").mockResolvedValue({
    success: true, revision: 4, before_revision: 3, affected_ids: [target.id], script: read.file!, episode: 1, problems: [],
  });
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  inspector({ ...read, shots: [shotFacts({ ...original, characters_in_segment: ["林夏/礼服"],
    reference_views: { "林夏/礼服": ["front", "back"] } }, "segments")] });
  fireEvent.click(screen.getByTestId("shot-view-picker-trigger-林夏/礼服"));
  expect(await screen.findByTestId("shot-view-option-back")).toHaveAttribute("aria-pressed", "true");
  expect(screen.queryByTestId("shot-view-toggle-multi-side")).not.toBeInTheDocument();
  fireEvent.click(screen.getByTestId("shot-view-option-front"));
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  await waitFor(() => expect(edit).toHaveBeenCalledWith("demo", expect.objectContaining({
    expected_revision: 3, operations: [{ op: "update", id: target.id, fields: { reference_views: null } }],
  })));
});

it("选择提及同步加入参考图，移除参考图同步清除正文胶囊，删光正文提及同步移出参考图且不误删手动参考", async () => {
  const user = userEvent.setup();
  useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: viewProject });
  inspector({ ...read, shots: [shotFacts({ ...original, characters_in_segment: ["林夏"], image_prompt: null }, "segments")] });
  const editor = screen.getByRole("combobox", { name: "分镜图提示词" });
  const patch = () => useShotDrafts.getState().drafts[shotDraftKey(target)]?.patch;
  await user.type(editor, "近景，@礼服");
  await user.click(await screen.findByRole("option", { name: /礼服/ }));
  expect(patch()).toEqual({ image_prompt: "近景，@[林夏/礼服] ", characters_in_segment: ["林夏", "林夏/礼服"] });
  const remove = () => screen.getByRole("button", { name: "移除参考图 · 林夏/礼服" });
  expect(remove()).toAppearBefore(editor);
  // Clicking × removes both the reference card and its mention pill from the prompt (baseline 林夏 stays intact)
  await user.click(remove());
  expect(patch()?.characters_in_segment).toBeUndefined();
  expect(patch()?.image_prompt).toBe("近景，");
  expect(screen.getByRole("button", { name: "移除参考图 · 林夏" })).toBeInTheDocument();
  expect(screen.queryByTestId("mention-pill-林夏/礼服")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "加入参考图" })).not.toBeInTheDocument();
  // Typing a mention and then deleting the last mention removes it while keeping manual non-mentioned 林夏
  await user.type(editor, "@礼服");
  await user.click(await screen.findByRole("option", { name: /礼服/ }));
  expect(patch()?.characters_in_segment).toEqual(["林夏", "林夏/礼服"]);
  await replacePrompt(editor, "近景，空镜");
  expect(patch()).toEqual({ image_prompt: "近景，空镜" });
  expect(screen.getByRole("button", { name: "移除参考图 · 林夏" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "移除参考图 · 林夏/礼服" })).not.toBeInTheDocument();
});

it("剪辑页粘贴已登记资产自动绑定、未知资产标红，历史未绑定提及可一键加入或转纯文本", async () => {
  useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: viewProject });
  inspector(read, target.id);
  const editor = screen.getByRole("combobox", { name: "分镜图提示词" });
  fireEvent.paste(editor, {
    clipboardData: { getData: (type: string) => type === "text/plain" ? "@[林夏/礼服]遇到@[旅人]" : "" },
  });
  expect(screen.getByTestId("mention-pill-林夏/礼服")).not.toHaveClass("text-warn");
  expect(screen.getByTestId("mention-pill-旅人")).toHaveClass("text-destructive");
  expect(screen.getByText(/未注册：@旅人/)).toBeVisible();
  expect(useShotDrafts.getState().drafts[shotDraftKey(target)]?.patch).toEqual({
    characters_in_segment: ["林夏/礼服"], image_prompt: "@[林夏/礼服]遇到@[旅人]旧画面",
  });
});

it("历史脚本中已存在的未绑定提及显示黄色提示并可一键加入参考图或转为纯文本", async () => {
  const user = userEvent.setup();
  useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: viewProject });
  inspector({ ...read, shots: [shotFacts({ ...original, characters_in_segment: [], image_prompt: "@[林夏/礼服] 回眸" }, "segments")] });
  expect(screen.getByTestId("mention-pill-林夏/礼服")).toHaveClass("text-warn");
  await user.click(screen.getByRole("button", { name: "加入参考图" }));
  expect(useShotDrafts.getState().drafts[shotDraftKey(target)]?.patch).toEqual({ characters_in_segment: ["林夏/礼服"] });
  expect(screen.getByTestId("mention-pill-林夏/礼服")).not.toHaveClass("text-warn");
});

it("分镜图预览先保存草稿，再按请求顺序展示临时构图素材", async () => {
  const beforePreview = vi.fn().mockResolvedValue(true);
  const preview = vi.spyOn(API, "previewPrompt").mockResolvedValue({
    item_id: target.id, content_mode: "narration", video: { text: null, unavailable: "pending", warnings: [] },
    storyboard_image: { text: "Reference_Images: 图1为补充参考图。", warnings: [], unavailable: null,
      references: [{ index: 1, label: "样张", logical_type: "material", material_id: "m1", path: "materials/ref.png" }] },
  });
  render(<StudioContext.Provider value={context}>
    <ShotReadContext.Provider value={read}>
      <StoryboardImagePromptEditor file={read.file!} dirty beforePreview={beforePreview} id={target.id} kind="segments"
        value={original} patch={vi.fn()} disabled={false} setExtra={vi.fn()}
        extra={[{ id: "m1", name: "样张", relative_path: "materials/ref.png" } as Awaited<ReturnType<typeof materialsApi.saveFromTarget>>]} />
    </ShotReadContext.Provider>
  </StudioContext.Provider>);
  fireEvent.click(screen.getByRole("button", { name: "保存并查看最终提示词" }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(beforePreview).toHaveBeenCalledBefore(preview);
  expect(preview).toHaveBeenCalledWith("demo", read.file, target.id, expect.objectContaining({ extraRefMaterialIds: ["m1"] }));
  expect(await dialog.findByText("Reference_Images: 图1为补充参考图。")).toBeVisible();
  expect(dialog.getByText("图片1 · 样张")).toBeVisible();
});

it("完整输入方括号提及时自动绑定，候选列表显示已有的图号", async () => {
  const user = userEvent.setup();
  useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: viewProject });
  inspector({ ...read, shots: [shotFacts({ ...original, image_prompt: null }, "segments")] });
  const editor = screen.getByRole("combobox", { name: "分镜图提示词" });
  await user.type(editor, "@[[林夏/礼服]");
  expect(await screen.findByTestId("mention-pill-林夏/礼服")).not.toHaveClass("text-warn");
  expect(useShotDrafts.getState().drafts[shotDraftKey(target)]?.patch?.characters_in_segment).toEqual(["林夏/礼服"]);
  await user.type(editor, "@礼服");
  expect(await screen.findByRole("option", { name: /礼服/ })).toHaveTextContent("图 1");
});
