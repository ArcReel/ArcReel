import { act, render } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { useProjectsStore } from "@/stores/projects-store";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { ShotsStageSkeleton, StudioWorkbenchSkeleton } from "./StudioSkeleton";

afterEach(() => {
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
});

it.each([
  [null, "16/9"],
  ["16:9", "16/9"],
  ["9:16", "9/16"],
] as const)("keeps the shot frame stable while loading with lobby aspect %s", (aspect, expected) => {
  const context = {
    location: { project: "demo", view: "workbench", episode: 1, stage: "shots", session: null },
    layout: { stagePx: 800 },
  } as StudioContextValue;
  const project = { title: "Demo", style: "", content_mode: "narration" as const };
  if (aspect) {
    useProjectsStore.getState().setProjects([{
      ...project, name: "demo", aspect_ratio: aspect, thumbnail: null, status: {}, last_activity_at: null,
    }]);
  }
  const { container, rerender } = render(<StudioWorkbenchSkeleton location={context.location} />);
  const checkFrame = () => expect(container.querySelector(".shot-frame")).toHaveStyle({ aspectRatio: expected });
  checkFrame();
  rerender(<StudioContext.Provider value={context}><ShotsStageSkeleton /></StudioContext.Provider>);
  checkFrame();
  act(() => useProjectsStore.getState().setCurrentProject("demo", {
    ...project, aspect_ratio: aspect ?? "16:9", characters: {}, episodes: [],
  }));
  checkFrame();
});
