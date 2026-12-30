import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { deriveForm } from "./model/project-settings-form";
import { ProjectVoiceCard } from "./ProjectVoiceCard";

it("keeps the storyboard binding visible, explains incompatible inputs and enables a compatible workflow", () => {
  const value = deriveForm(
    { title: "Demo", content_mode: "drama", episodes: [], characters: {}, style: "" },
    "demo", { video: "", videoI2V: "", videoR2V: "", image: "", imageT2I: "", imageI2I: "" }, null,
  );
  const onChange = vi.fn();
  const props = {
    value, onChange, generationRoute: "storyboard" as const, narrationDefaults: null,
    audioBackends: [], providerNames: {}, modelNames: { "custom-1/talking": "Talking Video" },
  };
  const caps = { loading: false, voiceConsistency: "soft" as const, resolvedVideoBackend: "minimax/H3", supportsReferenceAudio: false };
  const { rerender } = render(<ProjectVoiceCard {...props} capabilities={caps} />);
  const reference = screen.getByRole("button", { name: "参考音频（可选）" });
  expect(reference).toBeDisabled();
  expect(screen.getByRole("status")).toHaveTextContent(/minimax\/H3.*首帧和参考音频/);
  expect(screen.getByRole("status")).not.toHaveClass("text-warn");
  rerender(<ProjectVoiceCard {...props} capabilities={{ ...caps, resolvedVideoBackend: "custom-1/talking", supportsReferenceAudio: true }} />);
  expect(screen.getByRole("status")).toHaveTextContent(/Talking Video.*支持参考音频/);
  fireEvent.click(reference);
  const bound = onChange.mock.calls[0][0](value);
  expect(bound.voiceBinding).toBe("reference_audio");
  rerender(<ProjectVoiceCard {...props} value={bound} capabilities={caps} />);
  expect(screen.getByRole("status")).toHaveClass("text-warn");
  expect(screen.getByRole("button", { name: "文字描述音色（默认）" })).toBeEnabled();
});
