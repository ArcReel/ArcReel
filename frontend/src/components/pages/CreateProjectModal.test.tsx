import { render, screen, fireEvent, waitFor, act, within } from "@testing-library/react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import userEvent from "@testing-library/user-event";

globalThis.URL.createObjectURL ??= vi.fn(() => "blob:mock");
globalThis.URL.revokeObjectURL ??= vi.fn();
import i18n from "@/i18n";
import { CreateProjectModal } from "./CreateProjectModal";
import { API, ApiRequestError } from "@/api";
import { useProjectsStore } from "@/stores/projects-store";
import { useAppStore } from "@/stores/app-store";

const navigateMock = vi.fn();
vi.mock("wouter", () => ({
  useLocation: () => ["/app/projects", navigateMock],
}));

const mockSysConfig = {
  settings: {
    default_video_backend: "",
    default_image_backend: "",
    default_text_backend: "",
    text_backend_simple: "",
    text_backend_complex: "",
    video_generate_audio: false,
    anthropic_api_key: { is_set: false, masked: null },
    anthropic_base_url: "",
    anthropic_model: "",
    anthropic_default_haiku_model: "",
    anthropic_default_opus_model: "",
    anthropic_default_sonnet_model: "",
    claude_code_subagent_model: "",
    agent_session_cleanup_delay_seconds: 0,
    agent_max_concurrent_sessions: 0,
  },
  options: {
    video_backends: ["gemini-aistudio/veo-3"],
    image_backends: ["gemini-aistudio/nano-banana"],
    text_backends: ["gemini-aistudio/g25"],
    audio_backends: ["dashscope/qwen3-tts-flash"],
    provider_names: { "gemini-aistudio": "Gemini AI Studio", dashscope: "DashScope" },
  },
};

const narrationDefaults = {
  audio_backend: "dashscope/qwen3-tts-flash",
  narration_voice: "Cherry",
  narration_speed: 1.1,
};

const mockProviders = {
  providers: [
    {
      id: "gemini-aistudio",
      display_name: "Gemini AI Studio",
      description: "",
      status: "ready" as const,
      media_types: ["video", "image", "text"],
      capabilities: [],
      credential_count: 0,
      models: {
        "veo-3": {
          display_name: "veo-3",
          media_type: "video",
          capabilities: [],
          default: false,
          supported_durations: [4, 6, 8],
        },
      },
    },
  ],
};

function stubModelVideoCapabilities() {
  vi.spyOn(API, "getModelVideoCapabilities").mockImplementation((backend) => {
    const durations = backend === "ark/seedance" ? [5, 10] : [4, 6, 8];
    const [provider_id, model] = backend.split("/");
    return Promise.resolve({
      provider_id,
      model,
      supported_durations: durations,
      max_duration: Math.max(...durations),
      max_reference_images: 3,
      first_frame: true,
      last_frame: true,
      source: "registry",
      voice_consistency: "soft",
      duration_constraints: {
        resolution: null,
        uses_reference_images: false,
        allowed: durations,
        excluded: {},
      },
    });
  });
}

function installStubs(name = "demo-proj") {
  navigateMock.mockClear();
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
  useProjectsStore.setState({ showCreateModal: true });
  useAppStore.setState(useAppStore.getInitialState(), true);
  vi.spyOn(API, "getSystemConfig").mockResolvedValue(mockSysConfig as never);
  vi.spyOn(API, "getProviders").mockResolvedValue(mockProviders as never);
  vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });
  vi.spyOn(API, "getNarrationDefaults").mockResolvedValue(narrationDefaults);
  vi.spyOn(API, "getAutoBackends").mockResolvedValue({ t2i: null, i2i: null, i2v: null, r2v: null, text: null });
  vi.spyOn(API, "getTtsModelCapabilities").mockResolvedValue({ supports_speed: true, voices: [] });
  stubModelVideoCapabilities();
  vi.spyOn(API, "createProject").mockResolvedValue({ success: true, name, project: {} as never });
  vi.spyOn(API, "uploadStyleImage").mockResolvedValue({
    success: true,
    style_image: "",
    style_description: "",
    url: "",
  });
}

const nextButton = () => screen.getByRole("button", { name: /^(下一步|Next)$/ });
const clickNext = () => fireEvent.click(nextButton());
const createButton = () => screen.findByRole("button", { name: /^(创建项目|Create Project)$/ });

async function openAdvanced() {
  fireEvent.click(await screen.findByRole("button", { name: "调整" }));
}

function fillBasics({ mode = "旁白/解说", route = "分镜图生视频" }: { mode?: string; route?: string } = {}) {
  fireEvent.change(screen.getByRole("textbox", { name: "项目标题" }), { target: { value: "demo" } });
  fireEvent.click(screen.getByRole("radio", { name: new RegExp(mode) }));
  fireEvent.click(screen.getByRole("radio", { name: new RegExp(route) }));
}

async function walkToStyle() {
  clickNext();
  const create = await createButton();
  await waitFor(() => expect(create).toBeEnabled());
  return create;
}

function pickCustomStyleFile() {
  fireEvent.click(screen.getByRole("tab", { name: "自定义" }));
  const file = new File(["content"], "style.png", { type: "image/png" });
  const fileInput = document.querySelector("input[type='file']") as HTMLInputElement;
  Object.defineProperty(fileInput, "files", { value: [file], configurable: true });
  fireEvent.change(fileInput);
  return file;
}

describe("CreateProjectModal", () => {
  beforeEach(() => installStubs());

  it("has no default content mode or generation route and lists what step 1 still needs", () => {
    render(<CreateProjectModal />);
    for (const radio of screen.getAllByRole("radio")) {
      if (/竖屏/.test(radio.closest("label")?.textContent ?? "")) continue;
      expect(radio).not.toBeChecked();
    }
    expect(nextButton()).toBeDisabled();
    expect(nextButton()).toHaveAccessibleDescription("还需要：项目标题、创作类型、生成方式");

    fireEvent.change(screen.getByRole("textbox", { name: "项目标题" }), { target: { value: "demo" } });
    fireEvent.click(screen.getByRole("radio", { name: /剧情演绎/ }));
    expect(nextButton()).toHaveAccessibleDescription("还需要：生成方式");

    fireEvent.click(screen.getByRole("radio", { name: /参考生视频/ }));
    expect(nextButton()).toBeEnabled();
    expect(nextButton()).not.toHaveAccessibleDescription();
  });

  it("marks finished steps in the step indicator as the wizard advances", async () => {
    render(<CreateProjectModal />);
    const steps = within(screen.getByRole("list", { name: "创建步骤" }));
    expect(steps.getByText("作品设定").closest("li")).toHaveAttribute("aria-current", "step");
    fillBasics();
    clickNext();
    await waitFor(() => expect(steps.getByText("风格与节奏").closest("li")).toHaveAttribute("aria-current", "step"));
    expect(steps.getByText("（已完成）")).toBeInTheDocument();
  });

  it("creates the project once, only from the last step, and opens it", async () => {
    render(<CreateProjectModal />);
    fillBasics();
    clickNext();
    const create = await createButton();
    expect(API.createProject).not.toHaveBeenCalled();
    await waitFor(() => expect(create).toBeEnabled());
    fireEvent.click(create);
    fireEvent.click(create);
    await waitFor(() => expect(API.createProject).toHaveBeenCalledTimes(1));
    const payload = vi.mocked(API.createProject).mock.calls[0][0];
    expect(payload).toEqual(
      expect.objectContaining({
        title: "demo",
        content_mode: "narration",
        aspect_ratio: "9:16",
        generation_mode: "storyboard",
        grid_storyboard: false,
        style_template_id: "live_premium_drama",
        video_backend: null,
        default_image_backend: null,
        default_duration: null,
        narration_delivery: "post_production",
      }),
    );
    for (const key of ["audio_backend", "target_duration", "episode_target_duration", "speech_rate_units_per_second"]) {
      expect(payload).not.toHaveProperty(key);
    }
    expect(navigateMock).toHaveBeenCalledWith("/app/projects/demo-proj");
    expect(useProjectsStore.getState().showCreateModal).toBe(false);
  });

  it("closes from the cancel button", () => {
    render(<CreateProjectModal />);
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    expect(useProjectsStore.getState().showCreateModal).toBe(false);
  });

  it("ignores close requests while the project is being created", async () => {
    let resolveCreate: (value: Awaited<ReturnType<typeof API.createProject>>) => void = () => {};
    vi.spyOn(API, "createProject").mockImplementation(
      () => new Promise((resolve) => (resolveCreate = resolve)),
    );
    render(<CreateProjectModal />);
    fillBasics();
    fireEvent.click(await walkToStyle());
    await waitFor(() => expect(API.createProject).toHaveBeenCalled());

    fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });
    expect(screen.getByRole("button", { name: "取消" })).toBeDisabled();
    expect(useProjectsStore.getState().showCreateModal).toBe(true);

    await act(async () => resolveCreate({ success: true, name: "demo-proj", project: {} as never }));
    expect(navigateMock).toHaveBeenCalledWith("/app/projects/demo-proj");
  });

  it("shows the global group and omits all three fields when creating an inheriting project", async () => {
    render(<CreateProjectModal />);
    fillBasics();
    clickNext();
    expect(await screen.findByText("生成模型：跟随全局默认 · 旁白配音方式：后期配音")).toBeVisible();
    await openAdvanced();
    fireEvent.click(await screen.findByRole("radio", { name: "TTS 配音" }));
    expect(screen.getByRole("radio", { name: "跟随全局" })).toBeChecked();
    expect(screen.getByText("生成模型：跟随全局默认 · 旁白配音方式：TTS 配音，跟随全局设置")).toBeVisible();
    expect(screen.getByText("Cherry")).toBeVisible();
    expect(screen.getByText("1.1")).toBeVisible();
    fireEvent.click(await createButton());
    await waitFor(() => expect(API.createProject).toHaveBeenCalled());
    const [request] = vi.mocked(API.createProject).mock.calls[0];
    expect(request.narration_delivery).toBe("use_tts");
    for (const key of ["audio_backend", "narration_voice", "narration_speed"]) {
      expect(request).not.toHaveProperty(key);
    }
  });

  it("lets step 2 continue with global defaults when the model catalog cannot be read", async () => {
    vi.spyOn(API, "getSystemConfig").mockRejectedValue(new Error("network down"));
    render(<CreateProjectModal />);
    fillBasics();
    clickNext();
    expect(await createButton()).toBeEnabled();
    await openAdvanced();
    expect(await screen.findByText("network down")).toBeVisible();
    fireEvent.click(await createButton());
    await waitFor(() => expect(API.createProject).toHaveBeenCalledTimes(1));
  });

  it("asks the no-project endpoint for the candidate model and lists its narrowed durations", async () => {
    vi.spyOn(API, "getSystemConfig").mockResolvedValue({
      ...mockSysConfig,
      settings: { ...mockSysConfig.settings, default_video_backend: "gemini-aistudio/veo-3" },
    } as never);
    vi.spyOn(API, "getModelVideoCapabilities").mockResolvedValue({
      provider_id: "gemini-aistudio",
      model: "veo-3",
      supported_durations: [8],
      max_duration: 8,
      max_reference_images: 3,
      first_frame: true,
      last_frame: true,
      source: "registry",
      voice_consistency: "soft",
      duration_constraints: { resolution: null, uses_reference_images: true, allowed: [8], excluded: {} },
    } as never);
    render(<CreateProjectModal />);
    fillBasics({ route: "参考生视频" });
    clickNext();
    await openAdvanced();
    await waitFor(() =>
      expect(API.getModelVideoCapabilities).toHaveBeenCalledWith(
        "gemini-aistudio/veo-3",
        expect.objectContaining({ usesReferenceImages: true, resolution: null }),
      ),
    );
    expect(await screen.findByRole("radio", { name: "8 秒" })).toBeInTheDocument();
    expect(screen.queryByRole("radio", { name: "4 秒" })).not.toBeInTheDocument();
  });

  it("submits grid_storyboard only while the storyboard route keeps it on", async () => {
    render(<CreateProjectModal />);
    fillBasics();
    fireEvent.click(screen.getByRole("switch", { name: "多宫格分镜" }));
    fireEvent.click(screen.getByRole("radio", { name: /参考生视频/ }));
    expect(screen.queryByRole("switch", { name: "多宫格分镜" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("radio", { name: /分镜图生视频/ }));
    expect(screen.getByRole("switch", { name: "多宫格分镜" })).not.toBeChecked();
    fireEvent.click(screen.getByRole("switch", { name: "多宫格分镜" }));

    fireEvent.click(await walkToStyle());
    await waitFor(() =>
      expect(API.createProject).toHaveBeenCalledWith(
        expect.objectContaining({ generation_mode: "storyboard", grid_storyboard: true }),
      ),
    );
  });

  it("hides the grid toggle for ad projects and clears it when switching to ad", () => {
    render(<CreateProjectModal />);
    fillBasics();
    fireEvent.click(screen.getByRole("switch", { name: "多宫格分镜" }));
    fireEvent.click(screen.getByRole("radio", { name: /广告\/短片/ }));
    expect(screen.queryByRole("switch", { name: "多宫格分镜" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("radio", { name: /旁白\/解说/ }));
    expect(screen.getByRole("switch", { name: "多宫格分镜" })).not.toBeChecked();
  });

  it("submits the speech rate and episode target duration filled on step 2", async () => {
    render(<CreateProjectModal />);
    fillBasics();
    clickNext();
    fireEvent.change(await screen.findByLabelText(/^语速（可选）$/), { target: { value: "6" } });
    fireEvent.change(screen.getByLabelText(/单集目标时长/), { target: { value: "120" } });
    fireEvent.click(await createButton());
    await waitFor(() =>
      expect(API.createProject).toHaveBeenCalledWith(
        expect.objectContaining({ speech_rate_units_per_second: 6, episode_target_duration: 120 }),
      ),
    );
  });

  it("names the fields to fix and focuses the first one instead of creating while durations are out of range", async () => {
    render(<CreateProjectModal />);
    fillBasics();
    clickNext();
    fireEvent.change(await screen.findByLabelText(/^语速（可选）$/), { target: { value: "99" } });
    fireEvent.change(screen.getByLabelText(/单集目标时长/), { target: { value: "5" } });
    const create = await createButton();
    expect(create).toHaveAccessibleDescription("请修正：单集目标时长、语速");
    fireEvent.click(create);
    expect(screen.getByLabelText(/单集目标时长/)).toHaveFocus();
    expect(API.createProject).not.toHaveBeenCalled();
  });

  it("expands the folded model and voiceover settings and focuses the field when a check inside them fails on create", async () => {
    render(<CreateProjectModal />);
    fillBasics();
    clickNext();
    await openAdvanced();
    fireEvent.click(await screen.findByRole("radio", { name: "TTS 配音" }));
    fireEvent.click(screen.getByRole("radio", { name: "项目覆盖" }));
    const voice = screen.getByLabelText("旁白音色 ID");
    fireEvent.change(voice, { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "收起" }));
    expect(voice).not.toBeVisible();
    expect(screen.getByText("有设置需要修正")).toBeVisible();

    const create = await createButton();
    expect(create).toHaveAccessibleDescription("还需要：旁白音色 ID");
    fireEvent.click(create);
    expect(screen.getByRole("button", { name: "收起" })).toHaveAttribute("aria-expanded", "true");
    expect(voice).toBeVisible();
    expect(voice).toHaveFocus();
    expect(API.createProject).not.toHaveBeenCalled();
  });

  it("goes back to step 1 with the entered basics kept", async () => {
    render(<CreateProjectModal />);
    fillBasics();
    clickNext();
    fireEvent.click(await screen.findByRole("button", { name: "上一步" }));
    expect(screen.getByRole("textbox", { name: "项目标题" })).toHaveValue("demo");
    expect(API.createProject).not.toHaveBeenCalled();
    expect(screen.getByRole("radio", { name: /旁白\/解说/ })).toBeChecked();
    expect(nextButton()).toBeEnabled();
  });

  it("revalidates duration and resolution when step 1 switches the executing video model", async () => {
    vi.spyOn(API, "getSystemConfig").mockResolvedValue({
      ...mockSysConfig,
      settings: {
        ...mockSysConfig.settings,
        default_video_backend_i2v: "gemini-aistudio/veo-3",
        default_video_backend_r2v: "ark/seedance",
      },
    } as never);
    vi.spyOn(API, "getProviders").mockResolvedValue({
      providers: [
        {
          id: "gemini-aistudio", display_name: "Gemini AI Studio", description: "", status: "ready" as const,
          media_types: ["video", "image", "text"], capabilities: [], credential_count: 0,
          models: {
            "veo-3": {
              display_name: "veo-3", media_type: "video", capabilities: [], default: false,
              supported_durations: [4, 6, 8],
              resolutions: ["720p", "1080p"],
            },
          },
        },
        {
          id: "ark", display_name: "Ark", description: "", status: "ready" as const,
          media_types: ["video"], capabilities: [], credential_count: 0,
          models: {
            seedance: {
              display_name: "seedance", media_type: "video", capabilities: [], default: false,
              supported_durations: [5, 10],
              resolutions: ["720p"],
            },
          },
        },
      ],
    } as never);

    render(<CreateProjectModal />);
    fillBasics();
    clickNext();
    await openAdvanced();
    fireEvent.click(await screen.findByRole("radio", { name: "4 秒" }));
    fireEvent.change(screen.getByRole("combobox", { name: /分辨率/ }), { target: { value: "1080p" } });
    fireEvent.click(screen.getByRole("button", { name: "上一步" }));
    fireEvent.click(screen.getByRole("radio", { name: /参考生视频/ }));
    fireEvent.click(await walkToStyle());
    await waitFor(() =>
      expect(API.createProject).toHaveBeenCalledWith(
        expect.objectContaining({ generation_mode: "reference_video", default_duration: null }),
      ),
    );
    const payload = vi.mocked(API.createProject).mock.calls[0][0] as { model_settings?: Record<string, unknown> };
    expect(payload.model_settings).toBeUndefined();
  });

  it("writes the image quality picked on step 2 into model_settings under the executing image model", async () => {
    vi.spyOn(API, "getSystemConfig").mockResolvedValue({
      ...mockSysConfig,
      settings: { ...mockSysConfig.settings, default_image_backend: "openai/gpt-image-2" },
      options: { ...mockSysConfig.options, image_backends: ["openai/gpt-image-2"] },
    } as never);
    vi.spyOn(API, "getProviders").mockResolvedValue({
      providers: [
        ...mockProviders.providers,
        {
          id: "openai", display_name: "OpenAI", description: "", status: "ready" as const,
          media_types: ["image"], capabilities: [], credential_count: 0,
          models: {
            "gpt-image-2": {
              display_name: "GPT Image 2", media_type: "image", capabilities: [], default: true,
              supported_durations: [], resolutions: ["1K", "2K"], qualities: ["low", "medium", "high"],
            },
          },
        },
      ],
    } as never);

    const user = userEvent.setup();
    render(<CreateProjectModal />);
    fillBasics();
    clickNext();
    await openAdvanced();
    await user.click(await screen.findByRole("combobox", { name: "画质" }));
    await user.click(await screen.findByRole("option", { name: "high" }));
    expect(screen.getByRole("combobox", { name: "画质" })).toHaveTextContent("high");
    fireEvent.click(await createButton());

    await waitFor(() => expect(API.createProject).toHaveBeenCalled());
    const payload = vi.mocked(API.createProject).mock.calls[0][0] as { model_settings?: Record<string, unknown> };
    expect(payload.model_settings).toEqual({ "openai/gpt-image-2": { quality: "high" } });
  });

  it("lets step 2 pick independent t2i and i2i image resolutions when global defaults use different models", async () => {
    vi.spyOn(API, "getSystemConfig").mockResolvedValue({
      ...mockSysConfig,
      settings: {
        ...mockSysConfig.settings,
        default_image_backend_t2i: "gemini-aistudio/nano-banana",
        default_image_backend_i2i: "openai/gpt-image-2",
      },
      options: {
        ...mockSysConfig.options,
        image_backends: ["gemini-aistudio/nano-banana", "openai/gpt-image-2"],
        provider_names: { "gemini-aistudio": "Gemini AI Studio", openai: "OpenAI" },
      },
    } as never);
    vi.spyOn(API, "getProviders").mockResolvedValue({
      providers: [
        {
          ...mockProviders.providers[0],
          models: {
            ...mockProviders.providers[0].models,
            "nano-banana": {
              display_name: "Nano Banana",
              media_type: "image",
              capabilities: [],
              default: true,
              supported_durations: [],
              resolutions: ["1K", "2K", "4K"],
              qualities: [],
            },
          },
        },
        {
          id: "openai",
          display_name: "OpenAI",
          description: "",
          status: "ready" as const,
          media_types: ["image"],
          capabilities: [],
          credential_count: 0,
          models: {
            "gpt-image-2": {
              display_name: "GPT Image 2",
              media_type: "image",
              capabilities: [],
              default: true,
              supported_durations: [],
              resolutions: ["1K", "2K"],
              qualities: [],
            },
          },
        },
      ],
    } as never);

    const user = userEvent.setup();
    render(<CreateProjectModal />);
    fillBasics();
    clickNext();
    await openAdvanced();

    const t2iPicker = await screen.findByRole("combobox", { name: "文生图 · 分辨率" });
    const i2iPicker = screen.getByRole("combobox", { name: "图生图 · 分辨率" });
    await user.click(t2iPicker);
    await user.click(await screen.findByRole("option", { name: "4K" }));
    await user.click(i2iPicker);
    expect(screen.queryByRole("option", { name: "4K" })).not.toBeInTheDocument();
    await user.click(await screen.findByRole("option", { name: "2K" }));

    fireEvent.click(await createButton());

    await waitFor(() => expect(API.createProject).toHaveBeenCalled());
    const payload = vi.mocked(API.createProject).mock.calls[0][0] as { model_settings?: Record<string, unknown> };
    expect(payload.model_settings).toEqual({
      "gemini-aistudio/nano-banana": { resolution: "4K" },
      "openai/gpt-image-2": { resolution: "2K" },
    });
  });

  it("collapses split image resolutions into one picker when step 2 overrides the project default image model", async () => {
    vi.spyOn(API, "getSystemConfig").mockResolvedValue({
      ...mockSysConfig,
      settings: {
        ...mockSysConfig.settings,
        default_image_backend_t2i: "gemini-aistudio/nano-banana",
        default_image_backend_i2i: "openai/gpt-image-2",
      },
      options: {
        ...mockSysConfig.options,
        image_backends: ["gemini-aistudio/nano-banana", "openai/gpt-image-2"],
        provider_names: { "gemini-aistudio": "Gemini AI Studio", openai: "OpenAI" },
      },
    } as never);
    vi.spyOn(API, "getProviders").mockResolvedValue({
      providers: [
        {
          ...mockProviders.providers[0],
          models: {
            ...mockProviders.providers[0].models,
            "nano-banana": {
              display_name: "Nano Banana",
              media_type: "image",
              capabilities: [],
              default: true,
              supported_durations: [],
              resolutions: ["1K", "2K", "4K"],
              qualities: [],
            },
          },
        },
        {
          id: "openai",
          display_name: "OpenAI",
          description: "",
          status: "ready" as const,
          media_types: ["image"],
          capabilities: [],
          credential_count: 0,
          models: {
            "gpt-image-2": {
              display_name: "GPT Image 2",
              media_type: "image",
              capabilities: [],
              default: true,
              supported_durations: [],
              resolutions: ["1K", "2K"],
              qualities: [],
            },
          },
        },
      ],
    } as never);

    const user = userEvent.setup();
    render(<CreateProjectModal />);
    fillBasics();
    clickNext();
    await openAdvanced();

    await user.click(await screen.findByRole("combobox", { name: "图生图 · 分辨率" }));
    await user.click(await screen.findByRole("option", { name: "2K" }));
    await user.click(screen.getByRole("combobox", { name: "默认图片模型" }));
    await user.click(await screen.findByRole("option", { name: /nano-banana/ }));

    expect(screen.queryByRole("combobox", { name: "文生图 · 分辨率" })).not.toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: "图生图 · 分辨率" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("combobox", { name: "分辨率" }));
    await user.click(await screen.findByRole("option", { name: "4K" }));

    fireEvent.click(await createButton());

    await waitFor(() => expect(API.createProject).toHaveBeenCalled());
    const payload = vi.mocked(API.createProject).mock.calls[0][0] as { model_settings?: Record<string, unknown> };
    expect(payload.model_settings).toEqual({
      "gemini-aistudio/nano-banana": { resolution: "4K" },
    });
  });

  it("shows an error toast and stays on the last step when createProject fails", async () => {
    vi.spyOn(API, "createProject").mockRejectedValueOnce(new Error("boom"));
    render(<CreateProjectModal />);
    fillBasics();
    fireEvent.click(await walkToStyle());
    await waitFor(() => expect(useAppStore.getState().toast?.text).toBe("创建项目失败：boom"));
    expect(navigateMock).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "创建项目" })).toBeEnabled();
  });

  it("uploads the custom style image after creating the project", async () => {
    render(<CreateProjectModal />);
    fillBasics();
    const create = await walkToStyle();
    const file = pickCustomStyleFile();
    fireEvent.click(create);

    await waitFor(() =>
      expect(API.createProject).toHaveBeenCalledWith(expect.objectContaining({ style_template_id: null })),
    );
    await waitFor(() => expect(API.uploadStyleImage).toHaveBeenCalledWith("demo-proj", file));
  });

  it("shows the server's reason, as one sentence, when the style image upload is rejected", async () => {
    vi.spyOn(API, "uploadStyleImage").mockRejectedValueOnce(
      new ApiRequestError("还没有设置文本默认模型：请在「全局设置 → 默认模型」中选择。", undefined, 400),
    );
    render(<CreateProjectModal />);
    fillBasics();
    const create = await walkToStyle();
    pickCustomStyleFile();
    fireEvent.click(create);

    await waitFor(() =>
      expect(useAppStore.getState().toast).toMatchObject({
        text: "风格参考图上传失败：还没有设置文本默认模型：请在「全局设置 → 默认模型」中选择。可稍后在项目设置中重新上传。",
        tone: "warning",
      }),
    );
    expect(navigateMock).toHaveBeenCalledWith("/app/projects/demo-proj");
  });

  it.each([
    ["a network failure", new TypeError("Failed to fetch")],
    ["a gateway timeout", new ApiRequestError("Gateway Timeout", undefined, 504)],
    ["a request error the server gave no detail for", new ApiRequestError("上传失败", undefined, 413)],
  ])("falls back to the generic hint when the style image upload fails with %s", async (_case, error) => {
    vi.spyOn(API, "uploadStyleImage").mockRejectedValueOnce(error);
    render(<CreateProjectModal />);
    fillBasics();
    const create = await walkToStyle();
    pickCustomStyleFile();
    fireEvent.click(create);

    await waitFor(() =>
      expect(useAppStore.getState().toast).toMatchObject({
        text: "风格参考图上传失败，可稍后在项目设置中重新上传",
        tone: "warning",
      }),
    );
    expect(navigateMock).toHaveBeenCalledWith("/app/projects/demo-proj");
  });

  it("keeps the uploaded style preview across leaving and returning to step 2, and frees every preview it stops using", async () => {
    let seq = 0;
    const created = vi.spyOn(URL, "createObjectURL").mockImplementation(() => `blob:preview-${++seq}`);
    const revoked = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    render(<CreateProjectModal />);
    fillBasics();
    await walkToStyle();
    fireEvent.click(screen.getByRole("tab", { name: "自定义" }));
    const fileInput = document.querySelector("input[type='file']") as HTMLInputElement;
    Object.defineProperty(fileInput, "files", { value: [new File(["content"], "style.png", { type: "image/png" })] });
    fireEvent.change(fileInput);
    const preview = () => screen.getByRole("img", { name: "上传风格参考图" }).getAttribute("src");
    expect(preview()).toBe("blob:preview-1");

    fireEvent.click(screen.getByRole("button", { name: "上一步" }));
    clickNext();
    await createButton();

    const shown = preview();
    expect(shown).not.toBeNull();
    expect(revoked).not.toHaveBeenCalledWith(shown);
    const stale = created.mock.results.map((r) => r.value as string).filter((url) => url !== shown);
    expect(revoked.mock.calls.map(([url]) => url).sort()).toEqual(stale.sort());
    created.mockRestore();
    revoked.mockRestore();
  });

  it("creates without a style when the custom tab has no image", async () => {
    render(<CreateProjectModal />);
    fillBasics();
    const create = await walkToStyle();
    fireEvent.click(screen.getByRole("tab", { name: "自定义" }));
    fireEvent.click(create);
    await waitFor(() =>
      expect(API.createProject).toHaveBeenCalledWith(expect.objectContaining({ style_template_id: null })),
    );
    expect(API.uploadStyleImage).not.toHaveBeenCalled();
  });
});

describe("CreateProjectModal ad mode", () => {
  beforeEach(() => installStubs("ad-proj"));

  it("submits the chosen target duration and no default duration", async () => {
    render(<CreateProjectModal />);
    fillBasics({ mode: "广告\\/短片" });
    clickNext();
    fireEvent.click(await screen.findByRole("radio", { name: "30 秒" }));
    expect(screen.queryByLabelText(/单集目标时长/)).not.toBeInTheDocument();
    fireEvent.click(await createButton());
    await waitFor(() => expect(API.createProject).toHaveBeenCalled());

    const payload = vi.mocked(API.createProject).mock.calls[0][0];
    expect(payload).toEqual(expect.objectContaining({ content_mode: "ad", target_duration: 30 }));
    expect(payload).not.toHaveProperty("default_duration");
    expect(navigateMock).toHaveBeenCalledWith("/app/projects/ad-proj");
  });

  it("holds creation until a custom total length is a positive whole number", async () => {
    render(<CreateProjectModal />);
    fillBasics({ mode: "广告\\/短片" });
    clickNext();
    fireEvent.click(await screen.findByRole("radio", { name: "自定义" }));
    const create = await createButton();
    expect(create).toHaveAccessibleDescription("请修正：作品总时长");
    fireEvent.click(create);
    expect(API.createProject).not.toHaveBeenCalled();
    const custom = screen.getByRole("spinbutton", { name: "自定义作品总时长（秒）" });
    expect(custom).toHaveFocus();
    fireEvent.change(custom, { target: { value: "45" } });
    await waitFor(() => expect(create).not.toHaveAccessibleDescription());
    fireEvent.click(create);
    await waitFor(() =>
      expect(API.createProject).toHaveBeenCalledWith(expect.objectContaining({ target_duration: 45 })),
    );
  });
});

function sysConfigFor(lang: string) {
  return {
    ...mockSysConfig,
    settings: { ...mockSysConfig.settings, default_video_backend: "gemini-aistudio/veo-3" },
    options: {
      ...mockSysConfig.options,
      provider_names: {
        "gemini-aistudio": lang === "en" ? "Gemini AI Studio (EN)" : "Gemini AI Studio（中文）",
      },
    },
  };
}

describe("CreateProjectModal language switch", () => {
  beforeEach(() => {
    navigateMock.mockClear();
    useProjectsStore.setState(useProjectsStore.getInitialState(), true);
    useProjectsStore.setState({ showCreateModal: true });
    useAppStore.setState(useAppStore.getInitialState(), true);
    vi.spyOn(API, "getSystemConfig").mockImplementation(() =>
      Promise.resolve(sysConfigFor(i18n.language) as never),
    );
    vi.spyOn(API, "getProviders").mockResolvedValue(mockProviders as never);
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });
    vi.spyOn(API, "getNarrationDefaults").mockResolvedValue(narrationDefaults);
    vi.spyOn(API, "getTtsModelCapabilities").mockResolvedValue({ supports_speed: true, voices: [] });
    stubModelVideoCapabilities();
  });

  afterEach(async () => {
    await act(async () => {
      await i18n.changeLanguage("zh");
    });
  });

  async function goToStep2() {
    fillBasics();
    clickNext();
    await waitFor(async () => expect(await createButton()).toBeEnabled());
    await openAdvanced();
  }

  it("renders the model catalog in the new language after the interface language changes", async () => {
    render(<CreateProjectModal />);
    await goToStep2();
    expect(screen.getAllByText(/Gemini AI Studio（中文）/).length).toBeGreaterThan(0);

    await act(async () => {
      await i18n.changeLanguage("en");
    });

    await waitFor(() =>
      expect(screen.getAllByText(/Gemini AI Studio \(EN\)/).length).toBeGreaterThan(0),
    );
    expect(screen.queryByText(/Gemini AI Studio（中文）/)).not.toBeInTheDocument();
  });

  it("keeps step2 usable while the catalog is being refetched", async () => {
    let releaseRefetch: (() => void) | null = null;
    vi.spyOn(API, "getSystemConfig").mockImplementation(() => {
      const lang = i18n.language;
      if (lang !== "en") return Promise.resolve(sysConfigFor(lang) as never);
      return new Promise((resolve) => {
        releaseRefetch = () => resolve(sysConfigFor(lang) as never);
      });
    });

    render(<CreateProjectModal />);
    await goToStep2();

    await act(async () => {
      await i18n.changeLanguage("en");
    });

    expect(screen.getAllByText(/Gemini AI Studio（中文）/).length).toBeGreaterThan(0);
    expect(await createButton()).toBeEnabled();

    await act(async () => {
      releaseRefetch?.();
      await Promise.resolve();
    });
    await waitFor(() =>
      expect(screen.getAllByText(/Gemini AI Studio \(EN\)/).length).toBeGreaterThan(0),
    );
  });
});
