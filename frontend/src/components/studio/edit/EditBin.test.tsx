import { act, fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { StudioContext, type StudioContextValue } from "../studio-context";
import * as episode from "../shots/episode-shots";
import * as edit from "./edit-session";
import { API } from "@/api";
import { RebindMaterial } from "./MaterialControls";
import { EditBin } from "./EditBin";

const context = {
  layout: { mode: "mobile", bin: "sheet" },
  location: { project: "demo", episode: 1, stage: "edit", view: "workbench" },
} as StudioContextValue;

it("素材底部面板显示完整镜头卡片，点加号即可在选中片段之后剪入", () => {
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

const material = {
  id: "m1", name: "雨幕", media_type: "image", content_version_id: "v1",
  duration_seconds: null, relative_path: "rain.png",
} as const;

it("重新打开素材页签读取成功后清除旧的加载错误", async () => {
  vi.spyOn(edit, "useEditSession").mockReturnValue({
    project: "demo", view: { readout: { clips: [] } },
  } as unknown as edit.EditSession);
  vi.spyOn(API, "listTimelineMaterials").mockRejectedValueOnce(new Error("读取失败")).mockResolvedValue([material]);
  render(<StudioContext.Provider value={context}><EditBin /></StudioContext.Provider>);
  const tab = screen.getByRole("button", { name: "项目素材" });
  fireEvent.click(tab);
  expect(await screen.findByText("读取失败")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "镜头" }));
  fireEvent.click(tab);
  expect(await screen.findByText("雨幕")).toBeVisible();
  expect(screen.queryByText("读取失败")).not.toBeInTheDocument();
});

it("重新绑定仅在本项目素材更新后重试并恢复选择框标签", async () => {
  vi.spyOn(edit, "useEditSession").mockReturnValue({ project: "demo" } as edit.EditSession);
  const list = vi.spyOn(API, "listTimelineMaterials").mockRejectedValueOnce(new Error("读取失败")).mockResolvedValue([material]);
  render(<RebindMaterial clip="c1" audio={false} disabled={false} />);
  expect(await screen.findByText("读取失败")).toBeVisible();
  const notify = (detail: string) => act(() => { window.dispatchEvent(new CustomEvent("project-materials-change", { detail })); });
  notify("other");
  expect(list).toHaveBeenCalledTimes(1);
  notify("demo");
  await screen.findByRole("option", { name: "雨幕" });
  expect(screen.queryByText("读取失败")).not.toBeInTheDocument();
});
