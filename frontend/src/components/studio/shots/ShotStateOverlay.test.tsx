import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { useTasksStore } from "@/stores/tasks-store";
import { makeTask } from "@/test/factories";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { shotFacts, type ShotFacts } from "./episode-shots";
import { ShotStateOverlay } from "./ShotStateOverlay";

const context = { location: { project: "demo", episode: 1 } } as StudioContextValue;
const shot = shotFacts({ segment_id: "E1S01", generated_assets: { storyboard_image: "storyboards/a.png" } }, "segments");

afterEach(() => vi.restoreAllMocks());

function overlay(fields: Partial<ShotFacts>) {
  return <StudioContext.Provider value={context}>
    <ShotStateOverlay shot={{ ...shot, ...fields }} video={false} disabled={false} />
  </StudioContext.Provider>;
}

it("only offers cancellation while the task is queued", () => {
  const cancel = vi.spyOn(useTasksStore.getState(), "cancelTask").mockResolvedValue(undefined);
  const task = makeTask({ task_id: "t1", status: "queued" });
  const result = render(overlay({ task }));
  fireEvent.click(screen.getByRole("button", { name: "取消" }));
  expect(cancel).toHaveBeenCalledWith("t1");
  result.rerender(overlay({ task: { ...task, status: "running", result: { progress_percent: 61 } } }));
  expect(screen.queryByText("已开始，无法取消")).not.toBeInTheDocument();
  expect(screen.getByRole("progressbar")).toHaveAttribute("value", "61");
  expect(screen.queryByRole("button", { name: "取消" })).not.toBeInTheDocument();
});

it("retires the previous shot's task controls immediately and lets a new task interrupt the exit", async () => {
  const task = makeTask({ task_id: "old", status: "queued" });
  const { rerender } = render(overlay({ task }));
  const cancel = screen.getByRole("button", { name: "取消" });
  rerender(overlay({ id: "E1S02" }));
  expect(cancel).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "取消" })).not.toBeInTheDocument();

  const cancelTask = vi.spyOn(useTasksStore.getState(), "cancelTask").mockResolvedValue(undefined);
  rerender(overlay({ id: "E1S02", task: { ...task, task_id: "new" } }));
  fireEvent.click(screen.getByRole("button", { name: "取消" }));
  expect(cancelTask).toHaveBeenCalledWith("new");
  rerender(overlay({ id: "E1S02" }));
  await waitFor(() => expect(screen.queryByText("取消")).not.toBeInTheDocument());
});
