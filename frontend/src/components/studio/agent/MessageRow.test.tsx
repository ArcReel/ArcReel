import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { base64OfSize } from "@/test/image-data";
import { stubImageCanvas } from "@/test/imageCanvas";
import type { Turn } from "@/types";
import { MAX_ENCODED_IMAGE_BYTES } from "@/utils/media/image-transcode";
import { agentApi } from "@/api/agent";
import { MessageRow } from "./MessageRow";

const userTurn: Turn = {
  type: "user",
  uuid: "u-1",
  timestamp: "2026-05-02T14:21:00Z",
  content: [{ type: "text", text: "只改第 3 集" }],
};

const imageTurn: Turn = {
  type: "user",
  uuid: "u-2",
  timestamp: "2026-05-02T14:25:00Z",
  content: [
    { type: "image", source: { type: "base64", media_type: "image/png", data: "AAAA" } },
    { type: "text", text: "按这张图改人设" },
  ],
};

const twoImageTurn: Turn = {
  ...imageTurn,
  content: [
    { type: "image", source: { type: "base64", media_type: "image/png", data: "AAAA" } },
    { type: "image", source: { type: "base64", media_type: "image/jpeg", data: "BBBB" } },
    { type: "text", text: "按这两张图改人设" },
  ],
};



describe("MessageRow", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("shows editable attachment thumbnails and submits only the images that remain", () => {
    const onSubmitEdit = vi.fn();
    render(<MessageRow turn={twoImageTurn} editable editing onSubmitEdit={onSubmitEdit} />);

    expect(screen.getByRole("img", { name: "编辑中的附件 1/2" })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "编辑中的附件 2/2" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "移除编辑中的图片 1/2" }));

    expect(screen.getByRole("img", { name: "编辑中的附件 1/1" })).toBeInTheDocument();
    fireEvent.keyDown(screen.getByLabelText("改写消息内容"), { key: "Enter", metaKey: true });
    expect(onSubmitEdit).toHaveBeenCalledWith("u-2", "按这两张图改人设", [
      { data: "BBBB", media_type: "image/jpeg" },
    ]);
  });

  it("leaves text drags to the textarea and handles file drags", () => {
    render(<MessageRow turn={userTurn} editable editing />);
    const input = screen.getByLabelText("改写消息内容");
    for (const dispatch of [fireEvent.dragOver, fireEvent.drop]) {
      expect(dispatch(input, { dataTransfer: { types: ["text/plain"], files: [] } })).toBe(true);
      expect(dispatch(input, { dataTransfer: { types: ["Files"], files: [] } })).toBe(false);
    }
  });

  it("skips unsupported images before counting attachment slots", async () => {
    const canvas = stubImageCanvas();
    render(<MessageRow turn={userTurn} editable editing />);
    const gifs = Array.from({ length: 5 }, () => new File(["gif"], "skip.gif", { type: "image/gif" }));
    const png = new File(["png"], "keep.png", { type: "image/png" });
    fireEvent.change(screen.getByLabelText("上传图片、音频或视频"), { target: { files: [...gifs, png] } });
    expect(screen.getByRole("alert")).toHaveTextContent("暂不支持 GIF");
    await act(() => canvas.decodes[0].finish({ width: 8, height: 8 }));
    expect(screen.getByRole("img", { name: "编辑中的附件 1/1" })).toBeInTheDocument();
  });

  it("keeps resend disabled until a newly selected image finishes loading", async () => {
    const canvas = stubImageCanvas();
    const onSubmitEdit = vi.fn();
    render(<MessageRow turn={imageTurn} editable editing onSubmitEdit={onSubmitEdit} />);

    fireEvent.change(screen.getByLabelText("上传图片、音频或视频"), {
      target: { files: [new File(["new-image"], "new.png", { type: "image/png" })] },
    });
    expect(screen.getByRole("button", { name: "重新发送" })).toBeDisabled();
    fireEvent.keyDown(screen.getByLabelText("改写消息内容"), { key: "Enter", metaKey: true });
    expect(onSubmitEdit).not.toHaveBeenCalled();

    await act(async () => {
      await canvas.decodes[0].finish({ width: 800, height: 600 });
    });
    expect(screen.getByRole("button", { name: "重新发送" })).toBeEnabled();
  });

  it("keeps the composing key from submitting a half-typed candidate", () => {
    const onSubmitEdit = vi.fn();
    render(<MessageRow turn={userTurn} editable editing onSubmitEdit={onSubmitEdit} />);

    const textarea = screen.getByLabelText("改写消息内容");
    fireEvent.keyDown(textarea, { key: "Enter", metaKey: true, isComposing: true });
    fireEvent.keyDown(textarea, { key: "Enter", metaKey: true, keyCode: 229 });

    expect(onSubmitEdit).not.toHaveBeenCalled();

    fireEvent.keyDown(textarea, { key: "Enter", metaKey: true });
    expect(onSubmitEdit).toHaveBeenCalledOnce();
  });

  it("keeps user HTML, event attributes and unsafe links as literal text", () => {
    const text = '<img src=x onerror="alert(1)"><script>alert(1)</script> [x](javascript:alert(1))';
    const { container } = render(<MessageRow turn={{ ...userTurn, content: [{ type: "text", text }] }} />);

    expect(screen.getByText(text)).toBeInTheDocument();
    expect(container.querySelector("img, script, a[href]")).toBeNull();
    expect(container.querySelector("[onerror]")).toBeNull();
  });

  it("rewrites a 7.5-24MB historical image message after serial client transcoding", async () => {
    const canvas = stubImageCanvas();
    const onSubmitEdit = vi.fn();
    const oversized = base64OfSize(4 * 1024 * 1024);
    const largeImageTurn: Turn = {
      ...userTurn,
      uuid: "u-large",
      content: [
        { type: "image", source: { type: "base64", media_type: "image/png", data: oversized } },
        { type: "image", source: { type: "base64", media_type: "image/png", data: oversized } },
        { type: "text", text: "按这两张图改人设" },
      ],
    };
    render(<MessageRow turn={largeImageTurn} editable editing onSubmitEdit={onSubmitEdit} />);

    expect(screen.getByRole("button", { name: "重新发送" })).toBeDisabled();
    expect(canvas.decodes).toHaveLength(1);

    await act(async () => {
      await canvas.decodes[0].finish({ width: 4000, height: 3000 });
    });
    expect(canvas.decodes).toHaveLength(2);
    await act(async () => {
      await canvas.decodes[1].finish({ width: 4000, height: 3000 });
    });

    const resend = screen.getByRole("button", { name: "重新发送" });
    expect(resend).toBeEnabled();
    fireEvent.click(resend);

    const payload = onSubmitEdit.mock.calls[0][2] as Array<{ data: string; media_type: string }>;
    const maxBase64Chars = 4 * Math.ceil(MAX_ENCODED_IMAGE_BYTES / 3);
    expect(payload).toHaveLength(2);
    expect(payload.every((image) => image.media_type === "image/jpeg")).toBe(true);
    expect(payload.every((image) => image.data.length <= maxBase64Chars)).toBe(true);
  });

  it("removes a failed historical attachment, keeps order, and reports its original position", async () => {
    const canvas = stubImageCanvas();
    const onSubmitEdit = vi.fn();
    const brokenTurn: Turn = {
      ...userTurn,
      uuid: "u-broken",
      content: [
        { type: "image", source: { type: "base64", media_type: "image/png", data: "AAAA" } },
        {
          type: "image",
          source: {
            type: "base64",
            media_type: "image/png",
            data: base64OfSize(MAX_ENCODED_IMAGE_BYTES + 1),
          },
        },
        { type: "image", source: { type: "base64", media_type: "image/jpeg", data: "BBBB" } },
        { type: "text", text: "按这三张图改人设" },
      ],
    };
    render(<MessageRow turn={brokenTurn} editable editing onSubmitEdit={onSubmitEdit} />);

    await act(async () => {
      await canvas.decodes[0].fail();
    });

    expect(screen.getByRole("alert")).toHaveTextContent(
      "第 2 张历史附图无法读取，已移除；如需保留请重新上传",
    );
    expect(screen.getByRole("img", { name: "编辑中的附件 1/2" })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "编辑中的附件 2/2" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "重新发送" }));

    expect(onSubmitEdit).toHaveBeenCalledWith("u-broken", "按这三张图改人设", [
      { data: "AAAA", media_type: "image/png" },
      { data: "BBBB", media_type: "image/jpeg" },
    ]);
  });
});

it.each(["audio", "video"] as const)("按需预览 %s，改写消息保留附件引用", async type => {
  const media: Turn = { ...userTurn, content: [{
    type, name: "clip", attachment_id: "ref", media_type: type + "/mp4", size_bytes: 123, relative_path: "media.mp4", url: "/preview",
  }] };
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:clip");
  const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  const preview = vi.spyOn(agentApi, "previewAssistantMedia").mockResolvedValue(new Blob(["clip"]));
  const submit = vi.fn();
  const view = render(<MessageRow turn={media} editable />);
  expect(preview).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "预览 clip" }));
  expect((await screen.findByLabelText("clip")).tagName).toBe(type.toUpperCase());
  view.rerender(<MessageRow turn={media} editing editable onSubmitEdit={submit} />);
  fireEvent.click(screen.getByRole("button", { name: "重新发送" }));
  expect(revoke).toHaveBeenCalledWith("blob:clip");
  expect(submit).toHaveBeenCalledWith("u-1", "", [{ attachment_id: "ref" }]);
  expect(screen.getByRole("button", { name: "移除 clip" })).toBeEnabled();
  view.rerender(<MessageRow turn={media} editing editable submitting onSubmitEdit={submit} />);
  expect(screen.queryByRole("button", { name: "移除 clip" })).not.toBeInTheDocument();
});
