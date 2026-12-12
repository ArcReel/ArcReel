import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ShotDetail } from "./ShotDetail";
import { API } from "@/api";
import type { NarrationSegment } from "@/types";
import { createDeferred } from "@/test/deferred";
import { makeNarrationSegment } from "@/test/factories";

function detailElement(segment: NarrationSegment, props: Partial<Parameters<typeof ShotDetail>[0]> = {}) {
  return (
    <ShotDetail
      segment={segment}
      segmentId={segment.segment_id}
      contentMode="narration"
      aspectRatio="9:16"
      projectName="demo"
      scriptFile="episode_1.json"
      selectedIndex={0}
      totalCount={1}
      onPrev={() => {}}
      onNext={() => {}}
      durationOptions={[8]}
      {...props}
    />
  );
}

describe("ShotDetail 最终提示词预览", () => {
  it.each([
    ["分镜图", "渲染后的画面"],
    ["视频", "渲染后的动作"],
  ])("等修改保存成功后才请求并展示%s提示词", async (side, expected) => {
    const saved = createDeferred<boolean>();
    const request = vi.spyOn(API, "previewScriptItemPrompts").mockResolvedValue({
      item_id: "E1S01", content_mode: "narration",
      storyboard_image: { text: "渲染后的画面", unavailable: null, warnings: [] },
      video: { text: "渲染后的动作", unavailable: null, warnings: [] },
    });
    render(detailElement(makeNarrationSegment(), { onUpdatePrompt: () => saved.promise }));
    fireEvent.change(screen.getByDisplayValue("雨夜街道"), { target: { value: "改过的画面" } });
    fireEvent.click(screen.getByTitle(`${side}最终提示词`));
    expect(request).not.toHaveBeenCalled();
    saved.resolve(true);
    const dialog = await screen.findByRole("dialog", { name: `${side}最终提示词` });
    expect(await within(dialog).findByText(expected)).toBeInTheDocument();
  });

  it.each([false, new Error("写入失败")])("保存或刷新失败时不请求预览（%s）", async (result) => {
    const request = vi.spyOn(API, "previewScriptItemPrompts");
    render(detailElement(makeNarrationSegment(), { onUpdatePrompt: async () => {
      if (result instanceof Error) throw result;
      return result;
    } }));
    fireEvent.change(screen.getByDisplayValue("雨夜街道"), { target: { value: "改过的画面" } });
    fireEvent.click(screen.getByTitle("分镜图最终提示词"));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(request).not.toHaveBeenCalled();
  });
});

const legacyDialogueSegment = (dialogue: { speaker: string; line: string }[]) =>
  makeNarrationSegment({
    video_prompt: "撑伞走过",
    utterances: dialogue.map(({ speaker, line }) => ({ kind: "dialogue", speaker, text: line })),
  });

describe("ShotDetail 旁白片段的台词", () => {
  it("shows the previous storyboard when the request includes it and hides it at a segment break", async () => {
    vi.spyOn(API, "previewScriptItemPrompts").mockResolvedValue({
      item_id: "E1S02", content_mode: "narration",
      storyboard_image: { text: "图1为上一分镜图", unavailable: null, warnings: [],
        previous_storyboard: "E1S01", reference_count: 1, max_reference_images: 3 },
      video: { text: "", unavailable: null, warnings: [] },
    });
    const segment = makeNarrationSegment({ segment_id: "E1S02" });
    const props = { previousStoryboardPath: "storyboards/scene_E1S01.png" };
    const view = render(detailElement(segment, props));
    expect(await screen.findByText("参考上一分镜图 E1S01")).toBeInTheDocument();
    view.rerender(detailElement({ ...segment, segment_break: true }, props));
    expect(screen.queryByText("参考上一分镜图 E1S01")).not.toBeInTheDocument();
  });

  it("没有存量台词时不出现台词编辑入口", () => {
    render(detailElement(legacyDialogueSegment([]), { onUpdatePrompt: vi.fn() }));

    expect(screen.queryByText("对话")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "添加对话" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "清除台词" })).not.toBeInTheDocument();
    expect(screen.queryByPlaceholderText("角色")).not.toBeInTheDocument();
  });

  it("存量台词只读列出，没有可编辑的输入框和添加入口", () => {
    render(detailElement(legacyDialogueSegment([{ speaker: "阿离", line: "你终于回来了。" }]), { onUpdatePrompt: vi.fn() }));

    expect(screen.getByText("阿离")).toBeInTheDocument();
    expect(screen.getByText("你终于回来了。")).toBeInTheDocument();
    expect(screen.queryByDisplayValue("你终于回来了。")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "添加对话" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "清除台词" })).toBeEnabled();
  });

  it("清除台词并保存后，utterances 提交为空，其余提示词字段保留", () => {
    const onUpdatePrompt = vi.fn();
    render(detailElement(legacyDialogueSegment([{ speaker: "阿离", line: "你终于回来了。" }]), { onUpdatePrompt }));

    fireEvent.click(screen.getByRole("button", { name: "清除台词" }));
    expect(screen.queryByText("你终于回来了。")).not.toBeInTheDocument();
    expect(screen.getByText("台词已清除，保存后生效")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    expect(onUpdatePrompt).toHaveBeenCalledWith("E1S01", {
      utterances: [],
    });
  });

  it("清除台词后放弃修改，台词恢复显示", () => {
    render(detailElement(legacyDialogueSegment([{ speaker: "阿离", line: "你终于回来了。" }]), { onUpdatePrompt: vi.fn() }));

    fireEvent.click(screen.getByRole("button", { name: "清除台词" }));
    fireEvent.click(screen.getByRole("button", { name: "放弃修改" }));

    expect(screen.getByText("你终于回来了。")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "清除台词" })).toBeInTheDocument();
  });

  it("只读模式（缺 onUpdatePrompt）：台词可读，不提供清除", () => {
    render(detailElement(legacyDialogueSegment([{ speaker: "阿离", line: "你终于回来了。" }])));

    expect(screen.getByText("你终于回来了。")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "清除台词" })).not.toBeInTheDocument();
  });
});

describe("ShotDetail 旁白正文", () => {
  it("编辑旁白正文后保存，只提交 { novel_text }", () => {
    const onUpdatePrompt = vi.fn();
    render(detailElement(makeNarrationSegment({ novel_text: "雨下了一夜。" }), { onUpdatePrompt }));

    fireEvent.change(screen.getByRole("textbox", { name: "旁白正文" }), { target: { value: "雨停了。" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    expect(onUpdatePrompt).toHaveBeenCalledWith("E1S01", { novel_text: "雨停了。" });
  });

  it("上游保存后未修改的正文跟随新内容，放弃修改恢复为已保存内容", () => {
    const onUpdatePrompt = vi.fn();
    const { rerender } = render(detailElement(makeNarrationSegment({ novel_text: "雨下了一夜。" }), { onUpdatePrompt }));
    const box = () => screen.getByRole("textbox", { name: "旁白正文" }) as HTMLTextAreaElement;

    rerender(detailElement(makeNarrationSegment({ novel_text: "Agent 改过的正文。" }), { onUpdatePrompt }));
    expect(box().value).toBe("Agent 改过的正文。");

    fireEvent.change(box(), { target: { value: "改写中的正文" } });
    fireEvent.click(screen.getByRole("button", { name: "放弃修改" }));
    expect(box().value).toBe("Agent 改过的正文。");
  });

  it("只读模式（缺 onUpdatePrompt）：旁白正文不可编辑", () => {
    render(detailElement(makeNarrationSegment()));

    expect(screen.getByRole("textbox", { name: "旁白正文" })).toHaveAttribute("readonly");
  });
  it("新增旁白分镜先弹框填写正文，正文为空不可确认，确认后带正文新增", async () => {
    const onInsertShot = vi.fn().mockResolvedValue(true);
    render(detailElement(makeNarrationSegment(), { onUpdatePrompt: vi.fn(), onInsertShot }));

    fireEvent.click(screen.getByRole("button", { name: "在此后插入" }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText(/旁白正文是该分镜的内容基底/)).toBeInTheDocument();
    const confirm = within(dialog).getByRole("button", { name: "新增分镜" });
    expect(confirm).toBeDisabled();

    fireEvent.change(within(dialog).getByRole("textbox", { name: "旁白正文" }), { target: { value: "风停了。" } });
    fireEvent.click(confirm);

    await waitFor(() => expect(onInsertShot).toHaveBeenCalledWith("E1S01", "风停了。"));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });
  it("本集唯一的分镜也可以移除，新增仍可用", () => {
    render(
      detailElement(makeNarrationSegment(), {
        onUpdatePrompt: vi.fn(),
        onInsertShot: vi.fn(),
        onRemoveShot: vi.fn(),
      })
    );

    expect(screen.getByRole("button", { name: "移除分镜" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "在此后插入" })).toBeEnabled();
  });
  it("旁白配音生成进行中时移除分镜禁用并说明原因，新增仍可用", () => {
    render(
      detailElement(makeNarrationSegment(), {
        onUpdatePrompt: vi.fn(),
        onInsertShot: vi.fn(),
        onRemoveShot: vi.fn(),
        generatingNarration: true,
      })
    );

    const remove = screen.getByRole("button", { name: "移除分镜" });
    expect(remove).toBeDisabled();
    expect(remove).toHaveAccessibleDescription("该分镜有生成任务进行中，完成后才能移除");
    expect(screen.getByRole("button", { name: "在此后插入" })).toBeEnabled();
  });
});

describe("ShotDetail 改序与章节切分点", () => {
  it("旁白分镜通过「调整顺序」菜单前移、后移一位，与上下翻镜分离", async () => {
    const onMoveShot = vi.fn();
    render(detailElement(makeNarrationSegment(), { onMoveShot, selectedIndex: 1, totalCount: 3 }));

    expect(screen.getByRole("group", { name: "切换分镜" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "调整顺序" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "前移分镜" }));
    fireEvent.click(screen.getByRole("button", { name: "调整顺序" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "后移分镜" }));

    expect(onMoveShot.mock.calls).toEqual([
      ["E1S01", "earlier"],
      ["E1S01", "later"],
    ]);
  });

  it("在分镜设置菜单中切换章节切分点进入未保存修改并在页头显示徽章，保存时写回", async () => {
    const onUpdatePrompt = vi.fn().mockResolvedValue(true);
    render(detailElement(makeNarrationSegment({ segment_break: false }), { onUpdatePrompt }));

    expect(screen.queryByText("章节切分点")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "分镜设置" }));
    const item = await screen.findByRole("menuitemcheckbox", { name: "设为章节切分点" });
    expect(item).not.toBeChecked();
    fireEvent.click(item);

    expect(screen.getByText("章节切分点")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(onUpdatePrompt).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => expect(onUpdatePrompt).toHaveBeenCalledWith("E1S01", { segment_break: true }));
  });

  it("只读模式不给分镜设置菜单，但已标记章节切分点时仍展示边界徽章", () => {
    render(detailElement(makeNarrationSegment({ segment_break: true })));

    expect(screen.queryByRole("button", { name: "分镜设置" })).not.toBeInTheDocument();
    expect(screen.getByText("章节切分点")).toBeInTheDocument();
  });
});
