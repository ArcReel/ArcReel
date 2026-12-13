import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { parseStudioLocation } from "./studio-location";
import { useStudioStore } from "./studio-store";
import { useStudioChanges } from "./useStudioChanges";

it("收起检查器后在原地址高亮被遮住的镜头并清除提示点", async () => {
  const location = parseStudioLocation("/app/studio/proj/episodes/1/shots", "")!;
  const drawer = useStudioStore.getState().setInspectorDrawerOpen;
  drawer(true);
  render(<>
    <button data-stage="shots">分镜</button>
    <button data-shot-id="E1S2">E1S2</button>
    <aside data-studio-drawer="inspector" />
  </>);
  const shot = screen.getByText("E1S2");
  const stage = screen.getByText("分镜");
  const overlay = screen.getByRole("complementary");
  vi.spyOn(shot, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 100, 100));
  let hit = overlay;
  const original = document.elementFromPoint;
  document.elementFromPoint = () => hit;
  try {
    const { result } = renderHook(() => useStudioChanges(location));
    result.current([{ entity_type: "grid", action: "grid_ready", target: { kind: "shot", episode_id: 1, shot_id: "E1S2" } }]);
    await waitFor(() => expect(stage).toHaveAttribute("data-change-dot"));
    hit = shot;
    act(() => drawer(false));
    await waitFor(() => expect(shot).toHaveAttribute("data-change-pulse"));
    expect(stage).not.toHaveAttribute("data-change-dot");
  } finally {
    document.elementFromPoint = original;
    vi.restoreAllMocks();
  }
});

it("剪辑舞台只为当前剪法打亮，同集另一条剪法的改动只在选择器留点", async () => {
  const location = parseStudioLocation("/app/studio/proj/episodes/1/edit", "?tl=a")!;
  render(<>
    <button data-testid="edit-timeline-picker">剪法</button>
    <main data-stage-content="edit">舞台</main>
  </>);
  const picker = screen.getByText("剪法");
  const stage = screen.getByText("舞台");
  vi.spyOn(stage, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 100, 100));
  const original = document.elementFromPoint;
  document.elementFromPoint = () => stage;
  try {
    const { result } = renderHook(() => useStudioChanges(location));
    const change = (timeline_id: string) => ({ entity_type: "episode", action: "updated", target: { kind: "timeline", episode_id: 1, timeline_id } }) as const;
    result.current([change("b")]);
    await waitFor(() => expect(picker).toHaveAttribute("data-change-dot"));
    expect(stage).not.toHaveAttribute("data-change-pulse");
    result.current([change("a")]);
    await waitFor(() => expect(stage).toHaveAttribute("data-change-pulse"));
    expect(picker).toHaveAttribute("data-change-dot");
  } finally {
    document.elementFromPoint = original;
    vi.restoreAllMocks();
  }
});
