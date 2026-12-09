import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { makeNarrationSegment } from "@/test/factories";
import { useProjectsStore } from "@/stores/projects-store";
import type { EpisodeMeta, EpisodeScript, ProjectData } from "@/types";
import { EpisodePage } from "./EpisodePage";

vi.mock("@/components/workflow/WorkflowPanel", () => ({ WorkflowPanel: () => null }));

const OWN = (episode: number, title: string): EpisodeMeta => ({
  episode,
  title,
  script_file: `episode_${episode}.json`,
  source_origin: "own",
});

const PROJECT: ProjectData = {
  title: "测试",
  style: "",
  content_mode: "narration",
  generation_mode: "storyboard",
  characters: {},
  episodes: [OWN(1, "雨夜"), OWN(2, "天明"), { ...OWN(3, "番外"), source_origin: "none" }],
};

function script(episode: number): EpisodeScript {
  return {
    episode,
    title: "集",
    content_mode: "narration",
    novel: { title: "小说", chapter: "第一章" },
    segments: [makeNarrationSegment({ segment_id: `E${episode}S01` })],
  };
}

function page(episode: number, renderCanvas = () => <p>分镜画布</p>) {
  return (
    <LeaveGuardProvider>
      <EpisodePage
        projectName="demo"
        episode={episode}
        projectData={PROJECT}
        script={script(episode)}
        demo={false}
        onSaveTitle={vi.fn()}
        onViewUnit={vi.fn()}
        renderCanvas={renderCanvas}
      />
    </LeaveGuardProvider>
  );
}

const entry = () => screen.getByRole("button", { name: "查看原文" });
const dialog = () => screen.findByRole("dialog", { name: "本集原文" });

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe("EpisodePage 查看原文", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: PROJECT });
    window.history.replaceState(null, "", "/");
  });

  it("切集后弹层关闭，上一集迟到的结果不落到新集上", async () => {
    const first = deferred<string>();
    const second = deferred<string>();
    vi.spyOn(API, "getSourceContent").mockImplementation((_project, filename) =>
      filename === "episode_1.txt" ? first.promise : second.promise,
    );
    const { rerender } = render(page(1));
    fireEvent.click(entry());
    await dialog();

    rerender(page(2));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    fireEvent.click(entry());
    const shown = within(await dialog());
    expect(shown.getByText("天明")).toBeInTheDocument();

    first.resolve("第一集的原文");
    second.resolve("第二集的原文");

    expect(await shown.findByText("第二集的原文")).toBeInTheDocument();
    expect(shown.queryByText("第一集的原文")).not.toBeInTheDocument();
  });
});
