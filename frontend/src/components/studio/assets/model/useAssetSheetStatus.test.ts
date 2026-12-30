import { seedTasks } from "@/test/task-state";
import { makeTask } from "@/test/factories";
import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import type { AssetSheetStatusRow } from "@/types";
import { useAssetSheetStatus } from "./useAssetSheetStatus";

function row(overrides: Partial<AssetSheetStatusRow>): AssetSheetStatusRow {
  return {
    unit_id: "scene/庭院",
    asset_type: "scene",
    name: "庭院",
    derivative: null,
    status: "missing",
    description_missing: false,
    image_to_image: false,
    ...overrides,
  };
}

describe("useAssetSheetStatus", () => {
  it("refreshes scene variant status when its task finishes", async () => {
    const variant = row({ unit_id: "scene/庭院/夜景", derivative: "夜景" });
    vi.spyOn(API, "getAssetSheetStatus").mockResolvedValueOnce({ assets: [variant] })
      .mockResolvedValueOnce({ assets: [{ ...variant, status: "current" }] });
    seedTasks([makeTask({ project_name: "demo", task_type: "scene_derivative", resource_id: "庭院/夜景", status: "running" })]);
    const { result } = renderHook(() => useAssetSheetStatus("demo"));
    await waitFor(() => expect(result.current.rows[0]?.status).toBe("missing"));
    act(() => seedTasks([]));
    await waitFor(() => expect(result.current.rows[0]?.status).toBe("current"));
  });

  it("does not carry one project's rows over to another while the new request is pending", async () => {
    const alpha = [row({ status: "current" })];
    vi.spyOn(API, "getAssetSheetStatus")
      .mockResolvedValueOnce({ assets: alpha })
      .mockReturnValueOnce(new Promise(() => {}));
    const { result, rerender } = renderHook(({ project }) => useAssetSheetStatus(project, true, "appearances"), {
      initialProps: { project: "alpha" },
    });
    await waitFor(() => expect(result.current).toEqual({ rows: alpha, loaded: true }));

    rerender({ project: "beta" });

    expect(result.current).toEqual({ rows: [], loaded: false });
  });
});
