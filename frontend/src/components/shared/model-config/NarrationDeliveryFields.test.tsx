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
  it("ignores a late capability answer for a model that is no longer selected and hides speed when unsupported", async () => {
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
    await waitFor(() => expect(screen.queryByRole("spinbutton", { name: "配音语速（可选）" })).not.toBeInTheDocument());
    await act(async () => answerPrevious({ supports_speed: true, voices: [] }));

    expect(screen.queryByRole("spinbutton", { name: "配音语速（可选）" })).not.toBeInTheDocument();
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
    await screen.findByText("从列表选择音色，或搜索输入自定义音色 ID");

    rerender(<NarrationDeliveryFields {...props} value={{ ...saved, audioBackend: "custom-1/qwen-audio-3.1-tts-next" }} />);
    await waitFor(() =>
      expect(API.getTtsModelCapabilities).toHaveBeenCalledWith("custom-1/qwen-audio-3.1-tts-next", expect.anything()),
    );
    await screen.findByText("照所选供应商文档填写音色 ID");
    const input = screen.getByLabelText("旁白音色");
    await userEvent.click(input);

    expect(screen.queryByRole("option")).not.toBeInTheDocument();
    expect(input).toHaveValue("my-cloned-voice");
    expect(props.onChange).not.toHaveBeenCalled();
  });

  it("auditions the project draft and releases pending playback when switching models", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "getTtsModelCapabilities").mockResolvedValue({
      supports_speed: true, supports_direction: true, speed_bounds: [0.5, 2], voices: [],
    });
    const audition = vi.spyOn(API, "auditionTts").mockImplementation(() => new Promise(() => {}));
    const props = { audioBackends: [], providerNames: {}, modelNames: {}, onChange: vi.fn() };
    const { rerender } = render(
      <NarrationDeliveryFields {...props} value={{ ...ttsProject, narrationDirection: "warmly" }} />,
    );
    expect(await screen.findByLabelText("演绎指导（可选）")).toHaveValue("warmly");
    expect(screen.getByRole("spinbutton", { name: "配音语速（可选）" })).toHaveAttribute("max", "2");
    await user.click(screen.getByRole("button", { name: "试听" }));
    expect(audition).toHaveBeenCalledWith(expect.objectContaining({
      provider: "dashscope", model: "qwen3-tts-flash", voice: "Cherry", speed: 1.2, direction: "warmly",
    }), expect.any(AbortSignal));
    vi.mocked(API.getTtsModelCapabilities).mockResolvedValue({ supports_speed: false, voices: [] });
    rerender(<NarrationDeliveryFields {...props} value={{ ...ttsProject, audioBackend: "other/model" }} />);
    expect(audition.mock.calls[0][1].aborted).toBe(true);
    expect(screen.queryByLabelText("演绎指导（可选）")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "刷新音色列表" })).not.toBeInTheDocument();
    expect(props.onChange).not.toHaveBeenCalled();
  });

  it("renders readable model and voice labels and can audition inherited narration without enabling override", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    vi.spyOn(API, "getTtsModelCapabilities").mockResolvedValue({
      supports_speed: true,
      supports_direction: true,
      supports_dynamic_voices: true,
      voices: [{ id: "Ada", label: "Ada · 温润女声" }],
    });
    const audition = vi.spyOn(API, "auditionTts").mockImplementation(() => new Promise(() => {}));
    render(
      <NarrationDeliveryFields
        value={{ ...ttsProject, override: false, audioBackend: "", narrationVoice: "" }}
        defaults={{ audio_backend: "custom-1/reader", narration_voice: "Ada", narration_speed: 1.3, narration_direction: "warmly" }}
        onChange={onChange}
        audioBackends={[]}
        providerNames={{ "custom-1": "BreezeBlue" }}
        modelNames={{ "custom-1/reader": "Breeze TTS 2" }}
      />,
    );
    expect(await screen.findByText("BreezeBlue · Breeze TTS 2")).toBeInTheDocument();
    expect(await screen.findByText("Ada · 温润女声")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "试听" }));
    expect(audition).toHaveBeenCalledWith(expect.objectContaining({
      provider: "custom-1", model: "reader", voice: "Ada", speed: 1.3, direction: "warmly",
    }), expect.any(AbortSignal));
    expect(screen.queryByRole("button", { name: "刷新音色列表" })).not.toBeInTheDocument();
    expect(onChange).not.toHaveBeenCalled();
  });

  it("allows a prompt-only audition and reports playback failure", async () => {
    vi.spyOn(API, "getTtsModelCapabilities").mockResolvedValue({
      supports_speed: false, supported_voice_sources: ["prompt_only"], voices: [],
    });
    vi.spyOn(API, "auditionTts").mockRejectedValue(new Error("failed"));
    renderFields({ ...ttsProject, narrationVoice: "" });
    await waitFor(() => expect(screen.getByRole("button", { name: "试听" })).toBeEnabled());
    const audition = screen.getByRole("button", { name: "试听" });
    await userEvent.click(audition);
    expect(await screen.findByRole("alert")).toHaveTextContent("试听失败");
    expect(audition).toBeEnabled();
  });

  it("flags a TTS project without a voice", () => {
    vi.spyOn(API, "getTtsModelCapabilities").mockResolvedValue({ supports_speed: true, voices: [] });
    renderFields({ ...ttsProject, narrationVoice: "  " });

    expect(screen.getByLabelText("旁白音色")).toHaveAttribute("aria-invalid", "true");
  });
});
