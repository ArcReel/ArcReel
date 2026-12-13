import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { WorkflowMigrationReport } from "@/types/workflow";

import { MigrationReportNotice } from "./MigrationReportNotice";

function report(overrides: Partial<WorkflowMigrationReport> = {}): WorkflowMigrationReport {
  return {
    schema_version: 2,
    migrated_at: "2026-10-13T00:00:00Z",
    from_schema_version: 14,
    to_schema_version: 18,
    complete: true,
    registered: {},
    adjusted: [
      {
        code: "draft_name_conflict_resolved",
        episode: 7,
        file: "drafts/episode_7/script_plan_segments.json",
        backup: "drafts/episode_7/step1_segments.json.kept.v9-1",
        params: {},
      },
      {
        code: "placeholder_asset_added",
        episode: null,
        file: null,
        backup: null,
        params: { asset_type: "scene", name: "雨巷" },
      },
    ],
    skipped: [
      {
        kind: "episode-audio",
        episode: 7,
        resource_id: "E7S01",
        artifact_path: "audio/segment_E7S01.wav",
        reason: "legacy audio version has no TTS settings to project a basis from",
      },
    ],
    acknowledged_at: null,
    ...overrides,
  };
}

const EPISODES = [{ episode: 7, title: "雨夜" }];

describe("MigrationReportNotice", () => {
  beforeEach(() => {
    useAppStore.setState(useAppStore.getInitialState(), true);
  });

  it("refreshes the status instead of hiding when the report on disk has changed", async () => {
    vi.spyOn(API, "acknowledgeMigrationReport").mockResolvedValue({ success: true, acknowledged: false });
    const refreshProject = vi.fn().mockResolvedValue("success");
    useProjectsStore.setState({ currentProjectName: "demo", refreshProject });
    render(<MigrationReportNotice projectName="demo" report={report()} episodes={EPISODES} />);
    const user = userEvent.setup();

    await user.click(screen.getByRole("button", { name: "本次升级调整了 3 项内容" }));
    await user.click(await screen.findByRole("button", { name: "知道了，不再提示" }));

    expect(refreshProject).toHaveBeenCalledWith("demo", undefined);
    expect(screen.getByRole("button", { name: "本次升级调整了 3 项内容" })).toBeInTheDocument();
  });

  it("stays and explains why when the acknowledgement cannot be saved", async () => {
    vi.spyOn(API, "acknowledgeMigrationReport").mockRejectedValue(new Error("磁盘已满"));
    render(<MigrationReportNotice projectName="demo" report={report()} episodes={EPISODES} />);
    const user = userEvent.setup();

    await user.click(screen.getByRole("button", { name: "本次升级调整了 3 项内容" }));
    await user.click(await screen.findByRole("button", { name: "知道了，不再提示" }));

    expect(screen.getByRole("dialog")).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.getByRole("button", { name: "本次升级调整了 3 项内容" })).toBeInTheDocument();
    expect(useAppStore.getState().toast?.text).toBe("没能关闭升级提示：磁盘已满");
  });
});
