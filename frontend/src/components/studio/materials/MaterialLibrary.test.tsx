import * as viewport from "@/hooks/useIsMobile";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import { materialsApi, materialUrl } from "@/api/materials";
import { useAuthStore } from "@/stores/auth-store";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { useTasksStore } from "@/stores/tasks-store";
import { makeTask } from "@/test/factories";
import { seedTasks } from "@/test/task-state";
import { createDeferred } from "@/test/deferred";
import type { FreeGenerationResponse, MaterialRecord, ProjectSourceItem } from "@/types/materials";
import { galleryCache } from "../navigation-cache";
import { useStudioStore } from "../studio-store";
import { Gallery } from "./Gallery";
import { MaterialLibrary } from "./MaterialLibrary";

const photo: MaterialRecord = {
  id: "mat_0000000000000001",
  name: "月色",
  scope: "project",
  media_type: "image",
  relative_path: "materials/images/moon.png",
  extension: ".png",
  favorite: false,
  content_version_id: "v1",
  content_digest: "d",
  size_bytes: 123,
  width: 900,
  height: 1600,
  duration_seconds: null,
  has_audio: null,
  loudness_lufs: null,
  source_kind: "generated",
  source_detail: null,
  prompt: "月光",
  generation_params: { model: "p/old", aspect_ratio: "9:16" },
  created_at: "2026-09-15",
  updated_at: "2026-09-15",
};
const source: ProjectSourceItem = {
  read_only: true,
  source_category: "storyboard",
  media_type: "image",
  name: "Shot3",
  version: 2,
  current: true,
  resource_type: "storyboards",
  resource_id: "Shot3",
  relative_path: "storyboards/scene_Shot3.png",
};
const page = <T,>(...items: T[]) => ({ items, total: items.length, limit: 50, offset: 0 });
beforeEach(() => {
  localStorage.clear();
  useAppStore.setState((s) => ({ capabilitiesRevision: s.capabilitiesRevision + 1 }));
  vi.spyOn(API, "getSystemConfig").mockResolvedValue({
    settings: {
      default_image_backend: "p/new",
      default_video_backend: "",
      video_generate_audio: false,
      video_poll_timeout_seconds: 3600,
    },
    options: { image_backends: ["p/new"], video_backends: [], text_backends: [] },
  });
  vi.spyOn(API, "getProviders").mockRejectedValue(new Error("offline"));
  vi.spyOn(API, "listCustomProviders").mockRejectedValue(new Error("offline"));
  vi.spyOn(materialsApi, "list").mockResolvedValue(page(photo));
  vi.spyOn(materialsApi, "sources").mockResolvedValue(page(source));
  vi.spyOn(materialsApi, "estimate").mockImplementation(async (_, draft) => ({
    target_count: 1,
    count_per_target: draft.count,
    total_calls: draft.count,
    estimated_cost: 2,
    currency: "USD",
    model: "p/new",
    resolved_params: {
      ...draft,
      model: "p/new",
      resolution: "1K",
      generate_audio: null,
      duration_seconds: null,
      references: [],
    },
    capabilities: { resolutions: ["1K"], durations: [], max_reference_images: 4 },
  }));
});
afterEach(() => {
  useTasksStore.setState(useTasksStore.getInitialState(), true);
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
  vi.restoreAllMocks();
});

it("keeps the mobile composer collapsed until opened and restores the draft when attaching references", async () => {
  vi.spyOn(viewport, "useIsMobile").mockReturnValue(true);
  const user = userEvent.setup();
  render(<MaterialLibrary projectName="demo" />);
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /描述想生成的画面.*开始生成/ }));
  const sheet = within(await screen.findByRole("dialog", { name: "开始生成" }));
  await user.type(sheet.getByRole("textbox"), "雨夜");
  await user.click(sheet.getByRole("button", { name: "关闭" }));
  await user.click(await screen.findByRole("button", { name: "用作参考" }));
  const reopened = within(await screen.findByRole("dialog", { name: "开始生成" }));
  expect(reopened.getByRole("textbox")).toHaveValue("雨夜");
  expect(reopened.getByRole("button", { name: /参考图 · 月色/ })).toBeVisible();
  await user.click(reopened.getByRole("button", { name: "关闭" }));
  expect(await screen.findByRole("button", { name: /雨夜.*参考图\s*1.*开始生成/ })).toBeVisible();
  await user.click(screen.getByRole("button", { name: /更多操作 · 月色/ }));
  await user.click(await screen.findByRole("button", { name: "生成视频" }));
  const video = within(await screen.findByRole("dialog", { name: "开始生成" }));
  expect(video.getByRole("button", { name: /首帧 · 月色/ })).toBeVisible();
  expect(video.getByRole("button", { name: "视频" })).toHaveAttribute("aria-pressed", "true");
});

it("guides users to Settings without estimating an unconfigured image or video model", async () => {
  const config = await API.getSystemConfig();
  vi.mocked(API.getSystemConfig).mockResolvedValue({
    ...config,
    settings: { ...config.settings, default_image_backend: "" },
    options: { ...config.options, image_backends: [] },
  });
  vi.useFakeTimers();
  render(<MaterialLibrary />);
  const generate = screen.getByRole("button", { name: "开始生成" });
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "moon" } });
  for (const type of ["图片", "视频"]) {
    fireEvent.click(within(screen.getByRole("group", { name: "开始生成" })).getByRole("button", { name: type }));
    await act(async () => vi.advanceTimersByTimeAsync(500));
    expect(materialsApi.estimate).not.toHaveBeenCalled();
    expect(generate).toBeDisabled();
    expect(screen.getByText(`请在设置中配置${type}模型`)).toBeVisible();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  }
});

function filterBy(label: string) {
  fireEvent.click(within(screen.getByRole("group", { name: "全部类型" })).getByRole("button", { name: label }));
}

function renderGallery() {
  return render(<Gallery>{(_item, preview) => preview}</Gallery>);
}

it.each([
  { items: [photo], label: "月色" },
  { items: [], label: "上传素材，或在下方生成图片和视频" },
])("restores $label immediately while refreshing the gallery", async ({ items, label }) => {
  const refresh = createDeferred<ReturnType<typeof page<MaterialRecord>>>();
  vi.mocked(materialsApi.list).mockResolvedValueOnce(page(...items)).mockReturnValueOnce(refresh.promise);
  const first = renderGallery();
  await screen.findByText(label);
  first.unmount();

  renderGallery();
  const region = screen.getByRole("region", { name: "素材" });
  const gallery = within(region);
  expect(gallery.getByText(label)).toBeVisible();
  expect(region).toHaveAttribute("aria-busy", "true");
  expect(gallery.queryByRole("status")).not.toBeInTheDocument();
  await act(async () => refresh.resolve(page({ ...photo, name: "新图" })));
  expect(gallery.getByText("新图")).toBeVisible();
});

it("does not show the previous session's gallery during a new session's first request", async () => {
  const first = renderGallery();
  await screen.findByText("月色");
  first.unmount();

  const { sessionVersion } = useAuthStore.getState();
  const request = createDeferred<ReturnType<typeof page<MaterialRecord>>>();
  try {
    useAuthStore.setState({ sessionVersion: sessionVersion + 1 });
    vi.mocked(materialsApi.list).mockReturnValueOnce(request.promise);
    renderGallery();
    expect(screen.getByRole("region", { name: "素材" })).toHaveAttribute("aria-busy", "true");
    expect(screen.queryByText("月色")).not.toBeInTheDocument();
    await act(async () => request.resolve(page<MaterialRecord>()));
    expect(screen.getByText("上传素材，或在下方生成图片和视频")).toBeVisible();
  } finally {
    useAuthStore.setState({ sessionVersion });
  }
});

it("invalidates picker gallery cache after deleting a material in the library", async () => {
  const pickerRefresh = createDeferred<ReturnType<typeof page<MaterialRecord>>>();
  vi.mocked(materialsApi.list)
    .mockResolvedValueOnce(page(photo))
    .mockResolvedValueOnce(page(photo))
    .mockResolvedValueOnce(page<MaterialRecord>())
    .mockReturnValueOnce(pickerRefresh.promise);
  vi.spyOn(materialsApi, "remove").mockResolvedValueOnce(undefined);
  const user = userEvent.setup();

  const picker = render(<Gallery picker>{(_item, card) => card}</Gallery>);
  await screen.findByText("月色");
  picker.unmount();

  const library = render(<MaterialLibrary />);
  await screen.findByText("月色");
  await user.click(screen.getByRole("button", { name: "更多操作 · 月色" }));
  await user.click(await screen.findByRole("button", { name: "删除" }));
  await user.click(within(await screen.findByRole("dialog", { name: "删除" })).getByRole("button", { name: "确认" }));
  await screen.findByText("上传素材，或在下方生成图片和视频");
  library.unmount();

  render(<Gallery picker>{(_item, card) => card}</Gallery>);
  expect(screen.queryByText("月色")).not.toBeInTheDocument();
  await act(async () => pickerRefresh.resolve(page<MaterialRecord>()));
  expect(await screen.findByText("暂无匹配内容")).toBeVisible();
});

it("shows a masonry skeleton once and keeps shared cards through slow filtering and reordering", async () => {
  const first = createDeferred<ReturnType<typeof page<MaterialRecord>>>();
  const next = createDeferred<ReturnType<typeof page<MaterialRecord>>>();
  vi.mocked(materialsApi.list).mockReturnValueOnce(first.promise).mockReturnValueOnce(next.promise);
  renderGallery();
  const region = screen.getByRole("region", { name: "素材" });
  expect(within(region).getByRole("status", { name: "加载中…" })).toHaveAttribute("aria-busy", "true");
  await act(async () => {
    first.resolve(page({ ...photo, relative_path: "other.mp4", media_type: "video", name: "视频一" }, photo));
  });
  const card = within(region).getByText("月色").closest("article");
  region.scrollTop = 350;
  filterBy("图片");
  expect(region).toHaveAttribute("aria-busy", "true");
  expect(region.scrollTop).toBe(0);
  expect(card).toBeInTheDocument();
  expect(within(region).queryByRole("status")).not.toBeInTheDocument();
  await act(async () => next.resolve(page(photo)));
  expect(region).toHaveAttribute("aria-busy", "false");
  expect(within(region).queryByText("视频一")).not.toBeInTheDocument();
  expect(within(region).getByText("月色").closest("article")).toBe(card);
});

it("reuses decoded thumbnails and replaces a failed load with a visible fallback", async () => {
  const image = { ...photo, relative_path: "materials/images/cached.png" };
  vi.mocked(materialsApi.list).mockImplementation(async (_, params) =>
    params.get("media_type") === "audio" ? page<MaterialRecord>() : page(image),
  );
  renderGallery();
  const thumbnail = async () => (await screen.findByRole("article")).querySelector("img")!;
  const first = await thumbnail();
  expect(first).toHaveAttribute("data-ready", "false");
  fireEvent.load(first);
  expect(first).toHaveAttribute("data-ready", "true");
  filterBy("音频");
  await waitFor(() => expect(first).not.toBeInTheDocument());
  filterBy("全部");
  const cached = await thumbnail();
  expect(cached).toHaveAttribute("data-ready", "true");
  expect(cached).toHaveAttribute("decoding", "sync");
  fireEvent.error(cached);
  expect(screen.getByRole("img", { name: "加载失败" })).toBeVisible();
});

it("shows only active free generations for this scope and media filter, including in an empty library", async () => {
  const global = { project_name: null, scope_kind: "global" as const };
  seedTasks([
    makeTask({
      ...global,
      task_id: "i",
      task_type: "free_image",
      media_type: "image",
      payload: { spec: { prompt: "全局图", aspect_ratio: "3:4" } },
    }),
    makeTask({ ...global, task_id: "v", task_type: "free_video", status: "running", payload: { prompt: "全局视频" } }),
    makeTask({ ...global, task_id: "x", task_type: "free_image", status: "failed", payload: { prompt: "失败图" } }),
    makeTask({ task_id: "p", task_type: "free_image", payload: { prompt: "项目图" } }),
    makeTask({ task_id: "s", task_type: "storyboard", payload: { prompt: "分镜图" } }),
  ]);
  vi.mocked(materialsApi.list).mockResolvedValue(page<MaterialRecord>());
  const { rerender } = render(<MaterialLibrary />);
  const gallery = () => screen.getByRole("region", { name: "素材" });
  await waitFor(() => expect(gallery()).toHaveAttribute("aria-busy", "false"));
  expect(gallery()).toHaveTextContent(/排队中.*全局图/);
  expect(gallery()).toHaveTextContent(/生成中.*全局视频/);
  expect(gallery()).not.toHaveTextContent(/项目图|失败图/);
  expect(screen.getByText("全局图").closest("article")).toHaveStyle({ aspectRatio: "0.75" });
  filterBy("图片");
  expect(gallery()).toHaveTextContent("全局图");
  expect(gallery()).not.toHaveTextContent("全局视频");
  filterBy("视频");
  expect(gallery()).toHaveTextContent("全局视频");
  expect(gallery()).not.toHaveTextContent("全局图");
  filterBy("音频");
  expect(gallery()).not.toHaveTextContent(/全局图|全局视频/);
  filterBy("全部");
  rerender(<MaterialLibrary projectName="proj" />);
  expect(gallery()).toHaveTextContent("项目图");
  expect(gallery()).not.toHaveTextContent(/全局图|全局视频|分镜图/);
  fireEvent.click(screen.getByRole("button", { name: "项目已有" }));
  expect(await screen.findByText("Shot3")).toBeVisible();
  expect(gallery()).not.toHaveTextContent("项目图");
});

it("only shows pending generations under compatible source and favorite filters", async () => {
  const user = userEvent.setup();
  seedTasks([makeTask({ project_name: "demo", task_type: "free_image", payload: { prompt: "日落" } })]);
  vi.mocked(materialsApi.list).mockResolvedValue(page<MaterialRecord>());
  render(<MaterialLibrary projectName="demo" />);
  expect(await screen.findByText("日落")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "筛选与排序" }));
  const source = screen.getByRole("combobox", { name: "全部来源" });
  await user.click(source);
  await user.click(await screen.findByRole("option", { name: "上传" }));
  expect(await screen.findByText("暂无匹配内容")).toBeVisible();
  await user.click(source);
  await user.click(await screen.findByRole("option", { name: "生成" }));
  expect(await screen.findByText("日落")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "只看收藏" }));
  expect(await screen.findByText("暂无匹配内容")).toBeVisible();
});

it("holds the generating tile until a concurrent materials refresh delivers the result", async () => {
  const pending = createDeferred<ReturnType<typeof page<MaterialRecord>>>();
  vi.mocked(materialsApi.list).mockResolvedValueOnce(page<MaterialRecord>()).mockReturnValueOnce(pending.promise);
  seedTasks([makeTask({ project_name: "demo", task_type: "free_video", payload: { prompt: "日落" } })]);
  render(<MaterialLibrary projectName="demo" />);
  const region = screen.getByRole("region", { name: "素材" });
  await waitFor(() => expect(region).toHaveAttribute("aria-busy", "false"));
  act(() => {
    window.dispatchEvent(new CustomEvent("project-materials-change", { detail: "demo" }));
  });
  act(() => seedTasks([]));
  expect(region).toHaveTextContent("日落");
  await act(async () => pending.resolve(page({ ...photo, media_type: "video", relative_path: "sunset.mp4" })));
  expect(region).not.toHaveTextContent("日落");
  const video = region.querySelector("video")!;
  fireEvent.loadedData(video);
  expect(video).toHaveAttribute("data-ready", "true");
});

it("fills the first row then places each new card below the shortest stack", async () => {
  const items = [1600, 450, 900, 1600, 0, 900].map((height, i): MaterialRecord => ({
    ...photo,
    id: String(i),
    relative_path: `materials/${i}`,
    name: `素材${i}`,
    media_type: height ? "image" : "audio",
    height,
  }));
  vi.mocked(materialsApi.list).mockResolvedValue(page(...items));
  renderGallery();
  const cards = await screen.findAllByRole("article");
  expect(cards).toHaveLength(6);
  const columns = Array.from({ length: 4 }, (_, index) =>
    cards.filter((card) => card.style.gridColumn === String(index + 1))
      .map((card) => within(card).getByText(/^素材\d$/).textContent),
  );
  expect(columns).toEqual([["素材0"], ["素材1", "素材4"], ["素材2", "素材5"], ["素材3"]]);
});

it("keeps read-only sources out of deletion and saves the selected version", async () => {
  const user = userEvent.setup();
  const save = vi.spyOn(materialsApi, "saveFromTarget").mockResolvedValue(photo);
  render(<MaterialLibrary projectName="demo" />);
  expect(screen.getByRole("button", { name: "我的素材" })).toHaveAttribute("aria-pressed", "true");
  await user.click(screen.getByRole("button", { name: "项目已有" }));
  await user.click(await screen.findByRole("button", { name: /更多操作 · Shot3/ }));
  expect(screen.queryByRole("button", { name: /删除|批量管理/ })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "保存到项目素材库" }));
  expect(save).toHaveBeenCalledWith("demo", source);
});

it("我的素材仍按素材 ID 保存到全局", async () => {
  const promote = vi.spyOn(materialsApi, "promote").mockResolvedValue({ ...photo, scope: "global" });
  render(<MaterialLibrary projectName="demo" />);
  await userEvent.click(await screen.findByRole("button", { name: "更多操作 · 月色" }));
  await userEvent.click(await screen.findByRole("button", { name: "保存到全局" }));
  expect(promote).toHaveBeenCalledWith("demo", photo.id);
});

it("直接保存项目已有的指定版本，提交防重，失败重试沿用操作 ID，成功后可另存", async () => {
  const user = userEvent.setup();
  const pending = createDeferred<MaterialRecord>();
  const globalKey = `${useAuthStore.getState().sessionVersion}\0\0recent`;
  galleryCache.set(globalKey, { items: [], total: 0, pages: 1 });
  const save = vi.spyOn(materialsApi, "saveToGlobal").mockReturnValueOnce(pending.promise).mockResolvedValue({ ...photo, scope: "global" });
  const open = async () => {
    await user.click(await screen.findByRole("button", { name: "更多操作 · Shot3" }));
    return screen.findByRole("button", { name: "保存到全局素材库" });
  };
  render(<MaterialLibrary projectName="demo" />);
  await user.click(screen.getByRole("button", { name: "项目已有" }));
  await user.click(await open());
  expect(save).toHaveBeenCalledWith("demo", {
    resource_type: "storyboards", resource_id: "Shot3", version: 2, operation_id: expect.any(String),
  });
  const retry = await open();
  expect(retry).toBeDisabled();
  await user.click(retry);
  expect(save).toHaveBeenCalledTimes(1);
  await act(async () => pending.reject(new Error("存储不可用")));
  expect(useAppStore.getState().toast).toMatchObject({ tone: "error", text: "存储不可用" });
  expect(galleryCache.get(globalKey)).toBeDefined();
  await user.click(retry);
  expect(galleryCache.get(globalKey)).toBeUndefined();
  expect(useAppStore.getState().toast).toMatchObject({ tone: "success", text: "已保存到全局素材库" });
  await user.click(await open());
  expect(save).toHaveBeenCalledTimes(3);
  const [first, again, next] = save.mock.calls.map(([, request]) => request.operation_id);
  expect(first).toBe(again);
  expect(next).toEqual(expect.any(String));
  expect(next).not.toBe(first);
});

function reorderedProject() {
  useProjectsStore.setState({
    currentProjectName: "demo",
    currentProjectData: {
      title: "Demo", style: "", content_mode: "drama", characters: {},
      episodes: [
        { episode: 8, title: "开场", script_file: "script.json" },
        { episode: 4, title: "尾声", script_file: "ending.json" },
      ],
    },
  });
}

it("lists timelines by stable ID and drops the previous episode's load error on change", async () => {
  reorderedProject();
  const user = userEvent.setup();
  const timelines = vi.spyOn(API, "listEditTimelines")
    .mockRejectedValueOnce(new Error("加载失败"))
    .mockResolvedValue({ timelines: [] });
  render(<MaterialLibrary projectName="demo" />);
  await user.click(await screen.findByRole("button", { name: /更多操作 · 月色/ }));
  await user.click(await screen.findByRole("button", { name: "添加到剪辑" }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(await dialog.findByRole("alert")).toHaveTextContent("加载失败");
  expect(timelines).toHaveBeenCalledWith("demo", 8, expect.anything());
  await user.click(dialog.getByRole("combobox", { name: "分集" }));
  await user.click(await screen.findByRole("option", { name: /尾声/ }));
  expect(timelines).toHaveBeenLastCalledWith("demo", 4, expect.anything());
  expect(await dialog.findByText("暂无匹配内容")).toBeVisible();
  expect(dialog.queryByRole("alert")).not.toBeInTheDocument();
  expect(dialog.getByRole("combobox", { name: "分集" })).toHaveTextContent("第 2 集 · 尾声");
});

it("filters owned items by prompt and reports timeline impact before trashing", async () => {
  reorderedProject();
  const user = userEvent.setup();
  const remove = vi.spyOn(materialsApi, "remove").mockResolvedValue({});
  vi.spyOn(materialsApi, "impact").mockResolvedValue({
    material_id: photo.id,
    active_usages: [{ file: "script.json", path: "/image" }, { file: "unknown.json", path: "/image" }],
    active_tasks: [{ task_id: "internal-task-id", status: "running" }],
    current_timelines: [],
    historical_revisions: [{ episode: 4, timeline_id: "t", name: "初剪", revision: 7, paths: ["/clips"] }],
  });
  render(<MaterialLibrary projectName="demo" />);
  vi.useFakeTimers();
  fireEvent.change(screen.getByRole("searchbox"), { target: { value: "月光" } });
  filterBy("图片");
  await act(() => vi.runOnlyPendingTimersAsync());
  vi.useRealTimers();
  expect(vi.mocked(materialsApi.list).mock.lastCall?.[1].get("q")).toBe("月光");
  expect(vi.mocked(materialsApi.list).mock.lastCall?.[1].get("media_type")).toBe("image");
  await user.click(await screen.findByRole("button", { name: /更多操作 · 月色/ }));
  await user.click(screen.getByRole("button", { name: "删除" }));
  const dialog = within(await screen.findByRole("dialog", { name: "删除" }));
  expect(await dialog.findByText(/初剪.*v7/)).toHaveTextContent("第 2 集 · 尾声");
  expect(dialog.getByText(/正在使用.*脚本.*进行中 1/)).toHaveTextContent("第 1 集 · 开场");
  expect(dialog.queryByText(/script.json|internal-task-id/)).not.toBeInTheDocument();
  expect(remove).not.toHaveBeenCalled();
  await user.click(dialog.getByRole("button", { name: "确认" }));
  expect(remove).toHaveBeenCalledWith("demo", photo.id);
});

it("preserves gallery position and draft when a preview model is unavailable", async () => {
  const user = userEvent.setup();
  render(<MaterialLibrary projectName="demo" />);
  await user.click(await screen.findByRole("button", { name: "用作参考" }));
  const prompt = screen.getByRole("textbox");
  fireEvent.change(prompt, { target: { value: "我的草稿" } });
  const region = screen.getByRole("region", { name: "素材" });
  region.scrollTop = 138;
  await user.click(within(region).getByRole("button", { name: /^月色/ }));
  const dialog = within(await screen.findByRole("dialog"));
  await user.click(dialog.getByRole("button", { name: "复用参数" }));
  await user.click(dialog.getByRole("button", { name: "关闭" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("模型不可用，请重新选择");
  expect(prompt).toHaveValue("我的草稿");
  expect(screen.getByRole("button", { name: /参考图 · 月色/ })).toBeVisible();
  expect(screen.getByRole("region", { name: "素材" }).scrollTop).toBe(138);
});

it("locks in-flight generation, retries the same intent and assigns a fresh id after success", async () => {
  const first = createDeferred<FreeGenerationResponse>();
  const submit = vi
    .spyOn(materialsApi, "generate")
    .mockImplementationOnce(() => first.promise)
    .mockResolvedValue({} as FreeGenerationResponse);
  vi.useFakeTimers();
  await act(async () => { render(<MaterialLibrary />); });
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "a moon" } });
  const button = screen.getByRole("button", { name: "开始生成" });
  await act(() => vi.runOnlyPendingTimersAsync());
  expect(button).toBeEnabled();
  expect(screen.getByText("预计 1 次 · $2.00")).toBeVisible();
  expect(screen.queryByRole("combobox", { name: "分辨率" })).not.toBeInTheDocument();
  fireEvent.click(button);
  await act(async () => { fireEvent.click(button); });
  expect(submit).toHaveBeenCalledOnce();
  await act(async () => first.reject(new Error("network")));
  await act(async () => { fireEvent.click(button); });
  expect(submit).toHaveBeenCalledTimes(2);
  await act(async () => { fireEvent.click(button); });
  expect(submit).toHaveBeenCalledTimes(3);
  const ids = submit.mock.calls.map(([, body]) => body.client_request_id);
  expect(ids[0]).toBeTruthy();
  expect(ids[0]).toBe(ids[1]);
  expect(ids[2]).not.toBe(ids[1]);
});

it("refreshes global candidates, compares siblings and restores the draft after reuse", async () => {
  const user = userEvent.setup();
  const evaluation = {
    score: 96, confidence: 1, auto_selected: true,
  };
  const first: MaterialRecord = {
    ...photo,
    scope: "global",
    relative_path: "global_materials/images/one.png",
    generation_params: { model: "p/new", candidate_group_id: "A", candidate_index: 0, count: 2, evaluation },
  };
  const sibling = {
    ...first,
    id: "two",
    name: "夜色",
    relative_path: "global_materials/images/two.png",
    generation_params: { ...first.generation_params, candidate_index: 1,
      evaluation: { ...evaluation, auto_selected: false, score: 41 },
    },
  };
  vi.mocked(materialsApi.list).mockResolvedValueOnce(page(first)).mockResolvedValue(page(first, sibling));
  render(<MaterialLibrary />);
  expect(await screen.findByRole("button", { name: /^月色/ })).toBeVisible();
  expect(screen.queryByRole("button", { name: /^夜色/ })).not.toBeInTheDocument();
  act(() => {
    window.dispatchEvent(new Event("global-materials-change"));
  });
  expect(await screen.findByRole("button", { name: /^夜色/ })).toBeVisible();
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "海浪" } });
  await user.click(screen.getByRole("button", { name: /^月色/ }));
  const dialog = within(await screen.findByRole("dialog"));
  const compare = dialog.getByRole("combobox", { name: "对比候选 (1)" });
  expect(compare).toHaveTextContent("对比候选 (1)");
  expect(dialog.getByText("new")).toBeVisible();
  expect(dialog.getByText("PNG")).toBeVisible();
  await user.click(compare);
  await user.click(await screen.findByRole("option", { name: "候选 2 · 夜色" }));
  expect(dialog.getByRole("button", { name: "并排" })).toHaveAttribute("aria-pressed", "true");
  const viewer = screen.getByRole("dialog");
  for (const item of [first, sibling]) {
    const preview = viewer.querySelector(`img[src="${materialUrl(undefined, item, 640)}"]`);
    const full = viewer.querySelector(`img[src="${materialUrl(undefined, item)}"]`)!;
    expect(preview).toHaveAttribute("decoding", "sync");
    fireEvent.load(full);
    expect(preview).toBeInTheDocument();
    fireEvent.transitionEnd(full);
    expect(preview).not.toBeInTheDocument();
    expect(full).toBeVisible();
  }
  await user.click(dialog.getByRole("button", { name: "卷帘" }));
  expect(dialog.getByText("自动优选")).toBeVisible();
  expect(dialog.getByText("96分")).toBeVisible();
  expect(dialog.getByText("41分")).toBeVisible();
  vi.mocked(materialsApi.list).mockResolvedValue(page(
    { ...first, generation_params: { ...first.generation_params, evaluation: { ...evaluation, score: 98 } } },
    { ...sibling, generation_params: { ...sibling.generation_params, evaluation: { ...evaluation, score: 45 } } },
  ));
  act(() => { window.dispatchEvent(new Event("global-materials-change")); });
  expect(await dialog.findByText("98分")).toBeVisible();
  expect(dialog.getByText("45分")).toBeVisible();
  const wipePreview = viewer.querySelector(`img[src="${materialUrl(undefined, sibling, 640)}"]`);
  expect(wipePreview).toBeInTheDocument();
  fireEvent.load(viewer.querySelector(`img[src="${materialUrl(undefined, sibling)}"]`)!);
  await waitFor(() => expect(wipePreview).not.toBeInTheDocument());
  const slider = dialog.getByRole("slider");
  fireEvent.keyDown(slider, { key: "ArrowRight" });
  expect(slider).toHaveAttribute("aria-valuenow", "51");
  await user.click(dialog.getByRole("button", { name: "复用参数" }));
  expect(await screen.findByRole("textbox")).toHaveValue("月光");
  await user.click(screen.getByRole("button", { name: "恢复原草稿" }));
  expect(screen.getByRole("textbox")).toHaveValue("海浪");
});

it("only submits a quoted prompt by shortcut, ignoring composition and held keys", async () => {
  const submit = vi.spyOn(materialsApi, "generate").mockResolvedValue({} as FreeGenerationResponse);
  vi.useFakeTimers();
  await act(async () => { render(<MaterialLibrary />); });
  const prompt = screen.getByRole("textbox");
  fireEvent.change(prompt, { target: { value: "月色" } });
  fireEvent.keyDown(prompt, { key: "Enter", ctrlKey: true });
  await act(() => vi.runOnlyPendingTimersAsync());
  expect(screen.getByRole("button", { name: "开始生成" })).toBeEnabled();
  fireEvent.keyDown(prompt, { key: "Enter", ctrlKey: true, isComposing: true });
  fireEvent.keyDown(prompt, { key: "Enter", metaKey: true, repeat: true });
  expect(submit).not.toHaveBeenCalled();
  await act(async () => { fireEvent.keyDown(prompt, { key: "Enter", metaKey: true }); });
  expect(submit).toHaveBeenCalledOnce();
});

it("clears an empty favorites filter and resets batch selection without leaving selection mode", async () => {
  const user = userEvent.setup();
  vi.mocked(materialsApi.list).mockImplementation(async (_, params) =>
    params.has("favorite") ? page<MaterialRecord>() : page(photo),
  );
  render(<MaterialLibrary />);
  const filter = screen.getByRole("button", { name: "筛选与排序" });
  filter.focus();
  await user.keyboard("{Enter}");
  await user.click(screen.getByRole("combobox", { name: "全部来源" }));
  await user.click(await screen.findByRole("option", { name: "生成" }));
  await user.click(screen.getByRole("combobox", { name: "排序" }));
  await user.click(await screen.findByRole("option", { name: "最早创建" }));
  await user.click(screen.getByRole("button", { name: "只看收藏" }));
  await user.keyboard("{Escape}");
  expect(filter).toHaveTextContent("3");
  expect(Object.fromEntries(vi.mocked(materialsApi.list).mock.lastCall![1])).toMatchObject({
    source_kind: "generated",
    sort: "oldest",
    favorite: "true",
  });
  await user.click(screen.getByRole("button", { name: "清除筛选" }));
  await user.click(screen.getByRole("button", { name: "批量管理" }));
  const tile = await screen.findByRole("button", { name: /^月色/ });
  await user.click(tile);
  expect(tile).toHaveAttribute("aria-pressed", "true");
  await user.click(screen.getByRole("button", { name: "清空选择" }));
  expect(tile).toHaveAttribute("aria-pressed", "false");
  expect(screen.getByRole("button", { name: "删除" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "完成" }));
  expect(tile).not.toHaveAttribute("aria-pressed");
});

it("resolves renamed references from later pages of a historical draft without changing their IDs", async () => {
  useStudioStore.setState({
    materialDraft: {
      project: "demo",
      draft: {
        prompt: "山水",
        media_type: "image",
        model: "p/new",
        aspect_ratio: "16:9",
        count: 1,
        reference_inputs: [
          { kind: "material", role: "reference_image", material_id: photo.id, label: "旧名称" },
          { kind: "project_path", role: "reference_image", locator: "characters/A#1.png", label: "角色" },
        ],
      },
    },
  });
  vi.mocked(materialsApi.list).mockImplementation(async (_, params) => {
    if (!params.has("media_type")) return page<MaterialRecord>();
    return params.get("offset") === "0" ? { ...page({ ...photo, id: "different" }), total: 2 } : page(photo);
  });
  render(<MaterialLibrary projectName="demo" />);
  const chip = screen.getByRole("button", { name: /参考图 · 旧名称/ });
  const asset = screen.getByRole("button", { name: /参考图 · 角色/ });
  expect(within(asset).getByRole("presentation")).toHaveAttribute("src", expect.stringContaining("characters/A%231.png?w=160"));
  expect(await within(chip).findByRole("presentation")).toHaveAttribute(
    "src",
    expect.stringContaining("moon.png?w=160"),
  );
  await waitFor(() =>
    expect(materialsApi.estimate).toHaveBeenCalledWith(
      "demo",
      expect.objectContaining({
        reference_inputs: [
          expect.objectContaining({ material_id: photo.id }),
          expect.objectContaining({ locator: "characters/A#1.png" }),
        ],
      }),
    ),
  );
});

it("shows subscription coverage in the material composer instead of a zero price", async () => {
  const config = await API.getSystemConfig();
  const model = "agent-7/gpt-image";
  vi.mocked(API.getSystemConfig).mockResolvedValue({
    ...config,
    settings: { ...config.settings, default_image_backend: model },
    options: { ...config.options, image_backends: [model] },
  });
  vi.mocked(materialsApi.estimate).mockResolvedValue({
    model, billing_mode: "subscription", target_count: 1, count_per_target: 1, total_calls: 1,
    estimated_cost: null, currency: null,
    resolved_params: { model, media_type: "image", count: 1, aspect_ratio: "16:9", resolution: null, duration_seconds: null, generate_audio: null, references: [] },
    capabilities: { resolutions: [], durations: [], max_reference_images: 5 },
  });
  render(<MaterialLibrary projectName="demo" />);
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "海面" } });
  expect(await screen.findByText("预计 1 次 · 订阅内")).toBeVisible();
});

it("defers Gallery video element mounting until the tile intersects the viewport", async () => {
  const callbacks: IntersectionObserverCallback[] = [];
  class MockObserver {
    callback: IntersectionObserverCallback;
    constructor(callback: IntersectionObserverCallback) {
      this.callback = callback;
      callbacks.push(callback);
    }
    observe() {}
    disconnect() {}
  }
  vi.stubGlobal("IntersectionObserver", MockObserver);
  try {
    const clip: MaterialRecord = {
      ...photo,
      id: "mat_video_001",
      media_type: "video",
      name: "海浪片段",
      relative_path: "materials/videos/wave.mp4",
      extension: ".mp4",
      duration_seconds: 5,
    };
    vi.mocked(materialsApi.list).mockResolvedValue(page(clip));
    renderGallery();
    const label = await screen.findByText("海浪片段");
    const tile = label.closest("article")!;
    expect(tile.querySelector("video")).toBeNull();
    await waitFor(() => expect(callbacks.length).toBeGreaterThan(0));
    act(() => {
      for (const cb of callbacks) {
        cb([{ isIntersecting: true } as IntersectionObserverEntry], {} as IntersectionObserver);
      }
    });
    const video = tile.querySelector("video");
    expect(video).not.toBeNull();
    expect(video).toHaveAttribute("preload", "metadata");
    fireEvent.loadedData(video!);
    expect(video).toHaveAttribute("data-ready", "true");
  } finally {
    vi.unstubAllGlobals();
  }
});
