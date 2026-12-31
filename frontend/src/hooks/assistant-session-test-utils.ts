import { act, renderHook } from "@testing-library/react";
import { vi } from "vitest";
import { API } from "@/api";
import { useAssistantStore } from "@/stores/assistant-store";
import { FakeSseStream } from "@/test/fakeSseStream";
import { useAssistantSession } from "./useAssistantSession";

export function setupAssistantSession() {
  useAssistantStore.setState(useAssistantStore.getInitialState(), true);
  FakeSseStream.reset();
  localStorage.clear();
  vi.restoreAllMocks();
  vi.spyOn(API, "listAssistantSkills").mockResolvedValue({ skills: [] });
  return vi.spyOn(API, "openAssistantEntriesStream").mockImplementation((options) => new FakeSseStream(options.onEvent));
}

export async function openSession() {
  const hook = renderHook(() => useAssistantSession("demo"));
  await act(async () => { await hook.result.current.switchSession("session-1"); });
  return hook;
}
