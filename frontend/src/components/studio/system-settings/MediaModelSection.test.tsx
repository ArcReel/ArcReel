import { act, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { createDeferred } from "@/test/deferred";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { SettingsBody } from "./SettingsBody";
import { MediaModelSection } from "./MediaModelSection";

const CONFIG = {
  options: {
    video_backends: ["gemini/veo-3", "ark/seedance"],
    image_backends: ["gemini/nano-banana", "openai/gpt-image-edit"],
    text_backends: ["gemini/g25"],
    audio_backends: [],
    provider_names: {},
  },
  settings: {
    default_video_backend: "gemini/veo-3",
    default_image_backend: "gemini/nano-banana",
    video_generate_audio: false,
    video_poll_timeout_seconds: 3600,
    market_github_proxy_prefix: "",
  },
};

const CANDIDATES = {
  image: {
    default: ["gemini/nano-banana", "openai/gpt-image-edit"],
    buckets: { t2i: ["gemini/nano-banana"], i2i: ["gemini/nano-banana", "openai/gpt-image-edit"] },
    filtered: {},
  },
  video: {
    default: ["gemini/veo-3", "ark/seedance"],
    buckets: { i2v: ["gemini/veo-3"], r2v: ["ark/seedance"] },
    filtered: {},
  },
  provider_names: {},
};

const NO_AUTO = { t2i: null, i2i: null, i2v: null, r2v: null };

function mockConfig(settings: Record<string, unknown> = {}) {
  vi.spyOn(API, "getSystemConfig").mockResolvedValue({
    ...CONFIG,
    settings: { ...CONFIG.settings, ...settings },
  } as unknown as Awaited<ReturnType<typeof API.getSystemConfig>>);
}

describe("MediaModelSection", () => {
  beforeEach(() => {
    useAppStore.setState(useAppStore.getInitialState(), true);
    vi.restoreAllMocks();
    mockConfig();
    vi.spyOn(API, "getAutoBackends").mockResolvedValue(NO_AUTO);
    vi.spyOn(API, "getRecommendationChanges").mockResolvedValue({ changes: [] });
    vi.spyOn(API, "getModelCandidates").mockResolvedValue(
      CANDIDATES as unknown as Awaited<ReturnType<typeof API.getModelCandidates>>,
    );
    vi.spyOn(API, "getProviders").mockResolvedValue({ providers: [] });
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });
  });

  it("requires explicit global media choices while allowing each purpose to follow its default", async () => {
    const user = userEvent.setup();
    vi.mocked(API.getSystemConfig).mockResolvedValue({
      options: { ...CONFIG.options, audio_backends: ["custom-1/reader"] },
      settings: { ...CONFIG.settings, default_video_backend: "", default_image_backend: "", default_audio_backend: "" },
    });
    render(<MediaModelSection />);
    for (const [name, model] of [
      ["默认视频模型", "veo-3"],
      ["默认图片模型", "nano-banana"],
      ["默认旁白配音模型", "reader"],
    ]) {
      const picker = await screen.findByRole("combobox", { name });
      expect(picker).toHaveTextContent("选择模型…");
      await user.click(picker);
      expect(await screen.findByRole("option", { name: new RegExp(model) })).toBeVisible();
      expect(screen.queryByRole("option", { name: /自动选择|跟随/ })).not.toBeInTheDocument();
      await user.keyboard("{Escape}");
    }

    for (const toggle of screen.getAllByRole("button", { name: "按用途指定模型" })) await user.click(toggle);
    for (const name of ["文生图", "图生图", "图生视频", "参考生视频"]) {
      const picker = await screen.findByRole("combobox", { name });
      expect(picker).toHaveTextContent("跟随默认");
      await user.click(picker);
      expect(await screen.findByRole("option", { name: "跟随默认" })).toBeVisible();
      await user.keyboard("{Escape}");
    }
  });

  it("shows the resolved legacy custom default until an explicit model is selected", async () => {
    const user = userEvent.setup();
    mockConfig({ default_image_backend: "" });
    vi.mocked(API.getAutoBackends).mockResolvedValue({ ...NO_AUTO, t2i: "custom-1/legacy" });
    render(<MediaModelSection />);
    const picker = await screen.findByRole("combobox", { name: "默认图片模型" });
    expect(picker).toHaveTextContent("自动选择（当前：custom-1 · legacy）");
    await user.click(picker);
    await user.click(await screen.findByRole("option", { name: /nano-banana/ }));
    expect(picker).toHaveTextContent("nano-banana");
    expect(picker).not.toHaveTextContent("自动选择");
  });

  it("auditions unsaved settings, refreshes personal voices and stops playback without saving", async () => {
    const user = userEvent.setup();
    const model = "custom-2/reader/2";
    vi.mocked(API.getSystemConfig).mockResolvedValue({
      options: { ...CONFIG.options, audio_backends: [model] },
      settings: { ...CONFIG.settings, default_audio_backend: model, narration_voice: "Ada", narration_speed: 1.25 },
    });
    const getVoices = vi.spyOn(API, "getTtsModelCapabilities").mockResolvedValue({
      supports_speed: true, supports_direction: true, supports_dynamic_voices: true, voices: [],
    });
    const pending = createDeferred<Blob>();
    const audition = vi.spyOn(API, "auditionTts").mockReturnValue(pending.promise);
    const save = vi.spyOn(API, "updateSystemConfig").mockResolvedValue(CONFIG);
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:audition");
    const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    const pause = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
    render(<MediaModelSection />);
    await user.type(await screen.findByLabelText("演绎指导（可选）"), "calmly");
    await user.click(screen.getByRole("button", { name: "刷新音色列表" }));
    await waitFor(() => expect(getVoices).toHaveBeenCalledTimes(2));
    await user.click(screen.getByRole("button", { name: "试听" }));
    expect(audition).toHaveBeenCalledWith({
      provider: "custom-2", model: "reader/2", voice: "Ada", speed: 1.25, direction: "calmly", language_type: "Chinese",
    }, expect.any(AbortSignal));
    expect(screen.getByRole("button", { name: "正在合成" })).toBeDisabled();
    await act(async () => pending.resolve(new Blob(["sample"])));
    expect(play).toHaveBeenCalledOnce();
    await user.click(screen.getByRole("button", { name: "停止试听" }));
    expect(pause).toHaveBeenCalledOnce();
    expect(revoke).toHaveBeenCalledWith("blob:audition");
    expect(save).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "保存" }));
    expect(save).toHaveBeenCalledWith({ narration_direction: "calmly" });
  });

  it("previews the resolved decision model and saves off independently", async () => {
    const user = userEvent.setup();
    const target = {
      provider_id: "custom-1", model_id: "judge", endpoint: "systemone",
      capabilities: { image_input: true, video_input: true, audio_input: false },
    };
    const options = {
      ...CONFIG.options, provider_names: { "custom-1": "Relay" },
      decision: { status: "ready" as const, target, automatic: target, candidates: [target] },
    };
    vi.mocked(API.getSystemConfig).mockResolvedValue({ ...CONFIG, options });
    const patch = vi.spyOn(API, "updateSystemConfig").mockResolvedValue({
      options, settings: { ...CONFIG.settings, default_decision_backend: "off" },
    });
    render(<MediaModelSection />);
    const picker = await screen.findByLabelText("默认决策模型");
    expect(picker).toHaveTextContent("自动");
    expect(screen.getByText("Relay · judge")).toBeVisible();
    expect(screen.getByText("图像")).toBeVisible();
    await user.click(picker);
    await user.click(await screen.findByRole("option", { name: "关闭" }));
    expect(picker).toHaveTextContent("关闭");
    expect(screen.queryByText("图像")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "保存" }));
    expect(patch).toHaveBeenCalledWith({ default_decision_backend: "off" });
  });

  it("lets the user retry a failed initial configuration load", async () => {
    vi.mocked(API.getSystemConfig).mockRejectedValueOnce(new Error("配置暂时不可用"));
    render(<MediaModelSection />);
    const error = await screen.findByRole("alert");
    expect(error).toHaveTextContent("配置暂时不可用");
    await userEvent.click(within(error).getByRole("button", { name: "重试" }));
    expect(await screen.findByDisplayValue("3600")).toBeVisible();
    expect(error).not.toBeInTheDocument();
  });

  it.each(["agent:8", "http:openai/lite"])("filters auxiliary sources and saves %s independently", async value => {
    const user = userEvent.setup();
    const options = { ...CONFIG.options, provider_names: { openai: "OpenAI" }, model_names: { "openai/lite": "Mini" }, auxiliary_text_models: [
      { kind: "http" as const, value: "http:openai/lite", label: "OpenAI · lite", provider_id: "openai",
        model_id: "lite", supports_vision: false, is_lightweight: true },
      { kind: "agent" as const, value: "agent:8", label: "Agent · Studio · Haiku", agent_id: 8, engine_kind: "claude_code",
        model: "claude-haiku-5-5", supports_vision: true, is_lightweight: true },
    ] };
    vi.mocked(API.getSystemConfig).mockResolvedValue({ ...CONFIG, options });
    const patch = vi.spyOn(API, "updateSystemConfig").mockResolvedValue({
      options, settings: { ...CONFIG.settings, text_generation_model: value },
    });
    render(<MediaModelSection />);
    const picker = await screen.findByTestId("auxiliary-model-picker-trigger");
    await waitFor(() => expect(picker).toHaveTextContent("自动（推荐） · 当前命中 OpenAI · Mini"));
    await user.click(picker);
    const menu = within(await screen.findByTestId("auxiliary-model-picker"));
    expect(menu.getByRole("tab", { name: "全部" })).toHaveAttribute("aria-selected", "true");
    expect(menu.getByText("当前优先使用：OpenAI · Mini")).toBeVisible();
    await user.click(menu.getByRole("tab", { name: "Studio" }));
    expect(menu.queryByText("Mini")).not.toBeInTheDocument();
    expect(menu.getByText("视觉")).toBeVisible();
    await user.type(menu.getByRole("searchbox"), "lite");
    expect(menu.queryByText("Haiku")).not.toBeInTheDocument();
    expect(menu.getByText("Mini")).toBeVisible();
    if (value === "agent:8") {
      await user.clear(menu.getByRole("searchbox"));
      await user.click(menu.getByText("Haiku"));
    } else {
      await user.click(menu.getByText("Mini"));
    }
    expect(picker).toHaveTextContent(value === "agent:8" ? "Studio · Haiku" : "OpenAI · Mini");
    await user.click(screen.getByRole("button", { name: "保存" }));
    expect(patch).toHaveBeenCalledWith({ text_generation_model: value });
  });

  it("keeps unavailable auxiliary selections visible until switched to auto", async () => {
    const user = userEvent.setup();
    vi.mocked(API.getSystemConfig).mockResolvedValue({
      ...CONFIG, settings: { ...CONFIG.settings, text_generation_model: "agent:99" },
    });
    render(<SettingsBody tier="constrained"><MediaModelSection /></SettingsBody>);
    const trigger = await screen.findByTestId("auxiliary-model-picker-trigger");
    await waitFor(() => expect(trigger).toHaveTextContent("agent:99不可用"));
    const reveal = vi.spyOn(trigger, "scrollIntoView");
    await user.click(trigger);
    const menu = within(await screen.findByTestId("auxiliary-model-picker"));
    expect(menu.getByText(/agent:99/)).toBeVisible();
    await user.click(menu.getByText("自动（推荐）"));
    expect(trigger).toHaveTextContent("没有可用的供应商");
    await waitFor(() => expect(reveal).toHaveBeenCalledWith({ block: "nearest" }));
  });

  it("prevents a second acknowledgement and reports a failed recommendation refresh", async () => {
    const change = { media_type: "video" as const, provider_id: "ark", recommended: "ark/seedance", current: "gemini/veo-3" };
    vi.mocked(API.getRecommendationChanges).mockResolvedValueOnce({ changes: [change] });
    vi.spyOn(API, "acknowledgeRecommendation").mockResolvedValue();
    render(<MediaModelSection />);
    const apply = await screen.findByRole("button", { name: "切换到 seedance" });
    const refresh = createDeferred<Awaited<ReturnType<typeof API.getSystemConfig>>>();
    vi.mocked(API.getSystemConfig).mockReturnValueOnce(refresh.promise);
    await userEvent.click(apply);
    expect(apply).toBeDisabled();
    await act(async () => refresh.reject(new Error("刷新配置失败")));
    expect(useAppStore.getState().toast).toMatchObject({ text: "刷新配置失败", tone: "error" });
    expect(screen.queryByRole("button", { name: "切换到 seedance" })).not.toBeInTheDocument();
  });

  it("preserves audio edits made while an applied recommendation refreshes", async () => {
    const user = userEvent.setup();
    const current = "dashscope/first";
    const recommended = "dashscope/second";
    const change = { media_type: "audio" as const, provider_id: "dashscope", recommended, current };
    const initial = {
      options: { ...CONFIG.options, audio_backends: [current, recommended] },
      settings: { ...CONFIG.settings, default_audio_backend: current, narration_voice: "old" },
    };
    vi.spyOn(API, "getSystemConfig").mockResolvedValueOnce(initial as never);
    vi.spyOn(API, "getRecommendationChanges")
      .mockResolvedValueOnce({ changes: [change] })
      .mockResolvedValue({ changes: [] });
    vi.spyOn(API, "getTtsModelCapabilities").mockResolvedValue({ supports_speed: true, voices: [] });
    vi.spyOn(API, "acknowledgeRecommendation").mockResolvedValue();
    const patch = vi.spyOn(API, "updateSystemConfig").mockResolvedValue(initial as never);
    const refresh = createDeferred<Awaited<ReturnType<typeof API.getSystemConfig>>>();
    vi.mocked(API.getSystemConfig).mockReturnValueOnce(refresh.promise);

    render(<MediaModelSection />);
    await user.click(await screen.findByRole("button", { name: "切换到 second" }));
    await waitFor(() => expect(API.getSystemConfig).toHaveBeenCalledTimes(2));
    expect(screen.queryByText("默认文本模型")).not.toBeInTheDocument();
    const voice = screen.getByLabelText("旁白音色");
    await user.clear(voice);
    await user.type(voice, "my-voice");
    await act(async () => refresh.resolve({
      ...initial, settings: { ...initial.settings, default_audio_backend: recommended, narration_voice: "first-voice" },
    } as never));

    expect(voice).toHaveValue("my-voice");
    await user.keyboard("{Escape}");
    await user.click(screen.getByRole("button", { name: "保存" }));
    expect(patch).toHaveBeenCalledWith(expect.objectContaining({ default_audio_backend: current, narration_voice: "my-voice" }));
  });

  it("renders the form and completes a save while the candidate request never settles", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "getModelCandidates").mockReturnValue(
      new Promise(() => {}) as ReturnType<typeof API.getModelCandidates>,
    );
    const patch = vi
      .spyOn(API, "updateSystemConfig")
      .mockResolvedValue(CONFIG as unknown as Awaited<ReturnType<typeof API.updateSystemConfig>>);
    render(<MediaModelSection />);

    await screen.findByRole("combobox", { name: "默认视频模型" });
    await user.click(screen.getByRole("combobox", { name: "默认视频模型" }));
    await user.click(await screen.findByRole("option", { name: /seedance/ }));
    await user.click(screen.getByRole("button", { name: /保存|Save/ }));

    await waitFor(() =>
      expect(patch).toHaveBeenCalledWith({ default_video_backend: "ark/seedance" }),
    );
    await waitFor(() => expect(screen.queryByRole("button", { name: "保存" })).not.toBeInTheDocument());
  });

  it("resets the voice and speed when switching audio models and restores saved state when switching back", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "getSystemConfig").mockResolvedValue({
      options: { ...CONFIG.options, audio_backends: ["grok/grok-tts", "dashscope/qwen3-tts-flash"] },
      settings: { ...CONFIG.settings, default_audio_backend: "grok/grok-tts", narration_voice: "eve", narration_speed: 1.4 },
    } as never);
    vi.spyOn(API, "getTtsModelCapabilities").mockImplementation(async (backend) => ({
      supports_speed: backend.startsWith("grok/"),
      voices: [{ id: backend.startsWith("grok/") ? "eve" : "Cherry", label: backend.startsWith("grok/") ? "Eve" : "芊悦" }],
    }));
    render(<MediaModelSection />);
    const audioSelect = await screen.findByRole("combobox", { name: "默认旁白配音模型" });
    await user.click(audioSelect);
    await user.click(await screen.findByRole("option", { name: /qwen3-tts-flash/ }));
    await waitFor(() => expect(screen.getByRole("combobox", { name: "旁白音色" })).toHaveTextContent("芊悦"));
    expect(screen.queryByRole("spinbutton", { name: "配音语速（可选）" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "保存" })).toBeEnabled();
    await user.click(audioSelect);
    await user.click(await screen.findByRole("option", { name: /grok-tts/ }));
    await waitFor(() => expect(screen.getByRole("combobox", { name: "旁白音色" })).toHaveTextContent("Eve"));
    expect(screen.getByRole("spinbutton", { name: "配音语速（可选）" })).toHaveValue(1.4);
    expect(screen.queryByRole("button", { name: "保存" })).not.toBeInTheDocument();
  });

  it.each([null, 1.2])("pins the discovered custom audio model with the entered voice and speed %s", async (requestedSpeed) => {
    const user = userEvent.setup();
    const model = "custom-2/relay";
    vi.spyOn(API, "getAutoBackends").mockResolvedValue({ ...NO_AUTO, audio: model });
    vi.spyOn(API, "getSystemConfig").mockResolvedValue({
      options: { ...CONFIG.options, audio_backends: [model] },
      settings: { ...CONFIG.settings, default_audio_backend: "", narration_voice: "", narration_speed: null },
    } as never);
    vi.spyOn(API, "getTtsModelCapabilities").mockResolvedValue({ supports_speed: true, voices: [] });
    const patch = vi.spyOn(API, "updateSystemConfig").mockResolvedValue(CONFIG as never);
    render(<MediaModelSection />);
    expect(await screen.findByRole("combobox", { name: "默认旁白配音模型" })).toHaveTextContent("relay");
    expect(screen.getByText(/已发现自定义供应商的默认音频模型/)).toBeInTheDocument();
    const speed = screen.getByRole("spinbutton", { name: "配音语速（可选）" });
    expect(speed).toBeDisabled();
    await user.type(screen.getByLabelText("旁白音色"), "speaker");
    await user.keyboard("{Escape}");
    expect(speed).toBeEnabled();
    if (requestedSpeed !== null) await user.type(speed, String(requestedSpeed));
    await user.click(screen.getByRole("button", { name: "保存" }));
    expect(patch).toHaveBeenCalledWith({ default_audio_backend: model, narration_voice: "speaker", narration_speed: requestedSpeed });
  });
});
