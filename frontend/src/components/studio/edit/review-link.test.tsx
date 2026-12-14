import { renderHook, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { API } from "@/api";
import { createDeferred } from "@/test/deferred";
import type { EditTimelineReadout, EditTimelineSummary } from "@/types/edit-timeline";
import { parseAppLink } from "@/utils/app-link";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { buildStudioPath, parseStudioLocation } from "../studio-location";
import { EditSessionProvider, useEditSession } from "./edit-session";

it.each([
  "/app/projects/demo/episodes/1?view=edit&t=17.25",
  "/app/studio/demo/episodes/1/edit?tl=gone&clip=c3&t=17.25",
])("补全剪法时保留审片时间，主动换剪法时清除 %s", async (link) => {
  const url = new URL(parseAppLink(link, window.location.origin)!, window.location.origin);
  const location = parseStudioLocation(url.pathname, url.search)!;
  const timelines = ["main", "alt"].map((id, i) => ({ id, updated_at: `2026-12-0${2 - i}` }) as EditTimelineSummary);
  vi.spyOn(API, "listEditTimelines").mockResolvedValue({ timelines });
  vi.spyOn(API, "getEditTimeline").mockReturnValue(createDeferred<EditTimelineReadout>().promise);
  let destination: string | undefined;
  const go: StudioContextValue["go"] = (next) => { destination = buildStudioPath(next); };
  const { result } = renderHook(useEditSession, {
    wrapper: ({ children }) => (
      <StudioContext.Provider value={{ location, go } as StudioContextValue}>
        <EditSessionProvider episode={1}>{children}</EditSessionProvider>
      </StudioContext.Provider>
    ),
  });
  await waitFor(() => expect(destination).toBe("/app/studio/demo/episodes/1/edit?tl=main&t=17.25"));
  result.current.switchTimeline("alt");
  expect(destination).toBe("/app/studio/demo/episodes/1/edit?tl=alt");
});
