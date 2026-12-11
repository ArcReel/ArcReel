import { useState } from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { API } from "@/api";
import { LeaveGuardProvider, useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { makeTask, makeWorkspaceResponse } from "@/test/factories";
import { seedTasks } from "@/test/task-state";

import { StartBlankScriptButton } from "./StartBlankScriptButton";

function stubWorkspaceRefresh() {
  return vi.spyOn(API, "getWorkspace").mockResolvedValue(
    makeWorkspaceResponse({
      title: "Demo",
      content_mode: "narration",
      style: "Anime",
      episodes: [{ episode: 2, title: "第二集", script_file: "scripts/episode_2.json", script_status: "generated" }],
      characters: {},
      scenes: {},
      props: {},
    }),
  );
}

function DirtyEditorHarness({
  discardsPlan,
  save = async () => true,
  onDiscard,
}: {
  discardsPlan: boolean;
  save?: () => Promise<boolean>;
  onDiscard?: () => void;
}) {
  const [dirty, setDirty] = useState(true);
  useLeaveGuard({
    dirty,
    save: async () => {
      const ok = await save();
      if (ok) setDirty(false);
      return ok;
    },
    discard: () => {
      setDirty(false);
      onDiscard?.();
    },
  });
  return (
    <>
      <span data-testid="dirty-state">{dirty ? "dirty" : "clean"}</span>
      <StartBlankScriptButton projectName="demo" episode={2} discardsPlan={discardsPlan} />
    </>
  );
}

describe("StartBlankScriptButton", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    seedTasks([]);
    useAppStore.setState(useAppStore.getInitialState(), true);
    useProjectsStore.setState(useProjectsStore.getInitialState(), true);
  });

  it("preserves unsaved edits if discarding fails after choosing discard, and clears them on success", async () => {
    const user = userEvent.setup();
    const start = vi
      .spyOn(API, "startBlankScript")
      .mockRejectedValueOnce(new Error("server busy"))
      .mockResolvedValueOnce({ success: true, script_file: "scripts/episode_2.json" });
    stubWorkspaceRefresh();
    const onDiscard = vi.fn();

    render(
      <LeaveGuardProvider>
        <DirtyEditorHarness discardsPlan onDiscard={onDiscard} />
      </LeaveGuardProvider>,
    );

    await user.click(screen.getByRole("button", { name: "从空白开始" }));
    const discardDialog = await screen.findByRole("alertdialog", { name: "弃置未确认的脚本规划？" });
    await user.click(within(discardDialog).getByRole("button", { name: "从空白开始" }));
    const leaveDialog = await screen.findByRole("alertdialog", { name: "有未保存的修改" });
    await user.click(within(leaveDialog).getByRole("button", { name: "放弃修改" }));

    await waitFor(() => expect(start).toHaveBeenCalledTimes(1));
    await waitFor(() =>
      expect(useAppStore.getState().toast).toMatchObject({
        text: "从空白开始失败：server busy",
        tone: "error",
      }),
    );
    expect(onDiscard).not.toHaveBeenCalled();
    expect(screen.getByTestId("dirty-state")).toHaveTextContent("dirty");

    await user.click(within(discardDialog).getByRole("button", { name: "从空白开始" }));
    const retryLeaveDialog = await screen.findByRole("alertdialog", { name: "有未保存的修改" });
    await user.click(within(retryLeaveDialog).getByRole("button", { name: "放弃修改" }));

    await waitFor(() => expect(start).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(onDiscard).toHaveBeenCalledTimes(1));
    expect(screen.getByTestId("dirty-state")).toHaveTextContent("clean");
  });

  it("disables destructive confirm button live when planning starts while dialog is open, and rechecks before submit", async () => {
    const user = userEvent.setup();
    const start = vi.spyOn(API, "startBlankScript").mockResolvedValue({ success: true, script_file: "scripts/episode_2.json" });

    render(
      <LeaveGuardProvider>
        <DirtyEditorHarness
          discardsPlan
          save={async () => {
            seedTasks([
              makeTask({
                project_name: "demo",
                task_type: "text_reference_script_plan",
                resource_id: "episode-2",
                status: "running",
              }),
            ]);
            return true;
          }}
        />
      </LeaveGuardProvider>,
    );

    await user.click(screen.getByRole("button", { name: "从空白开始" }));
    const discardDialog = await screen.findByRole("alertdialog", { name: "弃置未确认的脚本规划？" });

    act(() => {
      seedTasks([
        makeTask({
          project_name: "demo",
          task_type: "text_episode_plan",
          resource_id: "episode-planning-next",
          status: "running",
        }),
      ]);
    });
    expect(within(discardDialog).getByRole("button", { name: "从空白开始" })).toBeDisabled();
    expect(within(discardDialog).getByRole("alert")).toHaveTextContent("分集规划正在进行，请等待完成或停止后再提交。");

    act(() => {
      seedTasks([]);
    });
    const confirmButton = within(discardDialog).getByRole("button", { name: "从空白开始" });
    expect(confirmButton).toBeEnabled();

    await user.click(confirmButton);
    const leaveDialog = await screen.findByRole("alertdialog", { name: "有未保存的修改" });
    await user.click(within(leaveDialog).getByRole("button", { name: "保存并离开" }));

    await waitFor(() =>
      expect(useAppStore.getState().toast).toMatchObject({
        text: "本集正在规划脚本，请等待完成",
        tone: "error",
      }),
    );
    expect(start).not.toHaveBeenCalled();
  });
});
