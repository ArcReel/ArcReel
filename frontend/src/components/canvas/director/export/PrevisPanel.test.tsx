import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { initialScene } from "../layout-presets";
import { emptyMotion } from "../motion/tracks";
import { PrevisPanel } from "./PrevisPanel";

const shot = { projectName: "demo", episode: 1, resourceId: "E1S01" };

it("cancels an in-progress frame before submission and releases editor controls", async () => {
  let complete!: (value: Blob) => void;
  const pending = new Promise<Blob>((resolve) => { complete = resolve; });
  const onBusyChange = vi.fn();
  const renderFrame = vi.fn(() => pending);
  render(<PrevisPanel scene={initialScene("16:9", [])} shot={shot} renderFrame={renderFrame}
    exportGlb={vi.fn()} onBusyChange={onBusyChange} />);
  fireEvent.click(screen.getByRole("button", { name: /MP4/ }));
  await waitFor(() => expect(renderFrame).toHaveBeenCalledTimes(1));
  expect(screen.getByRole("progressbar")).toHaveAttribute("max", "120");
  fireEvent.click(screen.getByRole("button", { name: "取消导出" }));
  complete(new Blob(["png"], { type: "image/png" }));
  await waitFor(() => expect(onBusyChange).toHaveBeenLastCalledWith(false));
  expect(renderFrame).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it("shows the duration limit before starting an unsupported export", () => {
  const scene = initialScene("9:16", []);
  scene.motion = emptyMotion(30_001);
  render(<PrevisPanel scene={scene} shot={shot} renderFrame={vi.fn()} exportGlb={vi.fn()} />);
  expect(screen.getByRole("button", { name: /MP4/ })).toBeDisabled();
  expect(screen.getByText(/30 秒/)).toBeInTheDocument();
});
