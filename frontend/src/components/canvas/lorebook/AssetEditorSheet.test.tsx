import { seedTaskState, seedTasks } from "@/test/task-state";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { API } from "@/api";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { useAppStore } from "@/stores/app-store";
import { useConfigStatusStore } from "@/stores/config-status-store";
import { useProjectsStore } from "@/stores/projects-store";
import { createDeferred } from "@/test/deferred";
import { makeTask, makeWorkspaceResponse } from "@/test/factories";
import type { AssetSheetStatusRow, AssetSheetType, ProjectData } from "@/types";
import { AssetGallery } from "./AssetGallery";
import type { GalleryAssetSource } from "./gallery-model";

const BUCKET = { character: "characters", scene: "scenes", prop: "props", product: "products" } as const;

function makeProject(overrides: Partial<ProjectData> = {}): ProjectData {
  return {
    title: "Demo",
    content_mode: "drama",
    style: "Anime",
    episodes: [],
    characters: {
      林夕: { description: "白衣少女", voice_style: "清冷", character_sheet: "characters/林夕.png" },
      苏白: { description: "黑衣剑客" },
    },
    scenes: { 庭院: { description: "" } },
    props: { 玉佩: { description: "温润白玉" } },
    products: { 保温杯: { description: "不锈钢", brand: "暖暖", selling_points: ["保温 12 小时"] } },
    ...overrides,
  };
}

function row(type: AssetSheetType, name: string): AssetSheetStatusRow {
  return {
    unit_id: `${type}/${name}`,
    asset_type: type,
    name,
    derivative: null,
    status: "current",
    description_missing: false,
    image_to_image: false,
  };
}

let server: ProjectData;

function Harness({
  assetType,
  readOnly,
  onGenerate,
}: {
  assetType: AssetSheetType;
  readOnly: boolean;
  onGenerate: (name: string) => unknown;
}) {
  const project = useProjectsStore((s) => s.currentProjectData);
  const assets = (project?.[BUCKET[assetType]] ?? {}) as Record<string, GalleryAssetSource>;
  return (
    <AssetGallery
      projectName="demo"
      assetType={assetType}
      title="资产"
      assets={assets}
      readOnly={readOnly}
      onGenerate={onGenerate as (name: string) => void}
      libraryPreview={() => ({ description: "", voiceStyle: "", sheetPath: null, hasReferenceAudio: false, derivativeCount: 0 })}
    />
  );
}

function renderGallery(assetType: AssetSheetType = "character", { readOnly = false } = {}) {
  const onGenerate = vi.fn();
  const location = memoryLocation({ path: "/", record: true });
  const wrap = (children: ReactNode) => (
    <Router hook={location.hook}>
      <LeaveGuardProvider>{children}</LeaveGuardProvider>
    </Router>
  );
  render(wrap(<Harness assetType={assetType} readOnly={readOnly} onGenerate={onGenerate} />));
  return { onGenerate };
}

async function openAsset(user: ReturnType<typeof userEvent.setup>, name: string) {
  await user.click(screen.getByRole("button", { name }));
  return screen.findByRole("dialog", { name });
}

function patchServer(type: AssetSheetType, name: string, patch: Record<string, unknown>) {
  const bucket = server[BUCKET[type]] as unknown as Record<string, Record<string, unknown>>;
  bucket[name] = { ...bucket[name], ...patch };
  return Promise.resolve({ success: true });
}

describe("资产详情 Sheet", () => {
  beforeEach(() => {
    server = makeProject();
    useAppStore.setState(useAppStore.getInitialState(), true);
    useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: structuredClone(server) });
    vi.spyOn(API, "getWorkspace").mockImplementation(() =>
      Promise.resolve(makeWorkspaceResponse(structuredClone(server))),
    );
    vi.spyOn(API, "getAssetSheetStatus").mockResolvedValue({
      assets: [row("character", "林夕"), row("character", "苏白")],
    });
    vi.spyOn(API, "updateCharacter").mockImplementation((_p, name, patch) => patchServer("character", name, patch));
    vi.spyOn(API, "updateProjectScene").mockImplementation((_p, name, patch) => patchServer("scene", name, patch));
    vi.spyOn(API, "updateProjectProp").mockImplementation((_p, name, patch) => patchServer("prop", name, patch));
    vi.spyOn(API, "updateProjectProduct").mockImplementation((_p, name, patch) => patchServer("product", name, patch));
  });

  afterEach(() => {
    vi.restoreAllMocks();
    seedTaskState({ tasks: [], optimisticMarks: new Map() });
    useConfigStatusStore.setState({ availableMediaTypes: [] });
    useProjectsStore.setState(useProjectsStore.getInitialState(), true);
  });

  it("asks before switching to the next asset with unsaved changes, then saves and switches", async () => {
    const user = userEvent.setup();
    renderGallery();
    const sheet = await openAsset(user, "林夕");

    const description = within(sheet).getByRole("textbox", { name: "描述" });
    await user.clear(description);
    await user.type(description, "红衣少女");
    await user.click(within(sheet).getByRole("button", { name: "下一个" }));

    const leave = await screen.findByRole("alertdialog", { name: "「林夕」有未保存的修改" });
    expect(API.updateCharacter).not.toHaveBeenCalled();
    await user.click(within(leave).getByRole("button", { name: "保存并切换" }));

    expect(await screen.findByRole("dialog", { name: "苏白" })).toBeInTheDocument();
    expect(API.updateCharacter).toHaveBeenCalledWith("demo", "林夕", { description: "红衣少女" });
  });

  it("confirms the knock-on impact before saving and generating, and saves nothing when cancelled", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "getAssetRegenerationImpact").mockResolvedValue({
      stale: false,
      storyboards: 2,
      videos: 1,
      derivatives: 0,
    });
    const { onGenerate } = renderGallery();
    const sheet = await openAsset(user, "林夕");
    await user.type(within(sheet).getByRole("textbox", { name: "描述" }), "，佩剑");

    await user.click(within(sheet).getByRole("button", { name: "保存并生成" }));
    let confirm = await screen.findByRole("alertdialog", { name: "重新生成这张资产图？" });
    expect(await within(confirm).findByText("重新生成后，用到它的 2 张分镜图、1 段视频会转为过期。")).toBeInTheDocument();
    await user.click(within(confirm).getByRole("button", { name: "取消" }));
    expect(API.updateCharacter).not.toHaveBeenCalled();
    expect(onGenerate).not.toHaveBeenCalled();

    await user.click(within(sheet).getByRole("button", { name: "保存并生成" }));
    confirm = await screen.findByRole("alertdialog", { name: "重新生成这张资产图？" });
    await user.click(await within(confirm).findByRole("button", { name: "重新生成" }));

    await waitFor(() => expect(onGenerate).toHaveBeenCalledWith("林夕"));
    expect(API.updateCharacter).toHaveBeenCalledWith("demo", "林夕", { description: "白衣少女，佩剑" });
    expect(vi.mocked(API.updateCharacter).mock.invocationCallOrder[0]).toBeLessThan(
      onGenerate.mock.invocationCallOrder[0],
    );
  });

  it("rechecks generation occupancy after the description finishes saving", async () => {
    const user = userEvent.setup();
    const saving = createDeferred<{ success: boolean }>();
    vi.mocked(API.updateCharacter).mockReturnValue(saving.promise);
    vi.spyOn(API, "getAssetRegenerationImpact").mockResolvedValue({ stale: false, storyboards: 0, videos: 0, derivatives: 0 });
    const { onGenerate } = renderGallery();
    const sheet = await openAsset(user, "林夕");
    await user.type(within(sheet).getByRole("textbox", { name: "描述" }), "，佩剑");
    await user.click(within(sheet).getByRole("button", { name: "保存并生成" }));
    const confirm = await screen.findByRole("alertdialog", { name: "重新生成这张资产图？" });
    await user.click(await within(confirm).findByRole("button", { name: "重新生成" }));
    await waitFor(() => expect(API.updateCharacter).toHaveBeenCalled());
    act(() => seedTasks([
      makeTask({ project_name: "demo", task_type: "character", resource_id: "林夕", status: "running" }),
    ]));
    await act(() => saving.resolve({ success: true }));
    expect(await within(sheet).findByText("已保存")).toBeInTheDocument();
    expect(onGenerate).not.toHaveBeenCalled();
    expect(useAppStore.getState().toast?.text).toBe("资产图正在生成或修改，请等它结束后再操作");
  });

  it("offers to restore a same-named asset from the project trash after creating it", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "addCharacter").mockImplementation((_p, name, description, voiceStyle) => {
      server.characters[name] = { description, voice_style: voiceStyle };
      return Promise.resolve({ success: true, trash_record_id: "rec-1" });
    });
    const restore = vi.spyOn(API, "restoreTrashRecord").mockResolvedValue({
      object: { kind: "asset", asset_type: "character", name: "阿青 (1)" },
      restored: [],
      degraded: false,
      download_only: [],
    });
    renderGallery();

    await user.click(screen.getByRole("button", { name: "添加角色" }));
    const form = await screen.findByRole("dialog", { name: "添加角色" });
    await user.type(within(form).getByRole("textbox", { name: "名称" }), "阿青");
    await user.click(within(form).getByRole("button", { name: "创建" }));

    await waitFor(() =>
      expect(useAppStore.getState().toast?.text).toBe("项目回收站里有之前删除的「阿青」，恢复可以找回它的资产图与版本历史。"),
    );
    useAppStore.getState().toast?.action?.onClick();

    expect(restore).toHaveBeenCalledWith("demo", "rec-1");
    await waitFor(() =>
      expect(useAppStore.getState().toast).toMatchObject({
        text: "已从项目回收站恢复为「阿青 (1)」，可以再把它并入现有资产。",
        tone: "success",
      }),
    );
  });

  it("keeps unsaved edits visible when the asset is removed elsewhere, and closes once they are discarded", async () => {
    const user = userEvent.setup();
    renderGallery();
    const sheet = await openAsset(user, "林夕");
    await user.type(within(sheet).getByRole("textbox", { name: "描述" }), "，佩剑");

    const { 林夕: _removed, ...rest } = server.characters;
    server.characters = rest;
    act(() => useProjectsStore.setState({ currentProjectData: structuredClone(server) }));

    expect(screen.getByRole("dialog", { name: "林夕" })).toBeInTheDocument();
    expect(within(sheet).getByRole("textbox", { name: "描述" })).toHaveValue("白衣少女，佩剑");
    expect(within(sheet).getByText(/这个资产已被删除或改名/)).toBeInTheDocument();

    await user.click(within(sheet).getByRole("button", { name: "放弃修改" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "林夕" })).not.toBeInTheDocument());
  });
});
