import userEvent from "@testing-library/user-event";
import { act, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { useAppStore } from "@/stores/app-store";
import { materialsApi } from "@/api/materials";
import { PreviewActionsProvider } from "./ShotPreviewLayout";
import { ShotInspector } from "./ShotInspector";
import { API } from "@/api";
import { useProjectsStore } from "@/stores/projects-store";
import { StudioPendingProvider } from "../StudioPendingItems";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { useStudioStore } from "../studio-store";
import { matchesShot, shotFacts, ShotReadContext, shotsViewKey, type EpisodeScriptRead } from "./episode-shots";
import { CredentialList } from "../system-settings/CredentialList";
import { editShotDraft, useShotDrafts } from "./shot-draft";
import { useStripSize } from "./strip-size";
import { ShotsStage } from "./ShotsStage";

afterEach(() => {
  vi.restoreAllMocks();
  useShotDrafts.setState({ drafts: {} });
  useStudioStore.setState(useStudioStore.getInitialState(), true);
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
});

it("compares current media and falls back per shot without losing the comparison preference", () => {
  vi.spyOn(API, "getVersions").mockResolvedValue({ current_version: 0, resource_type: "storyboards", resource_id: "E1S01", versions: [] });
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  const read: EpisodeScriptRead = {
    kind: "segments", file: "episode_1.json", revision: 1, status: "ready",
    shots: ["both", "image", "video"].map((id) => shotFacts({ segment_id: id, generated_assets: {
      storyboard_image: id === "video" ? null : "storyboards/a.png",
      video_clip: id === "image" ? null : "videos/a.mp4",
    } }, "segments")),
  };
  function stage(id: string) {
    const context = { layout: { stagePx: 800 }, location: { project: "demo", episode: 1, selection: { kind: "shot", shot_id: id } } } as StudioContextValue;
    return <StudioContext.Provider value={context}>
      <ShotReadContext.Provider value={read}><ShotsStage /></ShotReadContext.Provider>
    </StudioContext.Provider>;
  }
  const { rerender, container } = render(stage("both"));
  const stageImg = container.querySelector('[data-preview-media] img');
  expect(stageImg).toHaveAttribute("src", expect.stringContaining("/api/v1/files/demo/storyboards/a.png?w=1280"));
  const modes = within(screen.getByRole("group", { name: "预览内容" }));
  const compare = modes.getByRole("button", { name: "对照" });
  fireEvent.click(compare);
  expect(screen.getByRole("button", { name: "查看 both" })).toBeVisible();
  expect(container.querySelector("video")).toHaveAttribute("src", expect.stringContaining("videos/a.mp4"));
  expect(container.querySelector("video")?.getAttribute("src")).not.toContain("w=");

  rerender(stage("image"));
  expect(compare).toBeDisabled();
  expect(container.querySelector("video")).toBeNull();
  expect(modes.getByRole("button", { pressed: true })).toHaveAccessibleName("分镜图");
  rerender(stage("video"));
  expect(modes.getByRole("button", { pressed: true })).toHaveAccessibleName("视频");
  expect(container.querySelector("video")).toBeVisible();
  rerender(stage("both"));
  expect(compare).toHaveAttribute("aria-pressed", "true");
  rerender(stage("image"));
  fireEvent.keyDown(modes.getByRole("button", { pressed: true }), { key: "ArrowLeft" });
  expect(modes.getByRole("button", { pressed: true })).toHaveAccessibleName("视频");
});

it("切换预览时显示对应媒体的评分，对照时同时标明分镜图和视频", () => {
  vi.spyOn(API, "getVersions").mockResolvedValue({ current_version: 0, resource_type: "storyboards", resource_id: "S1", versions: [] });
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  const row = { segment_id: "S1", generated_assets: { storyboard_image: "a.png", video_clip: "a.mp4" } };
  const evaluation = { confidence: 1, auto_selected: false };
  const read: EpisodeScriptRead = {
    kind: "segments", file: "episode_1.json", revision: 1, status: "ready",
    shots: [{ ...shotFacts(row, "segments"), flags: [
      { ...evaluation, resource_type: "storyboards", version: 1, score: 94 },
      { ...evaluation, resource_type: "videos", version: 2, score: 47 },
    ] }],
  };
  const context = { layout: { stagePx: 800 }, location: { project: "demo", episode: 1, selection: { kind: "shot", shot_id: "S1" } } } as StudioContextValue;
  const stage = (revision: number | null) => <StudioContext.Provider value={context}>
    <ShotReadContext.Provider value={{ ...read, revision }}><ShotsStage /></ShotReadContext.Provider>
  </StudioContext.Provider>;
  editShotDraft({ project: "demo", episode: 1, id: "S1", file: "episode_1.json", kind: "segments" }, row, 1, { image_prompt: "雨后" });
  const { rerender } = render(stage(1));
  const modes = within(screen.getByRole("group", { name: "预览内容" }));
  expect(screen.getByText("94分")).toBeVisible();
  expect(screen.queryByText("47分")).not.toBeInTheDocument();
  fireEvent.click(modes.getByRole("button", { name: "视频" }));
  expect(screen.queryByText("94分")).not.toBeInTheDocument();
  expect(screen.getByText("47分")).toBeVisible();
  rerender(stage(null));
  fireEvent.click(modes.getByRole("button", { name: "对照" }));
  expect(screen.getByText("分镜图 94分")).toBeVisible();
  expect(screen.getByText("视频 47分")).toBeVisible();
});

it("selects the first visible shot on entry and shows the visual prompt inside the empty frame", () => {
  const go = vi.fn();
  const read: EpisodeScriptRead = {
    kind: "scenes", file: "episode_1.json", revision: 1, status: "ready",
    shots: ["A", "B"].map(scene_id => shotFacts({ scene_id, image_prompt: "镜头追随人物" }, "scenes")),
  };
  useStudioStore.getState().setViewState(shotsViewKey(1), {
    query: "B", filter: "all", grid: false, selecting: false, picked: [], preview: "image", viewing: false,
  });
  function stage(id?: string) {
    const context = { go, layout: { stagePx: 800 }, location: { project: "demo", episode: 1,
      selection: id ? { kind: "shot", shot_id: id } : undefined } } as unknown as StudioContextValue;
    return <StudioContext.Provider value={context}>
      <ShotReadContext.Provider value={read}><ShotsStage /></ShotReadContext.Provider>
    </StudioContext.Provider>;
  }
  const { rerender, asFragment } = render(stage());
  const selected = expect.objectContaining({ selection: { kind: "shot", shot_id: "B" } });
  expect(go).toHaveBeenCalledWith(selected, { replace: true });
  go.mockClear();
  rerender(stage("deleted"));
  expect(go).toHaveBeenCalledWith(selected, { replace: true });
  go.mockClear();
  rerender(stage("A"));
  expect(go).not.toHaveBeenCalled();
  rerender(stage("B"));
  expect(screen.getByText("镜头追随人物")).toBeVisible();
  expect(asFragment().querySelector('span[aria-hidden][class*="border-foreground/35"]')).toBeNull();

  const narration = shotFacts(
    { segment_id: "E1S01", novel_text: "旁白", video_prompt: '<say who="角色">你好世界</say>' },
    "segments",
  );
  expect(narration.excerpt).toBe("旁白");
  expect(matchesShot(narration, { query: "你好", filter: "all" })).toBe(true);
});

it("shows a centered missing-script empty state once and navigates to script", async () => {
  const go = vi.fn();
  useProjectsStore.getState().setCurrentProject("demo", {
    title: "Demo", content_mode: "drama", style: "", episodes: [], characters: {},
  });
  const context = { go, location: { project: "demo", episode: 1, stage: "shots" } } as unknown as StudioContextValue;
  const read: EpisodeScriptRead = { status: "missing", file: null, revision: null, kind: "scenes", shots: [] };
  render(<StudioContext.Provider value={context}>
    <StudioPendingProvider>
      <ShotReadContext.Provider value={read}><ShotsStage /></ShotReadContext.Provider>
    </StudioPendingProvider>
  </StudioContext.Provider>);
  expect(screen.getAllByText("本集还没有脚本")).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "编写脚本" }));
  expect(go).toHaveBeenCalledWith(expect.objectContaining({ stage: "script", selection: null }));
});

function storyboard(aspect_ratio: string | { storyboard: string; video?: string }, model: "none" | "select" | "default" = "none", image: string | null = null) {
  const router = memoryLocation({ path: "/app/studio/demo/episodes/1/shots?shot=E1S03", record: true });
  useAppStore.setState(s => ({ capabilitiesRevision: s.capabilitiesRevision + 1 }));
  useProjectsStore.getState().setCurrentProject("demo", {
    title: "Demo", content_mode: "narration", style: "", episodes: [], characters: {}, aspect_ratio,
  });
  vi.spyOn(API, "listGrids").mockResolvedValue([]);
  vi.spyOn(API, "getVersions").mockResolvedValue({ current_version: 0, resource_type: "storyboards", resource_id: "E1S03", versions: [] });
  vi.spyOn(API, "getSystemConfig").mockResolvedValue({
    settings: { default_image_backend: model === "default" ? "openai/gpt-image-2" : "", default_video_backend: "",
      video_generate_audio: false, video_poll_timeout_seconds: 3600 },
    options: { image_backends: model === "none" ? [] : ["openai/gpt-image-2"], video_backends: [], text_backends: [] },
  });
  vi.spyOn(API, "estimateGeneration").mockResolvedValue({
    targets: [{ unit_id: "E1S03" }], skipped: [], estimated_cost: { USD: 1 }, unpriced_count: 0,
  });
  const read: EpisodeScriptRead = {
    kind: "segments", file: "episode_1.json", revision: 1, status: "ready",
    shots: [shotFacts({ segment_id: "E1S03", note: "雨后", image_prompt: "薄雾", generated_assets: { storyboard_image: image } }, "segments")],
  };
  const context = { layout: { stagePx: 800 }, location: { project: "demo", episode: 1, selection: { kind: "shot", shot_id: "E1S03" } } } as StudioContextValue;
  const shot = <Router hook={router.hook}><StudioContext.Provider value={context}>
    <ShotReadContext.Provider value={read}>
      <PreviewActionsProvider><main><ShotsStage /></main><ShotInspector /></PreviewActionsProvider>
    </ShotReadContext.Provider>
  </StudioContext.Provider></Router>;
  const { rerender } = render(shot);
  return { router, shot, rerender, stage: within(screen.getByRole("main")) };
}

it.each([
  ["9:16", "9/16"], ["16:9", "16/9"], [{ storyboard: "3:4" }, "3/4"], ["1:1", "1/1"],
] as const)("frames an empty shot at %j and links to providers", async (aspect, expected) => {
  const { router, stage } = storyboard(aspect);
  const heading = stage.getByRole("heading", { name: "还没有分镜图" });
  expect(heading.closest(".shot-frame")).toHaveStyle({ aspectRatio: expected });
  expect(heading.closest(".shot-frame")).toHaveTextContent("E1S03 · 雨后");
  fireEvent.click(await stage.findByRole("button", { name: "去配置图像模型" }));
  expect(router.history.at(-1)).toBe("/app/settings?section=providers");
});

it("uses the newly configured image model when returning to the shot after adding a key", async () => {
  const { stage, shot, rerender } = storyboard("16:9");
  fireEvent.click(await stage.findByRole("button", { name: "去配置图像模型" }));
  expect(screen.getByRole("button", { name: /生成分镜图/ })).toBeDisabled();

  const credential = {
    id: 1, provider: "openai", name: "新账号", is_active: true, api_key_masked: "…1234",
    credentials_filename: null, base_url: null, created_at: "2026-06-01T00:00:00Z",
  };
  vi.spyOn(API, "listCredentials").mockResolvedValueOnce({ credentials: [] }).mockResolvedValue({ credentials: [credential] });
  vi.spyOn(API, "checkProviderConnectivity").mockResolvedValue({
    success: true, operation: null, latency_ms: 1, error_code: null, message: "",
  });
  vi.spyOn(API, "createCredential").mockImplementation(async () => {
    vi.mocked(API.getSystemConfig).mockResolvedValue({
      settings: { default_image_backend: "openai/gpt-image-2", default_video_backend: "",
        video_generate_audio: false, video_poll_timeout_seconds: 3600 },
      options: { image_backends: ["openai/gpt-image-2"], video_backends: [], text_backends: [] },
    });
    return credential;
  });
  rerender(<CredentialList providerId="openai" supportsBaseUrl={false}
    secretFields={[{ key: "api_key", label: "API Key" }]} secretFieldGroups={[["api_key"]]} />);
  fireEvent.click(await screen.findByRole("button", { name: "添加密钥" }));
  const dialog = within(await screen.findByRole("dialog"));
  fireEvent.change(dialog.getByLabelText("名称"), { target: { value: credential.name } });
  fireEvent.change(dialog.getByLabelText("密钥"), { target: { value: "test-key" } });
  fireEvent.click(dialog.getByRole("button", { name: "添加密钥" }));
  expect(await screen.findByText(credential.name)).toBeVisible();

  rerender(shot);
  expect(await screen.findByRole("button", { name: /gpt-image-2/ })).toBeEnabled();
  await waitFor(() => {
    const actions = screen.getAllByRole("button", { name: /生成分镜图/ });
    expect(actions).toHaveLength(2);
    for (const action of actions) expect(action).toBeEnabled();
  });
});

it("uploads and applies a drop in the storyboard picker only once", async () => {
  const { stage } = storyboard("9:16");
  vi.spyOn(materialsApi, "list").mockResolvedValue({ items: [], total: 0, limit: 50, offset: 0 });
  fireEvent.click(stage.getByRole("button", { name: "从库选分镜图" }));
  expect(await screen.findByRole("dialog", { name: "分镜图" })).toBeVisible();
  const file = new File(["image"], "board.png", { type: "image/png" });
  vi.spyOn(materialsApi, "upload").mockResolvedValue({ id: "mat" } as Awaited<ReturnType<typeof materialsApi.upload>>);
  const apply = vi.spyOn(materialsApi, "apply").mockResolvedValue({});
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  fireEvent.click(screen.getByText("本地上传"));
  fireEvent.drop(screen.getByText("拖放文件或点击选择"), { dataTransfer: { files: [file] } });
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(materialsApi.upload).toHaveBeenCalledTimes(1);
  expect(apply).toHaveBeenCalledTimes(1);
});

it("returns from empty video to the storyboard picker and applies a dropped image to the selected shot", async () => {
  const { stage } = storyboard({ storyboard: "4:3", video: "9:16" });
  fireEvent.click(stage.getByRole("button", { name: "视频" }));
  expect((await stage.findByText("还没有视频")).closest(".shot-frame")).toHaveStyle({ aspectRatio: "9/16" });
  fireEvent.click(stage.getByRole("button", { name: "先生成分镜图" }));
  vi.spyOn(materialsApi, "list").mockResolvedValue({ items: [], total: 0, limit: 50, offset: 0 });
  fireEvent.click(stage.getByRole("button", { name: "从库选分镜图" }));
  expect(await screen.findByRole("dialog", { name: "分镜图" })).toBeVisible();
  fireEvent.keyDown(document.activeElement!, { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  const file = new File(["image"], "board.png", { type: "image/png" });
  vi.spyOn(materialsApi, "upload").mockResolvedValue({ id: "mat" } as Awaited<ReturnType<typeof materialsApi.upload>>);
  const apply = vi.spyOn(materialsApi, "apply").mockResolvedValue({});
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  fireEvent.drop(stage.getByText("还没有分镜图"), { dataTransfer: { files: [file] } });
  expect(materialsApi.upload).toHaveBeenCalledWith("demo", file);
  await waitFor(() => expect(apply).toHaveBeenCalledWith("demo", "mat", {
    target_kind: "storyboard", unit_id: "E1S03", script_file: "episode_1.json",
  }));
});

it("focuses the inline image picker when only the default is missing", async () => {
  const { stage } = storyboard("9:16", "select");
  fireEvent.click(await stage.findByRole("button", { name: "选择图像模型" }));
  await waitFor(() => expect(screen.getByLabelText("图像模型")).toHaveFocus());
});

it("submits the inspector candidate count from the viewfinder", async () => {
  const { stage } = storyboard("16:9", "default");
  const submit = vi.spyOn(API, "submitGeneration").mockResolvedValue({ generation_batch: {
    batch_id: "batch", project: "demo", done: false, skipped: [], members: [],
  } });
  const user = userEvent.setup();
  await user.click(await screen.findByRole("combobox", { name: "生成数量" }));
  await user.click(await screen.findByRole("option", { name: "3 张" }));
  const generate = await stage.findByRole("button", { name: /生成分镜图.*3/ });
  await waitFor(() => expect(generate).toBeEnabled());
  fireEvent.click(generate);
  expect(submit).toHaveBeenCalledWith("demo", expect.objectContaining({ action: "storyboard", unit_ids: ["E1S03"], count: 3 }));
});

it("offers video setup directly when a storyboard is available", async () => {
  const { stage, router } = storyboard("16:9", "none", "board.png");
  fireEvent.click(stage.getByRole("button", { name: "视频" }));
  fireEvent.click(await stage.findByRole("button", { name: "去配置视频模型" }));
  expect(router.history.at(-1)).toBe("/app/settings?section=providers");
});

it("swipes across the preview to the next visible shot, leaving vertical gestures alone", () => {
  const go = vi.fn();
  const context = { layout: { mode: "mobile", stagePx: 375 }, go, location: {
    project: "probe", episode: 1, selection: { kind: "shot", shot_id: "A" },
  } } as unknown as StudioContextValue;
  const read: EpisodeScriptRead = {
    kind: "segments", file: "episode_1.json", revision: 1, status: "ready",
    shots: ["A", "B", "C"].map(segment_id => shotFacts({ segment_id, generated_assets: {
      storyboard_image: "storyboards/a.png", video_clip: segment_id === "B" ? "videos/b.mp4" : null,
    } }, "segments")),
  };
  vi.spyOn(API, "getVersions").mockResolvedValue({ current_version: 0, resource_type: "storyboards", resource_id: "A", versions: [] });
  useStudioStore.getState().setViewState(shotsViewKey(1), {
    filter: "no_video", query: "", preview: "image", picked: [], grid: false, viewing: false,
  });
  render(<StudioContext.Provider value={context}>
    <ShotReadContext.Provider value={read}><ShotsStage /></ShotReadContext.Provider>
  </StudioContext.Provider>);
  const image = screen.getByRole("button", { name: "查看 A" });
  const touch = { pointerId: 1, pointerType: "touch", isPrimary: true, clientX: 300, clientY: 200 };
  const frame = image.closest<HTMLElement>(".shot-preview")!;
  image.closest<HTMLElement>("[data-preview-shot]")!.setPointerCapture = vi.fn();
  fireEvent.pointerDown(image, touch);
  fireEvent.pointerMove(image, { ...touch, clientX: 240, clientY: 350 });
  expect(frame).toHaveStyle({ transform: "none" });
  fireEvent.pointerUp(image, { ...touch, clientX: 240, clientY: 350 });
  expect(go).not.toHaveBeenCalled();
  fireEvent.pointerDown(image, touch);
  fireEvent.pointerMove(image, { ...touch, clientX: 200 });
  expect(frame).toHaveStyle({ transform: "translate3d(-35px, 0, 0)" });
  fireEvent.pointerCancel(image, touch);
  expect(frame).toHaveStyle({ transform: "none" });
  expect(go).not.toHaveBeenCalled();
  fireEvent.pointerDown(image, touch);
  fireEvent.pointerMove(image, { ...touch, clientX: 100 });
  fireEvent.pointerUp(image, { ...touch, clientX: 80 });
  expect(frame).toHaveStyle({ transform: "none" });
  expect(go).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ selection: { kind: "shot", shot_id: "C" } }));
});

it("舞台和历史版本只展示样片状态，不提供转正片操作", async () => {
  const id = "S01";
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  vi.spyOn(API, "getVersions").mockResolvedValue({
    resource_type: "videos", resource_id: id, current_version: 1,
    versions: [{ version: 1, filename: "draft.mp4", file_size: 1, created_at: "2026-08-01", is_current: true,
      video_stage: { role: "draft", draft_status: "upgradable", draft_resolution: "480p",
        draft_expires_at: null, draft_remaining_seconds: 864000, draft_upgrade_resolutions: ["1080p"],
        draft_unavailable_reason: null, upgraded_from_version: null, upgraded_target_resolution: null } }],
  });
  const read: EpisodeScriptRead = {
    kind: "segments", file: "episode_1.json", revision: 1, status: "ready",
    shots: [{ ...shotFacts({ segment_id: id, generated_assets: { video_clip: "draft.mp4" } }, "segments"),
      status: { storyboard_status: "missing", video_status: "current", storyboard_version_count: 0,
        video_version_count: 1, kept_from_older_prompt: false, storyboard_stale_diff: null,
        current_video_role: "draft", current_video_draft_status: "upgradable",
        current_video_draft_resolution: "480p", current_video_draft_upgrade_resolutions: ["1080p"] } }],
  };
  const context = { layout: { stagePx: 800 }, location: { project: "demo", episode: 1,
    selection: { kind: "shot", shot_id: id } } } as StudioContextValue;
  render(<StudioContext.Provider value={context}>
    <ShotReadContext.Provider value={read}><ShotsStage /></ShotReadContext.Provider>
  </StudioContext.Provider>);
  fireEvent.click(screen.getByRole("button", { name: "视频" }));
  expect(screen.getByText("样片 480p")).toBeVisible();
  expect(screen.queryByRole("button", { name: /转.*正片|转高清/ })).not.toBeInTheDocument();
  const history = screen.getByRole("button", { name: "历史版本" });
  await waitFor(() => expect(history).toBeEnabled());
  fireEvent.click(history);
  const versions = within(await screen.findByRole("dialog"));
  expect(versions.getByText("样片 480p")).toBeVisible();
  expect(versions.queryByRole("button", { name: /转.*正片|转高清/ })).not.toBeInTheDocument();
});

it("本地存储受限时以自动尺寸打开胶片条，仍可在本次会话切换尺寸", () => {
  const storage = vi.spyOn(window, "localStorage", "get").mockImplementation(() => {
    throw new DOMException("Blocked", "SecurityError");
  });
  try {
    const { result } = renderHook(useStripSize);
    expect(result.current.size).toBe("auto");
    act(() => result.current.setSize("l"));
    expect(result.current.size).toBe("l");
  } finally {
    storage.mockRestore();
  }
});
