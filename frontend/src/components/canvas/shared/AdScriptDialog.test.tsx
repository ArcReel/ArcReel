import { seedTasks } from "@/test/task-state";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { API, ApiRequestError } from "@/api";
import { useAdScriptStore } from "@/stores/ad-script-store";
import { useAssistantStore } from "@/stores/assistant-store";
import { useWorkflowStore } from "@/stores/workflow-store";
import type { ScriptOverwrite } from "@/types";
import { AdScriptHost } from "./AdScriptDialog";

const ACCEPTED = { batch: { members: [] } } as unknown as Awaited<ReturnType<typeof API.generateAdScript>>;



beforeEach(() => {
  seedTasks([]);
  useAdScriptStore.getState().close();
  useAssistantStore.getState().setInput("");
});

afterEach(() => {
  vi.restoreAllMocks();
  useWorkflowStore.getState().resetTarget();
});

describe("重新生成脚本", () => {
  const overwrite: ScriptOverwrite = {
    revision: "rev-1",
    entries: [],
    storyboard_count: 2,
    video_count: 1,
    narration_audio_count: 0,
    end_frame_count: 0,
    grid_member_count: 0,
    grid_count: 0,
    text: "将移除 E1S01、E1S02，以及 2 张分镜图、1 个视频。",
  };

  it("先列出将被移除的条目与产物，确认后带着清单版本重新提交", async () => {
    const submit = vi
      .spyOn(API, "generateAdScript")
      .mockRejectedValueOnce(new ApiRequestError("需要确认覆盖", { script_overwrite: overwrite }, 409))
      .mockResolvedValueOnce(ACCEPTED);
    useAdScriptStore.getState().open({ projectName: "proj", episode: 1, regenerate: true });
    render(<AdScriptHost projectName="proj" episode={1} />);

    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "重新生成脚本" }));

    expect(await screen.findByText("替换本集的正式脚本？")).toBeInTheDocument();
    expect(screen.getByText(/2 张分镜图、1 个视频/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "替换并重新生成" }));

    await waitFor(() =>
      expect(submit).toHaveBeenLastCalledWith("proj", 1, {
        instructions: null,
        regenerate: true,
        overwrite_revision: "rev-1",
      }),
    );
    expect(submit).toHaveBeenNthCalledWith(1, "proj", 1, {
      instructions: null,
      regenerate: true,
      overwrite_revision: null,
    });
  });
});
