import { seedTaskState } from "@/test/task-state";
import { act, fireEvent, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { useUsageHeaderStore } from "@/stores/usage-header-store";
import { createDeferred } from "@/test/deferred";
import { makeTask } from "@/test/factories";
import type { EpisodeItemRef, TaskItem } from "@/types";
import { makeUsageSummary } from "./usage-fixtures";
import {
  HEADER_PROJECT,
  renderUsageHeaderEntry,
  resetHeaderStores,
} from "./usage-header-test-utils";

const STARTED_AT = "2026-04-20T00:00:00Z";

function itemRef(itemId: string, position: number): EpisodeItemRef {
  return {
    episode_title: "雨夜",
    episode_position: 1,
    item_id: itemId,
    item_position: position,
    item_excerpt: "",
    item_thumbnail: null,
  };
}

function openWithTasks(tasks: TaskItem[]) {
  seedTaskState({ tasks });
  useUsageHeaderStore.setState({
    projectName: HEADER_PROJECT,
    summary: makeUsageSummary(),
  });
  useAppStore.setState({ usagePanelOpen: true });
  return renderUsageHeaderEntry();
}

function activeTask(overrides: Partial<TaskItem> = {}): TaskItem {
  return makeTask({
    task_id: "t-q",
    project_name: HEADER_PROJECT,
    media_type: "image",
    resource_id: "E1S10",
    status: "queued",
    started_at: STARTED_AT,
    ...overrides,
  });
}



describe("UsagePopover cancellation", () => {
  beforeEach(() => {
    resetHeaderStores();
    vi.restoreAllMocks();
    vi.spyOn(API, "getUsageSummary").mockResolvedValue(makeUsageSummary());
    vi.spyOn(API, "getUsageRecords").mockResolvedValue({
      items: [],
      next_cursor: null,
      total: 0,
    });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("keeps the latest cancellation preview when an older response arrives late", async () => {
    const first = createDeferred<{
      task: { task_id: string; task_type: string; resource_id: string; status: string };
      cascaded: { task_id: string; task_type: string; resource_id: string; resource_ref: EpisodeItemRef }[];
    }>();
    vi.spyOn(API, "cancelPreview").mockImplementation((taskId) =>
      taskId === "t-first"
        ? first.promise
        : Promise.resolve({
            task: {
              task_id: taskId,
              task_type: "storyboard",
              resource_id: "E1S11",
              status: "queued",
            },
            cascaded: [
              { task_id: "t-new", task_type: "video", resource_id: "E1S12", resource_ref: itemRef("S12", 5) },
            ],
          }),
    );
    openWithTasks([
      activeTask({ task_id: "t-first", resource_id: "E1S10", started_at: "2026-04-20T00:00:02Z" }),
      activeTask({ task_id: "t-second", resource_id: "E1S11", started_at: "2026-04-20T00:00:01Z" }),
    ]);

    const cancelButtons = screen.getAllByRole("button", { name: "取消此任务" });
    fireEvent.click(cancelButtons[0]);
    fireEvent.click(cancelButtons[1]);
    const dialog = await screen.findByRole("alertdialog", { name: "取消确认" });
    expect(dialog).toHaveTextContent("雨夜 · 5");

    await act(async () => {
      first.resolve({
        task: {
          task_id: "t-first",
          task_type: "storyboard",
          resource_id: "E1S10",
          status: "queued",
        },
        cascaded: [{ task_id: "t-old", task_type: "video", resource_id: "E1S99", resource_ref: itemRef("S99", 9) }],
      });
      await first.promise;
    });
    expect(dialog).toBeInTheDocument();
    expect(dialog).toHaveTextContent("雨夜 · 5");
    expect(dialog).not.toHaveTextContent("雨夜 · 9");
  });
});
