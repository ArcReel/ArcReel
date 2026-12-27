import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { StudioContext, type StudioContextValue } from "../studio-context";
import * as episode from "../shots/episode-shots";
import * as edit from "./edit-session";
import { EditBin } from "./EditBin";

afterEach(() => vi.restoreAllMocks());

it("素材底部面板显示完整镜头卡片，点加号即可在选中片段之后剪入", () => {
  const context = {
    layout: { mode: "mobile", bin: "sheet" },
    location: { project: "demo", episode: 1, stage: "edit", view: "workbench" },
  } as StudioContextValue;
  const commit = vi.fn();
  vi.spyOn(edit, "useEditSession").mockReturnValue({
    view: { readout: { clips: [{ id: "c1" }, { id: "c2" }] } }, selection: { kind: "clip", id: "c1" }, commit,
  } as unknown as edit.EditSession);
  vi.spyOn(episode, "useEpisodeScript").mockReturnValue({
    kind: "segments", file: "episode.json", revision: 1, status: "ready",
    shots: [episode.shotFacts({ segment_id: "E1S03", novel_text: "雨中站台" }, "segments")],
  });
  render(<StudioContext.Provider value={context}><EditBin /></StudioContext.Provider>);
  expect(screen.getByText("雨中站台")).toBeVisible();
  expect(screen.getByRole("listitem")).not.toHaveAttribute("draggable", "true");
  fireEvent.click(screen.getByRole("button", { name: "把 E1S03 剪入时间线" }));
  expect(commit).toHaveBeenCalledExactlyOnceWith(expect.any(String), [{ op: "insert", unit_id: "E1S03", after: "c1" }]);
});
