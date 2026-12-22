import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { AssistantSessionApi } from "@/hooks/useAssistantSession";
import { useAssistantStore } from "@/stores/assistant-store";
import * as images from "@/utils/media/image-transcode";
import { StudioAgentContext, StudioContext, type StudioContextValue } from "../studio-context";
import { ProjectStyleCard } from "./ProjectStyleCard";

afterEach(() => {
  vi.restoreAllMocks();
  useAssistantStore.setState(useAssistantStore.getInitialState(), true);
});

it("sends the saved reference image only on request and keeps the current session", async () => {
  const context = { openSession: vi.fn() } as unknown as StudioContextValue;
  const agent = { sendMessage: vi.fn().mockResolvedValue(true) } as unknown as AssistantSessionApi;
  useAssistantStore.setState({ currentSessionId: "style-session" });
  const dataUrl = "data:image/jpeg;base64,YQ==";
  vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(new Blob(["a"], { type: "image/png" })));
  vi.spyOn(images, "transcodeImageToJpeg").mockResolvedValue({ dataUrl });

  render(<StudioContext.Provider value={context}>
    <StudioAgentContext.Provider value={agent}>
      <ProjectStyleCard value={{ kind: "image", preview: "/style.png", description: "", file: null }} onChange={vi.fn()} />
    </StudioAgentContext.Provider>
  </StudioContext.Provider>);

  expect(agent.sendMessage).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "让 Agent 提炼风格描述" }));
  await waitFor(() => expect(agent.sendMessage).toHaveBeenCalledWith(
    expect.stringContaining("settings.style_description"),
    [expect.objectContaining({ dataUrl, mimeType: "image/jpeg" })],
  ));
  expect(context.openSession).toHaveBeenCalledWith("style-session");
});
