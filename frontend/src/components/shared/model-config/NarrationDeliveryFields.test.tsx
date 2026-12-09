import { act, render, screen, waitFor } from "@testing-library/react";
import { describe, it, expect, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import "@/i18n";
import { API } from "@/api";
import { NarrationDeliveryFields } from "./NarrationDeliveryFields";
import type { TtsModelCapabilitiesResponse } from "@/types";
import type { NarrationDeliveryValue } from "./narration-delivery";

const ttsProject: NarrationDeliveryValue = {
  override: true,
  delivery: "use_tts",
  audioBackend: "dashscope/qwen3-tts-flash",
  narrationVoice: "Cherry",
  narrationSpeed: 1.2,
};

function renderFields(value: NarrationDeliveryValue, onChange = vi.fn()) {
  render(
    <NarrationDeliveryFields
      value={value}
      onChange={onChange}
      audioBackends={["dashscope/qwen3-tts-flash", "openai/tts-1"]}
      providerNames={{ dashscope: "DashScope", openai: "OpenAI" }}
      modelNames={{}}
    />,
  );
  return onChange;
}

describe("NarrationDeliveryFields", () => {

  it("ignores a late capability answer for a model that is no longer selected", async () => {
    let answerPrevious: (value: TtsModelCapabilitiesResponse) => void = () => {};
    vi.spyOn(API, "getTtsModelCapabilities").mockImplementation((backend) =>
      backend === "openai/tts-1"
        ? new Promise((resolve) => {
            answerPrevious = resolve;
          })
        : Promise.resolve({ supports_speed: false, voices: [] }),
    );
    const props = {
      onChange: vi.fn(),
      audioBackends: ["dashscope/qwen3-tts-flash", "openai/tts-1"],
      providerNames: { dashscope: "DashScope", openai: "OpenAI" },
      modelNames: {},
    };
    const { rerender } = render(
      <NarrationDeliveryFields {...props} value={{ ...ttsProject, audioBackend: "openai/tts-1" }} />,
    );
    await waitFor(() => expect(API.getTtsModelCapabilities).toHaveBeenCalledWith("openai/tts-1", expect.anything()));

    rerender(<NarrationDeliveryFields {...props} value={ttsProject} />);
    await waitFor(() => expect(screen.getByLabelText("配音语速（可选）")).toBeDisabled());
    await act(async () => answerPrevious({ supports_speed: true, voices: [] }));

    expect(screen.getByLabelText("配音语速（可选）")).toBeDisabled();
  });

  it("after switching to a model without a voice list, offers none of the previous voices and keeps the saved id", async () => {
    vi.spyOn(API, "getTtsModelCapabilities").mockImplementation(async (backend) =>
      backend === "dashscope/qwen-audio-3.1-tts-plus"
        ? { supports_speed: true, voices: [{ id: "longanhuan_v3.1", label: "龙安欢 · 女声" }] }
        : { supports_speed: true, voices: [] },
    );
    const props = {
      onChange: vi.fn(),
      audioBackends: ["dashscope/qwen-audio-3.1-tts-plus", "custom-1/qwen-audio-3.1-tts-next"],
      providerNames: { dashscope: "DashScope", "custom-1": "Relay" },
      modelNames: {},
    };
    const saved = { ...ttsProject, audioBackend: "dashscope/qwen-audio-3.1-tts-plus", narrationVoice: "my-cloned-voice" };
    const { rerender } = render(<NarrationDeliveryFields {...props} value={saved} />);
    await screen.findByText("从列表选择音色，或照所选供应商文档填写音色 id");

    rerender(<NarrationDeliveryFields {...props} value={{ ...saved, audioBackend: "custom-1/qwen-audio-3.1-tts-next" }} />);
    await waitFor(() =>
      expect(API.getTtsModelCapabilities).toHaveBeenCalledWith("custom-1/qwen-audio-3.1-tts-next", expect.anything()),
    );
    await screen.findByText("照所选供应商文档填写音色 id");
    const input = screen.getByLabelText("旁白音色 ID");
    await userEvent.click(input);

    expect(screen.queryByRole("option")).not.toBeInTheDocument();
    expect(input).toHaveValue("my-cloned-voice");
    expect(props.onChange).not.toHaveBeenCalled();
  });

  it("flags a TTS project without a voice", () => {
    vi.spyOn(API, "getTtsModelCapabilities").mockResolvedValue({ supports_speed: true, voices: [] });
    renderFields({ ...ttsProject, narrationVoice: "  " });

    expect(screen.getByLabelText("旁白音色 ID")).toHaveAttribute("aria-invalid", "true");
  });
});
