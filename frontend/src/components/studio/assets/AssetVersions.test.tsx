import { useVersions } from "../shared/versions";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import { AssetVersions } from "./AssetVersions";
import { useAppStore } from "@/stores/app-store";

function History({ checkBusy = () => false }: { checkBusy?: () => boolean }) {
  const history = useVersions("demo", "characters", "Alice");
  return <AssetVersions projectName="demo" resourceType="characters" resourceId="Alice" history={history} checkBusy={checkBusy} />;
}

describe("AssetVersions", () => {
  beforeEach(() => {
    useAppStore.setState(useAppStore.getInitialState(), true);
    vi.restoreAllMocks();
  });

  it("恢复提交时刻复核占用态，命中即拒绝并提示", async () => {
    vi.spyOn(API, "getVersions").mockResolvedValue({
      resource_type: "characters",
      resource_id: "Alice",
      current_version: 2,
      versions: [
        {
          version: 1,
          filename: "v1.png",
          created_at: "2026-02-01T00:00:00Z",
          file_size: 10,
          is_current: false,
          prompt: "old prompt",
          file_url: "/api/v1/files/demo/versions/characters/v1.png",
        },
        {
          version: 2,
          filename: "v2.png",
          created_at: "2026-02-01T01:00:00Z",
          file_size: 12,
          is_current: true,
          file_url: "/api/v1/files/demo/versions/characters/v2.png",
        },
      ],
    });
    const restoreSpy = vi.spyOn(API, "restoreVersion").mockResolvedValue({ success: true });
    const checkBusy = vi.fn().mockReturnValue(true);

    render(<History checkBusy={checkBusy} />);

    expect(await screen.findByRole("button", { name: "v1" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "v1" }));

    const restoreButton = await screen.findByRole("button", { name: /切换到此版本/ });
    expect(restoreButton).toBeEnabled();

    fireEvent.click(restoreButton);

    expect(restoreSpy).not.toHaveBeenCalled();
    await waitFor(() =>
      expect(useAppStore.getState().toast?.text).toBe("生成或编辑进行中，暂无法切换版本"),
    );
  });

  describe("moving a history version to the project trash", () => {
    const deleted = { record: { id: "rec-1" } } as Awaited<ReturnType<typeof API.deleteFileViewEntry>>;

    function mockVersions() {
      return vi.spyOn(API, "getVersions").mockResolvedValue({
        resource_type: "characters",
        resource_id: "Alice",
        current_version: 2,
        versions: [
          { version: 1, filename: "v1.png", file: "versions/characters/Alice_v1.png", created_at: "2026-02-01", file_size: 1, is_current: false, file_url: "/v1.png" },
          { version: 2, filename: "v2.png", file: "versions/characters/Alice_v2.png", created_at: "2026-02-02", file_size: 1, is_current: true, file_url: "/v2.png" },
          { version: 3, filename: "v3.png", file: "versions/characters/Alice_v3.png", created_at: "2026-02-03", file_size: 1, is_current: false, file_url: "/v3.png" },
        ],
      });
    }

    it("does not treat the second click of a double-click as confirmation", async () => {
      mockVersions();
      const remove = vi.spyOn(API, "deleteFileViewEntry").mockResolvedValue(deleted);
      render(<History />);
      fireEvent.click(await screen.findByRole("button", { name: "将 v1 移入项目回收站" }));
      fireEvent.click(screen.getByRole("button", { name: "v1：移入项目回收站？" }), { detail: 2 });
      expect(remove).not.toHaveBeenCalled();
      expect(screen.getByRole("button", { name: "v1：移入项目回收站？" })).toBeInTheDocument();
    });

    it("greys out the current version with the reason and never deletes it", async () => {
      mockVersions();
      const remove = vi.spyOn(API, "deleteFileViewEntry").mockResolvedValue(deleted);
      render(<History />);
      const current = await screen.findByRole("button", { name: "当前版本不能删除，先切换到其他版本" });
      expect(current).toHaveAttribute("aria-disabled", "true");
      fireEvent.click(current);
      expect(screen.queryByRole("button", { name: /v2：/ })).not.toBeInTheDocument();
      expect(remove).not.toHaveBeenCalled();
    });

    it("rechecks occupancy when confirming and refuses if the resource became busy", async () => {
      mockVersions();
      const remove = vi.spyOn(API, "deleteFileViewEntry").mockResolvedValue(deleted);
      render(<History checkBusy={() => true} />);
      fireEvent.click(await screen.findByRole("button", { name: "将 v1 移入项目回收站" }));
      fireEvent.click(screen.getByRole("button", { name: "v1：移入项目回收站？" }));
      await waitFor(() =>
        expect(useAppStore.getState().toast?.text).toBe("生成或编辑进行中，暂无法删除版本"),
      );
      expect(remove).not.toHaveBeenCalled();
    });
  });
});
