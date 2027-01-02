import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { AssetThumb } from "./AssetThumb";

it("拒绝非图片协议并允许本地文件预览", () => {
  const props = { type: "character", alt: "预览", fallback: "暂无图片" } as const;
  const { rerender } = render(<AssetThumb {...props} imageUrl="javascript:void(0)" />);
  expect(screen.getByText("暂无图片")).toBeInTheDocument();
  rerender(<AssetThumb {...props} imageUrl="blob:https://example.com/preview" />);
  expect(screen.getByRole("img", { name: "预览" })).toHaveAttribute("src", "blob:https://example.com/preview");
});

it("falls back cleanly when an image fails to load and recovers on a new URL", () => {
  const props = { type: "character", alt: "角色图", fallback: "暂无图片" } as const;
  const { rerender } = render(<AssetThumb {...props} imageUrl="/api/v1/global-assets/character/a.png?w=320" />);
  const img = screen.getByRole("img", { name: "角色图" });
  fireEvent.error(img);
  expect(screen.getByText("暂无图片")).toBeInTheDocument();
  expect(screen.queryByRole("img", { name: "角色图" })).not.toBeInTheDocument();
  rerender(<AssetThumb {...props} imageUrl="/api/v1/global-assets/character/b.png?w=320" />);
  expect(screen.getByRole("img", { name: "角色图" })).toHaveAttribute(
    "src",
    expect.stringContaining("/api/v1/global-assets/character/b.png?w=320"),
  );
});
