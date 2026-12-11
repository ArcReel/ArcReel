import { seedTasks } from "@/test/task-state";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useAssistantStore } from "@/stores/assistant-store";
import { useWorkflowStore } from "@/stores/workflow-store";
import { ScriptPlanStart } from "./ScriptPlanStart";

function renderStart(savedInstructions = "") {
  render(<ScriptPlanStart projectName="p" episode={1} savedInstructions={savedInstructions} />);
}

describe("ScriptPlanStart", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    seedTasks([]);
    useAssistantStore.getState().setInput("");
    useWorkflowStore.setState({ plan: null, planKey: null });
  });

  it("hands off to the Agent after saving the instructions for this episode", async () => {
    const save = vi.spyOn(API, "saveScriptPlanInstructions").mockResolvedValue({ success: true });
    renderStart();

    fireEvent.change(screen.getByRole("textbox", { name: "附加指令（可选）" }), { target: { value: " 节奏紧凑 " } });
    fireEvent.click(screen.getByRole("button", { name: "交给 Agent" }));

    await waitFor(() => expect(useAssistantStore.getState().input).toContain("附加指令：节奏紧凑"));
    expect(save).toHaveBeenCalledWith("p", 1, "节奏紧凑");
    expect(useAssistantStore.getState().input).not.toContain("会丢失");
  });

  it("follows instructions saved elsewhere until the field is edited, then keeps the edit", () => {
    const { rerender } = render(<ScriptPlanStart projectName="p" episode={1} savedInstructions="旧指令" />);
    const field = screen.getByRole("textbox", { name: "附加指令（可选）" });

    rerender(<ScriptPlanStart projectName="p" episode={1} savedInstructions="别处保存的指令" />);
    expect(field).toHaveValue("别处保存的指令");

    fireEvent.change(field, { target: { value: "自己改的指令" } });
    rerender(<ScriptPlanStart projectName="p" episode={1} savedInstructions="又一次保存的指令" />);
    expect(field).toHaveValue("自己改的指令");
  });
});
