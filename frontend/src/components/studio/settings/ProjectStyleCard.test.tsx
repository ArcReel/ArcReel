import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { AssistantSessionApi } from "@/hooks/useAssistantSession";
import { useAssistantStore } from "@/stores/assistant-store";
import { projectsApi } from "@/api/projects";
import { useProjectsStore } from "@/stores/projects-store";
import { StudioAgentContext, StudioContext, type StudioContextValue } from "../studio-context";
import { ProjectStyleCard } from "./ProjectStyleCard";

afterEach(() => {
  vi.restoreAllMocks();
  useAssistantStore.setState(useAssistantStore.getInitialState(), true);
});

it("sends the saved reference image only on request and keeps the current session", async () => {
  const context = { location: { project: "demo" }, openSession: vi.fn() } as unknown as StudioContextValue;
  const agent = { sendMessage: vi.fn().mockResolvedValue(true) } as unknown as AssistantSessionApi;
  useAssistantStore.setState({ currentSessionId: "style-session" });
  const describe = vi.spyOn(projectsApi, "describeStyleImage").mockResolvedValue({ style_description: "水彩" });
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  render(<StudioContext.Provider value={context}>
    <StudioAgentContext.Provider value={agent}>
      <ProjectStyleCard value={{ kind: "image", preview: "/style.png", description: "", file: null }} onChange={vi.fn()} />
    </StudioAgentContext.Provider>
  </StudioContext.Provider>);

  expect(agent.sendMessage).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "提炼风格描述" }));
  await waitFor(() => expect(describe).toHaveBeenCalledWith("demo"));
  expect(agent.sendMessage).not.toHaveBeenCalled();
  expect(context.openSession).not.toHaveBeenCalled();
});
