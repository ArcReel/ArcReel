import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { API } from "@/api";
import { LeaveGuardProvider, useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { useAppStore } from "@/stores/app-store";
import { useCostStore } from "@/stores/cost-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { EpisodeCost, EpisodeMeta } from "@/types";

import { EpisodeHead } from "./EpisodeHead";

const FIRST: EpisodeMeta = { episode: 1, title: "第一章", script_file: "scripts/episode_1.json" };

function seedCost(projectName: string, actual: EpisodeCost["totals"]["actual"]) {
  const episodeCost: EpisodeCost = {
    episode: 1,
    title: "第一章",
    segments: [],
    totals: { estimate: { video: { USD: 10 } }, actual },
  };
  useCostStore.setState({
    costData: { project_name: projectName } as never,
    _episodeIndex: new Map([[1, episodeCost]]),
  });
}

function renderHead(meta: EpisodeMeta = FIRST, overrides: Partial<Parameters<typeof EpisodeHead>[0]> = {}) {
  return render(
    <EpisodeHead
      projectName="demo"
      episode={meta.episode}
      meta={meta}
      route="storyboard"
      canEditTitle
      onSaveTitle={vi.fn().mockResolvedValue(undefined)}
      canDelete
      {...overrides}
    />,
  );
}

async function openCostDetail(summary: string) {
  fireEvent.click(screen.getByRole("button", { name: summary }));
  return screen.findByRole("dialog");
}

describe("EpisodeHead", () => {
  beforeEach(() => {
    useProjectsStore.setState(useProjectsStore.getInitialState(), true);
    useCostStore.setState(useCostStore.getInitialState(), true);
    useAppStore.setState(useAppStore.getInitialState(), true);
  });

  it("counts history spend as spent but not against the remaining estimate", async () => {
    seedCost("demo", { unassigned: { USD: 10 } });

    renderHead();

    expect(await openCostDetail("预估 $10.00")).toHaveAccessibleDescription("已花 $10.00，剩余 $10.00");
  });

  it("deducts current-script spend from the remaining estimate", async () => {
    seedCost("demo", { video: { USD: 4 } });

    renderHead();

    expect(await openCostDetail("预估 $10.00")).toHaveAccessibleDescription("已花 $4.00，剩余 $6.00");
  });

  describe("确认删除并放弃修改后", () => {
    const IMPACT = { episode: 1, recoverable: true, revision: "r1", text: "将删除本集剧本" };

    function renderWithDirtyUnit(discard: () => void) {
      function DirtyUnit() {
        useLeaveGuard({ dirty: true, save: async () => true, discard });
        return null;
      }
      render(
        <LeaveGuardProvider>
          <DirtyUnit />
          <EpisodeHead projectName="demo" episode={1} meta={FIRST} route="storyboard" canEditTitle={false}
            onSaveTitle={vi.fn()} canDelete />
        </LeaveGuardProvider>,
      );
    }

    async function confirmAndDiscard() {
      fireEvent.click(screen.getByRole("button", { name: "这一集的更多操作" }));
      fireEvent.click(await screen.findByRole("menuitem", { name: "删除这一集" }));
      fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "移入项目回收站" }));
      fireEvent.click(within(await screen.findByRole("alertdialog", { name: "有未保存的修改" })).getByRole("button", { name: "放弃修改" }));
    }

    it("服务端因清单变化要求再次确认时未保存修改原样保留", async () => {
      vi.spyOn(API, "deleteEpisode").mockImplementation(async (_project, _episode, revision) => ({
        status: "confirmation_required",
        impact: revision ? { ...IMPACT, revision: "r2", text: "将删除本集剧本与 3 段视频" } : IMPACT,
      }));
      const discard = vi.fn();
      renderWithDirtyUnit(discard);

      await confirmAndDiscard();

      expect(await screen.findByText("将删除本集剧本与 3 段视频")).toBeInTheDocument();
      expect(discard).not.toHaveBeenCalled();
    });
  });
});
