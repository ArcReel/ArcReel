import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { AssetThumb } from "./AssetThumb";

it("拒绝非图片协议并允许本地文件预览", () => {
  const props = { type: "character", alt: "预览", fallback: "暂无图片" } as const;
  const { rerender } = render(<AssetThumb {...props} imageUrl="javascript:void(0)" />);
  expect(screen.getByText("暂无图片")).toBeInTheDocument();
  rerender(<AssetThumb {...props} imageUrl="blob:https://example.com/preview" />);
  expect(screen.getByRole("img", { name: "预览" })).toHaveAttribute("src", "blob:https://example.com/preview");
});
