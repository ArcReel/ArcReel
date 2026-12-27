import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { materialsApi } from "@/api/materials";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import { projectsApi } from "@/api/projects";
import type { EditClip, EditTimelineSummary } from "@/types/edit-timeline";
import { episodesApi } from "@/api/episodes";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { useStudioStore } from "../studio-store";
import { shotFacts, ShotReadContext, shotsViewKey, type EpisodeScriptRead } from "./episode-shots";
import { shotDraftKey, useShotDrafts } from "./shot-draft";
import { ShotInspector, ShotInspectorTitle } from "./ShotInspector";

const target = { project: "demo", episode: 1, id: "E1S01" };
const context = { location: { ...target, selection: { kind: "shot", shot_id: target.id } }, go: vi.fn() } as unknown as StudioContextValue;
const original = { segment_id: target.id, novel_text: "旧文", image_prompt: "旧画面" };
const read: EpisodeScriptRead = { kind: "segments", file: "episode_1.json", revision: 3, status: "ready",
  shots: [shotFacts(original, "segments"), shotFacts({ segment_id: "E1S02" }, "segments")] };

function inspector(script = read) {
  const router = memoryLocation({ path: "/app/studio/demo/episodes/1/shots?shot=E1S01", record: true });
  const view = (value: EpisodeScriptRead) => <Router hook={router.hook}><StudioContext.Provider value={context}>
    <ShotReadContext.Provider value={value}><ShotInspectorTitle /><ShotInspector /></ShotReadContext.Provider>
  </StudioContext.Provider></Router>;
  const { rerender } = render(view(script));
  return { router, update: (value: EpisodeScriptRead) => rerender(view(value)) };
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
  useProjectsStore.setState({ currentProjectName: null, currentProjectData: null });
});

it("protects a filtered-out shot until the editor explicitly resumes", async () => {
  useStudioStore.getState().setViewState(shotsViewKey(1), { filter: "all", query: "E1S02", picked: [] });
  inspector();
  expect(screen.getByTestId("shot-filtered-out")).toHaveTextContent("只读");
  const prompt = screen.getByRole("textbox", { name: "分镜图提示词" });
  expect(prompt).toBeDisabled();
  expect(await screen.findByRole("button", { name: /生成分镜图/ })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "继续编辑 E1S01" }));
  expect(prompt).toBeEnabled();
  expect(screen.queryByTestId("shot-filtered-out")).not.toBeInTheDocument();
});

it("counts narration as speech even without a dialogue row", async () => {
  vi.spyOn(episodesApi, "estimateScriptTiming").mockResolvedValue({ draft: 8 });
  inspector();
  expect(screen.getByPlaceholderText("分镜标题")).toHaveValue("");
  expect(await screen.findByText(/旁白约 8s/)).toBeVisible();
  expect(screen.queryByText(/纯画面/)).not.toBeInTheDocument();
});

it("rebases the edited prompt on the remote revision and retries only the local change", async () => {
  useShotDrafts.getState().put(shotDraftKey(target), {
    base: 3, original, patch: { image_prompt: "我的画面" }, notice: "conflict",
    conflict: { revision: 7, current: { ...original, novel_text: "新版正文" } },
  });
  const edit = vi.spyOn(episodesApi, "editScriptBatch").mockResolvedValue({
    success: true, revision: 8, before_revision: 7, affected_ids: [target.id], script: read.file!, episode: 1, problems: [],
  });
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  inspector();
  fireEvent.click(screen.getByRole("button", { name: /基于此版/ }));
  expect(screen.getByDisplayValue("新版正文")).toBeInTheDocument();
  expect(screen.getByDisplayValue("我的画面")).toBeInTheDocument();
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
    expect(screen.getByRole("button", { name: /重做分镜图/ })).toBeDisabled();
    expect(screen.getByRole("button", { name: /重新生成视频/ })).toBeDisabled();
    expect(screen.queryByLabelText("每项数量")).not.toBeInTheDocument();
  };
  const { router } = inspector(withPreview);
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

it("offers inline overrides when backends exist without defaults", async () => {
  catalogWithoutDefaults(["openai/gpt-image-2"], ["google/veo"]);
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
  expect(screen.getByLabelText("视频模型")).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "去配置" }));
  expect(context.go).toHaveBeenCalledWith(expect.objectContaining({ view: "settings", settingsTab: "models" }));
  fireEvent.click(screen.getByLabelText("图像模型"));
  fireEvent.click(await screen.findByRole("option", { name: /gpt-image-2/ }));
  await waitFor(() => expect(edit).toHaveBeenCalledWith("demo", expect.objectContaining({
    operations: [{ op: "update", id: target.id, fields: { image_model: "openai/gpt-image-2" } }],
  })));
  update({ ...read, revision: 4, shots: [shotFacts({ ...original, image_model: "openai/gpt-image-2" }, "segments")] });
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
    expect(board.getByRole("button", { name: /重做分镜图/ })).toBeDisabled();
    expect(board.queryByLabelText("每项数量")).not.toBeInTheDocument();
    expect(board.getByRole("button", { name: "从库选分镜图" })).toBeEnabled();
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
    duration_constraints: { resolution: "1080p", uses_reference_images: false, allowed: [4, 6, 8], excluded: {} },
  });
  vi.mocked(API.estimateGeneration).mockResolvedValue({
    targets: [{ unit_id: target.id }], skipped: [], estimated_cost: { USD: 1 }, unpriced_count: 0,
  });
  inspector({ ...read, shots: [{ ...read.shots[1], image: "previous.png" }, read.shots[0]] });
  expect(await screen.findByText(/跟随项目.*Seedream 4.0/)).toBeVisible();
  expect(await screen.findByText(/跟随项目.*Veo 3.1/)).toBeVisible();
  expect(screen.getByText("16:9")).toBeVisible();
  expect(screen.getByText("2K")).toBeVisible();
  expect(screen.getByText("1080p")).toBeVisible();
  expect(screen.getByText("含原生音频")).toBeVisible();
  expect(screen.getByRole("button", { name: "生成视频" })).toBeDisabled();
  expect(screen.getByText("需先生成分镜图")).toBeVisible();
  const boardAction = await screen.findByRole("button", { name: /生成分镜图/ });
  await waitFor(() => expect(boardAction).toBeEnabled());
  fireEvent.change(screen.getByRole("textbox", { name: "视频提示词" }), { target: { value: "推近" } });
  expect(boardAction).toBeEnabled();
  expect(boardAction).toBeVisible();
  fireEvent.change(screen.getByRole("textbox", { name: "分镜图提示词" }), { target: { value: "新画面" } });
  expect(boardAction).toBeDisabled();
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

it("分镜图过期时，行内编辑器禁止重新生成视频并提示处理方式", async () => {
  useProjectsStore.setState({ currentProjectName: target.project });
  vi.mocked(API.estimateGeneration).mockResolvedValue({
    targets: [{ unit_id: target.id }], skipped: [], estimated_cost: null, unpriced_count: 0,
  });
  const shot = { ...read.shots[0], image: "a.png", video: "a.mp4", status: {
    storyboard_status: "stale", video_status: "current", storyboard_version_count: 1, video_version_count: 1,
    kept_from_older_prompt: false, storyboard_stale_diff: null,
  } } as const;
  const editor = (storyboard_status: "current" | "stale") => (
    <StudioContext.Provider value={context}>
      <ShotReadContext.Provider value={{ ...read, shots: [{ ...shot, status: { ...shot.status, storyboard_status } }] }}>
        <ShotInspector inlineId={target.id} />
      </ShotReadContext.Provider>
    </StudioContext.Provider>
  );
  const { rerender } = render(editor("current"));
  const button = await screen.findByRole("button", { name: /重新生成视频/ });
  await waitFor(() => expect(button).toBeEnabled());
  rerender(editor("stale"));
  expect(button).toBeDisabled();
  expect(button).toHaveAttribute("title", "需先更新或保留分镜图");
});

it("直接选择其他镜头的分镜图作为尾帧，构图参考只随分镜生成请求送出", async () => {
  useProjectsStore.setState({currentProjectName:target.project});
  vi.spyOn(useProjectsStore.getState(),"refreshProject").mockResolvedValue("success");
  const image = {read_only:true,source_category:"storyboard",media_type:"image",resource_type:"storyboards",
    resource_id:"E1S02",name:"E1S02",current:true,version:2,relative_path:"storyboards/scene_E1S02.png"} as const;
  vi.spyOn(materialsApi,"sources").mockResolvedValue({items:[image],total:1,limit:50,offset:0});
  vi.spyOn(materialsApi,"list").mockResolvedValue({items:[],total:0,limit:50,offset:0});
  const save = vi.spyOn(materialsApi,"save").mockResolvedValue({id:"mat_ref",name:"样张"} as Awaited<ReturnType<typeof materialsApi.save>>);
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
  await choose("添加构图参考");
  vi.mocked(API.estimateGeneration).mockRejectedValue(new Error("参考图超出模型限制"));
  fireEvent.click(screen.getByRole("button",{name:"选择 · 1"}));
  await waitFor(()=>expect(API.estimateGeneration).toHaveBeenCalledWith("demo",expect.objectContaining({
    action:"storyboard",unit_ids:[target.id],extra_ref_material_ids:["mat_ref"],
  }),expect.anything()));
  expect(await screen.findByText(/参考图超出模型限制/)).toBeVisible();
  expect(screen.getByRole("textbox",{name:"分镜图提示词"})).toHaveValue(original.image_prompt);
});

it.each(["storyboard", "video", "reference_video"] as const)("quotes and submits several candidates for %s and resets only after acceptance", async (resource) => {
  useProjectsStore.setState({ currentProjectName: target.project });
  vi.mocked(API.estimateGeneration).mockResolvedValue({
    targets: [{ unit_id: target.id }], skipped: [], estimated_cost: { USD: 1 }, unpriced_count: 0,
  });
  const submit = vi.spyOn(API, "submitGeneration").mockResolvedValue({ generation_batch: {
    batch_id: "batch", project: target.project, done: false, skipped: [],
    members: [{ unit_id: target.id, task_id: "1", task_type: "storyboard", task: null, status: "queued", receipt: "submitted", deduped: false }],
  } });
  const kind = resource === "reference_video" ? "video_units" : "segments";
  const shot = { ...read.shots[0], image: resource === "storyboard" ? null : "a.png", reference: kind === "video_units" };
  render(<StudioContext.Provider value={context}>
    <ShotReadContext.Provider value={{ ...read, kind, shots: [shot] }}>
      <ShotInspector inlineId={target.id} />
    </ShotReadContext.Provider>
  </StudioContext.Provider>);
  const count = await screen.findByLabelText("每项数量");
  expect(count).toHaveValue("1");
  fireEvent.change(count, { target: { value: "4" } });
  const button = await screen.findByRole("button", { name: resource === "storyboard" ? /生成分镜图/ : /生成视频/ });
  await waitFor(() => expect(button).toBeEnabled());
  fireEvent.click(button);
  expect(submit).toHaveBeenCalledWith("demo", expect.objectContaining({
    count: 4, action: resource === "storyboard" ? "storyboard" : "video", scope: "single",
  }));
  await waitFor(() => expect(count).toHaveValue("1"));
});

it("shows only the matching evaluation above each generation row", async () => {
  const shot = shotFacts({ ...original, generated_assets: { storyboard_image: "board.png", video_clip: "clip.mp4" } }, "segments");
  inspector({ ...read, shots: [{ ...shot, flags: [
    { resource_type: "videos", version: 2, evaluation_state: "pending" },
    { resource_type: "storyboards", version: 1, verdict: "defect", tags: ["visual_defect"], dismissed: false,
      score: 1, confidence: 1, recommended_out_sec: null, auto_selected: false },
  ] }] });
  const warning = await screen.findByText("画面异常");
  const pending = screen.getByText("评估中…");
  const image = screen.getByRole("button", { name: /重做分镜图/ });
  const video = screen.getByRole("button", { name: /重新生成视频/ });
  expect(image.parentElement?.previousElementSibling).toContainElement(warning);
  expect(video.parentElement?.previousElementSibling).toBe(pending);
});

function evaluatedVideo(cut?: number) {
  catalogWithoutDefaults();
  const timeline = { id: "tl-1", name: "初剪", episode: 1, revision: 1 };
  const clip: EditClip = {
    id: "c1", source_kind: "shot", unit_id: target.id, status: "ready", start: 0, duration: cut ?? 5,
    video_version: 2, video_resource_type: "videos", source_duration: 5, source_volume: 1,
    trim: { source_in: 0, source_out: cut ?? 5, basis_version: 2 }, hold: 0,
    carries_narration: false, narration: null, reason: null, transition_to_next: null,
  };
  const clips = [clip];
  if (cut) clips.push({ ...clip, id: "c2", start: cut, duration: 5 - cut, trim: { source_in: cut, source_out: 5, basis_version: 2 } });
  const list = vi.spyOn(projectsApi, "listEditTimelines").mockResolvedValue({ timelines: [timeline as EditTimelineSummary] });
  const detail = vi.spyOn(projectsApi, "getEditTimeline").mockResolvedValue({
    timeline, schema_version: 3, revision: 1, latest_revision: 1, duration: 5, clips, issues: [], audio_clips: [],
  });
  const script: EpisodeScriptRead = { ...read, shots: [{
    ...read.shots[0], image: "board.png", video: "clip.mp4", status: {
      storyboard_status: "stale", video_status: "current", storyboard_version_count: 1, video_version_count: 2,
      kept_from_older_prompt: false, storyboard_stale_diff: null,
    },
    flags: [{ resource_type: "videos", version: 2, verdict: "trim_recoverable", tags: ["tail_decay"], dismissed: false,
      score: 3, confidence: 1, recommended_out_sec: 4, auto_selected: false }],
  }] };
  return { list, detail, script };
}

it("分镜图过期时仍可忽略或裁剪已有视频，检查器只读时禁用", async () => {
  const { script } = evaluatedVideo();
  const { update } = inspector(script);
  const trim = await screen.findByRole("button", { name: /在「初剪」截至/ });
  await waitFor(() => expect(trim).toBeEnabled());
  const dismiss = screen.getByRole("button", { name: "忽略" });
  expect(dismiss).toBeEnabled();
  expect(screen.getByRole("button", { name: /重新生成视频/ })).toBeDisabled();
  update({ ...script, revision: null });
  expect(trim).toBeDisabled();
  expect(dismiss).toBeDisabled();
});

it.each(["list", "detail"] as const)("单条时间线 %s 加载失败后可以重试", async (failure) => {
  const fixture = evaluatedVideo();
  fixture[failure].mockRejectedValueOnce(new Error("offline"));
  inspector(fixture.script);
  fireEvent.click(await screen.findByRole("button", { name: "重试" }));
  await waitFor(() => expect(screen.getByRole("button", { name: /在「初剪」截至/ })).toBeEnabled());
});

it.each([4, 4.5])("切分点 %s 在建议出点或之后时不提供自动裁尾", async (cut) => {
  const { script } = evaluatedVideo(cut);
  inspector(script);
  expect(await screen.findByText(/手动裁剪/)).toBeVisible();
  expect(screen.queryByRole("button", { name: /在「初剪」截至/ })).not.toBeInTheDocument();
});
