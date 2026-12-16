import { act, renderHook } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ApiRequestError } from "@/api/errors";
import { directorApi, type DirectorState } from "@/api/director";
import { useProjectsStore } from "@/stores/projects-store";
import { initialScene } from "./layout-presets";
import { setPose } from "./scene-model";
import { useDirectorDraft } from "./useDirectorDraft";

const shot = { projectName: "sample", episode: 1, resourceId: "S01" };
const baseline: DirectorState = {
  aspect_ratio: "16:9", revision: 0, scene: null, scene_digest: null, assets: ["甲"],
  invalid_assets: [], applied: null, script_fingerprint: "fp", binding_token: "b",
};

afterEach(() => { vi.unstubAllGlobals(); });

it("保存冲突保留本地修改，不更新版本，不覆盖远程草稿", async () => {
  const save = vi.spyOn(directorApi, "saveDraft").mockRejectedValue(new ApiRequestError("Conflict", null, 409));
  const { result } = renderHook(() => useDirectorDraft(shot, baseline));
  const local = initialScene("16:9", ["甲", "乙"]);
  act(() => result.current.edit(local));
  await act(async () => { await result.current.save(); });
  expect(save).toHaveBeenCalledExactlyOnceWith(shot, { expected_revision: 0, binding_token: "b", scene: local });
  expect(result.current.history.scene).toEqual(local);
  expect(result.current.dirty).toBe(true);
  expect(result.current.state.revision).toBe(0);
  expect(result.current.error).toContain("导出本地草稿");
});

it("截图先保存再预览，移除或应用改变剧本指纹后，旧候选必须重新预览", async () => {
  const revoke = vi.fn();
  vi.stubGlobal("URL", class extends URL {
    static createObjectURL = () => "blob:composition";
    static revokeObjectURL = revoke;
  });
  const save = vi.spyOn(directorApi, "saveDraft").mockImplementation((_shot, draft) => Promise.resolve({
    ...baseline, scene: draft.scene, scene_digest: "s", revision: 1,
  }));
  const preview = vi.spyOn(directorApi, "preview").mockResolvedValue({ reference_count: 3, warnings: [] });
  const apply = vi.spyOn(directorApi, "apply").mockResolvedValue({ ...baseline, script_fingerprint: "after" });
  const refresh = vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  const { result } = renderHook(() => useDirectorDraft(shot, baseline));
  const scene = result.current.history.scene;
  const image = new Blob(["png"], { type: "image/png" });
  result.current.controls.current = {
    capture: () => Promise.resolve(image), view: vi.fn(), camera: vi.fn(), exportControls: vi.fn(),
  };
  await act(async () => { await result.current.capture(); });
  expect(save).toHaveBeenCalledBefore(preview);
  expect(preview).toHaveBeenCalledWith(shot, { binding_token: "b", expected_revision: 1, camera_id: "wide" });
  const [item] = result.current.candidates;
  act(() => result.current.edit(setPose(scene, scene.objects[0].id, "sit")));
  await act(async () => { await result.current.apply(item); });
  expect(apply).not.toHaveBeenCalled();
  act(() => result.current.removed({ ...result.current.state, script_fingerprint: "new" }));
  expect(result.current.candidates[0].preview).toBeNull();
  await act(async () => { await result.current.restore(item); });
  await act(async () => { await result.current.apply(result.current.candidates[0]); });
  expect(apply).toHaveBeenCalledExactlyOnceWith(shot, {
    expected_revision: 1, binding_token: "b", expected_script_fingerprint: "new", scene_digest: "s", camera_id: "wide",
  }, image);
  expect(refresh).toHaveBeenCalledWith("sample", { scope: { episodes: [1] } });
  expect(revoke).toHaveBeenCalledWith(item.url);
});
