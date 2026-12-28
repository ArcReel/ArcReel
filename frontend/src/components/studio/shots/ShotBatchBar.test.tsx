import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useProjectsStore } from "@/stores/projects-store";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { ShotBatchBar } from "./ShotBatchBar";

afterEach(() => {
  vi.restoreAllMocks();
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
});

it("uses composite call counts and shows conflicting settings before submitting", async () => {
  useProjectsStore.setState({ currentProjectName: "demo" });
  vi.spyOn(API, "listGrids").mockResolvedValue([]);
  const submit = vi.spyOn(API, "submitGeneration");
  const conflict = "请统一图像模型和分辨率，或重新分组。S01 (p/m · 2K), S02 (p/m · 4K)";
  vi.spyOn(API, "estimateGeneration").mockImplementation(async (_, req) => {
    if (req.action !== "storyboard") throw new Error();
    if (req.storyboard_method === "grid" && req.count === 3) throw new Error(conflict);
    return { targets: [{ unit_id: "S01" }, { unit_id: "S02" }], skipped: [], target_count: 2,
      count_per_target: req.count ?? 1, total_calls: req.storyboard_method === "grid" ? 4 : 8,
      estimated_cost: { USD: 12 }, unpriced_count: 0 };
  });
  const context = { location: { project: "demo", episode: 1 } } as StudioContextValue;
  render(<StudioContext.Provider value={context}><ShotBatchBar picked={["S01", "S02"]} shots={[]} reference={false} /></StudioContext.Provider>);
  fireEvent.click(screen.getByText("宫格图"));
  expect(screen.getByText(/整张审阅/)).toBeVisible();
  fireEvent.change(screen.getByLabelText("每项数量"), { target: { value: "4" } });
  const facts = (await screen.findByText("生成项")).closest("dl");
  expect(facts).toHaveTextContent(/生成项2每项数量4预计调用4估算费用.*12/);
  fireEvent.change(screen.getByLabelText("每项数量"), { target: { value: "3" } });
  expect(await screen.findByText(/请统一图像模型和分辨率/)).toHaveTextContent(conflict);
  expect(submit).not.toHaveBeenCalled();
});
