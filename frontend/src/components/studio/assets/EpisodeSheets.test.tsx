import { act, fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { createDeferred } from "@/test/deferred";
import type { GenerationSubmission } from "@/types";
import { useStudioStore } from "../studio-store";
import { EpisodeSheets } from "./EpisodeSheets";

async function leaveBeforeReceipt(destination: string) {
  const router = memoryLocation({ path: "/app/studio/proj/episodes/1/assets", record: true });
  useAppStore.getState().clearWorkspaceNotifications();
  useStudioStore.getState().enterProject("proj");
  vi.spyOn(API, "estimateGeneration").mockResolvedValue({
    targets: [{ unit_id: "character/小林", shots: ["E1U1"] }, { unit_id: "scene/公园", shots: ["E1U2"] }],
    skipped: [], estimated_cost: null, unpriced_count: 2,
  });
  const response = createDeferred<GenerationSubmission>();
  const submit = vi.spyOn(API, "submitGeneration").mockReturnValue(response.promise);
  const view = render(<Router hook={router.hook}><EpisodeSheets project="proj" episode={1} onClose={vi.fn()} /></Router>);
  fireEvent.click(await screen.findByRole("checkbox", { name: "公园" }));
  fireEvent.click(screen.getByRole("button", { name: /生成 1 张/ }));
  view.unmount();
  useStudioStore.getState().enterProject(destination);
  router.navigate(`/app/studio/${destination}`);
  await act(async () => response.resolve({ generation_batch: {
    project: "proj", batch_id: "b", done: true, members: [], skipped: [{ unit_id: "character/小林" }],
  } }));
  expect(submit).toHaveBeenCalledWith("proj", { action: "asset", scope: "batch", episode_id: 1, unit_ids: ["character/小林"] });
  return router;
}

it("离开本集后按提交时的勾选清单交付补图回执", async () => {
  await leaveBeforeReceipt("proj");
  const [note] = useAppStore.getState().workspaceNotifications;
  expect(note?.text).toMatch(/小林.*E1U1.*已有结果/);
  expect(note.text).not.toContain("公园");
  expect(note.target).toEqual({ kind: "asset", asset_type: "character", asset_id: "小林" });
});

it("切换项目后补图回执不在新项目解析同名角色，点击才返回原项目", async () => {
  const router = await leaveBeforeReceipt("other");
  const { toast, workspaceNotifications: [note] } = useAppStore.getState();
  expect(note?.text).toMatch(/proj.*第 1 集.*小林.*已有结果/s);
  expect(note.target).toBeNull();
  expect(router.history.at(-1)).toBe("/app/studio/other");
  expect(toast?.action).toBeDefined();
  note.action?.onClick();
  expect(decodeURIComponent(router.history.at(-1)!)).toBe("/app/studio/proj/episodes/1/assets?asset=character:小林");
});
