import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { useProjectsStore } from "@/stores/projects-store";
import { makeNarrationSegment } from "@/test/factories";
import { ShotSplitView } from "./ShotSplitView";


const segments = [
  makeNarrationSegment({ segment_id: "E1S01", image_prompt: "雨夜街道" }),
  makeNarrationSegment({ segment_id: "E1S02", image_prompt: "清晨码头" }),
];

afterEach(() => {
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
});

function renderView(onUpdatePrompt = vi.fn().mockResolvedValue(true)) {
  useProjectsStore.setState({
    currentScripts: { "episode_1.json": { episode: 1, content_mode: "narration", segments } as never },
  });
  render(
    <LeaveGuardProvider>
      <ShotSplitView
        segments={segments}
        contentMode="narration"
        aspectRatio="9:16"
        projectName="demo"
        scriptFile="episode_1.json"
        onUpdatePrompt={onUpdatePrompt}
        durationOptions={[8]}
      />
    </LeaveGuardProvider>,
  );
  return onUpdatePrompt;
}

const position = () => screen.getByText(/^\d \/ 2$/).textContent;

describe("ShotSplitView 切换拦截与快捷键", () => {
  it("改了提示词后按 J 先询问，放弃修改后切到下一个分镜且不提交", async () => {
    const onUpdatePrompt = renderView();
    fireEvent.change(screen.getByDisplayValue("雨夜街道"), { target: { value: "雨后的街道" } });

    fireEvent.keyDown(document.body, { key: "j" });
    const dialog = await screen.findByRole("alertdialog", { name: "「分镜 1」有未保存的修改" });
    expect(within(dialog).getByRole("button", { name: "保存并切换" })).toBeInTheDocument();
    expect(position()).toBe("1 / 2");

    fireEvent.click(within(dialog).getByRole("button", { name: "放弃修改" }));

    await waitFor(() => expect(position()).toBe("2 / 2"));
    expect(screen.getByDisplayValue("清晨码头")).toBeInTheDocument();
    expect(onUpdatePrompt).not.toHaveBeenCalled();
  });

  it("焦点在输入框里或输入法组合输入中时 J 不切换分镜", () => {
    renderView();

    fireEvent.keyDown(screen.getByDisplayValue("雨夜街道"), { key: "j" });
    fireEvent.keyDown(document.body, { key: "j", isComposing: true });

    expect(position()).toBe("1 / 2");
  });

  it("⌘S 与 Ctrl+S 在输入框里也保存当前分镜，并拦下浏览器的保存网页", async () => {
    const onUpdatePrompt = renderView();
    const box = screen.getByDisplayValue("雨夜街道");
    fireEvent.change(box, { target: { value: "雨后的街道" } });

    expect(fireEvent.keyDown(box, { key: "s", metaKey: true })).toBe(false);
    await waitFor(() => expect(onUpdatePrompt).toHaveBeenCalledWith("E1S01", { image_prompt: "雨后的街道" }));

    fireEvent.change(box, { target: { value: "雨停后的街道" } });
    expect(fireEvent.keyDown(box, { key: "s", ctrlKey: true })).toBe(false);
    await waitFor(() => expect(onUpdatePrompt).toHaveBeenLastCalledWith("E1S01", { image_prompt: "雨停后的街道" }));
  });

  it("外部删除当前分镜时保留可见修改，放弃后才显示真实列表里的分镜", async () => {
    const save = vi.fn().mockRejectedValue(new Error("分镜已不存在"));
    const view = (items: typeof segments) => <LeaveGuardProvider><ShotSplitView segments={items} contentMode="narration" aspectRatio="9:16" projectName="demo" scriptFile="episode_1.json" onUpdatePrompt={save} /></LeaveGuardProvider>;
    const { rerender } = render(view(segments));
    fireEvent.change(screen.getByDisplayValue("雨夜街道"), { target: { value: "保留我的修改" } });
    rerender(view([segments[1]]));
    expect(screen.getByDisplayValue("保留我的修改")).toBeInTheDocument();
    expect(screen.getByText(/这个分镜已被删除/)).toHaveAttribute("role", "status");
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("分镜已不存在");
    expect(screen.getByDisplayValue("保留我的修改")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "放弃修改" }));
    expect(screen.getByDisplayValue("清晨码头")).toBeInTheDocument();
  });
});
