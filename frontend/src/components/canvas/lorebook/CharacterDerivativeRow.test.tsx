import { seedTaskState } from "@/test/task-state";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { makeTask } from "@/test/factories";
import type { CharacterDerivativeStatus } from "@/types";
import { CharacterDerivativeRow, type CharacterDerivativeRowProps } from "./CharacterDerivativeRow";

const SHEET_PATH = "characters/derivatives/阿岚/战斗装.png";

function renderRow(status: CharacterDerivativeStatus | undefined, overrides: Partial<CharacterDerivativeRowProps> = {}) {
  render(
    <ul>
      <CharacterDerivativeRow
        projectName="demo"
        characterName="阿岚"
        name="战斗装"
        derivative={{ description: status?.description ?? "换上黑色重甲", character_sheet: status?.character_sheet }}
        status={status}
        ownerHasSheet
        readOnly={false}
        busy={false}
        onView={vi.fn()}
        onRenamed={vi.fn()}
        onSheetsChanged={vi.fn()}
        {...overrides}
      />
    </ul>,
  );
}


describe("CharacterDerivativeRow", () => {
  beforeEach(() => {
    useAppStore.setState(useAppStore.getInitialState(), true);
  });

  afterEach(() => {
    seedTaskState({ tasks: [], optimisticMarks: new Map() });
    useProjectsStore.setState(useProjectsStore.getInitialState(), true);
    vi.restoreAllMocks();
  });

  it("rechecks the busy slot at submit time and drops the click", async () => {
    const spy = vi.spyOn(API, "generateCharacterDerivative");
    vi.spyOn(API, "getAssetRegenerationImpact").mockResolvedValue({ stale: false, storyboards: 0, videos: 0, derivatives: 0 });
    renderRow({ description: "换上黑色重甲", character_sheet: SHEET_PATH, stale: false });
    seedTaskState({
      tasks: [makeTask({ project_name: "demo", task_type: "character", resource_id: "阿岚" })],
      optimisticMarks: new Map(),
    });

    fireEvent.click(screen.getByRole("button", { name: "重新生成" }));

    await waitFor(() => expect(useAppStore.getState().toast?.text).toBe("生成或编辑进行中，暂无法修改衍生"));
    expect(spy).not.toHaveBeenCalled();
  });
});
