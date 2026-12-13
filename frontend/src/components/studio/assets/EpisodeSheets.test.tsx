import { act, fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { createDeferred } from "@/test/deferred";
import type { GenerationSubmission } from "@/types";
import { useStudioStore } from "../studio-store";
import { EpisodeSheets } from "./EpisodeSheets";

it("离开本集后按提交时的勾选清单交付补图回执", async () => {
  useStudioStore.getState().enterProject("proj");
  vi.spyOn(API, "estimateGeneration").mockResolvedValue({
    targets: [{ unit_id: "character/小林", shots: ["E1U1"] }, { unit_id: "scene/公园", shots: ["E1U2"] }],
    skipped: [], estimated_cost: null, unpriced_count: 2,
  });
  const response = createDeferred<GenerationSubmission>();
  const submit = vi.spyOn(API, "submitGeneration").mockReturnValue(response.promise);
  const view = render(<EpisodeSheets project="proj" episode={1} onClose={vi.fn()} />);
  fireEvent.click(await screen.findByRole("checkbox", { name: "公园" }));
  fireEvent.click(screen.getByRole("button", { name: /生成 1 张/ }));
  view.unmount();
  await act(async () => response.resolve({ generation_batch: {
    project: "proj", batch_id: "b", done: true, members: [], skipped: [{ unit_id: "character/小林" }],
  } }));
  expect(submit).toHaveBeenCalledWith("proj", { action: "asset", scope: "batch", episode_id: 1, unit_ids: ["character/小林"] });
  const [note] = useAppStore.getState().workspaceNotifications;
  expect(note?.text).toMatch(/小林.*E1U1.*已有结果/);
  expect(note.text).not.toContain("公园");
  expect(note.target).toEqual({ kind: "asset", asset_type: "character", asset_id: "小林" });
});
