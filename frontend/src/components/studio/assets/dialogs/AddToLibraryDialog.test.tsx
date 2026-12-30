import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useAppStore } from "@/stores/app-store";
import type { Asset } from "@/types/assets/asset";
import { AddToLibraryDialog, type LibraryImportPreview } from "./AddToLibraryDialog";

const PREVIEW: LibraryImportPreview = {
  description: "白衣少年，腰间佩剑",
  voiceStyle: "清亮少年音",
  hasReferenceAudio: true,
  sheetPath: null,
  derivativeCount: 2,
};

const EXISTING: Asset = {
  id: "lib-1",
  type: "character",
  name: "Hero",
  description: "",
  voice_style: "",
  image_path: null,
  audio_path: null,
  source_project: null,
  updated_at: null,
  derivatives: [],
};

function dialogFor(busy: boolean) {
  return (
    <AddToLibraryDialog
      resourceType="character"
      resourceId="Hero"
      projectName="demo"
      preview={PREVIEW}
      busy={busy}
      open
      onOpenChange={() => {}}
    />
  );
}

function renderDialog(busy = false) {
  return render(dialogFor(busy));
}

describe("AddToLibraryDialog", () => {
  beforeEach(() => {
    useAppStore.setState(useAppStore.getInitialState(), true);
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("counts scene variants without showing character voice fields", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ asset: null })));
    render(<AddToLibraryDialog resourceType="scene" resourceId="客厅" projectName="demo"
      preview={{ ...PREVIEW, description: "客厅" }} open onOpenChange={vi.fn()} />);
    expect(await screen.findByText("场景变体")).toBeVisible();
    expect(screen.getByText("2 个变体")).toBeVisible();
    expect(screen.queryByText("清亮少年音")).not.toBeInTheDocument();
  });

  it("asks for explicit overwrite when a same-name asset appears after the lookup", async () => {
    const user = userEvent.setup();
    const writes: unknown[] = [];
    const fetchMock = vi.fn(async (_url: string, options?: RequestInit) => {
      if (options?.method !== "POST") {
        return Response.json({ asset: null });
      }
      if (typeof options.body === "string") writes.push(JSON.parse(options.body));
      return writes.length === 1
        ? Response.json({ detail: { message: "角色已存在", existing: EXISTING } }, { status: 409 })
        : Response.json({ asset: EXISTING });
    });
    vi.stubGlobal("fetch", fetchMock);
    const { rerender } = renderDialog();

    const dialog = await screen.findByRole("dialog");
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    await user.click(within(dialog).getByRole("button", { name: "加入资产库" }));
    const overwrite = await within(dialog).findByRole("button", { name: "覆盖已有" });
    expect(writes).toEqual([{
      project_name: "demo", resource_type: "character", resource_id: "Hero", overwrite: false,
    }]);

    expect(overwrite).toBeEnabled();
    rerender(dialogFor(true));
    expect(overwrite).toBeDisabled();
    await user.click(overwrite);
    expect(writes).toHaveLength(1);

    rerender(dialogFor(false));
    expect(overwrite).toBeEnabled();
    await user.click(overwrite);
    expect(useAppStore.getState().toast?.text).toBe("「Hero」已加入资产库");
    expect(writes[1]).toEqual({
      project_name: "demo", resource_type: "character", resource_id: "Hero", overwrite: true,
      overwrite_asset_id: "lib-1",
    });
  });
});
