import { act, fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { isResourceBusy, useTasksStore } from "@/stores/tasks-store";
import { makeTask } from "@/test/factories";
import { createDeferred } from "@/test/deferred";
import type { GenerationSubmission } from "@/types";
import { useStudioStore } from "../studio-store";
import { EpisodeSheets } from "./EpisodeSheets";

async function leaveBeforeReceipt(destination: string) {
  const router = memoryLocation({ path: "/app/studio/proj/assets", record: true });
  useAppStore.getState().clearWorkspaceNotifications();
  useStudioStore.getState().enterProject("proj");
  const estimate = {
    targets: [{ unit_id: "character/小林", shots: ["E1U1"] }, { unit_id: "scene/公园", shots: ["E1U2"] }],
    skipped: [], estimated_cost: null, unpriced_count: 2,
  };
  const response = createDeferred<GenerationSubmission>();
  const submit = vi.spyOn(API, "submitGeneration").mockReturnValue(response.promise);
  const view = render(<Router hook={router.hook}><EpisodeSheets project="proj" episode={1} label="第 1 集" estimate={estimate} onClose={vi.fn()} /></Router>);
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
  expect(decodeURIComponent(router.history.at(-1)!)).toBe("/app/studio/proj/assets?asset=character:小林");
});

it("只提交预估可用的资产，逐项显示新增、复用和确认前被占用的回执", async () => {
  const router = memoryLocation({ path: "/app/studio/proj/assets" });
  const existing = makeTask({ task_id: "existing", task_type: "character", resource_id: "小林", status: "running" });
  const done = makeTask({ task_id: "new", task_type: "prop", resource_id: "灯", status: "succeeded" });
  const ids = ["character/小林", "character/小陈", "prop/灯"];
  const estimate = {
    targets: ids.map((unit_id) => ({ unit_id })),
    skipped: [{ unit_id: "character/小白/雨衣", reason: "asset_resource_busy" }],
    estimated_cost: null, unpriced_count: 3,
  };
  vi.spyOn(useTasksStore.getState(), "refreshTasks").mockResolvedValue(undefined);
  const submit = vi.spyOn(API, "submitGeneration").mockResolvedValue({ generation_batch: {
    project: "proj", batch_id: "batch", done: false, skipped: [], members: [
      { ...existing, unit_id: ids[0], task: existing, receipt: "existing", deduped: true },
      { unit_id: ids[1], task_id: null, task_type: null, task: null, status: "blocked", receipt: "blocked",
        deduped: false, problem: { code: "asset_resource_busy", action: "wait_for_task", params: {}, detail: "" } },
      { ...done, unit_id: ids[2], task: done, receipt: "submitted", deduped: false },
    ],
  } });
  render(<Router hook={router.hook}><EpisodeSheets project="proj" episode={null} label="全部" estimate={estimate} onClose={vi.fn()} /></Router>);
  expect(await screen.findByText(/小白.*雨衣.*任务结束后再试/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /生成 3 张/ }));
  expect(await screen.findByText("已有任务")).toBeVisible();
  expect(screen.getByText(/资产有生成任务正在排队或执行/)).toBeVisible();
  expect(screen.getByText("已提交任务")).toBeVisible();
  expect(submit).toHaveBeenCalledWith("proj", expect.objectContaining({ unit_ids: ids }));
  expect(isResourceBusy("character", "proj", "小林")).toBe(true);
  expect(isResourceBusy("character", "proj", "小陈")).toBe(false);
  expect(isResourceBusy("prop", "proj", "灯")).toBe(false);
});
