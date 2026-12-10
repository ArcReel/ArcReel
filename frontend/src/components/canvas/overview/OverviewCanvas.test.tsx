import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";

import { API } from "@/api";
import { makeWorkspaceResponse } from "@/test/factories";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { useAppStore } from "@/stores/app-store";
import { useCostStore } from "@/stores/cost-store";
import { useOverviewGenerateStore } from "@/stores/overview-generate-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { CostEstimateResponse, ProjectData } from "@/types";

import { OverviewCanvas } from "./OverviewCanvas";

function makeProjectData(overrides: Partial<ProjectData> = {}): ProjectData {
  return {
    title: "Demo",
    content_mode: "drama",
    style: "Anime",
    aspect_ratio: "9:16",
    overview: {
      synopsis: "summary",
      genre: "fantasy",
      theme: "growth",
      world_setting: "palace",
    },
    episodes: [
      { episode: 1, title: "EP1", script_file: "scripts/episode_1.json", duration_seconds: 50 },
      { episode: 2, title: "EP2", script_file: "scripts/episode_2.json", duration_seconds: 40 },
    ],
    characters: {},
    scenes: {},
    props: {},
    ...overrides,
  };
}


function withRouter(children: ReactNode, location = memoryLocation({ path: "/", record: true })) {
  return (
    <Router hook={location.hook}>
      <LeaveGuardProvider>{children}</LeaveGuardProvider>
    </Router>
  );
}

function renderOverview(props: Partial<Parameters<typeof OverviewCanvas>[0]> = {}) {
  const location = memoryLocation({ path: "/", record: true });
  const element = (next: Partial<Parameters<typeof OverviewCanvas>[0]>) =>
    withRouter(<OverviewCanvas projectName="demo" projectData={makeProjectData()} {...next} />, location);
  const view = render(element(props));
  return { ...view, location, rerender: (next: Partial<Parameters<typeof OverviewCanvas>[0]>) => view.rerender(element(next)) };
}


function setCost(
  projectName: string,
  actual: Record<string, Record<string, number>>,
  overrides: Partial<CostEstimateResponse> = {},
) {
  useCostStore.setState({
    costData: {
      project_name: projectName,
      models: { image: { provider: "p", model: "m" }, video: { provider: "p", model: "m" } },
      episodes: [],
      project_totals: { estimate: { image: { USD: 2 }, video: { USD: 3 } }, actual },
      unpriced: { estimate: [], actual: [] },
      missing_local_calls: false,
      ...overrides,
    },
  });
}

describe("OverviewCanvas", () => {
  beforeEach(() => {
    useAppStore.setState(useAppStore.getInitialState(), true);
    useProjectsStore.setState(useProjectsStore.getInitialState(), true);
    useCostStore.setState(useCostStore.getInitialState(), true);
    useOverviewGenerateStore.setState(useOverviewGenerateStore.getInitialState(), true);
    vi.restoreAllMocks();
    vi.spyOn(API, "getWorkspace").mockResolvedValue(makeWorkspaceResponse(makeProjectData()));
  });

  it("shows a dash instead of another project's cost left in the store", () => {
    setCost("another-project", { video: { USD: 9 } });
    renderOverview();

    expect(screen.getByText("预估 —")).toBeInTheDocument();
    expect(screen.getByText("已花 —")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "明细" })).not.toBeInTheDocument();
  });

  it("shows a real zero spend as 0 but an unrecorded spend as a dash with the reason", () => {
    setCost("demo", {});
    const view = renderOverview();
    expect(screen.getByText("已花 0")).toBeInTheDocument();

    setCost("demo", {}, { missing_local_calls: true });
    view.rerender({});
    expect(screen.getByText("已花 —")).toBeInTheDocument();
    expect(screen.getByText(/本机没有这个项目的生成记录/)).toBeInTheDocument();
  });

  it("explains unpriced estimates and calls and links each custom model to its price", () => {
    const relayImage = { call_type: "image", provider: "custom-3", provider_name: "Relay", model: "img" } as const;
    setCost(
      "demo",
      { video: { USD: 1 } },
      {
        project_totals: { estimate: {}, actual: { video: { USD: 1 } } },
        unpriced: { estimate: [{ ...relayImage, count: 2 }], actual: [{ ...relayImage, count: 1 }] },
      },
    );
    renderOverview();

    expect(screen.getByText("预估 —")).toBeInTheDocument();
    expect(screen.getByText("已花 $1.00")).toBeInTheDocument();
    expect(screen.getByText("有 2 项预估的模型没有价格，未计入预估。")).toBeInTheDocument();
    expect(screen.getByText("有 1 次调用的模型没有价格，未计入已花。")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Relay / img" })).toHaveAttribute(
      "href",
      "/app/settings?section=providers&custom=3&model=img",
    );
  });
});
