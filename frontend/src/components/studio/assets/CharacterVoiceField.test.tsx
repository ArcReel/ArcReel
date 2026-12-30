import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { CharacterVoiceField } from "./CharacterVoiceField";

it("keeps samples optional in text mode and surfaces missing audio when binding is enabled", () => {
  const context = { location: { project: "demo" }, go: vi.fn() } as unknown as StudioContextValue;
  const view = (voiceBinding: "prompt" | "reference_audio", referenceAudio?: string) => (
    <StudioContext.Provider value={context}>
      <CharacterVoiceField projectName="demo" name="Lin" voiceBinding={voiceBinding} referenceAudio={referenceAudio}
        voiceStyle="低沉" onVoiceStyleChange={vi.fn()} />
    </StudioContext.Provider>
  );
  const { rerender } = render(view("prompt"));
  expect(screen.getByRole("textbox", { name: "声音风格" })).toHaveValue("低沉");
  expect(screen.getByRole("button", { name: "可选：参考音频" })).toHaveAttribute("aria-expanded", "false");
  expect(screen.getByText(/仅在项目开启参考音频时生效/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "去设置" }));
  expect(context.go).toHaveBeenCalledWith(expect.objectContaining({ settingsTab: "voice" }));
  rerender(view("reference_audio"));
  expect(screen.getByText(/尚未添加参考音频/)).toBeVisible();
  expect(screen.getByRole("button", { name: "上传参考音频" })).toBeVisible();
  rerender(view("reference_audio", "characters/refs_audio/Lin.wav"));
  expect(screen.queryByText(/尚未添加参考音频/)).not.toBeInTheDocument();
});
