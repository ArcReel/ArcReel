import { Profiler, useState } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";
import { apiTransport } from "@/api/transport";
import { API } from "@/api";
import { materialsApi } from "@/api/materials";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { createDeferred } from "@/test/deferred";
import { makeTask, makeWorkspaceResponse } from "@/test/factories";
import { seedTasks } from "@/test/task-state";
import type { AssetSheetStatusRow, ProjectData } from "@/types";
import { planStudioLayout } from "../layout/plan-layout";
import { StudioContext } from "../studio-context";
import { parseStudioLocation } from "../studio-location";
import { useStudioStore } from "../studio-store";
import { AssetStage } from "./AssetStage";

function Stage({ search }: { search: string }) {
  const [location, go] = useState(() => parseStudioLocation("/app/studio/demo/assets", search)!);
  const layout = planStudioLayout({ viewportWidth: 1600, rootFontSize: 14, stage: "assets", inspectorKind: "detail",
    wideStage: false, agentOpen: false, sidebarPreference: "auto", inspectorDrawerOpen: false });
  return <StudioContext.Provider value={{ location, go, layout, openFocus: vi.fn(), openNotification: vi.fn(),
    canReturn: false, returnToOrigin: vi.fn(), dismissReturn: vi.fn(), openSession: vi.fn(), closeAgent: vi.fn() }}>
    <AssetStage>{(catalog, inspector) => <>{catalog}{inspector}</>}</AssetStage>
  </StudioContext.Provider>;
}

async function openStage(overrides: Partial<ProjectData> = {}, assets: AssetSheetStatusRow[] = [], search = "?asset=character:林夕/便装") {
  const project: ProjectData = {
    title: "Demo", content_mode: "drama", style: "Anime", episodes: [], scenes: {}, props: {},
    characters: {
      林夕: {
        description: "少女", character_sheet: "characters/林夕.png",
        derivatives: { 便装: { description: "白衣", character_sheet: "characters/林夕/便装.png" }, 战甲: { description: "黑甲" } },
      },
      苏白: { description: "剑客", derivatives: { 便装: { description: "布衣" } } },
    },
    ...overrides,
  };
  useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: structuredClone(project) });
  vi.spyOn(API, "getAssetSheetStatus").mockResolvedValue({ assets });
  vi.spyOn(API, "estimateGeneration").mockResolvedValue({ targets: [], skipped: [], estimated_cost: null, unpriced_count: 0 });
  await act(async () => { render(<LeaveGuardProvider><Stage search={search} /></LeaveGuardProvider>); });
  return project;
}

beforeEach(() => {
  vi.spyOn(API, "getVersions").mockResolvedValue({ resource_type: "characters", resource_id: "林夕", versions: [], current_version: 0 });
});

afterEach(() => {
  seedTasks([]);
  vi.restoreAllMocks();
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
  useAppStore.setState(useAppStore.getInitialState(), true);
  useStudioStore.setState(useStudioStore.getInitialState(), true);
});

it.each([
  ["character", "characters", "林夕"],
  ["character", "character_derivatives", "林夕/便装"],
  ["scene", "scene_derivatives", "客厅/夜景"],
])("从设定图下的保存菜单直接保存 %s 的 %s 当前版本", async (kind, resource_type, resource_id) => {
  const save = vi.spyOn(materialsApi, "saveToGlobal").mockResolvedValue({} as Awaited<ReturnType<typeof materialsApi.saveToGlobal>>);
  vi.mocked(API.getVersions).mockResolvedValue({
    resource_type, resource_id, current_version: 2,
    versions: [{ version: 2, filename: "a.png", file_size: 1, file_url: "/2", created_at: "2026-02-01", is_current: true }],
  });
  await openStage({ scenes: { 客厅: { description: "客厅", scene_sheet: "base.png", derivatives: {
    夜景: { description: "月光", scene_sheet: "night.png" },
  } } } }, [], `?asset=${kind}:${resource_id}`);
  expect(screen.queryByRole("button", { name: "更多操作 · 林夕" })).not.toBeInTheDocument();
  const sheet = within(screen.getByRole("region", { name: "设定图" }));
  expect(sheet.queryByRole("button", { name: /素材库.*v2/ })).not.toBeInTheDocument();
  const menu = sheet.getByRole("button", { name: "保存与复用设定图" });
  expect(menu).toHaveTextContent("保存");
  await userEvent.click(menu);
  expect(await screen.findByRole("menuitem", { name: "保存到项目素材库" })).toBeVisible();
  expect(screen.getByRole("menuitem", { name: "带参数到素材库继续生成" })).toBeVisible();
  await userEvent.click(screen.getByRole("menuitem", { name: "保存到全局素材库" }));
  expect(save).toHaveBeenCalledWith("demo", { resource_type, resource_id, version: 2, operation_id: expect.any(String) });
  expect(menu).toHaveAttribute("aria-expanded", "false");
});

it("无版本记录仍可保存当前图，缺图时隐藏保存入口", async () => {
  const save = vi.spyOn(materialsApi, "saveToGlobal").mockResolvedValue({} as Awaited<ReturnType<typeof materialsApi.saveToGlobal>>);
  await openStage();
  await userEvent.click(screen.getByRole("button", { name: "保存与复用设定图" }));
  await userEvent.click(await screen.findByRole("menuitem", { name: "保存到全局素材库" }));
  expect(save).toHaveBeenCalledWith("demo", { resource_type: "character_derivatives", resource_id: "林夕/便装", operation_id: expect.any(String) });
  await userEvent.click(screen.getByRole("button", { name: "战甲" }));
  expect(screen.queryByRole("button", { name: "保存与复用设定图" })).not.toBeInTheDocument();
});

it("当前预览加载失败时隐藏全局保存，仍可按版本保存到项目或复用参数", async () => {
  const save = vi.spyOn(materialsApi, "saveFromTarget").mockResolvedValue({} as Awaited<ReturnType<typeof materialsApi.saveFromTarget>>);
  vi.mocked(API.getVersions).mockResolvedValue({
    resource_type: "characters", resource_id: "林夕", current_version: 2,
    versions: [{ version: 2, filename: "a.png", file_size: 1, file_url: "/2", created_at: "2026-02-01", is_current: true }],
  });
  await openStage({}, [], "?asset=character:林夕");
  const sheet = within(screen.getByRole("region", { name: "设定图" }));
  fireEvent.error(sheet.getByRole("img"));
  await userEvent.click(sheet.getByRole("button", { name: "保存与复用设定图" }));
  expect(await screen.findByRole("menuitem", { name: "带参数到素材库继续生成" })).toBeVisible();
  expect(screen.queryByRole("menuitem", { name: "保存到全局素材库" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("menuitem", { name: "保存到项目素材库" }));
  expect(save).toHaveBeenCalledWith("demo", { resource_type: "characters", resource_id: "林夕", version: 2 });
});

it("预览并保存历史设定图时保留当前版本", async () => {
  const save = vi.spyOn(materialsApi, "saveToGlobal").mockResolvedValue({} as Awaited<ReturnType<typeof materialsApi.saveToGlobal>>);
  const restore = vi.spyOn(API, "restoreVersion");
  vi.mocked(API.getVersions).mockResolvedValue({
    resource_type: "characters", resource_id: "林夕", current_version: 2,
    versions: [1, 2].map(version => ({
      version, filename: "a.png", file_size: 1, file_url: "/" + version, created_at: "2026-02-01", is_current: version === 2,
    })),
  });
  await openStage({}, [], "?asset=character:林夕");
  await userEvent.click(await screen.findByRole("button", { name: /v2.*共2版/ }));
  await userEvent.click(screen.getByRole("button", { name: "v1" }));
  await userEvent.click(screen.getByRole("button", { name: "保存到全局素材库 · v1" }));
  expect(save).toHaveBeenCalledWith("demo", {
    resource_type: "characters", resource_id: "林夕", version: 1, operation_id: expect.any(String),
  });
  expect(restore).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "v2", current: true })).toBeVisible();
});

it("场景变体单独加载设定图、评分、历史和出场镜头，切换回基础场景", async () => {
  vi.spyOn(apiTransport, "request").mockImplementation(async path => {
    if (path.endsWith("/asset-evaluations")) return {
      "客厅/夜景": [{ resource_type: "scene_derivatives", version: 1, score: 81 }],
    };
    throw new Error("offline");
  });
  await openStage({
    episodes: [{ episode: 8, title: "开场", script_file: "episode_8.json" }],
    scenes: { 客厅: { description: "客厅", scene_sheet: "base.png", derivatives: {
      夜景: { description: "月光", scene_sheet: "night.png", referenced: false },
    } } },
  }, [{
    asset_type: "scene", name: "客厅", unit_id: "scene/客厅/夜景", derivative: "夜景",
    description_missing: false, image_to_image: true, status: "current", referenced: true,
    appearances: [{ episode_id: 8, shot_id: "S1", storyboard: null }],
  }], "?asset=scene:客厅");
  expect(screen.getByRole("group", { name: "场景变体" })).toBeVisible();
  expect(screen.queryByText("@[客厅/夜景]")).not.toBeInTheDocument();
  expect(screen.getByRole("textbox", { name: "描述" })).toHaveValue("客厅");
  expect(screen.queryByRole("button", { name: "第 1 集 · S1" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "夜景" }));
  expect(screen.getByRole("button", { name: "夜景", pressed: true })).toHaveFocus();
  expect(screen.getByText("@[客厅/夜景]")).toBeVisible();
  expect(screen.getByText("脚本中已引用")).toBeVisible();
  expect(await screen.findByText("81分")).toBeVisible();
  expect(screen.getByRole("textbox", { name: "变体描述" })).toHaveValue("月光");
  expect(screen.getByRole("img", { name: "变体「客厅/夜景」的设定图" })).toHaveAttribute("src", expect.stringContaining("night.png"));
  expect(screen.getByRole("button", { name: "第 1 集 · S1" })).toBeVisible();
  expect(API.getVersions).toHaveBeenCalledWith("demo", "scene_derivatives", "客厅/夜景", expect.anything());
  await userEvent.click(screen.getByRole("button", { name: "基础场景" }));
  expect(screen.getByRole("button", { name: "夜景", pressed: false })).toBeVisible();
  expect(screen.queryByRole("button", { name: "第 1 集 · S1" })).not.toBeInTheDocument();
});

it("从基础场景新增变体，按场景名和变体名保存", async () => {
  const add = vi.spyOn(API, "addAssetDerivative").mockResolvedValue({ success: true });
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  await openStage({ scenes: { 客厅: { description: "客厅" } } }, [], "?asset=scene:客厅");
  fireEvent.click(screen.getByRole("button", { name: "新增变体" }));
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.getByText(/反打视角/)).toBeInTheDocument();
  fireEvent.change(dialog.getByRole("textbox", { name: "变体名" }), { target: { value: "夜景" } });
  fireEvent.change(dialog.getByRole("textbox", { name: "变体描述" }), { target: { value: "月光" } });
  await act(async () => { fireEvent.click(dialog.getByRole("button", { name: "添加" })); });
  expect(add).toHaveBeenCalledWith("demo", "scene", "客厅", "夜景", "月光");
});

it("生成变体设定图时只提交所选场景变体", async () => {
  const submit = vi.spyOn(API, "submitGeneration").mockRejectedValue(new Error("offline"));
  await openStage({ scenes: { 客厅: { description: "客厅", scene_sheet: "base.png", derivatives: {
    夜景: { description: "月光" },
  } } } }, [], "?asset=scene:客厅/夜景");
  const sheet = within(screen.getByRole("region", { name: "设定图" }));
  const generate = sheet.getByRole("button", { name: "生成变体设定图 · 价格未知" });
  await act(async () => { fireEvent.click(generate); });
  expect(submit).toHaveBeenCalledWith("demo", { action: "asset", scope: "single", unit_ids: ["scene/客厅/夜景"], force: false });
});

const staleSheets = [
  { derivative: null, description: "少女", field: "描述", generate: /重新生成设定图 ·/ },
  { derivative: "便装", description: "白衣", field: "造型描述", generate: /重新生成 ·/ },
];

async function openStaleSheet({ derivative, description }: typeof staleSheets[number]) {
  const unit_id = derivative ? "character/林夕/便装" : "character/林夕";
  await openStage({}, [{
    asset_type: "character", name: "林夕", derivative, unit_id, status: "stale", description_missing: false,
    image_to_image: false, previous_text: "旧描述", current_text: description, reasons: ["description_changed"],
    snapshot: "v1.png", keep_token: "seen",
  }], derivative ? "?asset=character:林夕/便装" : "?asset=character:林夕");
  return unit_id;
}

it.each(staleSheets)("沿用旧图与重新生成互斥，未保存时仍能核对已保存描述 $field", async (sheet) => {
  const { description, field, generate } = sheet;
  const pending = createDeferred<Awaited<ReturnType<typeof API.submitGeneration>>>();
  vi.spyOn(API, "getAssetRegenerationImpact").mockResolvedValue({ stale: true, storyboards: 1, videos: 0, derivatives: 0 });
  const submit = vi.spyOn(API, "submitGeneration").mockReturnValue(pending.promise);
  const keep = vi.spyOn(API, "keepAssetSheet").mockReturnValue(createDeferred<{ unit_id: string }>().promise);
  const unit_id = await openStaleSheet(sheet);
  const card = within(screen.getByRole("region", { name: "设定图" }));
  const paid = await card.findByRole("button", { name: generate });
  fireEvent.click(paid);
  const dialog = within(await screen.findByRole("alertdialog"));
  await act(async () => { fireEvent.click(dialog.getByRole("button", { name: "重新生成" })); });
  expect(submit).toHaveBeenCalledExactlyOnceWith("demo", {
    action: "asset", scope: "single", unit_ids: [unit_id], force: true,
  });
  const keepButton = card.getByRole("button", { name: "沿用旧图" });
  expect(keepButton).toBeDisabled();
  fireEvent.click(keepButton);
  expect(keep).not.toHaveBeenCalled();
  await act(async () => pending.reject(new Error("offline")));
  await waitFor(() => expect(keepButton).toBeEnabled());

  const input = card.getByRole("textbox", { name: field });
  fireEvent.change(input, { target: { value: "未保存" } });
  expect(keepButton).toBeDisabled();
  const imageCount = card.queryAllByRole("img").length;
  const toggle = card.getByRole("button", { name: "查看改动" });
  fireEvent.click(toggle);
  expect(card.queryAllByRole("img")).toHaveLength(imageCount);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(card.getByText("当前已保存描述").nextElementSibling).toHaveTextContent(description);
  expect(toggle).toAppearBefore(input);
  fireEvent.click(toggle);
  fireEvent.change(input, { target: { value: description } });
  expect(toggle).toAppearBefore(paid);
  await waitFor(() => expect(paid).toBeEnabled());
  fireEvent.click(keepButton);
  expect(keep).toHaveBeenCalledWith("demo", unit_id, "seen");
  expect(paid).toBeDisabled();
});

it("造型重生成核对影响期间角色被占用，停止提交", async () => {
  const impact = createDeferred<Awaited<ReturnType<typeof API.getAssetRegenerationImpact>>>();
  vi.spyOn(API, "getAssetRegenerationImpact").mockReturnValue(impact.promise);
  const submit = vi.spyOn(API, "submitGeneration").mockRejectedValue(new Error("unexpected submit"));
  await openStage();
  fireEvent.click(await screen.findByRole("button", { name: /重新生成 · 价格未知/ }));
  await act(async () => {
    seedTasks([makeTask({ project_name: "demo", task_type: "character", resource_id: "林夕", status: "running" })]);
    impact.resolve({ stale: false, storyboards: 0, videos: 0, derivatives: 0 });
  });
  expect(useAppStore.getState().toast?.text).toBe("生成或编辑进行中，暂无法修改造型");
  expect(submit).not.toHaveBeenCalled();
});

it.each(["林夕/便装", "林夕/战甲", "苏白/便装"])("造型改名在刷新成功后只跟随仍选中的原造型，当前选中 %s", async (selection) => {
  const project = await openStage();
  const rename = createDeferred<{ success: boolean }>();
  const refresh = createDeferred<ReturnType<typeof makeWorkspaceResponse>>();
  vi.spyOn(API, "renameAssetDerivative").mockReturnValue(rename.promise);
  vi.spyOn(API, "getWorkspace").mockReturnValue(refresh.promise);
  fireEvent.click(screen.getByRole("button", { name: "重命名造型" }));
  fireEvent.change(screen.getByRole("textbox", { name: "「便装」的新名称" }), { target: { value: "白衣" } });
  fireEvent.click(screen.getByRole("button", { name: "确认重命名" }));
  if (selection === "林夕/战甲") fireEvent.click(screen.getByRole("button", { name: "战甲" }));
  if (selection === "苏白/便装") {
    fireEvent.click(screen.getByRole("button", { name: "苏白" }));
    fireEvent.click(screen.getByRole("button", { name: "便装" }));
  }
  await act(async () => rename.resolve({ success: true }));
  expect(screen.getByRole("button", { name: selection.split("/")[1], pressed: true })).toBeVisible();
  const looks = project.characters.林夕.derivatives!;
  looks.白衣 = looks.便装;
  delete looks.便装;
  await act(async () => refresh.resolve(makeWorkspaceResponse(project)));
  expect(await screen.findByText(`@[${selection === "林夕/便装" ? "林夕/白衣" : selection}]`)).toBeInTheDocument();
});

it("删除造型后刷新失败仍停留在原选择", async () => {
  await openStage();
  vi.spyOn(API, "deleteAssetDerivative").mockResolvedValue({ success: true });
  vi.spyOn(API, "getWorkspace").mockRejectedValue(new Error("offline"));
  await userEvent.click(screen.getByRole("button", { name: "「便装」的更多操作" }));
  await userEvent.click(await screen.findByRole("menuitem", { name: "删除" }));
  await userEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "删除" }));
  expect(useAppStore.getState().toast?.text).toContain("刷新失败");
  expect(screen.getByRole("button", { name: "便装", pressed: true })).toBeInTheDocument();
});

it("提交局部修改期间锁定指令，失败后可继续编辑", async () => {
  const response = createDeferred<Awaited<ReturnType<typeof API.editImage>>>();
  vi.spyOn(API, "editImage").mockReturnValue(response.promise);
  await openStage();
  await userEvent.click(screen.getByRole("button", { name: "「便装」的更多操作" }));
  await userEvent.click(await screen.findByRole("menuitem", { name: "局部修改" }));
  const field = await screen.findByRole("textbox", { name: "编辑指令" });
  fireEvent.change(field, { target: { value: "换成蓝衣" } });
  fireEvent.keyDown(field, { key: "Enter", ctrlKey: true });
  try {
    expect(field).toBeDisabled();
  } finally {
    await act(async () => response.reject(new Error("offline")));
  }
  expect(field).toBeEnabled();
  expect(field).toHaveValue("换成蓝衣");
});

async function selectImports() {
  const items = ["小雨", "小风", "小雪"].map((name, index) => ({ name, id: `asset-${index}`, type: "character" as const,
    description: "", voice_style: "", image_path: null, audio_path: null, source_project: null, updated_at: null, derivatives: [] }));
  vi.spyOn(API, "listAssets").mockResolvedValue({ items, total: 3, counts: { character: 3, scene: 0, prop: 0 } });
  const response = createDeferred<Awaited<ReturnType<typeof API.applyAssetsToProject>>>();
  vi.spyOn(API, "applyAssetsToProject").mockReturnValue(response.promise);
  const group = within(screen.getByRole("region", { name: "角色" }));
  const open = () => fireEvent.click(group.getByRole("button", { name: "从库导入" }));
  open();
  for (const { name } of items) fireEvent.click(await screen.findByRole("button", { name }));
  const succeeded = items.map(({ name, id }) => ({ name, id }));
  return { group, open, response, succeeded };
}

async function startImport() {
  const selection = await selectImports();
  fireEvent.click(screen.getByRole("button", { name: "导入 3 个" }));
  return selection;
}

it("选择后同名资产由其他操作加入项目，导入只提交剩余项", async () => {
  const project = await openStage();
  await selectImports();
  project.characters.小雨 = { description: "" };
  act(() => useProjectsStore.setState({ currentProjectData: project }));
  expect(screen.getByRole("button", { name: /小雨.*已在项目/, pressed: false })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "导入 2 个" }));
  expect(API.applyAssetsToProject).toHaveBeenCalledWith(expect.objectContaining({ asset_ids: ["asset-1", "asset-2"] }));
});

function expectReturnToAssets() {
  const previous = window.location.href;
  onTestFinished(() => window.history.replaceState(null, "", previous));
  useAppStore.getState().toast?.action?.onClick();
  expect(window.location.pathname).toBe("/app/studio/demo/assets");
  expect(new URLSearchParams(window.location.search).get("asset")).toBe("character:林夕/便装");
}

it("离开资产页后，全成功的导入也能从通知返回提交项目", async () => {
  const project = await openStage();
  const { response, succeeded } = await startImport();
  cleanup();
  useProjectsStore.getState().setCurrentProject("other", project);
  const refresh = vi.spyOn(API, "getWorkspace").mockResolvedValue(makeWorkspaceResponse(project));
  await act(async () => response.resolve({ succeeded, skipped: [], failed: [] }));
  const { workspaceNotifications } = useAppStore.getState();
  expect(workspaceNotifications[0]?.text).toContain("小雨");
  expect(refresh).not.toHaveBeenCalled();
  expect(useProjectsStore.getState().currentProjectName).toBe("other");
  expectReturnToAssets();
});

it("导入刷新已更新资产后切集，通知仍列出成功项并可返回", async () => {
  const project = await openStage();
  const { response, succeeded } = await startImport();
  cleanup();
  const store = useProjectsStore.getState();
  const reread = createDeferred<null>();
  vi.spyOn(API, "getScript").mockResolvedValueOnce(null).mockReturnValueOnce(reread.promise).mockResolvedValue(null);
  await store.loadEpisodeScript("demo", 1, "episode_1.json");
  project.episodes = [{ episode: 1, title: "EP1", script_file: "episode_1.json", script_status: "generated" }];
  for (const { name } of succeeded) project.characters[name] = { description: "" };
  vi.spyOn(API, "getWorkspace").mockResolvedValue(makeWorkspaceResponse(project));
  await act(async () => response.resolve({ succeeded, skipped: [], failed: [] }));
  expect(useProjectsStore.getState().currentProjectData?.characters.小雨).toBeDefined();
  await store.loadEpisodeScript("demo", 2, "episode_2.json");
  await act(async () => reread.resolve(null));
  const { workspaceNotifications } = useAppStore.getState();
  expect(workspaceNotifications[0]?.text).toContain("小雨");
  expectReturnToAssets();
});

it("部分导入时显示跳过项与失败原因，重新选择时已导入项不可再选", async () => {
  const project = await openStage();
  const { group, open, response } = await startImport();
  project.characters.小雨 = { description: "" };
  project.characters.小风 = { description: "" };
  vi.spyOn(API, "getWorkspace").mockResolvedValue(makeWorkspaceResponse(project));
  await act(async () => response.resolve({
    succeeded: [{ id: "asset-0", name: "小雨" }], skipped: [{ id: "asset-1", name: "小风" }],
    failed: [{ id: "asset-2", reason: "not_found" }],
  }));
  expect(await group.findByRole("button", { name: "小雨" })).toBeInTheDocument();
  const receipt = useAppStore.getState().workspaceNotifications[0]?.text;
  expect(receipt).toEqual(expect.stringMatching(/小风.*没有改动\n.*asset-2.*找不到/));
  open();
  expect(await screen.findByRole("button", { name: /小雨.*已在项目/, pressed: false })).toBeDisabled();
  expect(screen.getByRole("button", { name: "导入 0 个" })).toBeDisabled();
});

it("分集按播出位置区分同名和无标题的集，补图仍指向稳定集号", async () => {
  await openStage({ episodes: [
    { episode: 8, title: "开场", script_file: "episode_8.json" },
    { episode: 4, title: "开场", script_file: "episode_4.json" },
    { episode: 2, title: "", script_file: "episode_2.json" },
  ] });
  const picker = screen.getByRole("combobox", { name: "分集" });
  await userEvent.click(picker);
  expect(await screen.findByRole("option", { name: "第 1 集 · 开场" })).toBeVisible();
  expect(screen.getByRole("option", { name: "第 3 集" })).toBeVisible();
  await userEvent.click(screen.getByRole("option", { name: "第 2 集 · 开场" }));
  expect(picker).toHaveTextContent("第 2 集 · 开场");
  expect(API.estimateGeneration).toHaveBeenCalledWith("demo", expect.objectContaining({ episode_id: 4 }), expect.anything());
});

it("重生成前对照草稿与已保存描述，取消后不改图", async () => {
  vi.spyOn(API, "getAssetRegenerationImpact").mockResolvedValue({ stale: true, storyboards: 3, videos: 2, derivatives: 1 });
  const submit = vi.spyOn(API, "submitGeneration");
  await openStage({}, [], "?asset=character:林夕");
  fireEvent.change(screen.getByRole("textbox", { name: "描述" }), { target: { value: "红衣少女" } });
  const generate = screen.getByRole("button", { name: /保存并生成 · 价格未知/ });
  await act(async () => { fireEvent.click(generate); });
  const dialog = screen.getByRole("alertdialog");
  expect(dialog).toHaveTextContent("3 张分镜图、2 段视频");
  expect(dialog).toHaveTextContent("1 张造型设定图");
  expect(within(dialog).getByText("少女")).toBeVisible();
  expect(within(dialog).getByText("红衣少女")).toBeVisible();
  fireEvent.click(within(dialog).getByRole("button", { name: "取消" }));
  expect(submit).not.toHaveBeenCalled();
  expect(screen.getByRole("textbox", { name: "描述" })).toHaveValue("红衣少女");
});

it("项目进度沿用可用基础图计数，分集仍展示造型的出场镜头", async () => {
  const base = { asset_type: "character", description_missing: false, image_to_image: false, derivative: null } as const;
  await openStage({
    episodes: [{ episode: 8, title: "开场", script_file: "episode_8.json" }],
    status: {
      needs_repair: false, repair_reason: null, source_remaining: false,
      episodes_summary: { total: 1, scripted: 1, in_production: 0, completed: 0 },
      assets: { character: { available: 1, stale: 1, total: 2 } },
    },
  }, [
    { ...base, name: "林夕", unit_id: "character/林夕", status: "stale" },
    { ...base, name: "苏白", unit_id: "character/苏白", status: "missing" },
    { ...base, name: "林夕", unit_id: "character/林夕/便装", derivative: "便装", status: "current",
      appearances: ["S1", "S2"].map(shot_id => ({ episode_id: 8, shot_id, storyboard: null })) },
  ]);
  expect(await screen.findByRole("button", { name: "第 1 集 · S2" })).toBeInTheDocument();
  expect(screen.getByText("1/2")).toBeVisible();
  expect(screen.getByText("第 1 集")).toBeVisible();
  await userEvent.click(screen.getByRole("combobox", { name: "按设定图状态筛选" }));
  await userEvent.click(await screen.findByRole("option", { name: "待生成" }));
  const group = within(screen.getByRole("region", { name: "角色" }));
  expect(group.queryByRole("button", { name: "林夕" })).not.toBeInTheDocument();
  const submit = vi.spyOn(API, "submitGeneration").mockRejectedValue(new Error("offline"));
  await act(async () => { fireEvent.click(group.getByRole("button", { name: "生成设定图" })); });
  const quick = within(screen.getByRole("dialog", { name: "苏白" }));
  const generate = quick.getByRole("button", { name: "生成设定图 · 价格未知" });
  expect(submit).not.toHaveBeenCalled();
  await act(async () => { fireEvent.click(generate); });
  expect(submit).toHaveBeenCalledWith("demo", { action: "asset", scope: "single", unit_ids: ["character/苏白"], force: false });
});

it("桌面默认展示首张卡片，筛选期间保留编辑内容，可直接查看造型", async () => {
  await openStage({}, [], "");
  const description = screen.getByRole("textbox", { name: "描述" });
  fireEvent.change(description, { target: { value: "未保存的描述" } });
  fireEvent.change(screen.getByRole("searchbox"), { target: { value: "苏白" } });
  expect(screen.getByRole("textbox", { name: "描述" })).toHaveValue("未保存的描述");
  fireEvent.change(screen.getByRole("searchbox"), { target: { value: "" } });
  fireEvent.change(description, { target: { value: "少女" } });
  expect(screen.getByRole("button", { name: "林夕", pressed: true })).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "便装" }));
  expect(screen.getByRole("button", { name: "便装", pressed: true })).toBeVisible();
});

it("切换分集重新估价时保留补图按钮，拿到新报价后才允许操作", async () => {
  const next = createDeferred<Awaited<ReturnType<typeof API.estimateGeneration>>>();
  const estimate = { targets: [{ unit_id: "character/苏白" }], skipped: [], estimated_cost: null, unpriced_count: 1 };
  await openStage({ episodes: [{ episode: 4, title: "开场", script_file: "episode_4.json" }] }, [], "");
  await screen.findByText("已全部就绪");
  vi.mocked(API.estimateGeneration).mockResolvedValue(estimate);
  const scope = screen.getByRole("combobox", { name: "分集" });
  await userEvent.click(scope);
  await userEvent.click(await screen.findByRole("option", { name: /开场/ }));
  const fill = await screen.findByRole("button", { name: /补本集设定图/ });
  vi.mocked(API.estimateGeneration).mockReturnValueOnce(next.promise);
  await userEvent.click(scope);
  await userEvent.click(await screen.findByRole("option", { name: "全部分集" }));
  expect(fill).toBeVisible();
  expect(fill).toBeDisabled();
  await act(async () => next.resolve(estimate));
  expect(fill).toHaveAccessibleName(/补全项目设定图/);
  expect(fill).toBeEnabled();
});

it("从已就绪的分集切换到全部分集时，按项目统计、估价和提交缺图", async () => {
  await openStage({ episodes: [{ episode: 4, title: "开场", script_file: "episode_4.json" }] }, [
    { asset_type: "character", name: "苏白", unit_id: "character/苏白", status: "missing",
      description_missing: false, image_to_image: false, derivative: null, appearances: [] },
  ]);
  await userEvent.click(screen.getByRole("combobox", { name: "分集" }));
  await userEvent.click(await screen.findByRole("option", { name: /开场/ }));
  expect(await screen.findByText("本集已就绪")).toBeVisible();
  vi.mocked(API.estimateGeneration).mockClear().mockResolvedValue({
    targets: [{ unit_id: "character/苏白" }], skipped: [], estimated_cost: null, unpriced_count: 1,
  });
  const submit = vi.spyOn(API, "submitGeneration").mockRejectedValue(new Error("offline"));
  await userEvent.click(screen.getByRole("combobox", { name: "分集" }));
  await userEvent.click(await screen.findByRole("option", { name: "全部分集" }));
  expect(API.estimateGeneration).toHaveBeenCalledWith("demo", { action: "asset", scope: "batch" }, expect.anything());
  expect(await screen.findByText("全项目缺 1 张设定图")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: /补全项目设定图/ }));
  const dialog = within(screen.getByRole("dialog", { name: /补全项目设定图/ }));
  await act(async () => { fireEvent.click(dialog.getByRole("button", { name: /生成 1 张/ })); });
  expect(submit).toHaveBeenCalledWith("demo", { action: "asset", scope: "batch", unit_ids: ["character/苏白"] });
});

it("设定图候选数仅用于本次生成", async () => {
  const submit = vi.spyOn(API, "submitGeneration").mockResolvedValue({ generation_batch: {
    batch_id: "batch", project: "demo", done: false, skipped: [],
    members: [{ unit_id: "character/Alice", task_id: "1", task_type: "character", task: null, status: "queued", receipt: "submitted", deduped: false }],
  } });
  await openStage({ characters: { Alice: { description: "主角" } } }, [], "?asset=character:Alice");
  const count = screen.getByLabelText("每项数量");
  expect(count).toHaveValue("1");
  await act(async () => { fireEvent.change(count, { target: { value: "8" } }); });
  const generate = screen.getByRole("button", { name: /生成设定图 · 价格未知/ });
  await act(async () => { fireEvent.click(generate); });
  expect(submit).toHaveBeenCalledWith("demo", expect.objectContaining({ action: "asset", count: 8, unit_ids: ["character/Alice"] }));
  expect(count).toHaveValue("1");
});

it("造型单独清除覆盖，不修改角色本体或项目设置", async () => {
  useAppStore.setState(s => ({ capabilitiesRevision: s.capabilitiesRevision + 1 }));
  vi.spyOn(API, "getSystemConfig").mockResolvedValue({
    settings: {
      default_video_backend: "", default_image_backend: "p/base",
      video_generate_audio: false,
      video_poll_timeout_seconds: 3600,
    },
    options: { image_backends: ["p/base", "p/other"], video_backends: [], text_backends: [] },
  });
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  const patch = vi.spyOn(API, "updateAssetDerivative").mockResolvedValue({ success: true });
  const owner = vi.spyOn(API, "updateCharacter");
  await openStage({ characters: { 林夕: { description: "主角", derivatives: {
    便装: { description: "白衣", image_model: "p/other", image_resolution: "2K" },
  } } } });
  await userEvent.click(await screen.findByRole("button", { name: "恢复跟随项目" }));
  expect(patch).toHaveBeenCalledWith("demo", "character", "林夕", "便装", { image_model: null, image_resolution: null });
  expect(owner).not.toHaveBeenCalled();
});

it("项目、出场状态和报价并行加载，首次显示全部分集与正确的默认详情", async () => {
  const status = createDeferred<Awaited<ReturnType<typeof API.getAssetSheetStatus>>>();
  vi.spyOn(API, "getAssetSheetStatus").mockReturnValue(status.promise);
  vi.spyOn(API, "estimateGeneration").mockResolvedValue({ targets: [], skipped: [], estimated_cost: null, unpriced_count: 0 });
  const originalScrollTo = HTMLElement.prototype.scrollTo;
  const scrollTo = vi.fn();
  HTMLElement.prototype.scrollTo = scrollTo;
  onTestFinished(() => { HTMLElement.prototype.scrollTo = originalScrollTo; });
  useStudioStore.setState({ pendingScroll: { "assets.grid": { top: 240, left: 0 } } });

  render(<Stage search="" />);
  expect(API.getAssetSheetStatus).toHaveBeenCalledWith("demo", expect.objectContaining({ include: "appearances" }));
  expect(API.estimateGeneration).toHaveBeenCalledWith("demo", { action: "asset", scope: "batch" }, expect.anything());
  act(() => useProjectsStore.getState().setCurrentProject("demo", {
    title: "Demo", content_mode: "drama", style: "", characters: { 林夕: { description: "少女" } },
    episodes: [{ episode: 4, title: "开场", script_file: "episode_4.json" }],
  }));
  expect(API.getAssetSheetStatus).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("button", { name: "林夕" })).not.toBeInTheDocument();
  expect(screen.queryByRole("textbox", { name: "描述" })).not.toBeInTheDocument();
  expect(scrollTo).not.toHaveBeenCalled();
  await act(async () => status.resolve({ assets: [] }));
  expect(screen.getByRole("combobox", { name: "分集" })).toHaveTextContent("全部分集");
  expect(screen.getByRole("button", { name: "林夕", pressed: true })).toBeVisible();
  expect(screen.getByRole("textbox", { name: "描述" })).toHaveValue("少女");
  expect(scrollTo).toHaveBeenCalledWith({ top: 240, left: 0 });
});

it("设定图和造型共用项目评分，版本历史尚未刷新时显示同版评分", async () => {
  const request = vi.spyOn(apiTransport, "request").mockImplementation(async path => {
    if (String(path).endsWith("/asset-evaluations")) return {
      林夕: [{ resource_type: "characters", version: 2, score: 92, auto_selected: true }],
      "林夕/便装": [{ resource_type: "character_derivatives", version: 3, score: 63 }],
    };
    throw new Error("offline");
  });
  vi.mocked(API.getVersions).mockResolvedValue({
    resource_type: "characters", resource_id: "林夕", current_version: 2,
    versions: [1, 2].map(version => ({
      version, filename: "a.png", file_size: 1, file_url: "/" + version, created_at: "2026-02-01",
      is_current: version === 2, evaluation_state: "pending" as const,
    })),
  });
  await openStage({}, [], "?asset=character:林夕");
  expect(await screen.findByText("自动优选")).toBeVisible();
  const sheet = within(screen.getByRole("region", { name: "设定图" }));
  expect(sheet.getByText("92分")).toBeVisible();
  expect(sheet.queryByText("评估中…")).not.toBeInTheDocument();
  expect(screen.queryByText("63分")).not.toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "版本历史" })).not.toBeInTheDocument();
  const drawer = sheet.getByRole("button", { name: /v2.*共2版/, expanded: false });
  await userEvent.click(drawer);
  expect(screen.getByRole("region", { name: "版本历史" })).toBeVisible();
  await userEvent.click(drawer);
  expect(screen.queryByRole("region", { name: "版本历史" })).not.toBeInTheDocument();
  vi.mocked(API.getVersions).mockResolvedValue({
    resource_type: "character_derivatives", resource_id: "林夕/便装", current_version: 3,
    versions: [{ version: 3, filename: "b.png", file_size: 1, file_url: "/3", created_at: "2026-02-01", is_current: true }],
  });
  await userEvent.click(screen.getByRole("button", { name: "便装" }));
  expect(await screen.findByText("63分")).toBeVisible();
  expect(screen.queryByText("92分")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "v3", expanded: false }));
  expect(screen.getByRole("region", { name: "版本历史" })).toBeVisible();
  expect(request.mock.calls.filter(([path]) => path.endsWith("/asset-evaluations"))).toHaveLength(1);
});

it.each([
  { id: "林夕", field: "描述", label: "上传设定图" },
  { id: "林夕/便装", field: "造型描述", label: "上传「林夕/便装」的造型设定图" },
])("编辑区按图、描述、生成排序，直接上传和编辑当前图 $id", async ({ id, field, label }) => {
  const base = vi.spyOn(API, "uploadFile").mockResolvedValue({ success: true });
  const look = vi.spyOn(API, "uploadAssetDerivativeSheet").mockResolvedValue({
    success: true, version: 1, path: "look.png", asset_fingerprints: { "look.png": 45 },
  });
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  await openStage({}, [], `?asset=character:${id}`);
  const stage = within(screen.getByRole("region", { name: "设定图" }));
  const description = stage.getByRole("textbox", { name: field });
  expect(stage.getByRole("img")).toAppearBefore(description);
  expect(description).toAppearBefore(stage.getByLabelText("每项数量"));
  expect(stage.getByLabelText("每项数量")).toAppearBefore(stage.getByRole("button", { name: /重新生成/ }));
  const input = stage.getByLabelText(label);
  const picked = vi.fn();
  input.addEventListener("click", picked);
  await userEvent.click(stage.getByRole("button", { name: "上传" }));
  expect(picked).toHaveBeenCalledOnce();
  const file = new File(["img"], "design.png", { type: "image/png" });
  await userEvent.upload(input, file);
  expect(base.mock.calls).toEqual(id === "林夕" ? [["demo", "character", file, "林夕"]] : []);
  expect(look.mock.calls).toEqual(id === "林夕" ? [] : [["demo", "character", "林夕", "便装", file]]);
  expect(useProjectsStore.getState().assetFingerprints["look.png"]).toBe(id === "林夕" ? undefined : 45);
  await userEvent.click(stage.getByRole("button", { name: "编辑图" }));
  expect(await screen.findByRole("dialog", { name: "局部修改" })).toHaveTextContent(`「${id}」`);
});

it("切换造型前可取消离开，保存时将描述写入造型并将声音写入角色", async () => {
  const update = vi.spyOn(API, "updateAssetDerivative").mockResolvedValue({ success: true });
  const owner = vi.spyOn(API, "updateCharacter").mockResolvedValue({ success: true });
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  await openStage();
  const input = screen.getByRole("textbox", { name: "造型描述" });
  fireEvent.change(input, { target: { value: "外套" } });
  fireEvent.change(screen.getByRole("textbox", { name: "声音风格" }), { target: { value: "沙哑" } });
  await userEvent.click(screen.getByRole("button", { name: "基础造型" }));
  await userEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "继续编辑" }));
  expect(input).toHaveValue("外套");
  await userEvent.click(screen.getByRole("button", { name: "基础造型" }));
  await userEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "保存并离开" }));
  expect(update).toHaveBeenCalledWith("demo", "character", "林夕", "便装", { description: "外套" });
  expect(owner).toHaveBeenCalledWith("demo", "林夕", { voice_style: "沙哑" });
  expect(await screen.findByRole("textbox", { name: "描述" })).toHaveValue("少女");
});

it("外部删除造型保留草稿，放弃后可返回基础造型", async () => {
  const project = await openStage();
  const input = screen.getByRole("textbox", { name: "造型描述" });
  fireEvent.change(input, { target: { value: "未保存" } });
  delete project.characters.林夕.derivatives!.便装;
  act(() => useProjectsStore.setState({ currentProjectData: project }));
  expect(screen.getByText(/此造型已被删除或改名/)).toBeVisible();
  expect(input).toHaveValue("未保存");
  await userEvent.click(screen.getByRole("button", { name: "放弃修改" }));
  await userEvent.click(screen.getByRole("button", { name: /林夕\/便装 · 已删除或改名/ }));
  expect(screen.getByRole("button", { name: "基础造型", pressed: true })).toBeVisible();
});

it("删除造型并成功刷新后回到角色基础造型", async () => {
  const project = await openStage();
  delete project.characters.林夕.derivatives!.便装;
  const remove = vi.spyOn(API, "deleteAssetDerivative").mockResolvedValue({ success: true });
  vi.spyOn(API, "getWorkspace").mockResolvedValue(makeWorkspaceResponse(project));
  await userEvent.click(screen.getByRole("button", { name: "「便装」的更多操作" }));
  await userEvent.click(await screen.findByRole("menuitem", { name: "删除" }));
  await userEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "删除" }));
  expect(remove).toHaveBeenCalledWith("demo", "character", "林夕", "便装");
  expect(await screen.findByRole("button", { name: "基础造型", pressed: true })).toBeVisible();
  expect(screen.queryByText(/已删除或改名/)).not.toBeInTheDocument();
});

it.each(["prop", "product"])("道具和商品复用设定图编辑区，不出现切换栏 %s", async type => {
  await openStage({ props: { 杯子: { description: "道具杯" } }, products: { 杯子: { description: "商品杯", brand: "测试" } } },
    [], `?asset=${type}:杯子`);
  expect(screen.queryByRole("group", { name: /场景变体|角色造型/ })).not.toBeInTheDocument();
  const sheet = within(screen.getByRole("region", { name: "设定图" }));
  const description = sheet.getByRole("textbox", { name: "描述" });
  expect(description).toHaveValue(type === "prop" ? "道具杯" : "商品杯");
  expect(sheet.getByRole("button", { name: "上传" })).toBeEnabled();
  expect(sheet.getByRole("button", { name: "编辑图" })).toBeDisabled();
  const button = sheet.getByRole("button", { name: /生成设定图/ });
  expect(description).toAppearBefore(button);
  expect(button).toAppearBefore(type === "prop" ? screen.getByText("别名") : screen.getByRole("textbox", { name: "品牌" }));
});

it("从素材库应用变体图时保留所属场景和变体名", async () => {
  const apply = vi.spyOn(materialsApi, "apply").mockResolvedValue({});
  vi.spyOn(materialsApi, "list").mockResolvedValue({ items: [], total: 0, limit: 50, offset: 0 });
  vi.spyOn(materialsApi, "sources").mockResolvedValue({ items: [{
    read_only: true, source_category: "storyboard", media_type: "image", name: "月光", version: 1,
    current: true, resource_type: "storyboards", resource_id: "Shot3", relative_path: "storyboards/moon.png",
  }], total: 1, limit: 50, offset: 0 });
  vi.spyOn(materialsApi, "saveFromTarget").mockResolvedValue({
    id: "mat1", name: "月光", scope: "project", media_type: "image", relative_path: "materials/moon.png", extension: ".png",
    favorite: false, content_version_id: "v1", content_digest: "d", size_bytes: 1, width: 800, height: 450,
    duration_seconds: null, has_audio: null, loudness_lufs: null, source_kind: "generated", source_detail: null,
    prompt: "", generation_params: {}, created_at: "2026-09-15", updated_at: "2026-09-15",
  });
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  await openStage({ scenes: { 客厅: { description: "客厅", derivatives: { 夜景: { description: "月光" } } } } }, [], "?asset=scene:客厅/夜景");
  expect(screen.getByText(/请先生成基础场景的设定图/)).toBeVisible();
  expect(screen.getByRole("button", { name: /生成变体设定图/ })).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: "素材库" }));
  const dialog = within(await screen.findByRole("dialog"));
  await userEvent.click(dialog.getByText("项目已有"));
  await userEvent.click(await dialog.findByRole("button", { name: /月光/ }));
  expect(apply).toHaveBeenCalledWith("demo", "mat1", {
    target_kind: "asset_sheet", asset_type: "scene", asset_name: "客厅", derivative_name: "夜景",
  });
});

it("版本加载失败时即使抽屉已折叠也可重试", async () => {
  vi.mocked(API.getVersions).mockRejectedValueOnce(new Error("offline")).mockResolvedValue({
    resource_type: "characters", resource_id: "林夕", current_version: 1,
    versions: [{ version: 1, filename: "a.png", file_size: 1, file_url: "/1", created_at: "2026-02-01", is_current: true }],
  });
  await openStage({}, [], "?asset=character:林夕");
  const sheet = within(screen.getByRole("region", { name: "设定图" }));
  await userEvent.click(await sheet.findByRole("button", { name: "重试" }));
  expect(await sheet.findByRole("button", { name: "v1", expanded: false })).toBeVisible();
  expect(sheet.queryByRole("region", { name: "版本历史" })).not.toBeInTheDocument();
});

it("切换角色造型后，多角度操作跟随当前造型的主图", async () => {
  vi.spyOn(API, "previewAssetViews").mockResolvedValue({ calls: 1, slots: ["side"], estimated_cost: null, prompts: [], unpriced_count: 1 });
  await openStage();
  expect(screen.getByTestId("asset-views-section")).toBeVisible();
  expect(screen.getByTestId("asset-views-generate-pack")).toBeEnabled();
  await userEvent.click(screen.getByRole("button", { name: "战甲" }));
  expect(screen.getByTestId("asset-views-generate-pack")).toBeDisabled();
});

class FakeAssetIntersectionObserver {
  static instances: FakeAssetIntersectionObserver[] = [];
  readonly callback: IntersectionObserverCallback;
  connected = false;
  constructor(callback: IntersectionObserverCallback) {
    this.callback = callback;
    FakeAssetIntersectionObserver.instances.push(this);
  }
  observe() { this.connected = true; }
  unobserve() {}
  disconnect() { this.connected = false; }
  static intersectAll() {
    for (const observer of FakeAssetIntersectionObserver.instances.filter((item) => item.connected)) {
      observer.callback([{ isIntersecting: true } as IntersectionObserverEntry], observer as unknown as IntersectionObserver);
    }
  }
}

function buildLargeAssetDataset(perType = 200) {
  const characters: ProjectData["characters"] = {};
  const scenes: NonNullable<ProjectData["scenes"]> = {};
  const props: NonNullable<ProjectData["props"]> = {};
  const rows: AssetSheetStatusRow[] = [];

  for (let i = 1; i <= perType; i += 1) {
    const pad = String(i).padStart(3, "0");
    const hasSheet = i % 2 === 1;
    const cName = `角色_${pad}`;
    characters[cName] = { description: `角色描述 ${pad}`, ...(hasSheet ? { character_sheet: `characters/${cName}.png` } : {}) };
    rows.push({
      unit_id: `character/${cName}`, asset_type: "character", name: cName, derivative: null,
      status: hasSheet ? "current" : "missing", description_missing: false, image_to_image: false,
      appearances: [{ episode_id: 1, shot_id: `S${pad}`, storyboard: null }],
    });

    const sName = `场景_${pad}`;
    scenes[sName] = { description: `场景描述 ${pad}`, ...(hasSheet ? { scene_sheet: `scenes/${sName}.png` } : {}) };
    rows.push({
      unit_id: `scene/${sName}`, asset_type: "scene", name: sName, derivative: null,
      status: hasSheet ? "current" : "missing", description_missing: false, image_to_image: false,
      appearances: [{ episode_id: 1, shot_id: `S${pad}`, storyboard: null }],
    });

    const pName = `道具_${pad}`;
    props[pName] = { description: `道具描述 ${pad}`, ...(hasSheet ? { prop_sheet: `props/${pName}.png` } : {}) };
    rows.push({
      unit_id: `prop/${pName}`, asset_type: "prop", name: pName, derivative: null,
      status: hasSheet ? "current" : "missing", description_missing: false, image_to_image: false,
      appearances: [{ episode_id: 1, shot_id: `S${pad}`, storyboard: null }],
    });
  }

  return { overrides: { characters, scenes, props }, rows };
}

describe("AssetStage 大规模渲染与惰性 QuickSheet 回归保护", () => {
  it("600 个资产默认零 eager Popover，渐进渲染并固定深链选中项，切换选中不重渲未受影响卡片", async () => {
    FakeAssetIntersectionObserver.instances = [];
    vi.stubGlobal("IntersectionObserver", FakeAssetIntersectionObserver);
    onTestFinished(() => { vi.unstubAllGlobals(); });

    const { overrides, rows } = buildLargeAssetDataset(200);
    const project: ProjectData = {
      title: "Large", content_mode: "drama", style: "Anime", episodes: [], ...overrides,
    };
    useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: project });
    vi.spyOn(API, "getAssetSheetStatus").mockResolvedValue({ assets: rows });
    vi.spyOn(API, "estimateGeneration").mockResolvedValue({ targets: [], skipped: [], estimated_cost: null, unpriced_count: 0 });
    const fileUrlSpy = vi.spyOn(API, "getFileUrl");

    const commits: Array<{ phase: string; actualDuration: number }> = [];
    await act(async () => {
      render(
        <LeaveGuardProvider>
          <Profiler id="asset-stage" onRender={(_id, phase, actualDuration) => { commits.push({ phase, actualDuration }); }}>
            <Stage search="?asset=character:角色_180" />
          </Profiler>
        </LeaveGuardProvider>,
      );
    });

    // 初始渐进批次（每组 24 张 + 固定深链选中项 角色_180 = 73 张），远少于 600 张
    const cards = document.querySelectorAll("button[data-asset]");
    expect(cards.length).toBe(24 * 3 + 1);
    expect(screen.getByRole("button", { name: "角色_180", pressed: true })).toBeVisible();
    // 零 eager Popover trigger
    expect(document.querySelectorAll('section ul [data-slot="popover-trigger"], section ul [aria-haspopup="dialog"]')).toHaveLength(0);

    // 切换选中 1 张已渲染的卡片：仅受影响卡片调用 getFileUrl，未受影响卡片跳过重渲
    fileUrlSpy.mockClear();
    commits.length = 0;
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "角色_003" }));
    });
    expect(screen.getByRole("button", { name: "角色_003", pressed: true })).toBeVisible();
    // 角色_180 无图、角色_003 有图：仅有 角色_003（+ 详情检视区）读取文件 URL，其余 53+ 张有图卡片不重渲
    const calledPaths = new Set(fileUrlSpy.mock.calls.map((call) => call[1]));
    expect(calledPaths.has("characters/角色_003.png")).toBe(true);
    expect(calledPaths.size).toBe(1);
    expect(commits.length).toBeGreaterThan(0);

    // 触发滚动哨兵后加载下一批
    act(() => FakeAssetIntersectionObserver.intersectAll());
    expect(document.querySelectorAll("button[data-asset]").length).toBe(48 * 3);

    // 搜索能直接命中尚未滚动加载的远端资产并选中
    const searchInput = screen.getByRole("searchbox");
    await act(async () => {
      fireEvent.change(searchInput, { target: { value: "道具_199" } });
    });
    const found = screen.getByRole("button", { name: "道具_199" });
    expect(found).toBeVisible();
    await act(async () => {
      fireEvent.click(found);
    });
    expect(screen.getByRole("button", { name: "道具_199", pressed: true })).toBeVisible();
  });

  it("QuickSheet 惰性挂载：单击直接打开，键盘 Enter/Space 打开且 Escape 关闭后焦点回到触发按钮", async () => {
    const user = userEvent.setup();
    await openStage(
      {
        characters: {
          林夕: { description: "少女", character_sheet: "characters/林夕.png" },
          苏白: { description: "剑客" },
          顾寒: { description: "谋士" },
        },
      },
      [
        { asset_type: "character", name: "林夕", unit_id: "character/林夕", status: "current", description_missing: false, image_to_image: false, derivative: null },
        { asset_type: "character", name: "苏白", unit_id: "character/苏白", status: "missing", description_missing: false, image_to_image: false, derivative: null },
        { asset_type: "character", name: "顾寒", unit_id: "character/顾寒", status: "missing", description_missing: false, image_to_image: false, derivative: null },
      ],
      "?asset=character:林夕",
    );

    expect(document.querySelectorAll('section ul [data-slot="popover-trigger"], section ul [aria-haspopup="dialog"]')).toHaveLength(0);

    const group = within(screen.getByRole("region", { name: "角色" }));
    const triggers = group.getAllByRole("button", { name: "生成设定图" });
    expect(triggers).toHaveLength(2);

    // 1. 单击首次交互立即打开 Popover，Escape 关闭并归还焦点
    await user.click(triggers[0]!);
    expect(await screen.findByRole("dialog", { name: "苏白" })).toBeVisible();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "苏白" })).not.toBeInTheDocument());
    expect(group.getAllByRole("button", { name: "生成设定图" })[0]).toHaveFocus();

    // 2. 键盘 Enter 打开未挂载的 QuickSheet，Escape 关闭并归还焦点
    const secondTrigger = group.getAllByRole("button", { name: "生成设定图" })[1]!;
    secondTrigger.focus();
    await user.keyboard("{Enter}");
    expect(await screen.findByRole("dialog", { name: "顾寒" })).toBeVisible();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "顾寒" })).not.toBeInTheDocument());
    expect(group.getAllByRole("button", { name: "生成设定图" })[1]).toHaveFocus();

    // 3. 键盘 Space 再次打开已挂载的 QuickSheet
    await user.keyboard(" ");
    expect(await screen.findByRole("dialog", { name: "顾寒" })).toBeVisible();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "顾寒" })).not.toBeInTheDocument());
    expect(group.getAllByRole("button", { name: "生成设定图" })[1]).toHaveFocus();
  });
});
