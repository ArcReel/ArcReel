import { seedTaskState } from "@/test/task-state";
import { afterEach, describe, expect, it } from "vitest";
import { makeTask } from "@/test/factories";
import { hasActiveAssetName, hasActiveDerivativeId, isAssetBusy } from "./assetBusyGuard";

describe("isAssetBusy", () => {
  afterEach(() => seedTaskState({ tasks: [], optimisticMarks: new Map() }));

  it("treats a derivative as busy while its base character is occupied", () => {
    seedTaskState({
      tasks: [makeTask({ project_name: "demo", task_type: "character", resource_id: "林夕", status: "running" })],
    });

    expect(isAssetBusy("derivative_image", "character", "demo", "林夕/战斗装")).toBe(true);
    expect(isAssetBusy("derivative_image", "character", "demo", "苏白/战斗装")).toBe(false);
  });

  it.each(["scene_derivative", "image_edit"])("isolates %s by owner, variant and asset type", (task_type) => {
    seedTaskState({ tasks: [makeTask({
      project_name: "demo", task_type, resource_type: "scene_derivative", resource_id: "客厅/夜景", status: "running",
    })] });
    expect(isAssetBusy("whole_asset", "scene", "demo", "客厅")).toBe(true);
    expect(isAssetBusy("image", "scene", "demo", "客厅")).toBe(true);
    expect(isAssetBusy("derivative_image", "scene", "demo", "客厅/夜景")).toBe(true);
    expect(isAssetBusy("derivative_image", "scene", "demo", "客厅/反打")).toBe(false);
    expect(isAssetBusy("derivative_image", "character", "demo", "客厅/夜景")).toBe(false);
    expect(isAssetBusy("voice", "scene", "demo", "客厅")).toBe(false);
  });

  it("matches NFC and NFD asset and derivative active identifiers equivalently", () => {
    expect(hasActiveAssetName(new Set(["Cafe\u0301"]), "Café")).toBe(true);
    expect(hasActiveDerivativeId(new Set(["Cafe\u0301/Giáp"]), "Café/Gia\u0301p")).toBe(true);
    expect(hasActiveDerivativeId(new Set(["Cafe\u0301/Giáp"]), "Café/Other")).toBe(false);
  });
});
