import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import { materialsApi } from "@/api/materials";
import { useAppStore } from "@/stores/app-store";
import { createDeferred } from "@/test/deferred";
import type { FreeGenerationResponse, MaterialRecord, ProjectSourceItem } from "@/types/materials";
import { useStudioStore } from "../studio-store";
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
      default_text_backend: "",
      text_backend_simple: "",
      text_backend_complex: "",
      video_generate_audio: false,
      video_poll_timeout_seconds: 3600,
      agent_session_cleanup_delay_seconds: 300,
      agent_max_concurrent_sessions: 5,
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
  vi.useRealTimers();
  vi.restoreAllMocks();
  localStorage.clear();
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
  render(<MaterialLibrary />);
  const cards = await screen.findAllByRole("article");
  expect(cards).toHaveLength(6);
  const columns = [...new Set(cards.map((card) => card.parentElement!))];
  expect(
    columns.map((column) =>
      within(column)
        .getAllByRole("article")
        .map((card) => within(card).getByText(/^素材\d$/).textContent),
    ),
  ).toEqual([["素材0"], ["素材1", "素材4"], ["素材2", "素材5"], ["素材3"]]);
});

it("keeps read-only sources out of deletion and saves the selected version", async () => {
  const user = userEvent.setup();
  const save = vi.spyOn(materialsApi, "save").mockResolvedValue(photo);
  render(<MaterialLibrary projectName="demo" />);
  expect(screen.getByRole("button", { name: "我的素材" })).toHaveAttribute("aria-pressed", "true");
  await user.click(screen.getByRole("button", { name: "项目已有" }));
  await user.click(await screen.findByRole("button", { name: /更多操作 · Shot3/ }));
  expect(screen.queryByRole("button", { name: /删除|批量管理/ })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "另存为素材" }));
  expect(save).toHaveBeenCalledWith("demo", source);
});

it("filters owned items by prompt and reports timeline impact before trashing", async () => {
  const user = userEvent.setup();
  const remove = vi.spyOn(materialsApi, "remove").mockResolvedValue({});
  vi.spyOn(materialsApi, "impact").mockResolvedValue({
    material_id: photo.id,
    active_usages: [{ file: "script.json", path: "/image" }],
    active_tasks: [{ task_id: "internal-task-id", status: "running" }],
    current_timelines: [],
    historical_revisions: [{ episode: 1, timeline_id: "t", name: "初剪", revision: 7, paths: ["/clips"] }],
  });
  render(<MaterialLibrary projectName="demo" />);
  await user.type(screen.getByRole("searchbox"), "月光");
  await user.click(within(screen.getByRole("group", { name: "全部类型" })).getByRole("button", { name: "图片" }));
  await waitFor(() => expect(vi.mocked(materialsApi.list).mock.lastCall?.[1].get("q")).toBe("月光"));
  expect(vi.mocked(materialsApi.list).mock.lastCall?.[1].get("media_type")).toBe("image");
  await user.click(await screen.findByRole("button", { name: /更多操作 · 月色/ }));
  await user.click(screen.getByRole("button", { name: "删除" }));
  const dialog = within(await screen.findByRole("dialog", { name: "删除" }));
  expect(await dialog.findByText(/初剪.*v7/)).toBeVisible();
  expect(dialog.getByText(/正在使用.*脚本.*进行中 1/)).toBeVisible();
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
  await user.type(prompt, "我的草稿");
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
  render(<MaterialLibrary />);
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "a moon" } });
  const button = screen.getByRole("button", { name: "开始生成" });
  await waitFor(() => expect(button).toBeEnabled());
  expect(screen.getByText("预计 1 次 · $2.00")).toBeVisible();
  expect(screen.queryByRole("combobox", { name: "分辨率" })).not.toBeInTheDocument();
  fireEvent.click(button);
  fireEvent.click(button);
  await waitFor(() => expect(submit).toHaveBeenCalledOnce());
  await act(async () => first.reject(new Error("network")));
  fireEvent.click(button);
  await waitFor(() => expect(submit).toHaveBeenCalledTimes(2));
  fireEvent.click(button);
  await waitFor(() => expect(submit).toHaveBeenCalledTimes(3));
  const ids = submit.mock.calls.map(([, body]) => body.client_request_id);
  expect(ids[0]).toBeTruthy();
  expect(ids[0]).toBe(ids[1]);
  expect(ids[2]).not.toBe(ids[1]);
});

it("refreshes global candidates, compares siblings and restores the draft after reuse", async () => {
  const user = userEvent.setup();
  const first: MaterialRecord = {
    ...photo,
    scope: "global",
    relative_path: "global_materials/images/one.png",
    generation_params: { model: "p/new", candidate_group_id: "A", candidate_index: 0, count: 2 },
  };
  const sibling = {
    ...first,
    id: "two",
    name: "夜色",
    relative_path: "global_materials/images/two.png",
    generation_params: { ...first.generation_params, candidate_index: 1 },
  };
  vi.mocked(materialsApi.list).mockResolvedValueOnce(page(first)).mockResolvedValue(page(first, sibling));
  render(<MaterialLibrary />);
  expect(await screen.findByRole("button", { name: /^月色/ })).toBeVisible();
  expect(screen.queryByRole("button", { name: /^夜色/ })).not.toBeInTheDocument();
  act(() => {
    window.dispatchEvent(new Event("global-materials-change"));
  });
  expect(await screen.findByRole("button", { name: /^夜色/ })).toBeVisible();
  await user.type(screen.getByRole("textbox"), "海浪");
  await user.click(screen.getByRole("button", { name: /^月色/ }));
  const dialog = within(await screen.findByRole("dialog"));
  const compare = dialog.getByRole("combobox", { name: "对比候选 (1)" });
  expect(compare).toHaveTextContent("对比候选 (1)");
  expect(dialog.getByText("new")).toBeVisible();
  expect(dialog.getByText("PNG")).toBeVisible();
  await user.click(compare);
  await user.click(await screen.findByRole("option", { name: "候选 2 · 夜色" }));
  expect(dialog.getByRole("button", { name: "并排" })).toHaveAttribute("aria-pressed", "true");
  await user.click(dialog.getByRole("button", { name: "卷帘" }));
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
  render(<MaterialLibrary />);
  const prompt = screen.getByRole("textbox");
  fireEvent.change(prompt, { target: { value: "月色" } });
  fireEvent.keyDown(prompt, { key: "Enter", ctrlKey: true });
  await waitFor(() => expect(screen.getByRole("button", { name: "开始生成" })).toBeEnabled());
  fireEvent.keyDown(prompt, { key: "Enter", ctrlKey: true, isComposing: true });
  fireEvent.keyDown(prompt, { key: "Enter", metaKey: true, repeat: true });
  expect(submit).not.toHaveBeenCalled();
  fireEvent.keyDown(prompt, { key: "Enter", metaKey: true });
  await waitFor(() => expect(submit).toHaveBeenCalledOnce());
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
        reference_inputs: [{ kind: "material", role: "reference_image", material_id: photo.id, label: "旧名称" }],
      },
    },
  });
  vi.mocked(materialsApi.list).mockImplementation(async (_, params) => {
    if (!params.has("media_type")) return page<MaterialRecord>();
    return params.get("offset") === "0" ? { ...page({ ...photo, id: "different" }), total: 2 } : page(photo);
  });
  render(<MaterialLibrary projectName="demo" />);
  const chip = screen.getByRole("button", { name: /参考图 · 旧名称/ });
  expect(await within(chip).findByRole("presentation")).toHaveAttribute(
    "src",
    expect.stringContaining("moon.png?w=160"),
  );
  await waitFor(() =>
    expect(materialsApi.estimate).toHaveBeenCalledWith(
      "demo",
      expect.objectContaining({
        reference_inputs: [expect.objectContaining({ material_id: photo.id })],
      }),
    ),
  );
});
