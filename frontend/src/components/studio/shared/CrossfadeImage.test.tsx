import { createDeferred } from "@/test/deferred";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it } from "vitest";
import { CrossfadeImage } from "./CrossfadeImage";

it("没有淡入过渡时只在新图加载期间保留旧图", async () => {
  const image = (src: string) => <CrossfadeImage src={src} alt="设定图" fallback={null} />;
  const { container, rerender } = render(image("old.png"));
  fireEvent.load(screen.getByRole("img"));
  rerender(image("new.png"));
  const previous = container.querySelector('img[src="old.png"]');
  expect(previous).toBeInTheDocument();
  fireEvent.load(screen.getByRole("img"));
  await waitFor(() => expect(previous).not.toBeInTheDocument());
  expect(screen.getByRole("img")).toHaveAttribute("src", "new.png");
});

it("淡入被取消时移除旧图", async () => {
  const image = (src: string) => <CrossfadeImage src={src} alt="设定图" fallback={null} />;
  const { container, rerender } = render(image("before.png"));
  fireEvent.load(screen.getByRole("img"));
  rerender(image("after.png"));
  const current = screen.getByRole("img");
  const transition = createDeferred<void>();
  Object.defineProperty(current, "getAnimations", {
    value: () => [{ transitionProperty: "opacity", finished: transition.promise }],
  });
  await act(async () => fireEvent.load(current));
  const previous = container.querySelector('img[src="before.png"]');
  expect(previous).toBeInTheDocument();
  await act(async () => transition.reject(new DOMException("Cancelled", "AbortError")));
  expect(previous).not.toBeInTheDocument();
  expect(current).toHaveAttribute("src", "after.png");
});
