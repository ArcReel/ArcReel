import { seedTaskState } from "@/test/task-state";
import { fireEvent, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { type RefreshProjectResult, useProjectsStore } from "@/stores/projects-store";
import type { TaskItem, VideoCapabilities } from "@/types";
import { EndFrameRow } from "./EndFrameRow";

const PROJECT = "demo";
const SHOT = "E1S01";
const SCRIPT = "episode_1.json";

function caps(lastFrame: boolean): VideoCapabilities {
  return {
    provider_id: "gemini",
    model: "veo-3",
    supported_durations: [5, 8],
    max_duration: 8,
    max_reference_images: 3,
    first_frame: true,
    last_frame: lastFrame,
    source: "registry",
    voice_consistency: "soft",
    duration_constraints: {
      resolution: null,
      uses_reference_images: false,
      allowed: [5, 8],
      excluded: {},
    },
  };
}

function videoTask(status: TaskItem["status"]): TaskItem {
  return {
    task_id: "t1",
    project_name: PROJECT,
    task_type: "video",
    media_type: "video",
    resource_id: SHOT,
    resource_type: null,
    script_file: SCRIPT,
    payload: {},
    status,
    result: null,
    error_message: null,
    cancelled_by: null,
    provider_id: null,
    provider_job_id: null,
    source: "webui",
    queued_at: "2026-01-01T00:00:00Z",
    started_at: null,
    finished_at: null,
    updated_at: "2026-01-01T00:00:00Z",
  };
}

function renderRow(props: Partial<Parameters<typeof EndFrameRow>[0]> = {}) {
  return render(
    <EndFrameRow
      projectName={PROJECT}
      segmentId={SHOT}
      scriptFile={SCRIPT}
      contentMode="narration"
      aspectRatio="9:16"
      endFramePath={null}
      {...props}
    />,
  );
}

const refreshProject = vi.fn().mockResolvedValue("success" satisfies RefreshProjectResult);

beforeEach(() => {
  useAppStore.setState({ toast: null });
  vi.spyOn(API, "getVideoCapabilities").mockResolvedValue(caps(true));
  vi.spyOn(API, "listGrids").mockResolvedValue([]);
  useProjectsStore.setState({
    currentProjectName: PROJECT,
    currentScripts: {
      [SCRIPT]: {
        episode: 1,
        title: "第一集",
        segments: [
          {
            segment_id: SHOT,
            novel_text: "",
            image_prompt: "",
            video_prompt: "",
            generated_assets: { storyboard_image: "storyboards/E1S01_v1.png" },
          },
        ],
         
      } as any,
    },
    refreshProject,
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  refreshProject.mockClear();
  seedTaskState({ tasks: [], optimisticMarks: new Map() });
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
});

describe("EndFrameRow 占用态", () => {

  it("选图器打开后本分镜被入队：提交时刻复核占用态并拒绝", async () => {
    const select = vi.spyOn(API, "selectEndFrame");
    const { getByRole, findByText, findByRole } = renderRow();
    await findByText("未设置");

    fireEvent.click(getByRole("button", { name: /^尾帧/ }));
    fireEvent.click(getByRole("button", { name: "选择图片" }));

    fireEvent.click(await findByRole("button", { name: /^分镜 1$/ }));

    seedTaskState({ tasks: [videoTask("queued")] });

    fireEvent.click(getByRole("button", { name: "设为尾帧" }));
    await waitFor(() => {
      expect(select).not.toHaveBeenCalled();
    });
  });
});
