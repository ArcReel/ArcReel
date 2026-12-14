import { seedTaskState } from "@/test/task-state";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import { LeaveGuardProvider, useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { makeTask } from "@/test/factories";
import type { AssetSheetStatusRow, AssetSheetType, ProjectData } from "@/types";
import { AssetGallery } from "./AssetGallery";

interface Source {
  description: string;
  scene_sheet?: string;
}

const SCENES: Record<string, Source> = {
  庭院: { description: "阴森古朴", scene_sheet: "scenes/庭院.png" },
  书房: { description: "堆满古籍" },
  卧室: { description: "雕花木床", scene_sheet: "scenes/卧室.png" },
};

function row(name: string, status: AssetSheetStatusRow["status"], type: AssetSheetType = "scene"): AssetSheetStatusRow {
  return {
    unit_id: `${type}/${name}`,
    asset_type: type,
    name,
    derivative: null,
    status,
    description_missing: false,
    image_to_image: false,
  };
}

const libraryPreview = (source: Source) => ({ description: source.description, sheetPath: source.scene_sheet });

function renderGallery(overrides: Partial<Parameters<typeof AssetGallery<Source>>[0]> = {}) {
  return render(
    <AssetGallery<Source>
      projectName="demo"
      assetType="scene"
      title="场景"
      assets={SCENES}
      readOnly={false}
      onGenerate={vi.fn()}
      libraryPreview={libraryPreview}
      {...overrides}
    />,
  );
}


async function openMenu(user: ReturnType<typeof userEvent.setup>, name: string) {
  await user.click(screen.getByRole("button", { name: `「${name}」的更多操作` }));
  return screen.findByRole("menu");
}

describe("AssetGallery", () => {
  beforeEach(() => {
    useAppStore.setState(useAppStore.getInitialState(), true);
    vi.spyOn(API, "getAssetSheetStatus").mockResolvedValue({
      assets: [row("庭院", "stale"), row("书房", "missing"), row("卧室", "current")],
    });
  });

  afterEach(() => {
    seedTaskState({ tasks: [], optimisticMarks: new Map() });
    vi.restoreAllMocks();
  });

  it("refuses to open a sheet-writing dialog once the asset became busy", async () => {
    const user = userEvent.setup();
    renderGallery();
    const menu = await openMenu(user, "庭院");
    act(() => seedTaskState({
      tasks: [makeTask({ project_name: "demo", task_type: "scene", media_type: "image", resource_id: "庭院", status: "running" })],
    }));

    const addToLibrary = within(menu).getByRole("menuitem", { name: "加入资产库" });
    expect(addToLibrary).toHaveAttribute("aria-disabled", "true");
    await user.click(addToLibrary);

    expect(screen.queryByRole("dialog", { name: /加入资产库/ })).not.toBeInTheDocument();
  });

  describe("deleting an asset", () => {
    beforeEach(() => {
      const project = {
        title: "demo",
        scenes: SCENES,
        episodes: [
          { episode: 1, title: "开端" },
          { episode: 2, title: "夜访" },
        ],
      } as unknown as ProjectData;
      useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: project });
      vi.spyOn(API, "getProject").mockResolvedValue({ project, scripts: {} } as never);
    });

    afterEach(() => {
      useProjectsStore.setState(useProjectsStore.getInitialState(), true);
    });

    describe("确认删除并放弃其他未保存修改后", () => {
      const discard = vi.fn();
      function DirtyUnit() {
        useLeaveGuard({ dirty: true, save: async () => true, discard });
        return null;
      }

      beforeEach(() => {
        discard.mockClear();
        vi.spyOn(API, "previewProjectAssetDeletion").mockResolvedValue({
          success: true,
          dry_run: true,
          name: "书房",
          references: 0,
          episodes: [],
        });
      });

      async function confirmDeletion(user: ReturnType<typeof userEvent.setup>) {
        render(
          <LeaveGuardProvider>
            <DirtyUnit />
            <AssetGallery<Source>
              projectName="demo"
              assetType="scene"
              title="场景"
              assets={SCENES}
              readOnly={false}
              onGenerate={vi.fn()}
              libraryPreview={libraryPreview}
            />
          </LeaveGuardProvider>,
        );
        await user.click(within(await openMenu(user, "书房")).getByRole("menuitem", { name: "删除" }));
        const dialog = await screen.findByRole("alertdialog", { name: "删除场景「书房」？" });
        await within(dialog).findByText("资产将连同设定图、版本历史与造型移入项目回收站，保留 30 天，期间可以在「项目设置 → 文件与备份」的项目回收站里恢复。");
        await user.click(within(dialog).getByRole("button", { name: "删除" }));
        return within(await screen.findByRole("alertdialog", { name: "有未保存的修改" }));
      }

      it("询问期间资产变为占用：不删除，修改保留", async () => {
        const user = userEvent.setup();
        const remove = vi.spyOn(API, "deleteProjectAsset").mockResolvedValue({ success: true });
        const leave = await confirmDeletion(user);

        act(() => seedTaskState({
          tasks: [makeTask({ project_name: "demo", task_type: "scene", media_type: "image", resource_id: "书房", status: "running" })],
        }));
        await user.click(leave.getByRole("button", { name: "放弃修改" }));

        await waitFor(() => expect(useAppStore.getState().toast?.text).toBe("设定图正在生成或修改，请等它结束后再操作"));
        expect(remove).not.toHaveBeenCalled();
        expect(discard).not.toHaveBeenCalled();
      });
    });
  });
  describe("merging an asset", () => {
    beforeEach(() => {
      const project = { title: "demo", scenes: SCENES, episodes: [] } as unknown as ProjectData;
      useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: project });
      vi.spyOn(API, "getProject").mockResolvedValue({ project, scripts: {} } as never);
    });

    afterEach(() => {
      useProjectsStore.setState(useProjectsStore.getInitialState(), true);
    });

    it("blocks merging into an asset whose card has a write in flight and says why", async () => {
      const user = userEvent.setup();
      let finishUpload: (value: never) => void = () => {};
      vi.spyOn(API, "uploadFile").mockReturnValue(new Promise((resolve) => (finishUpload = resolve)));
      const merge = vi.spyOn(API, "mergeProjectAsset").mockResolvedValue({
        success: true,
        dry_run: true,
        source: "庭院",
        target: "书房",
        as_derivative: false,
        aliases_added: [],
        derivative_created: null,
        derivatives_moved: [],
        derivatives_folded: [],
        references: 0,
        episodes: [],
      });
      renderGallery();

      const target = screen.getByRole("article", { name: "书房" });
      const file = new File(["sheet"], "scene.png", { type: "image/png" });
      fireEvent.change(within(target).getByLabelText("上传设定图", { selector: "input" }), { target: { files: [file] } });

      await user.click(within(await openMenu(user, "庭院")).getByRole("menuitem", { name: "并入…" }));
      const dialog = await screen.findByRole("alertdialog", { name: "把「庭院」并入另一个资产" });
      await user.click(within(dialog).getByRole("combobox", { name: "保留方" }));
      await user.click(await screen.findByRole("option", { name: "书房" }));

      await waitFor(() => expect(merge).toHaveBeenCalledWith("demo", "scene", "庭院", "书房", expect.objectContaining({ dryRun: true })));
      const confirm = within(dialog).getByRole("button", { name: "并入" });
      expect(await within(dialog).findByText("「书房」正在上传设定图、恢复版本或删除，完成后才能合并")).toBeInTheDocument();
      expect(confirm).toBeDisabled();

      await act(async () => finishUpload({ path: "x" } as never));
      await waitFor(() => expect(confirm).toBeEnabled());

      act(() => seedTaskState({
        tasks: [makeTask({ project_name: "demo", task_type: "scene", media_type: "image", resource_id: "书房", status: "running" })],
      }));
      expect(confirm).toBeDisabled();
      expect(within(dialog).getByText("「书房」正在生成，生成结束后才能合并")).toBeInTheDocument();
      expect(merge).toHaveBeenCalledTimes(1);
    });
  });
});
