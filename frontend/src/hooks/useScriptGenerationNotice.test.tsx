import { act, render } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useScriptGenerationNotice } from "@/hooks/useScriptGenerationNotice";
import { useAssistantStore } from "@/stores/assistant-store";
import { useAppStore } from "@/stores/app-store";
import type { ContentBlock, Turn } from "@/types";

function Harness() {
  useScriptGenerationNotice();
  return null;
}

function toolUse(name: string, id: string): ContentBlock {
  return { type: "tool_use", name, id, input: {} };
}



function assistantTurn(...content: ContentBlock[]): Turn {
  return { type: "assistant", content };
}

const SCRIPT_TOOL = "mcp__arcreel__generate_episode_script";

describe("useScriptGenerationNotice", () => {
  beforeEach(() => {
    useAppStore.setState(useAppStore.getInitialState(), true);
    useAssistantStore.setState(useAssistantStore.getInitialState(), true);
  });

  it("does not fire twice for the same tool_use id across re-renders/reconnect", () => {
    useAssistantStore.setState({ sessionStatus: "running" });
    const spy = vi.spyOn(useAppStore.getState(), "pushToast");
    render(<Harness />);

    act(() => {
      useAssistantStore.setState({
        draftTurn: assistantTurn(toolUse(SCRIPT_TOOL, "tu-1")),
      });
    });
    act(() => {
      useAssistantStore.setState({ draftTurn: null });
      useAssistantStore.setState({
        draftTurn: assistantTurn(toolUse(SCRIPT_TOOL, "tu-1")),
      });
    });

    expect(spy).toHaveBeenCalledTimes(1);
  });

  it("does not re-fire after switching away and back to the same running call", () => {
    useAssistantStore.setState({ sessionStatus: "running" });
    const spy = vi.spyOn(useAppStore.getState(), "pushToast");
    render(<Harness />);

    act(() => {
      useAssistantStore.setState({
        draftTurn: assistantTurn(toolUse(SCRIPT_TOOL, "tu-keep")),
      });
    });
    act(() => {
      useAssistantStore.setState({ draftTurn: null, turns: [], sessionStatus: "idle" });
    });
    act(() => {
      useAssistantStore.setState({
        sessionStatus: "running",
        draftTurn: assistantTurn(toolUse(SCRIPT_TOOL, "tu-keep")),
      });
    });

    expect(spy).toHaveBeenCalledTimes(1);
  });
});
