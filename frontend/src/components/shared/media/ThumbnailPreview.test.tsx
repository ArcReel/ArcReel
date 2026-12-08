import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import {
  buildProjectThumbnailPreview,
  ThumbnailPreviewButton,
  ThumbnailPreviewGroup,
} from "./ThumbnailPreview";

describe("ThumbnailPreview", () => {
  it("shows a progressive hover card (w=160 placeholder until w=1280 loads) with metadata", async () => {
    const user = userEvent.setup();
    const item = buildProjectThumbnailPreview({
      projectName: "demo",
      path: "characters/hero.png",
      fingerprint: 42,
      title: "主角",
      badge: "角色",
      description: "黑衣侠客",
    });

    render(
      <ThumbnailPreviewGroup>
        <ThumbnailPreviewButton item={item}>
          <img src={item.thumbSrc} alt="" />
        </ThumbnailPreviewButton>
      </ThumbnailPreviewGroup>,
    );

    await user.hover(screen.getByRole("button", { name: "查看「主角」的大图" }));

    const popup = await waitFor(() => {
      const el = document.querySelector<HTMLElement>('[data-slot="thumbnail-preview-card"]');
      expect(el).not.toBeNull();
      return el!;
    });

    expect(within(popup).getByText("主角")).toBeInTheDocument();
    expect(within(popup).getByText("角色")).toBeInTheDocument();
    expect(within(popup).getByText("黑衣侠客")).toBeInTheDocument();

    const placeholderImg = popup.querySelector<HTMLImageElement>('img[aria-hidden="true"]');
    const hiResImg = within(popup).getByRole("img", { name: "主角" });
    expect(placeholderImg).toHaveAttribute("src", "/api/v1/files/demo/characters/hero.png?v=42&w=160");
    expect(hiResImg).toHaveAttribute("src", "/api/v1/files/demo/characters/hero.png?v=42&w=1280");

    fireEvent.load(hiResImg);
    expect(popup.querySelector('img[aria-hidden="true"]')).toBeNull();
    expect(hiResImg).toBeVisible();
  });

  it("switches preview payload across sibling triggers in the same group", async () => {
    const user = userEvent.setup();
    const first = buildProjectThumbnailPreview({
      projectName: "demo",
      path: "characters/a.png",
      fingerprint: null,
      title: "甲",
    });
    const second = buildProjectThumbnailPreview({
      projectName: "demo",
      path: "scenes/b.png",
      fingerprint: null,
      title: "乙",
    });

    render(
      <ThumbnailPreviewGroup>
        <ThumbnailPreviewButton item={first}>
          <img src={first.thumbSrc} alt="" />
        </ThumbnailPreviewButton>
        <ThumbnailPreviewButton item={second}>
          <img src={second.thumbSrc} alt="" />
        </ThumbnailPreviewButton>
      </ThumbnailPreviewGroup>,
    );

    await user.hover(screen.getByRole("button", { name: "查看「甲」的大图" }));
    await waitFor(() => {
      const popup = document.querySelector<HTMLElement>('[data-slot="thumbnail-preview-card"]');
      expect(popup).toHaveTextContent("甲");
    });

    await user.hover(screen.getByRole("button", { name: "查看「乙」的大图" }));
    await waitFor(() => {
      const popup = document.querySelector<HTMLElement>('[data-slot="thumbnail-preview-card"]');
      expect(popup).toHaveTextContent("乙");
      expect(popup?.querySelector('img[src="/api/v1/files/demo/scenes/b.png?w=1280"]')).not.toBeNull();
    });
  });

  it("opens a dark fullscreen viewer dialog with the original image URL on click", async () => {
    const user = userEvent.setup();
    const item = buildProjectThumbnailPreview({
      projectName: "demo",
      path: "props/sword.png",
      fingerprint: 7,
      title: "长剑",
    });

    render(
      <ThumbnailPreviewGroup>
        <ThumbnailPreviewButton item={item}>
          <img src={item.thumbSrc} alt="" />
        </ThumbnailPreviewButton>
      </ThumbnailPreviewGroup>,
    );

    await user.click(screen.getByRole("button", { name: "查看「长剑」的大图" }));

    const dialog = await screen.findByRole("dialog", { name: "长剑" });
    expect(within(dialog).getByRole("img", { name: "长剑" })).toHaveAttribute(
      "src",
      "/api/v1/files/demo/props/sword.png?v=7",
    );

    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });
});
