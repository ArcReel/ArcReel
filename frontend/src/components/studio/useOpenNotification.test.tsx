import { renderHook } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { useProjectsStore } from "@/stores/projects-store";
import { useAppStore } from "@/stores/app-store";
import { parseStudioLocation } from "./studio-location";
import { useOpenNotification } from "./useOpenNotification";

afterEach(() => {
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
  useAppStore.setState(useAppStore.getInitialState(), true);
});

it("opens a scene variant and rejects a missing variant even when a namesake character has that look", () => {
  useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: {
    title: "Demo", content_mode: "drama", style: "", episodes: [],
    scenes: { 城堡: { description: "", derivatives: { 夜景: { description: "" } } } },
    characters: { 城堡: { description: "", derivatives: { 盔甲: { description: "" } } } },
  } });
  const openFocus = vi.fn();
  const location = parseStudioLocation("/app/studio/demo/assets", "")!;
  const { result } = renderHook(() => useOpenNotification(location, openFocus));
  const target = { kind: "asset", asset_type: "scene", asset_id: "城堡/夜景" } as const;
  result.current(target);
  expect(openFocus).toHaveBeenCalledExactlyOnceWith(target, undefined);
  result.current({ ...target, asset_id: "城堡/盔甲" });
  expect(useAppStore.getState().toast?.tone).toBe("warning");
  expect(openFocus).toHaveBeenCalledTimes(1);
});
