import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { InlineAudioPlayer } from "./InlineAudioPlayer";

it("从元数据读取时长，跟随音频事件显示播放进度并在结束时复位", () => {
  const { container } = render(<InlineAudioPlayer src="/voice.wav" label="试听旁白配音" />);
  const audio = container.querySelector("audio")!;
  expect(audio.controls).toBe(false);
  expect(audio.preload).toBe("metadata");
  const play = vi.spyOn(audio, "play").mockResolvedValue();
  const pause = vi.spyOn(audio, "pause").mockImplementation(() => {});
  Object.defineProperty(audio, "duration", { value: 64 });
  fireEvent.loadedMetadata(audio);
  expect(screen.getByText("1:04")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "播放" }));
  expect(play).toHaveBeenCalledOnce();
  fireEvent.play(audio);
  fireEvent.timeUpdate(audio, { target: { currentTime: 16 } });
  const progress = screen.getByRole("progressbar", { name: "试听旁白配音" });
  expect(progress).toHaveAttribute("aria-valuenow", "25");
  fireEvent.click(screen.getByRole("button", { name: "暂停" }));
  expect(pause).toHaveBeenCalledOnce();
  fireEvent.pause(audio);
  expect(screen.getByRole("button", { name: "播放" })).toBeEnabled();
  fireEvent.ended(audio);
  expect(progress).toHaveAttribute("aria-valuenow", "0");
  expect(audio.currentTime).toBe(0);
});
