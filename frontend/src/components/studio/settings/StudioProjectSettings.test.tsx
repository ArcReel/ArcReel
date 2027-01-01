import userEvent from "@testing-library/user-event";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import "@/i18n";
import { API, ApiRequestError } from "@/api";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { createDeferred } from "@/test/deferred";
import { makeWorkspaceResponse } from "@/test/factories";
import type { ProjectData, ProjectOverview } from "@/types";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { parseStudioLocation } from "../studio-location";
import StudioProjectSettings from "./StudioProjectSettings";

const saveButton = () => screen.getByRole("button", { name: "保存" });
const writtenAt = "2026-01-01T00:00:00.000500+00:00";
const conflict = new ApiRequestError("故事设定冲突", undefined, 409);

function openSettings(overview: ProjectOverview, models: string[] = []) {
  const project: ProjectData = { title: "Demo", content_mode: "drama", style: "", episodes: [], characters: {}, overview };
  if (models.length) project.default_image_backend = models[0];
  useProjectsStore.getState().setCurrentProject("demo", project);
  vi.spyOn(API, "getSystemConfig").mockResolvedValue({ settings: {}, options: { image_backends: models } } as Awaited<ReturnType<typeof API.getSystemConfig>>);
  vi.spyOn(API, "getProviders").mockResolvedValue({ providers: models.length ? [{
    id: "p", display_name: "Provider", description: "", status: "ready", media_types: ["image"],
    capabilities: [], credential_count: 1,
    models: Object.fromEntries(models.map((model) => [model.split("/")[1], {
      display_name: model, media_type: "image", capabilities: [], default: false, supported_durations: [],
      resolutions: [], qualities: ["low", "high"], audio_track: "always_off", reference_route_audio_track: "always_off",
      voice_consistency: "none",
    }])),
  }] : [] });
  vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });
  vi.spyOn(API, "getNarrationDefaults").mockResolvedValue({ audio_backend: "", narration_voice: "", narration_speed: 1 });
  vi.spyOn(API, "getAutoBackends").mockResolvedValue({ t2i: null, i2i: null, i2v: null, r2v: null });
  const media = { default: [], buckets: {}, filtered: {} };
  vi.spyOn(API, "getModelCandidates").mockResolvedValue({
    image: media, video: media, provider_names: {}, model_names: {}, lifecycle: {},
  });
  const read = vi.spyOn(API, "getWorkspace");
  const story = vi.spyOn(API, "updateOverview");
  const update = vi.spyOn(API, "updateProject");
  const context = { location: parseStudioLocation("/app/studio/demo/settings", models.length ? "?tab=models" : "") } as StudioContextValue;
  render(
    <LeaveGuardProvider>
      <StudioContext.Provider value={context}>
        <StudioProjectSettings />
      </StudioContext.Provider>
    </LeaveGuardProvider>,
  );
  return { project, read, story, update };
}

afterEach(() => {
  vi.restoreAllMocks();
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
  useAppStore.setState(useAppStore.getInitialState(), true);
});

it("回读确认最后一笔梗概后结束保存，下一笔从确认值继续", async () => {
  const { project, read, story } = openSettings({});
  story.mockRejectedValueOnce(new TypeError("失联")).mockRejectedValueOnce(conflict);
  read.mockResolvedValue(makeWorkspaceResponse({ ...project, overview: { synopsis: "初稿" } }));
  const synopsis = await screen.findByLabelText("梗概");
  expect(screen.queryByRole("button", { name: "保存" })).not.toBeInTheDocument();
  fireEvent.change(synopsis, { target: { value: " 初稿 " } });
  fireEvent.click(saveButton());
  expect(await screen.findByText("已保存")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "保存" })).not.toBeInTheDocument();
  read.mockResolvedValue(makeWorkspaceResponse({ ...project, overview: { synopsis: "另窗修改" } }));
  fireEvent.change(synopsis, { target: { value: "续稿" } });
  fireEvent.click(saveButton());
  await screen.findByText(/故事设定冲突/);
  expect(story).toHaveBeenLastCalledWith("demo", { synopsis: "续稿" }, { synopsis: "初稿" });
  fireEvent.click(screen.getByRole("button", { name: "采用新内容" }));
  expect(synopsis).toHaveValue("另窗修改");
});

it.each([
  ["保存前", "新稿"],
  ["保存中", "新稿"],
  ["写前读取迟到", "新稿"],
  ["画幅也写入", "新稿"],
  ["写后改回原文", ""],
  ["回执后另写", "后稿"],
])("%s，刷新失败后保留最新梗概和另窗时长", async (timing, expected) => {
  const { project, read, story, update } = openSettings({});
  const pending = createDeferred<Awaited<ReturnType<typeof API.updateOverview>>>();
  const ratio = createDeferred<Awaited<ReturnType<typeof API.updateProject>>>();
  story.mockReturnValueOnce(pending.promise);
  update.mockReturnValueOnce(ratio.promise);
  read.mockRejectedValue(new TypeError("断网"));
  const synopsis = await screen.findByLabelText("梗概");
  fireEvent.change(synopsis, { target: { value: "新稿" } });
  const landscape = screen.getByRole("radio", { name: /横屏 16:9/ });
  fireEvent.click(landscape);
  const newer = timing === "写后改回原文" || timing === "回执后另写";
  const full = timing === "画幅也写入";
  const snapshot = makeWorkspaceResponse({
    ...project, overview: { synopsis: timing === "回执后另写" ? "后稿" : "" }, episode_target_duration: 123,
    metadata: {
      created_at: "2025-12-31T00:00:00+00:00",
      updated_at: newer ? "2025-12-31T16:00:00.000501-08:00" : "2026-01-01T08:00:00.000499+08:00",
    },
  });
  const deferred = createDeferred<typeof snapshot>();
  read.mockReturnValueOnce(deferred.promise);
  const refresh = () => useProjectsStore.getState().refreshProject("demo");
  const delayed = timing === "写前读取迟到" || full ? refresh() : null;
  const receive = async () => act(async () => {
    deferred.resolve(snapshot);
    await (delayed ?? refresh());
  });
  if (timing === "保存前") await receive();
  fireEvent.click(saveButton());
  if (timing === "保存中") await receive();
  await act(async () => pending.resolve({ success: true, updated_at: writtenAt, overview: { synopsis: "新稿" } }));
  if (delayed || newer) await receive();
  if (full) {
    await act(async () => ratio.resolve({ success: true, project: {
      ...snapshot.project, overview: { synopsis: "新稿" }, aspect_ratio: "16:9",
      metadata: { created_at: "2025-12-31T00:00:00+00:00", updated_at: "2026-01-01T00:00:01+00:00" },
    } }));
  } else {
    ratio.reject(new Error("画幅失败"));
    await screen.findByText(/画幅失败/);
    fireEvent.click(screen.getByRole("button", { name: "放弃修改" }));
  }
  expect(synopsis).toHaveValue(expected);
  expect(screen.getByRole("radio", { name: full ? /横屏 16:9/ : /竖屏 9:16/ })).toBeChecked();
  expect(screen.queryByRole("button", { name: "保存" })).not.toBeInTheDocument();
  expect(screen.getByLabelText(/单集目标时长/)).toHaveValue(123);
});

it.each(["画幅保存失败", "梗概响应丢失"])("梗概已落盘但%s，重试只补交画幅，保留另窗的题材", async (failure) => {
  const { project, read, story, update } = openSettings({ genre: "冒险" });
  const overview = { synopsis: "本地梗概", genre: "悬疑" };
  const final = { ...project, overview, aspect_ratio: "16:9" };
  read.mockResolvedValueOnce(makeWorkspaceResponse({ ...project, overview })).mockResolvedValue(makeWorkspaceResponse(final));
  if (failure === "画幅保存失败") {
    story.mockResolvedValue({ success: true, updated_at: writtenAt, overview });
    update.mockRejectedValueOnce(new Error(failure));
  } else {
    story.mockRejectedValue(new TypeError(failure));
  }
  update.mockResolvedValue({ success: true, project: final });
  fireEvent.change(await screen.findByLabelText("梗概"), { target: { value: " 本地梗概 " } });
  const landscape = screen.getByRole("radio", { name: /横屏 16:9/ });
  fireEvent.click(landscape);
  fireEvent.click(saveButton());
  expect(await screen.findByText(new RegExp(failure))).toBeInTheDocument();
  expect(landscape).toBeChecked();
  expect(update).toHaveBeenCalledTimes(failure === "画幅保存失败" ? 1 : 0);
  expect(screen.getByLabelText("题材")).toHaveValue(failure === "画幅保存失败" ? "悬疑" : "冒险");
  fireEvent.click(saveButton());

  expect(await screen.findByText("已保存")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "保存" })).not.toBeInTheDocument();
  expect(story.mock.calls).toEqual([["demo", { synopsis: "本地梗概" }, { synopsis: "" }]]);
  expect(update).toHaveBeenLastCalledWith("demo", { aspect_ratio: "16:9" });
  expect(screen.getByLabelText("题材")).toHaveValue("悬疑");
});

it.each(["仅保存梗概", "梗概保存后画幅失败", "梗概响应丢失"])("%s，保存中续写按原值校验，冲突保留输入且不回写另窗的世界观", async (scenario) => {
  const { project, read, story, update } = openSettings({ genre: "冒险" });
  const overview = { synopsis: "初稿", genre: "悬疑", world_setting: "另窗世界观" };
  read.mockResolvedValue(makeWorkspaceResponse({ ...project, overview }));
  update.mockRejectedValue(new Error("画幅保存失败"));
  const pending = createDeferred<Awaited<ReturnType<typeof API.updateOverview>>>();
  story.mockReturnValueOnce(pending.promise).mockRejectedValueOnce(conflict);
  const synopsis = await screen.findByLabelText("梗概");
  const genre = screen.getByLabelText("题材");
  if (scenario !== "仅保存梗概") fireEvent.click(screen.getByRole("radio", { name: /横屏 16:9/ }));
  fireEvent.change(synopsis, { target: { value: "初稿" } });
  fireEvent.click(saveButton());
  fireEvent.change(synopsis, { target: { value: "续稿" } });
  fireEvent.change(genre, { target: { value: "科幻" } });
  if (scenario === "梗概响应丢失") pending.reject(new TypeError("失联"));
  else pending.resolve({ success: true, updated_at: writtenAt, overview });

  await waitFor(() => expect(saveButton()).toBeEnabled());
  fireEvent.click(saveButton());
  expect(await screen.findByText(/故事设定冲突/)).toBeInTheDocument();
  expect(update).toHaveBeenCalledTimes(scenario === "梗概保存后画幅失败" ? 1 : 0);
  expect(story).toHaveBeenLastCalledWith("demo", { synopsis: "续稿", genre: "科幻" }, { synopsis: "初稿", genre: "冒险" });
  expect(synopsis).toHaveValue("续稿");
  expect(genre).toHaveValue("科幻");
  expect(screen.getByLabelText("世界观")).toHaveValue(scenario === "梗概响应丢失" ? "" : "另窗世界观");

  fireEvent.click(screen.getByRole("button", { name: "放弃修改" }));
  expect(synopsis).toHaveValue("初稿");
  expect(genre).toHaveValue("悬疑");
  expect(screen.getByLabelText("世界观")).toHaveValue("另窗世界观");
});

it.each(["核对已写入的梗概", "重试时续写题材", "重试前已改题材"])("回执和首次回读都失联，%s时保留已读到的外部版本", async (scenario) => {
  const { project, read, story } = openSettings({ genre: "冒险" });
  const remote = { ...project, overview: { synopsis: "初稿", genre: "悬疑", theme: "另窗主题" } };
  const retry = createDeferred<Awaited<ReturnType<typeof API.getWorkspace>>>();
  read.mockRejectedValueOnce(new TypeError("断网")).mockReturnValueOnce(retry.promise)
    .mockResolvedValue(makeWorkspaceResponse(remote));
  story.mockRejectedValueOnce(new TypeError("失联")).mockRejectedValue(conflict);
  fireEvent.change(await screen.findByLabelText("梗概"), { target: { value: "初稿" } });
  fireEvent.click(saveButton());
  await screen.findByText(/失联/);
  act(() => useProjectsStore.getState().setCurrentProject("demo", remote));
  const genre = screen.getByLabelText("题材");
  const editGenre = () => fireEvent.change(genre, { target: { value: "科幻" } });
  if (scenario === "重试前已改题材") editGenre();
  fireEvent.click(saveButton());
  if (scenario === "重试时续写题材") editGenre();
  if (scenario === "重试前已改题材") fireEvent.change(screen.getByLabelText("梗概"), { target: { value: "续稿" } });
  await act(async () => retry.resolve(makeWorkspaceResponse(remote)));

  const clean = scenario === "核对已写入的梗概";
  if (scenario === "重试时续写题材") fireEvent.click(saveButton());
  await screen.findByText(clean ? "已保存" : /故事设定冲突/);
  expect(story.mock.calls.slice(1)).toEqual(clean ? [] : [["demo", { genre: "科幻" }, { genre: "冒险" }]]);
  expect(genre).toHaveValue(clean ? "悬疑" : "科幻");
  if (clean) editGenre();
  expect(screen.getByLabelText("梗概")).toHaveValue(scenario === "重试前已改题材" ? "续稿" : "初稿");
  expect(screen.getByLabelText("主题")).toHaveValue("另窗主题");
  fireEvent.click(screen.getByRole("button", { name: "放弃修改" }));
  expect(genre).toHaveValue("悬疑");
});

it.each(["立即回读", "首次回读失败"])("失联后%s，仍能把保存时改回的原文写到中间稿上", async (scenario) => {
  const { project, read, story } = openSettings({ synopsis: " 原文 " });
  const pending = createDeferred<Awaited<ReturnType<typeof API.updateOverview>>>();
  const overview = { synopsis: "原文" };
  story.mockReturnValueOnce(pending.promise).mockResolvedValueOnce({ success: true, updated_at: writtenAt, overview });
  if (scenario === "首次回读失败") read.mockRejectedValueOnce(new TypeError("断网"));
  read.mockResolvedValueOnce(makeWorkspaceResponse({ ...project, overview: { synopsis: "中间稿" } }))
    .mockResolvedValue(makeWorkspaceResponse({ ...project, overview }));
  const synopsis = await screen.findByLabelText("梗概");
  fireEvent.change(synopsis, { target: { value: "中间稿" } });
  fireEvent.click(saveButton());
  fireEvent.change(synopsis, { target: { value: " 原文 " } });
  pending.reject(new TypeError("失联"));

  await waitFor(() => expect(saveButton()).toBeEnabled());
  expect(screen.queryByRole("alert")?.textContent).toBe(scenario === "立即回读" ? undefined : "保存失败：失联");
  expect(synopsis).toHaveValue(" 原文 ");
  fireEvent.click(saveButton());
  expect(await screen.findByText("已保存")).toBeInTheDocument();
  expect(story.mock.calls).toEqual([
    ["demo", { synopsis: "中间稿" }, { synopsis: " 原文 " }],
    ["demo", { synopsis: "原文" }, { synopsis: "中间稿" }],
  ]);
});

it.each(["只吻合一项", "明确冲突"])("%s时不确认失联的整批修改，也不越过故事冲突交付画幅", async (scenario) => {
  const { project, read, story, update } = openSettings({ synopsis: "原文", genre: "冒险" });
  const changes = { synopsis: "初稿", genre: "科幻" };
  const overview = scenario === "明确冲突" ? changes : { ...changes, genre: "悬疑" };
  read.mockResolvedValue(makeWorkspaceResponse({ ...project, overview }));
  story.mockRejectedValueOnce(scenario === "明确冲突" ? conflict : new TypeError("失联")).mockRejectedValue(conflict);
  fireEvent.change(await screen.findByLabelText("梗概"), { target: { value: "初稿" } });
  fireEvent.change(screen.getByLabelText("题材"), { target: { value: "科幻" } });
  fireEvent.click(screen.getByRole("radio", { name: /横屏 16:9/ }));
  fireEvent.click(saveButton());
  await screen.findByText(/失联|故事设定冲突/);
  fireEvent.click(saveButton());
  await waitFor(() => expect(saveButton()).toBeEnabled());
  expect(screen.getByText(/故事设定冲突/)).toBeInTheDocument();
  expect(story).toHaveBeenNthCalledWith(2, "demo", changes, { synopsis: "原文", genre: "冒险" });
  expect(update).not.toHaveBeenCalled();
});

it.each(["失联", "明确冲突", "冲突后首次回读失败"])("保存中改回原文，%s时只重验被另窗改写的字段，放弃才采用另窗内容", async (scenario) => {
  const { project, read, story } = openSettings({ synopsis: "原文", genre: "冒险" });
  const pending = createDeferred<Awaited<ReturnType<typeof API.updateOverview>>>();
  story.mockReturnValueOnce(pending.promise).mockRejectedValue(conflict);
  const offline = scenario === "冲突后首次回读失败";
  if (offline) read.mockRejectedValueOnce(new TypeError("断网"));
  const overview = { synopsis: "另窗梗概", genre: "冒险", theme: "另窗主题" };
  read.mockResolvedValue(makeWorkspaceResponse({ ...project, overview }));
  const synopsis = await screen.findByLabelText("梗概");
  const genre = screen.getByLabelText("题材");
  fireEvent.change(synopsis, { target: { value: "中间稿" } });
  if (offline) fireEvent.change(genre, { target: { value: "科幻" } });
  fireEvent.click(saveButton());
  fireEvent.change(synopsis, { target: { value: "原文" } });
  if (offline) fireEvent.change(genre, { target: { value: "冒险" } });
  const failure = scenario === "失联" ? new TypeError("失联") : conflict;
  pending.reject(failure);
  expect(await screen.findByRole("alert")).toHaveTextContent(failure.message);
  expect(synopsis).toHaveValue("原文");
  expect(saveButton()).toBeEnabled();
  fireEvent.click(saveButton());
  await waitFor(() => expect(saveButton()).toBeEnabled());
  expect(screen.getByRole("alert")).toHaveTextContent("故事设定冲突");
  expect(story).toHaveBeenNthCalledWith(2, "demo", { synopsis: "原文" }, { synopsis: "原文" });
  expect(synopsis).toHaveValue("原文");
  fireEvent.click(screen.getByRole("button", { name: "放弃修改" }));
  expect(synopsis).toHaveValue("另窗梗概");
  expect(screen.getByLabelText("主题")).toHaveValue("另窗主题");
});

it("仅去掉梗概首尾空格时不写入，下一次编辑采用已读到的外部主题", async () => {
  const { project, read, story, update } = openSettings({ synopsis: "原文", theme: "旧主题" });
  const remote = { ...project, overview: { synopsis: "原文", theme: "新主题" } };
  fireEvent.change(await screen.findByLabelText("梗概"), { target: { value: " 原文 " } });
  act(() => useProjectsStore.getState().setCurrentProject("demo", remote));
  expect(screen.getByText("此内容已在别处更新")).toBeInTheDocument();
  read.mockResolvedValue(makeWorkspaceResponse(remote));
  fireEvent.click(saveButton());
  await waitFor(() => expect(screen.getByLabelText("主题")).toHaveValue("新主题"));
  expect(story).not.toHaveBeenCalled();
  expect(update).not.toHaveBeenCalled();
  const overview = { ...remote.overview, theme: "合稿" };
  story.mockResolvedValue({ success: true, updated_at: writtenAt, overview });
  read.mockResolvedValue(makeWorkspaceResponse({ ...project, overview }));
  fireEvent.change(screen.getByLabelText("主题"), { target: { value: "合稿" } });
  fireEvent.click(saveButton());
  await waitFor(() => expect(story).toHaveBeenCalledWith("demo", { theme: "合稿" }, { theme: "新主题" }));
});

it.each([
  ["新稿", "另窗主题"],
  ["原文", ""],
])("写入成功但回读失败时保留回执，刷新恢复后显示另窗确认的%s", async (synopsis, theme) => {
  const { project, read, story } = openSettings({ synopsis: "原文" });
  story.mockResolvedValue({ success: true, updated_at: writtenAt, overview: { synopsis: "新稿" } });
  read.mockRejectedValue(new TypeError("断网"));
  fireEvent.change(await screen.findByLabelText("梗概"), { target: { value: "新稿" } });
  fireEvent.click(saveButton());
  await waitFor(() => expect(useAppStore.getState().toast?.text).toMatch(/刷新失败/));
  expect(screen.getByLabelText("梗概")).toHaveValue("新稿");
  expect(screen.queryByRole("button", { name: "保存" })).not.toBeInTheDocument();
  act(() => useProjectsStore.getState().setCurrentProject("demo", {
    ...project, overview: { synopsis, theme },
    metadata: { created_at: "2025-12-31T00:00:00Z", updated_at: "2026-01-01T00:00:00.000501Z" },
  }));
  expect(screen.getByLabelText("梗概")).toHaveValue(synopsis);
  expect(screen.getByLabelText("主题")).toHaveValue(theme);
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(story).toHaveBeenCalledOnce();
});

it("切换图片模型后保留各自未保存的画质，保存时提交两项", async () => {
  const { update } = openSettings({}, ["p/alpha", "p/beta"]);
  update.mockReturnValue(createDeferred<Awaited<ReturnType<typeof API.updateProject>>>().promise);
  const user = userEvent.setup();
  const choose = async (name: string, option: RegExp) => {
    await user.click(await screen.findByRole("combobox", { name }));
    await user.click(await screen.findByRole("option", { name: option }));
  };
  await choose("画质", /high/);
  await choose("默认图片模型", /beta/);
  await choose("画质", /low/);
  await choose("默认图片模型", /alpha/);
  expect(screen.getByRole("combobox", { name: "画质" })).toHaveTextContent("high");
  await user.click(saveButton());
  expect(update).toHaveBeenCalledWith("demo", expect.objectContaining({ model_settings: {
    "p/alpha": expect.objectContaining({ quality: "high" }), "p/beta": expect.objectContaining({ quality: "low" }),
  } }));
});
